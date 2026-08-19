"""Call-tree profilers for fast (sampling) and detailed (instrumented) modes."""

from __future__ import annotations

import itertools
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from pyscope.filters import (
    NOISE_LIB_FUNCNAMES,
    c_span_label,
    is_interesting_lib_module,
    is_noise_frame,
    is_pyscope_agent_path,
    is_stdlib_path,
    is_third_party_path,
    resolve_c_function,
    should_record_c_call,
)
from pyscope.project import ProjectContext
from pyscope.timeline import TimelineRecorder, snapshot_local_names

# Cached verdicts for _should_record. IF_USER_PARENT depends on the live stack
# and so is resolved per event rather than cached.
_RECORD_YES = "yes"
_RECORD_NO = "no"
_RECORD_IF_USER_PARENT = "parent"


def _now() -> float:
    return time.perf_counter()


def _is_extension_filename(filename: str) -> bool:
    return (filename or "").startswith("<extension")


def _frame_identity(frame) -> tuple[str, str, str, int]:
    code = frame.f_code
    filename = code.co_filename
    funcname = code.co_name
    module = frame.f_globals.get("__name__", "") or ""
    return module, funcname, filename, frame.f_lineno


def _span_key(module: str, funcname: str, filename: str) -> str:
    base = os.path.basename(filename) if filename else ""
    if module:
        return f"{module}.{funcname}"
    if base:
        return f"{base}:{funcname}"
    return funcname


def _sampled_item_bytes(seq: list, n: int, probes: int = 8) -> int:
    """Mean payload size of up to ``probes`` elements spread across ``seq``.

    Estimating from samples keeps this O(1) in the length of the container. A full
    scan would be O(n) per call, and this runs on every return from the function
    holding the container — so a loop appending to a list would cost O(n^2) overall.
    """
    step = max(1, n // probes)
    total = 0
    taken = 0
    for i in range(0, n, step):
        if taken >= probes:
            break
        try:
            total += len(seq[i])
        except Exception:
            continue
        taken += 1
    if not taken:
        return 0
    return total // taken


def _estimate_retained_bytes(obj: Any) -> int:
    """Cheap size estimate for hotspot tracking during profiling.

    Must stay O(1) in container length: called on every return from the frame
    that owns the object.
    """
    try:
        if hasattr(obj, "nbytes"):
            return int(obj.nbytes)  # numpy
    except Exception:
        pass
    try:
        if type(obj).__name__ == "Tensor":
            return int(obj.numel() * obj.element_size())
    except Exception:
        pass
    try:
        if isinstance(obj, dict) and obj:
            n = len(obj)
            sample = next(iter(obj.values()))
            if hasattr(sample, "nbytes"):
                return int(sample.nbytes) * n
            if type(sample).__name__ == "Tensor":
                return int(sample.numel() * sample.element_size()) * n
            if isinstance(sample, (bytes, bytearray, memoryview)):
                # islice, not list(), so this stays O(probes) rather than O(n)
                probe = list(itertools.islice(obj.values(), 8))
                return sys.getsizeof(obj) + _sampled_item_bytes(probe, len(probe)) * n
            # shallow fallback scaled
            return sys.getsizeof(obj) + n * sys.getsizeof(sample)
        if isinstance(obj, list) and obj:
            n = len(obj)
            sample = obj[0]
            if hasattr(sample, "nbytes"):
                return int(sample.nbytes) * n
            # bytearray / bytes buffers: len() is the payload size
            if isinstance(sample, (bytes, bytearray, memoryview)):
                return sys.getsizeof(obj) + _sampled_item_bytes(obj, n) * n
            return sys.getsizeof(obj) + n * sys.getsizeof(sample)
        if isinstance(obj, (bytes, bytearray, memoryview)):
            return sys.getsizeof(obj)
        return sys.getsizeof(obj)
    except Exception:
        return 0


@dataclass
class SpanNode:
    name: str
    module: str = ""
    filename: str = ""
    lineno: int = 0
    calls: int = 0
    inclusive_ns: int = 0
    exclusive_ns: int = 0
    children: dict[str, "SpanNode"] = field(default_factory=dict)

    def child(self, key: str, **kwargs) -> "SpanNode":
        node = self.children.get(key)
        if node is None:
            node = SpanNode(name=kwargs.get("name", key))
            for k, v in kwargs.items():
                if k != "name" and hasattr(node, k):
                    setattr(node, k, v)
            self.children[key] = node
        return node

    def to_dict(
        self,
        *,
        max_children: int = 40,
        min_duration_ms: float = 0.05,
        max_depth: int = 24,
        depth: int = 0,
    ) -> dict[str, Any]:
        """Serialize tree with pruning so reports stay UI-friendly."""
        kids_sorted = sorted(self.children.values(), key=lambda c: c.inclusive_ns, reverse=True)
        children_out: list[dict[str, Any]] = []
        if depth < max_depth:
            kept = 0
            other_ns = 0
            other_calls = 0
            for c in kids_sorted:
                dur_ms = c.inclusive_ns / 1e6
                if kept < max_children and dur_ms >= min_duration_ms:
                    children_out.append(
                        c.to_dict(
                            max_children=max_children,
                            min_duration_ms=min_duration_ms,
                            max_depth=max_depth,
                            depth=depth + 1,
                        )
                    )
                    kept += 1
                else:
                    other_ns += c.inclusive_ns
                    other_calls += c.calls
            if other_ns > 0:
                children_out.append(
                    {
                        "name": "(other)",
                        "module": "",
                        "filename": "",
                        "lineno": 0,
                        "calls": other_calls,
                        "duration_ms": round(other_ns / 1e6, 3),
                        "self_ms": round(other_ns / 1e6, 3),
                        "children": [],
                    }
                )
        return {
            "name": self.name,
            "module": self.module,
            "filename": self.filename,
            "lineno": self.lineno,
            "calls": self.calls,
            "duration_ms": round(self.inclusive_ns / 1e6, 3),
            "self_ms": round(self.exclusive_ns / 1e6, 3),
            "children": children_out,
        }


@dataclass
class LiveObjectPeak:
    name: str
    type: str
    peak_bytes: int
    function: str
    filename: str
    object_id: int = 0
    lineno: int = 0


class DetailedProfiler:
    """Call tree via sys.monitoring (PY_START/PY_RETURN) or setprofile.

    * detailed (default): monitoring when available; user project frames only.
    * library mode: setprofile with Python third-party frames + Python→C
      extension entry points (OpenCV, torch, numpy, scipy, …). Higher overhead.
    """

    _TOOL_ID = None

    def __init__(
        self,
        track_objects: bool = True,
        min_object_bytes: int = 256 * 1024,
        project_root: str = "",
        script_path: str = "",
        exclude_dirs: Optional[list[str]] = None,
        user_code_only: bool = True,
        track_c_calls: bool = False,
        include_library_python: bool = False,
        record_timeline: bool = True,
    ) -> None:
        self.root = SpanNode(name="<root>")
        # stack entries: (node, start_time, token, timeline_id)
        self._stack: list[tuple[SpanNode, float, Any, Optional[int]]] = []
        self._active = False
        self.track_objects = track_objects and os.environ.get("PYSCOPE_TRACK_LOCALS", "1") != "0"
        self.min_object_bytes = min_object_bytes
        # Keyed by object id so the same retained object is not reported many times
        self.object_peaks: dict[int, LiveObjectPeak] = {}
        self._return_counter = 0
        # (filename, funcname, module) -> cached _should_record verdict
        self._record_cache: dict[tuple[str, str, str], str] = {}
        # (filename, funcname) -> how many returns we have seen, for scan backoff
        self._locals_seen: dict[tuple[str, str], int] = {}
        self.user_code_only = user_code_only
        self.track_c_calls = track_c_calls
        self.include_library_python = include_library_python or (not user_code_only)
        # library / c_call mode requires setprofile (monitoring has no C-call events)
        self._use_monitoring = (
            hasattr(sys, "monitoring") and not track_c_calls and not self.include_library_python
        )
        # When including library Python without c_calls, still prefer monitoring if possible
        if include_library_python and not track_c_calls and hasattr(sys, "monitoring"):
            self._use_monitoring = True
        if track_c_calls:
            self._use_monitoring = False
        self.project = ProjectContext(
            script_path=script_path,
            project_root=project_root,
            exclude_dirs=list(exclude_dirs or []),
        )
        max_spans = 100_000
        try:
            max_spans = int(os.environ.get("PYSCOPE_TIMELINE_MAX", "100000"))
        except Exception:
            pass
        self.timeline = TimelineRecorder(
            enabled=record_timeline and os.environ.get("PYSCOPE_NO_TIMELINE", "0") != "1",
            min_duration_ms=float(os.environ.get("PYSCOPE_TIMELINE_MIN_MS", "0.05")),
            max_spans=max(1000, max_spans),
            locals_min_ms=float(os.environ.get("PYSCOPE_TIMELINE_LOCALS_MIN_MS", "1.0")),
            approx=False,
            min_per_symbol=int(os.environ.get("PYSCOPE_TIMELINE_MIN_PER_SYMBOL", "3")),
        )

    def _parent_is_user_function(self) -> bool:
        """True if the top of our recorded stack is a user *function* (not module body)."""
        if not self._stack:
            return False
        parent = self._stack[-1][0]
        if _is_extension_filename(parent.filename):
            return False
        if not self.project.is_user_code(parent.filename):
            return False
        # Module-level frames are usually import-time; skip library children under them
        raw = parent.name or ""
        if raw in ("<module>", "__main__") or raw.endswith(".py"):
            return False
        return True

    def _should_record(self, filename: str, funcname: str, module: str = "") -> bool:
        """Whether this frame becomes a span.

        Split into a cacheable verdict (pure function of the frame's identity) and
        a stack-dependent tail, so the common case is a single dict lookup instead
        of repeated path math on every call/return event.
        """
        key = (filename, funcname, module)
        verdict = self._record_cache.get(key)
        if verdict is None:
            verdict = self._static_record_verdict(filename, funcname, module)
            if len(self._record_cache) < 50_000:
                self._record_cache[key] = verdict
        if verdict is _RECORD_YES:
            return True
        if verdict is _RECORD_NO:
            return False
        # _RECORD_IF_USER_PARENT: depends on the live stack, so never cached.
        return self._parent_is_user_function()

    def _static_record_verdict(self, filename: str, funcname: str, module: str) -> str:
        if not filename or filename.startswith("<frozen"):
            return _RECORD_NO
        if is_pyscope_agent_path(filename):
            return _RECORD_NO
        if module.startswith("pyscope"):
            return _RECORD_NO
        if is_noise_frame(module, funcname, filename):
            return _RECORD_NO
        if self.user_code_only and not self.include_library_python:
            if self.project.project_root:
                return _RECORD_YES if self.project.is_user_code(filename) else _RECORD_NO
            # Without a project root, skip obvious stdlib/import plumbing
            plain = not is_stdlib_path(filename) and "importlib" not in filename.replace("\\", "/")
            return _RECORD_YES if plain else _RECORD_NO
        # Library-aware mode: always keep user code
        if self.project.is_user_code(filename):
            return _RECORD_YES
        if is_stdlib_path(filename):
            return _RECORD_NO
        if filename.startswith("<"):
            return _RECORD_NO
        # Third-party / other library Python: only as direct callees of a user *function*
        # (avoids drowning the tree in import-time numpy/cv2/torch package init).
        if not self.include_library_python:
            return _RECORD_NO
        if funcname in ("<module>",) or funcname in (
            "__getattr__",
            "__getattribute__",
        ):
            return _RECORD_NO
        if funcname in NOISE_LIB_FUNCNAMES:
            return _RECORD_NO
        if is_third_party_path(filename) or not is_stdlib_path(filename):
            return _RECORD_IF_USER_PARENT
        return _RECORD_NO

    def start(self) -> None:
        self._active = True
        self.timeline.start()
        if self._use_monitoring:
            self._start_monitoring()
        else:
            sys.setprofile(self._profile)

    def stop(self) -> None:
        if self._use_monitoring:
            self._stop_monitoring()
        else:
            sys.setprofile(None)
        self._active = False
        end = _now()
        while self._stack:
            node, start, _token, tl_id = self._stack.pop()
            dt = int((end - start) * 1e9)
            node.inclusive_ns += dt
            if tl_id is not None:
                self.timeline.leave(tl_id, force_keep=True)
        self.timeline.stop()
        self._recompute_exclusive(self.root)

    def _tl_enter(
        self,
        *,
        name: str,
        filename: str,
        lineno: int = 0,
        module: str = "",
        kind: str = "user",
    ) -> Optional[int]:
        is_user = kind == "user" and self.project.is_user_code(filename)
        if kind == "extension":
            is_user = False
        return self.timeline.enter(
            name=name,
            filename=filename,
            lineno=lineno,
            module=module,
            kind=kind,
            is_user=is_user or (kind == "user"),
        )

    def _tl_leave(
        self,
        tl_id: Optional[int],
        *,
        frame=None,  # noqa: ANN001
        is_user: bool = False,
    ) -> None:
        if tl_id is None:
            return
        names = None
        if is_user and frame is not None:
            names = snapshot_local_names(frame)
        self.timeline.leave(tl_id, locals_names=names)

    def _start_monitoring(self) -> None:
        mon = sys.monitoring
        # Pick a free tool id
        tool_id = None
        for candidate in range(0, getattr(mon, "DEBUGGER_ID", 2) + 5):
            try:
                mon.use_tool_id(candidate, "pyscope")
                tool_id = candidate
                break
            except Exception:
                continue
        if tool_id is None:
            self._use_monitoring = False
            sys.setprofile(self._profile)
            return
        DetailedProfiler._TOOL_ID = tool_id
        mon.register_callback(tool_id, mon.events.PY_START, self._on_py_start)
        mon.register_callback(tool_id, mon.events.PY_RETURN, self._on_py_return)
        mon.register_callback(tool_id, mon.events.PY_YIELD, self._on_py_return)
        mon.set_events(tool_id, mon.events.PY_START | mon.events.PY_RETURN | mon.events.PY_YIELD)

    def _stop_monitoring(self) -> None:
        mon = sys.monitoring
        tool_id = DetailedProfiler._TOOL_ID
        if tool_id is None:
            return
        try:
            mon.set_events(tool_id, 0)
            mon.register_callback(tool_id, mon.events.PY_START, None)
            mon.register_callback(tool_id, mon.events.PY_RETURN, None)
            mon.register_callback(tool_id, mon.events.PY_YIELD, None)
            mon.free_tool_id(tool_id)
        except Exception:
            pass
        DetailedProfiler._TOOL_ID = None

    def _on_py_start(self, code, instruction_offset):  # noqa: ANN001
        if not self._active:
            return
        filename = code.co_filename
        funcname = code.co_name
        if not self._should_record(filename, funcname):
            return
        key = _span_key("", funcname, filename)
        name = funcname if funcname != "<module>" else (
            os.path.basename(filename) if filename else "<module>"
        )
        parent = self._stack[-1][0] if self._stack else self.root
        node = parent.child(
            key,
            name=name,
            module="",
            filename=filename,
            lineno=code.co_firstlineno,
        )
        node.calls += 1
        node.lineno = code.co_firstlineno
        kind = "user" if self.project.is_user_code(filename) else "library"
        tl_id = self._tl_enter(
            name=funcname if funcname != "<module>" else name,
            filename=filename,
            lineno=code.co_firstlineno,
            module="",
            kind=kind,
        )
        self._stack.append((node, _now(), id(code), tl_id))

    def _on_py_return(self, code, instruction_offset, retval):  # noqa: ANN001
        if not self._active:
            return
        filename = code.co_filename
        funcname = code.co_name
        if not self._should_record(filename, funcname):
            return
        ret_frame = None
        # Walking back to the returning frame is only worth it when we will
        # actually read its locals, so check the scan budget first.
        if self.track_objects and self._should_scan_locals(filename, funcname):
            try:
                for depth in range(1, 8):
                    fr = sys._getframe(depth)
                    if fr.f_code is code:
                        ret_frame = fr
                        self._track_locals_now(fr, funcname, filename)
                        break
            except Exception:
                pass
        code_id = id(code)
        # Exact match by code object id; close any mismatched frames above
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][2] == code_id:
                while len(self._stack) > i + 1:
                    stale, start, _tok, tl = self._stack.pop()
                    stale.inclusive_ns += int((_now() - start) * 1e9)
                    if tl is not None:
                        self.timeline.leave(tl, force_keep=True)
                node, start, _tok, tl_id = self._stack.pop()
                node.inclusive_ns += int((_now() - start) * 1e9)
                self._tl_leave(
                    tl_id,
                    frame=ret_frame,
                    is_user=self.project.is_user_code(filename),
                )
                return

    def _recompute_exclusive(self, node: SpanNode) -> None:
        for child in node.children.values():
            self._recompute_exclusive(child)
        child_sum = sum(c.inclusive_ns for c in node.children.values())
        node.exclusive_ns = max(0, node.inclusive_ns - child_sum)

    def live_object_hotspots(self, top_n: int = 15) -> list[dict[str, Any]]:
        items = sorted(self.object_peaks.values(), key=lambda x: x.peak_bytes, reverse=True)
        out = []
        for p in items[:top_n]:
            out.append(
                {
                    "type": p.type,
                    "name_hint": p.name,
                    "peak_bytes": p.peak_bytes,
                    "function": p.function,
                    "filename": p.filename,
                    "lineno": p.lineno,
                    "source": "live_locals",
                    "object_id": p.object_id,
                }
            )
        return out

    def _should_scan_locals(self, filename: str, funcname: str) -> bool:
        """Rate-limit locals inspection for hot functions.

        Reading ``frame.f_locals`` materializes a dict on every access, so scanning
        every return from a function called thousands of times in a loop is a large
        share of profiling overhead. Peak sizes still land because retained
        containers grow monotonically — we just sample the growth curve instead of
        reading every point on it.
        """
        key = (filename, funcname)
        seen = self._locals_seen.get(key, 0) + 1
        self._locals_seen[key] = seen
        if seen <= 16:
            return True
        if seen <= 256:
            return seen % 16 == 0
        return seen % 128 == 0

    def _track_locals(self, frame, funcname: str, filename: str) -> None:
        if not self._should_scan_locals(filename, funcname):
            return
        self._track_locals_now(frame, funcname, filename)

    def _track_locals_now(self, frame, funcname: str, filename: str) -> None:
        """Scan a frame's locals. Callers must have already spent the scan budget."""
        self._return_counter += 1
        # Always inspect on returns from user-ish frames; cheap filters inside
        try:
            locals_dict = frame.f_locals
            lineno = int(getattr(frame, "f_lineno", 0) or 0)
        except Exception:
            return
        # Avoid pathological frames
        try:
            items = list(locals_dict.items())
        except Exception:
            return
        if len(items) > 200:
            items = items[:200]
        for name, obj in items:
            if name.startswith("__"):
                continue
            try:
                if isinstance(obj, dict):
                    if len(obj) < 8 and not (
                        obj and hasattr(next(iter(obj.values()), None), "nbytes")
                    ):
                        # still allow small dicts of large arrays
                        if not (obj and hasattr(next(iter(obj.values()), None), "nbytes")):
                            continue
                elif isinstance(obj, list):
                    if len(obj) < 8:
                        continue
                elif isinstance(obj, (bytes, bytearray, memoryview)):
                    pass
                elif not (hasattr(obj, "nbytes") or type(obj).__name__ == "Tensor"):
                    continue
                size = _estimate_retained_bytes(obj)
                if size < self.min_object_bytes:
                    continue
                typ = type(obj).__name__
                mod = getattr(type(obj), "__module__", "")
                full_type = f"{mod}.{typ}" if mod else typ
                if isinstance(obj, dict):
                    hint = f"{name}=dict(len={len(obj)})"
                    if obj:
                        sample = next(iter(obj.values()))
                        if hasattr(sample, "shape"):
                            hint = f"{name}=dict(len={len(obj)}, value_shape={sample.shape})"
                elif isinstance(obj, list):
                    sample = obj[0] if obj else None
                    if sample is not None and isinstance(sample, (bytes, bytearray)):
                        hint = f"{name}=list(len={len(obj)}, item_bytes≈{len(sample)})"
                    else:
                        hint = f"{name}=list(len={len(obj)})"
                elif hasattr(obj, "shape"):
                    hint = f"{name}={typ}(shape={getattr(obj, 'shape', None)})"
                else:
                    hint = f"{name}={typ}"
                oid = id(obj)
                prev = self.object_peaks.get(oid)
                # Prefer a named binding in a user-looking function if sizes match
                if prev is None or size > prev.peak_bytes or (
                    size >= prev.peak_bytes and "=" in hint and "=" not in prev.name
                ):
                    self.object_peaks[oid] = LiveObjectPeak(
                        name=hint,
                        type=full_type,
                        peak_bytes=max(size, prev.peak_bytes if prev else 0),
                        function=funcname,
                        filename=filename,
                        object_id=oid,
                        lineno=lineno,
                    )
            except Exception:
                continue

    def _push_c_span(self, func: Any, caller_frame) -> None:  # noqa: ANN001
        if not self._stack:
            return
        mod, name = resolve_c_function(func)
        caller_file = caller_frame.f_code.co_filename if caller_frame else ""
        caller_func = caller_frame.f_code.co_name if caller_frame else ""
        caller_mod = ""
        try:
            caller_mod = caller_frame.f_globals.get("__name__", "") or ""
        except Exception:
            pass

        under_user_fn = self._parent_is_user_function()
        caller_file_is_user = self.project.is_user_code(caller_file)
        # User function body, or user module body calling an interesting native API
        # (e.g. top-level `cv.imread` loops — common in scripts).
        caller_is_user = caller_file_is_user and (
            caller_func != "<module>" or is_interesting_lib_module(mod)
        )
        if under_user_fn:
            caller_is_user = True

        if not caller_is_user and not under_user_fn:
            # C from unrecorded library Python: require a user ancestor on stack
            has_user_ancestor = any(
                self.project.is_user_code(n.filename) for n, _, _, _tl in self._stack
            )
            if not has_user_ancestor:
                return

        caller_interesting = is_interesting_lib_module(caller_mod) or is_third_party_path(
            caller_file
        )
        if not should_record_c_call(
            mod,
            name,
            caller_is_user=caller_is_user or under_user_fn,
            caller_is_interesting_lib=caller_interesting,
        ):
            return

        # Sequential Python→C calls never nest; only C→Python→C does. We do not
        # record that intermediate Python here, so close any open C frames first
        # to avoid false nesting (e.g. imread under numpy.accumulate).
        now = _now()
        while self._stack:
            token = self._stack[-1][2]
            if isinstance(token, tuple) and token[0] == "c":
                node, start, _tok, tl = self._stack.pop()
                node.inclusive_ns += int((now - start) * 1e9)
                if tl is not None:
                    self.timeline.leave(tl, force_keep=False)
                continue
            break

        label = c_span_label(mod, name)
        filename = f"<extension:{mod}>" if mod else "<extension>"
        key = f"c:{mod}:{name}"
        parent = self._nearest_python_node()
        node = parent.child(
            key,
            name=label,
            module=mod,
            filename=filename,
            lineno=0,
        )
        node.calls += 1
        tl_id = self._tl_enter(
            name=label,
            filename=filename,
            lineno=0,
            module=mod,
            kind="extension",
        )
        self._stack.append((node, now, ("c", id(func), key), tl_id))

    def _nearest_python_node(self) -> SpanNode:
        for node, _, token, _tl in reversed(self._stack):
            if isinstance(token, tuple) and token[0] == "c":
                continue
            if _is_extension_filename(node.filename):
                continue
            return node
        return self.root

    def _pop_c_span(self, func: Any) -> None:
        if not self._stack:
            return
        want = id(func) if func is not None else None
        token = self._stack[-1][2]
        if isinstance(token, tuple) and token and token[0] == "c":
            if want is not None and token[1] != want:
                # Find matching C frame (rare desync / re-entrancy)
                for i in range(len(self._stack) - 1, -1, -1):
                    t = self._stack[i][2]
                    if isinstance(t, tuple) and t[0] == "c" and t[1] == want:
                        while len(self._stack) > i + 1:
                            stale, start, _tok, tl = self._stack.pop()
                            stale.inclusive_ns += int((_now() - start) * 1e9)
                            if tl is not None:
                                self.timeline.leave(tl, force_keep=True)
                        node, start, _tok, tl_id = self._stack.pop()
                        node.inclusive_ns += int((_now() - start) * 1e9)
                        if tl_id is not None:
                            self.timeline.leave(tl_id)
                        return
                return
            node, start, _tok, tl_id = self._stack.pop()
            node.inclusive_ns += int((_now() - start) * 1e9)
            if tl_id is not None:
                self.timeline.leave(tl_id)

    def _profile(self, frame, event, arg):  # noqa: ANN001
        if not self._active:
            return

        if event == "c_call":
            if self.track_c_calls:
                self._push_c_span(arg, frame)
            return
        if event in ("c_return", "c_exception"):
            if self.track_c_calls:
                self._pop_c_span(arg)
            return

        if event not in ("call", "return"):
            return

        module, funcname, filename, lineno = _frame_identity(frame)
        if module.startswith("pyscope") or is_pyscope_agent_path(filename):
            return

        # Track large locals on user-ish returns
        if event == "return" and self.track_objects:
            if self.project.is_user_code(filename) or (
                self.include_library_python and not is_stdlib_path(filename)
            ):
                self._track_locals(frame, funcname, filename)

        if not self._should_record(filename, funcname, module):
            return

        key = _span_key(module, funcname, filename)
        name = funcname if funcname != "<module>" else (module or "<module>")

        if event == "call":
            parent = self._stack[-1][0] if self._stack else self.root
            node = parent.child(
                key,
                name=name,
                module=module,
                filename=filename,
                lineno=lineno,
            )
            node.calls += 1
            node.lineno = lineno
            kind = "user" if self.project.is_user_code(filename) else "library"
            tl_id = self._tl_enter(
                name=funcname if funcname != "<module>" else name,
                filename=filename,
                lineno=lineno,
                module=module,
                kind=kind,
            )
            self._stack.append((node, _now(), ("py", key), tl_id))
        elif event == "return":
            if not self._stack:
                return
            # Close any dangling C frames above this Python return
            while self._stack:
                token = self._stack[-1][2]
                if isinstance(token, tuple) and token[0] == "c":
                    node, start, _tok, tl = self._stack.pop()
                    node.inclusive_ns += int((_now() - start) * 1e9)
                    if tl is not None:
                        self.timeline.leave(tl)
                    continue
                break
            if not self._stack:
                return
            node, start, stack_key, tl_id = self._stack[-1]
            py_key = stack_key[1] if isinstance(stack_key, tuple) and stack_key[0] == "py" else stack_key
            if py_key == key or node.name == name:
                self._stack.pop()
                dt = int((_now() - start) * 1e9)
                node.inclusive_ns += dt
                self._tl_leave(
                    tl_id,
                    frame=frame,
                    is_user=self.project.is_user_code(filename),
                )
        return


class SamplingProfiler:
    """Periodic stack sampling for fast mode (lower overhead)."""

    def __init__(self, interval_s: float = 0.005, record_timeline: bool = True) -> None:
        self.interval_s = interval_s
        self.root = SpanNode(name="<root>")
        self._counts: dict[tuple[str, ...], int] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._main_thread = threading.main_thread()
        self._samples = 0
        self._start_time = 0.0
        self._end_time = 0.0
        self.object_peaks: dict[str, LiveObjectPeak] = {}
        max_spans = 100_000
        try:
            max_spans = int(os.environ.get("PYSCOPE_TIMELINE_MAX", "100000"))
        except Exception:
            pass
        self.timeline = TimelineRecorder(
            enabled=record_timeline and os.environ.get("PYSCOPE_NO_TIMELINE", "0") != "1",
            min_duration_ms=float(os.environ.get("PYSCOPE_TIMELINE_MIN_MS", "0.05")),
            max_spans=max(1000, max_spans),
            locals_min_ms=1e9,  # no locals in fast mode
            approx=True,
        )

    def live_object_hotspots(self, top_n: int = 15) -> list[dict[str, Any]]:
        return []

    def start(self) -> None:
        self._start_time = _now()
        self.timeline.start()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="pyscope-sampler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        self._end_time = _now()
        self.timeline.stop()
        self._build_tree()

    def _loop(self) -> None:
        sample_dt_ms = self.interval_s * 1000.0
        while not self._stop.wait(self.interval_s):
            sample_t = _now()
            frame = sys._current_frames().get(self._main_thread.ident)  # type: ignore[attr-defined]
            if frame is None:
                continue
            stack: list[str] = []
            path_meta: list[dict[str, Any]] = []
            while frame:
                module, funcname, filename, lineno = _frame_identity(frame)
                frame = frame.f_back
                if module.startswith("pyscope") or is_pyscope_agent_path(filename):
                    continue
                if is_noise_frame(module, funcname, filename):
                    continue
                key = _span_key(module, funcname, filename)
                name = funcname if funcname != "<module>" else (module or "<module>")
                stack.append(f"{key}\0{name}\0{module}\0{filename}")
                path_meta.append(
                    {
                        "name": funcname if funcname != "<module>" else name,
                        "filename": filename,
                        "module": module,
                        "lineno": lineno,
                        "kind": "user",
                        "is_user": True,
                    }
                )
            if not stack:
                continue
            stack = list(reversed(stack))
            path_meta = list(reversed(path_meta))
            path = tuple(stack)
            self._counts[path] = self._counts.get(path, 0) + 1
            self._samples += 1
            try:
                self.timeline.add_sample_path(path_meta, sample_t, sample_dt_ms)
            except Exception:
                pass

    def _build_tree(self) -> None:
        wall_ns = int(max(self._end_time - self._start_time, 1e-9) * 1e9)
        sample_ns = wall_ns / max(self._samples, 1)
        for path, count in self._counts.items():
            node = self.root
            for depth, item in enumerate(path):
                key, name, module, filename = item.split("\0", 3)
                node = node.child(key, name=name, module=module, filename=filename, lineno=0)
                node.inclusive_ns += int(count * sample_ns)
                node.calls += count
                if depth == len(path) - 1:
                    node.exclusive_ns += int(count * sample_ns)

        def recompute(n: SpanNode) -> None:
            if n.children:
                for c in n.children.values():
                    recompute(c)
                child_sum = sum(c.inclusive_ns for c in n.children.values())
                n.exclusive_ns = max(n.exclusive_ns, max(0, n.inclusive_ns - child_sum))

        recompute(self.root)
