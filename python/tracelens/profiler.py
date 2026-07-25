"""Call-tree profilers for fast (sampling) and detailed (instrumented) modes."""

from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from tracelens.filters import is_noise_frame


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
            return sys.getsizeof(obj) + n * sys.getsizeof(sample)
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


class DetailedProfiler:
    """sys.setprofile based call tree + live large-object peak tracking."""

    def __init__(self, track_objects: bool = True, min_object_bytes: int = 256 * 1024) -> None:
        self.root = SpanNode(name="<root>")
        self._stack: list[tuple[SpanNode, float, str]] = []
        self._active = False
        self.track_objects = track_objects
        self.min_object_bytes = min_object_bytes
        self.object_peaks: dict[str, LiveObjectPeak] = {}
        self._return_counter = 0

    def start(self) -> None:
        self._active = True
        sys.setprofile(self._profile)

    def stop(self) -> None:
        sys.setprofile(None)
        self._active = False
        end = _now()
        while self._stack:
            node, start, _ = self._stack.pop()
            dt = int((end - start) * 1e9)
            node.inclusive_ns += dt
        self._recompute_exclusive(self.root)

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
                    "source": "live_locals",
                }
            )
        return out

    def _track_locals(self, frame, funcname: str, filename: str) -> None:
        self._return_counter += 1
        # Always inspect on returns from user-ish frames; cheap filters inside
        try:
            locals_dict = frame.f_locals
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
                    if len(obj) < 16 and not (
                        obj and hasattr(obj[0], "nbytes")
                    ):
                        continue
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
                    hint = f"{name}=list(len={len(obj)})"
                elif hasattr(obj, "shape"):
                    hint = f"{name}={typ}(shape={getattr(obj, 'shape', None)})"
                else:
                    hint = f"{name}={typ}"
                key = f"{funcname}:{name}:{full_type}"
                prev = self.object_peaks.get(key)
                if prev is None or size > prev.peak_bytes:
                    self.object_peaks[key] = LiveObjectPeak(
                        name=hint,
                        type=full_type,
                        peak_bytes=size,
                        function=funcname,
                        filename=filename,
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
