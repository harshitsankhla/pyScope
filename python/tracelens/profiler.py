"""Call-tree profilers for fast (sampling) and detailed (instrumented) modes."""

from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from tracelens.filters import is_noise_frame
from tracelens.project import ProjectContext


def _now() -> float:
    return time.perf_counter()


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


def _estimate_retained_bytes(obj: Any) -> int:
    """Cheap size estimate for hotspot tracking during profiling."""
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
            # shallow fallback scaled
            return sys.getsizeof(obj) + n * sys.getsizeof(sample)
        if isinstance(obj, list) and obj:
            n = len(obj)
            sample = obj[0]
            if hasattr(sample, "nbytes"):
                return int(sample.nbytes) * n
            # bytearray / bytes buffers
            if isinstance(sample, (bytes, bytearray, memoryview)):
                # len() is the payload size for bytes/bytearray
                return sys.getsizeof(obj) + sum(len(x) for x in obj)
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
    """Call tree via sys.monitoring (PY_START/PY_RETURN) with setprofile fallback.

    setprofile also receives c_call events and can slow pure-Python loops by 50x+,
    so monitoring is preferred on Python 3.12+.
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
    ) -> None:
        self.root = SpanNode(name="<root>")
        # stack entries: (node, start_time, code_id)
        self._stack: list[tuple[SpanNode, float, int]] = []
        self._active = False
        self.track_objects = track_objects
        self.min_object_bytes = min_object_bytes
        # Keyed by object id so the same retained object is not reported many times
        self.object_peaks: dict[int, LiveObjectPeak] = {}
        self._return_counter = 0
        self._use_monitoring = hasattr(sys, "monitoring")
        self.user_code_only = user_code_only
        self.project = ProjectContext(
            script_path=script_path,
            project_root=project_root,
            exclude_dirs=list(exclude_dirs or []),
        )

    def _should_record(self, filename: str, funcname: str) -> bool:
        if not filename or filename.startswith("<frozen"):
            return False
        norm = filename.replace("\\", "/")
        # Only skip the TraceLens agent package — not repos named "tracelens"
        if (
            "/python/tracelens/" in norm
            or "/site-packages/tracelens/" in norm
            or norm.endswith("/tracelens/runner.py")
            or norm.endswith("/tracelens/profiler.py")
        ):
            return False
        if is_noise_frame("", funcname, filename):
            return False
        if self.user_code_only and self.project.project_root:
            return self.project.is_user_code(filename)
        # Without a project root, skip obvious stdlib/import plumbing
        if "importlib" in norm or "/lib/python" in norm:
            return False
        return True

    def start(self) -> None:
        self._active = True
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
            node, start, _ = self._stack.pop()
            dt = int((end - start) * 1e9)
            node.inclusive_ns += dt
        self._recompute_exclusive(self.root)

    def _start_monitoring(self) -> None:
        mon = sys.monitoring
        # Pick a free tool id
        tool_id = None
        for candidate in range(0, getattr(mon, "DEBUGGER_ID", 2) + 5):
            try:
                mon.use_tool_id(candidate, "tracelens")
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
        self._stack.append((node, _now(), id(code)))

    def _on_py_return(self, code, instruction_offset, retval):  # noqa: ANN001
        if not self._active:
            return
        filename = code.co_filename
        funcname = code.co_name
        if self.track_objects and self._should_record(filename, funcname):
            try:
                for depth in range(1, 8):
                    fr = sys._getframe(depth)
                    if fr.f_code is code:
                        self._track_locals(fr, funcname, filename)
                        break
            except Exception:
                pass
        if not self._should_record(filename, funcname):
            return
        code_id = id(code)
        # Exact match by code object id; close any mismatched frames above
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][2] == code_id:
                while len(self._stack) > i + 1:
                    stale, start, _ = self._stack.pop()
                    stale.inclusive_ns += int((_now() - start) * 1e9)
                node, start, _ = self._stack.pop()
                node.inclusive_ns += int((_now() - start) * 1e9)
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

    def _track_locals(self, frame, funcname: str, filename: str) -> None:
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

    def _profile(self, frame, event, arg):  # noqa: ANN001
        if not self._active:
            return
        if event not in ("call", "return"):
            return

        module, funcname, filename, lineno = _frame_identity(frame)
        if module.startswith("tracelens"):
            return

        # Track large locals even for some filtered frames (e.g. main)
        if event == "return" and self.track_objects:
            if not module.startswith("tracelens"):
                self._track_locals(frame, funcname, filename)

        if is_noise_frame(module, funcname, filename):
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
            # keep latest lineno
            node.lineno = lineno
            self._stack.append((node, _now(), key))
        elif event == "return":
            if not self._stack:
                return
            node, start, stack_key = self._stack[-1]
            # Pop if top matches, else best-effort pop when stack desyncs
            if stack_key == key or node.name == name:
                self._stack.pop()
                dt = int((_now() - start) * 1e9)
                node.inclusive_ns += dt
        return


class SamplingProfiler:
    """Periodic stack sampling for fast mode (lower overhead)."""

    def __init__(self, interval_s: float = 0.005) -> None:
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

    def live_object_hotspots(self, top_n: int = 15) -> list[dict[str, Any]]:
        return []

    def start(self) -> None:
        self._start_time = _now()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="tracelens-sampler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        self._end_time = _now()
        self._build_tree()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            frame = sys._current_frames().get(self._main_thread.ident)  # type: ignore[attr-defined]
            if frame is None:
                continue
            stack: list[str] = []
            while frame:
                module, funcname, filename, _lineno = _frame_identity(frame)
                frame = frame.f_back
                if module.startswith("tracelens"):
                    continue
                if is_noise_frame(module, funcname, filename):
                    continue
                key = _span_key(module, funcname, filename)
                name = funcname if funcname != "<module>" else (module or "<module>")
                stack.append(f"{key}\0{name}\0{module}\0{filename}")
            if not stack:
                continue
            stack = list(reversed(stack))
            path = tuple(stack)
            self._counts[path] = self._counts.get(path, 0) + 1
            self._samples += 1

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
