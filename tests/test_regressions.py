"""Regression tests for pyScope's collector and report shaping.

Run from the repo root:

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "python"))

from pyscope.memory import approx_deep_size, describe_object, scan_namespace_objects
from pyscope.profiler import DetailedProfiler, SpanNode, _estimate_retained_bytes
from pyscope.project import ProjectContext
from pyscope.timeline import TimelineRecorder
from pyscope.tree_shape import span_to_ui_dict


class TestDeepSize(unittest.TestCase):
    def test_returns_a_size_rather_than_none(self):
        """approx_deep_size fell off the end of its loop and returned None, which
        made every caller's size comparison raise and silently drop the object."""
        size = approx_deep_size({i: bytes(10_000) for i in range(10)})
        self.assertIsInstance(size, int)
        self.assertGreater(size, 100_000)

    def test_describe_object_reports_numeric_peak(self):
        info = describe_object([bytearray(100_000) for _ in range(5)])
        self.assertIsInstance(info["peak_bytes"], int)
        self.assertGreater(info["peak_bytes"], 400_000)


class TestNamespaceScan(unittest.TestCase):
    def test_finds_large_objects(self):
        ns = {"frames": {i: bytes(100_000) for i in range(20)}, "__file__": "x.py"}
        found = scan_namespace_objects(ns, script_path="x.py")
        self.assertTrue(found)
        self.assertGreater(found[0]["peak_bytes"], 1_000_000)

    def test_name_hint_keeps_the_shape_description(self):
        """Splitting the hint on "=" cut it at its own "len=" and produced
        hints like "frames=20)" instead of "frames=dict(len=20)"."""
        ns = {"frames": {i: bytes(100_000) for i in range(20)}, "__file__": "x.py"}
        hint = scan_namespace_objects(ns, script_path="x.py")[0]["name_hint"]
        self.assertTrue(hint.startswith("frames="), hint)
        self.assertIn("dict", hint)
        self.assertIn("len=20", hint)


class TestRetainedSizeEstimate(unittest.TestCase):
    def test_uniform_buffer_list_is_accurate(self):
        obj = [bytearray(1000) for _ in range(500)]
        self.assertAlmostEqual(_estimate_retained_bytes(obj) / 500_000, 1.0, delta=0.1)

    def test_cost_does_not_grow_with_container_length(self):
        """This runs on every return from the frame owning the container, so an
        O(n) scan made a loop that appends to a list quadratic overall."""
        small = [bytearray(100) for _ in range(1_000)]
        large = [bytearray(100) for _ in range(200_000)]

        def timed(obj):
            best = float("inf")
            for _ in range(5):
                t = time.perf_counter()
                _estimate_retained_bytes(obj)
                best = min(best, time.perf_counter() - t)
            return best

        # 200x the elements must not mean anything like 200x the work.
        self.assertLess(timed(large), max(timed(small) * 20, 0.002))


class TestProjectContextCache(unittest.TestCase):
    def test_cache_matches_uncached_result(self):
        ctx = ProjectContext(script_path="/app/main.py", project_root="/app")
        for path in ("/app/main.py", "/app/pkg/util.py", "/other/lib.py", "<string>", ""):
            expected = ctx._compute_is_user_code(path)
            self.assertEqual(ctx.is_user_code(path), expected, path)
            self.assertEqual(ctx.is_user_code(path), expected, path)  # cached read

    def test_excluded_dirs_still_respected_through_cache(self):
        ctx = ProjectContext(script_path="/app/main.py", project_root="/app", exclude_dirs=["tests"])
        self.assertTrue(ctx.is_user_code("/app/pkg/util.py"))
        self.assertFalse(ctx.is_user_code("/app/tests/test_util.py"))


class TestShouldRecordCache(unittest.TestCase):
    def _profiler(self):
        return DetailedProfiler(
            project_root="/app",
            script_path="/app/main.py",
            user_code_only=True,
            include_library_python=True,
        )

    def test_user_code_and_stdlib_verdicts(self):
        p = self._profiler()
        self.assertTrue(p._should_record("/app/util.py", "helper", "util"))
        self.assertFalse(p._should_record("/usr/lib/python3.11/json/decoder.py", "decode", "json"))

    def test_parent_dependent_verdict_is_not_frozen_by_the_cache(self):
        """Third-party frames are kept only under a user *function*. That depends
        on the live stack, so it must be re-evaluated even on a cache hit."""
        p = self._profiler()
        lib = "/usr/lib/python3.11/site-packages/thirdparty/core.py"

        self.assertFalse(p._should_record(lib, "compute", "thirdparty.core"))

        p._stack.append((SpanNode(name="run", filename="/app/main.py"), 0.0, ("py", "k"), None))
        self.assertTrue(p._should_record(lib, "compute", "thirdparty.core"))

        # Module-level user frames are import-time; library children stay hidden.
        p._stack[-1] = (SpanNode(name="<module>", filename="/app/main.py"), 0.0, ("py", "k"), None)
        self.assertFalse(p._should_record(lib, "compute", "thirdparty.core"))


class TestTimelineCallCounts(unittest.TestCase):
    def test_call_total_counts_every_invocation(self):
        tl = TimelineRecorder(min_duration_ms=1000.0, min_per_symbol=2)
        tl.start()
        for _ in range(50):
            sid = tl.enter(name="work", filename="/app/main.py", kind="user")
            tl.leave(sid)
        tl.stop()
        spans = tl.to_dict(mode="detailed")["spans"]
        self.assertTrue(spans)
        for s in spans:
            self.assertEqual(s["call_total"], 50)
            self.assertLessEqual(s["call_kept"], s["call_total"])

    def test_short_calls_still_get_representation(self):
        """Every call here is far below the duration floor. Without a per-symbol
        floor the function vanishes from the timeline entirely."""
        tl = TimelineRecorder(min_duration_ms=1000.0, min_per_symbol=3)
        tl.start()
        for _ in range(100):
            sid = tl.enter(name="fast_fn", filename="/app/main.py", kind="user")
            tl.leave(sid)
        tl.stop()
        spans = tl.to_dict(mode="detailed")["spans"]
        self.assertEqual(len(spans), 3)
        self.assertEqual(spans[0]["call_total"], 100)
        self.assertEqual(spans[0]["call_kept"], 3)

    def test_counting_survives_span_cap(self):
        tl = TimelineRecorder(min_duration_ms=0.0, max_spans=1000, min_per_symbol=0)
        tl.start()
        for _ in range(40):
            sid = tl.enter(name="work", filename="/app/main.py", kind="user")
            tl.leave(sid)
        tl.truncated = True  # simulate hitting the cap mid-run
        for _ in range(60):
            sid = tl.enter(name="work", filename="/app/main.py", kind="user")
            tl.leave(sid)
        tl.stop()
        spans = tl.to_dict(mode="detailed")["spans"]
        self.assertEqual(spans[0]["call_total"], 100)


class TestTreeRollup(unittest.TestCase):
    def test_pruned_children_are_rolled_up_not_dropped(self):
        """Children past the cap used to disappear, so child call counts and time
        no longer added up against the parent."""
        root = SpanNode(name="parent", filename="/app/main.py", calls=1, inclusive_ns=100_000_000)
        for i in range(60):
            root.children[f"c{i}"] = SpanNode(
                name=f"child{i}",
                filename="/app/main.py",
                calls=10,
                inclusive_ns=1_000_000,
            )
        out = span_to_ui_dict(root, script_path="/app/main.py", project_root="/app")

        total_calls = sum(c["calls"] for c in out["children"])
        self.assertEqual(total_calls, 600)
        self.assertTrue(any(c["name"].startswith("(other") for c in out["children"]))


if __name__ == "__main__":
    unittest.main()
