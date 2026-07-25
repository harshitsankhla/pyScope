"""JSON report assembly."""

from __future__ import annotations

import json
import os
import platform
import time
from typing import Any, Optional

from pyscope import __version__
from pyscope.profiler import SpanNode
from pyscope.project import ProjectContext, default_project_root
from pyscope.tree_shape import (
    dedupe_memory_hotspots,
    flatten_hotspots_script_first,
    shape_script_tree,
    span_to_ui_dict,
)


def read_native_metrics(path: Optional[str]) -> dict[str, Any]:
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def build_report(
    *,
    mode: str,
    command: list[str],
    exit_code: int,
    wall_time_s: float,
    root: SpanNode,
    script_path: str = "",
    project_root: str = "",
    exclude_dirs: Optional[list[str]] = None,
    peak_rss_bytes: Optional[int] = None,
    cpu_time_s: Optional[float] = None,
    memory_hotspots: Optional[list[dict[str, Any]]] = None,
    allocation_hotspots: Optional[list[dict[str, Any]]] = None,
    device_info: Optional[dict[str, Any]] = None,
    native_metrics: Optional[dict[str, Any]] = None,
    timeline: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    native = native_metrics or {}
    if peak_rss_bytes is None:
        peak_rss_bytes = native.get("peak_rss_bytes")
    if cpu_time_s is None and "cpu_time_s" in native:
        cpu_time_s = native.get("cpu_time_s")

    script_path = script_path or ""
    exclude_dirs = list(exclude_dirs or [])
    if not project_root and script_path:
        project_root = default_project_root(script_path)
    ctx = ProjectContext(
        script_path=script_path,
        project_root=project_root,
        exclude_dirs=exclude_dirs,
    )

    library_mode = mode == "library"
    shaped = shape_script_tree(
        root,
        script_path=ctx.script_path,
        project_root=ctx.project_root,
        exclude_dirs=ctx.exclude_dirs,
        expand_library=library_mode,
    )
    tree = span_to_ui_dict(shaped, ctx=ctx)
    hotspots = flatten_hotspots_script_first(
        shaped,
        script_path=ctx.script_path,
        project_root=ctx.project_root,
        exclude_dirs=ctx.exclude_dirs,
        library_mode=library_mode,
    )
    mem = dedupe_memory_hotspots(memory_hotspots or [], top_n=15)

    graph_note = (
        "Top rows are your project code under the project root. "
        "Wider = more time including nested calls. Click to go deeper. "
        "Call hierarchy (who called whom), not left-to-right order."
    )
    if library_mode:
        graph_note = (
            "Library mode: your functions plus C-extension entry points "
            "(e.g. cv2.cvtColor, torch.mm, numpy.dot). Native work appears as "
            "children of the Python function that called into the library. "
            "Wider = more time including nested calls."
        )

    report = {
        "pyscope_version": __version__,
        "schema_version": "1.4",
        "mode": mode,
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "command": command,
        "script_path": ctx.script_path,
        "project_root": ctx.project_root,
        "exclude_dirs": ctx.exclude_dirs,
        "exit_code": exit_code,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "summary": {
            "wall_time_ms": round(wall_time_s * 1000, 3),
            "peak_rss_bytes": peak_rss_bytes,
            "cpu_time_ms": round(cpu_time_s * 1000, 3) if cpu_time_s is not None else None,
            "metric_scope": {
                "peak_rss_bytes": "process",
                "cpu_time_ms": "process",
                "span_durations": "per-function",
            },
        },
        "ui_hints": {
            "graph": "call_tree_icicle",
            "graph_note": graph_note,
            "show_library_default": library_mode,
            "timeline_available": bool(timeline and timeline.get("spans")),
            "views": ["call_tree", "timeline"],
            "timeline_note": (
                "Time flows left → right. Vertical position is call depth (root on top). "
                "Each block is one invocation (or an approximate sample segment in fast mode). "
                "Labels show #k/N call counts. Click a block for details and locals."
            ),
            "labels": {
                "wall_time_ms": "Total runtime",
                "peak_rss_bytes": "Peak memory",
                "cpu_time_ms": "CPU used",
                "mode": "Profile mode",
                "exit_code": "Exit status",
            },
        },
        "tree": tree,
        "hotspots": hotspots,
        "memory_hotspots": mem,
        "allocation_hotspots": allocation_hotspots or [],
        "device_info": device_info or {},
        "timeline": timeline
        if timeline is not None
        else {
            "schema": "1.0",
            "spans": [],
            "span_count": 0,
            "truncated": False,
        },
    }
    return report


def write_report(report: dict[str, Any], path: Optional[str]) -> str:
    text = json.dumps(report, indent=2)
    if path:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
            f.write("\n")
    return text
