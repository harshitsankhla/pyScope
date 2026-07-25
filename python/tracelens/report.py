"""JSON report assembly."""

from __future__ import annotations

import json
import os
import platform
import time
from typing import Any, Optional

from tracelens import __version__
from tracelens.profiler import SpanNode


def flatten_hotspots(root: SpanNode, top_n: int = 25) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def walk(node: SpanNode, depth: int) -> None:
        if node.name != "<root>":
            rows.append(
                {
                    "name": node.name,
                    "module": node.module,
                    "filename": node.filename,
                    "lineno": node.lineno,
                    "calls": node.calls,
                    "duration_ms": round(node.inclusive_ns / 1e6, 3),
                    "self_ms": round(node.exclusive_ns / 1e6, 3),
                    "depth": depth,
                    "criticality": round(node.exclusive_ns / 1e6, 3),
                }
            )
        for child in node.children.values():
            walk(child, depth + 1)

    walk(root, 0)
    rows.sort(key=lambda r: r["self_ms"], reverse=True)
    for i, row in enumerate(rows[:top_n]):
        row["rank"] = i + 1
    return rows[:top_n]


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
    peak_rss_bytes: Optional[int] = None,
    cpu_time_s: Optional[float] = None,
    memory_hotspots: Optional[list[dict[str, Any]]] = None,
    allocation_hotspots: Optional[list[dict[str, Any]]] = None,
    device_info: Optional[dict[str, Any]] = None,
    native_metrics: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    native = native_metrics or {}
    if peak_rss_bytes is None:
        peak_rss_bytes = native.get("peak_rss_bytes")
    if cpu_time_s is None and "cpu_time_s" in native:
        cpu_time_s = native.get("cpu_time_s")

    tree = root.to_dict()
    # Prefer first real child as tree root for UI if single module entry
    report = {
        "tracelens_version": __version__,
        "schema_version": "1.0",
        "mode": mode,
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "command": command,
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
        "tree": tree,
        "hotspots": flatten_hotspots(root),
        "memory_hotspots": memory_hotspots or [],
        "allocation_hotspots": allocation_hotspots or [],
        "device_info": device_info or {},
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
