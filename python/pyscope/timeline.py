"""Chronological span timeline for pyScope reports."""

from __future__ import annotations

import os
import time
from typing import Any, Optional


def _now() -> float:
    return time.perf_counter()


def _file_stem(filename: str) -> str:
    if not filename or filename.startswith("<"):
        return ""
    return os.path.splitext(os.path.basename(filename))[0]


def _origin_from(kind: str, module: str, filename: str, name: str) -> str:
    if kind == "extension" or (filename or "").startswith("<extension"):
        mod = (module or "").strip()
        if mod:
            return mod.split(".", 1)[0]
        if "." in (name or ""):
            return name.split(".", 1)[0]
        return "ext"
    stem = _file_stem(filename)
    if stem:
        return stem
    mod = (module or "").strip()
    if mod:
        return mod.split(".", 1)[0]
    if "." in (name or ""):
        return name.split(".", 1)[0]
    return "app" if kind == "user" else "lib"


def _display_name(raw: str, filename: str, kind: str, module: str = "") -> str:
    """Match tree_shape labeling: file.func for user, package.fn for extensions."""
    if kind == "extension" or (filename or "").startswith("<extension"):
        return raw
    if raw in ("<module>", "__main__"):
        return os.path.basename(filename) if filename else raw
    stem = _file_stem(filename)
    if stem and raw and not raw.startswith(stem + ".") and stem != raw:
        return f"{stem}.{raw}"
    if module and kind == "library":
        root = module.split(".", 1)[0]
        if raw and not raw.startswith(root + "."):
            return f"{root}.{raw}"
    return raw


class TimelineRecorder:
    """Records enter/exit spans for a wall-clock flame chart."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        min_duration_ms: float = 0.05,
        max_spans: int = 100_000,
        locals_min_ms: float = 1.0,
        approx: bool = False,
    ) -> None:
        self.enabled = enabled
        self.min_duration_ms = min_duration_ms
        self.max_spans = max_spans
        self.locals_min_ms = locals_min_ms
        self.approx = approx
        self._t0 = 0.0
        self._t1 = 0.0
        self._next_id = 1
        self._open: list[dict[str, Any]] = []
        self._spans: list[dict[str, Any]] = []
        self.dropped_short = 0
        self.truncated = False
        self._symbol_counts: dict[str, int] = {}

    def start(self) -> None:
        self._t0 = _now()
        self._t1 = self._t0

    def stop(self) -> None:
        self._t1 = _now()
        # Close any still-open spans
        while self._open:
            self._close_top(end=_now(), locals_names=None, force_keep=True)

    def _elapsed_ms(self, t: float) -> float:
        return max(0.0, (t - self._t0) * 1000.0)

    def enter(
        self,
        *,
        name: str,
        filename: str = "",
        lineno: int = 0,
        module: str = "",
        kind: str = "user",
        is_user: bool = True,
    ) -> Optional[int]:
        if not self.enabled or self.truncated:
            return None
        if len(self._spans) >= self.max_spans:
            self.truncated = True
            return None
        now = _now()
        label = _display_name(name, filename, kind, module)
        origin = _origin_from(kind, module, filename, label)
        sid = self._next_id
        self._next_id += 1
        parent_id = self._open[-1]["id"] if self._open else 0
        depth = len(self._open)
        self._symbol_counts[label] = self._symbol_counts.get(label, 0) + 1
        call_index = self._symbol_counts[label]
        rec = {
            "id": sid,
            "parent_id": parent_id,
            "name": label,
            "raw_name": name,
            "origin": origin,
            "kind": kind,
            "filename": filename or "",
            "lineno": int(lineno or 0),
            "module": module or "",
            "t0": now,
            "depth": depth,
            "call_index": call_index,
            "is_user": is_user,
            "has_child_kept": False,
            "locals": None,
            "approx": self.approx,
        }
        self._open.append(rec)
        return sid

    def leave(
        self,
        span_id: Optional[int] = None,
        *,
        locals_names: Optional[list[str]] = None,
        force_keep: bool = False,
    ) -> None:
        if not self.enabled or not self._open:
            return
        if span_id is not None:
            # Find matching open span
            for i in range(len(self._open) - 1, -1, -1):
                if self._open[i]["id"] == span_id:
                    # Close everything above first (children)
                    while len(self._open) > i + 1:
                        self._close_top(end=_now(), locals_names=None, force_keep=True)
                    self._close_top(end=_now(), locals_names=locals_names, force_keep=force_keep)
                    return
            return
        self._close_top(end=_now(), locals_names=locals_names, force_keep=force_keep)

    def leave_top_if_c(self) -> None:
        """Close timeline top when tree force-closes a C frame."""
        if not self._open:
            return
        if self._open[-1].get("kind") == "extension":
            self._close_top(end=_now(), locals_names=None, force_keep=False)

    def _close_top(
        self,
        *,
        end: float,
        locals_names: Optional[list[str]],
        force_keep: bool,
    ) -> None:
        if not self._open:
            return
        rec = self._open.pop()
        t0 = rec["t0"]
        dur_ms = (end - t0) * 1000.0
        keep = force_keep or rec["has_child_kept"] or dur_ms >= self.min_duration_ms
        if not keep:
            self.dropped_short += 1
            return
        if self._open:
            self._open[-1]["has_child_kept"] = True
        if len(self._spans) >= self.max_spans:
            self.truncated = True
            return
        locals_out = None
        if (
            rec.get("is_user")
            and rec.get("kind") == "user"
            and dur_ms >= self.locals_min_ms
            and locals_names
        ):
            locals_out = locals_names[:40]
        self._spans.append(
            {
                "id": rec["id"],
                "parent_id": rec["parent_id"],
                "name": rec["name"],
                "origin": rec["origin"],
                "kind": rec["kind"],
                "filename": rec["filename"],
                "lineno": rec["lineno"],
                "module": rec.get("module") or "",
                "t0_ms": round(self._elapsed_ms(t0), 3),
                "t1_ms": round(self._elapsed_ms(end), 3),
                "depth": rec["depth"],
                "call_index": rec["call_index"],
                "locals": locals_out,
                "approx": bool(rec.get("approx")),
            }
        )

    def add_sample_path(
        self,
        path: list[dict[str, Any]],
        sample_t: float,
        sample_dt_ms: float,
    ) -> None:
        """Fast mode: merge consecutive identical full paths into approximate segments."""
        if not self.enabled or self.truncated:
            return
        if not path:
            return
        # path items: {name, filename, module, kind, is_user, lineno}
        key = tuple(
            (p.get("name"), p.get("filename"), p.get("kind")) for p in path
        )
        # If open stack matches path lengths and keys, extend; else close and reopen
        open_key = tuple(
            (o.get("raw_name"), o.get("filename"), o.get("kind")) for o in self._open
        )
        if open_key == key and self._open:
            # Extend last sample window stored on each open record
            for o in self._open:
                o["_last_t"] = sample_t
                o["_samples"] = o.get("_samples", 1) + 1
            return
        # Close mismatched suffix / all if path changed
        while self._open:
            open_key = tuple(
                (o.get("raw_name"), o.get("filename"), o.get("kind")) for o in self._open
            )
            if len(open_key) <= len(key) and open_key == key[: len(open_key)]:
                break
            end_t = self._open[-1].get("_last_t", sample_t)
            self._close_top(end=end_t, locals_names=None, force_keep=True)
        # Open any new frames
        for i, p in enumerate(path):
            if i < len(self._open):
                continue
            if len(self._spans) >= self.max_spans:
                self.truncated = True
                return
            sid = self.enter(
                name=p.get("name") or "?",
                filename=p.get("filename") or "",
                lineno=p.get("lineno") or 0,
                module=p.get("module") or "",
                kind=p.get("kind") or "user",
                is_user=bool(p.get("is_user", True)),
            )
            if sid is None:
                return
            self._open[-1]["_last_t"] = sample_t
            self._open[-1]["_samples"] = 1
            self._open[-1]["approx"] = True
            # start slightly before sample for visibility
            self._open[-1]["t0"] = sample_t - (sample_dt_ms / 1000.0) * 0.5

    def to_dict(self, *, mode: str, wall_time_ms: Optional[float] = None) -> dict[str, Any]:
        if wall_time_ms is None:
            wall_time_ms = max(0.0, (self._t1 - self._t0) * 1000.0)
        # Assign call_total from final symbol counts
        totals = dict(self._symbol_counts)
        for s in self._spans:
            s["call_total"] = totals.get(s["name"], s.get("call_index", 1))
        # Sort by start time for consumers
        spans = sorted(self._spans, key=lambda s: (s["t0_ms"], s["depth"], s["id"]))
        return {
            "schema": "1.0",
            "time_origin": "profile_start",
            "wall_time_ms": round(wall_time_ms, 3),
            "mode": mode,
            "truncated": self.truncated,
            "dropped_short": self.dropped_short,
            "max_events": self.max_spans,
            "min_duration_ms": self.min_duration_ms,
            "approx": self.approx,
            "span_count": len(spans),
            "spans": spans,
        }


def snapshot_local_names(frame, max_names: int = 40) -> list[str]:  # noqa: ANN001
    try:
        keys = list(frame.f_locals.keys())
    except Exception:
        return []
    out: list[str] = []
    for k in keys:
        if not isinstance(k, str):
            continue
        if k.startswith("__"):
            continue
        out.append(k)
        if len(out) >= max_names:
            break
    return out
