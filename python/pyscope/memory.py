"""Detailed-mode memory hotspot discovery (top-N, peak-oriented)."""

from __future__ import annotations

import gc
import sys
import tracemalloc
import warnings
from typing import Any


def approx_deep_size(obj: Any, max_depth: int = 4, max_objects: int = 50_000) -> int:
    """Approximate deep size with hard caps to bound overhead."""
    seen: set[int] = set()
    stack: list[tuple[Any, int]] = [(obj, 0)]
    total = 0
    count = 0
    while stack:
        current, depth = stack.pop()
        obj_id = id(current)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        try:
            # Array-like: data buffer dominates; avoid double-counting.
            if hasattr(current, "nbytes"):
                total += int(current.nbytes)  # type: ignore[attr-defined]
                count += 1
                continue
            if type(current).__name__ == "Tensor":
                try:
                    total += int(current.numel() * current.element_size())  # type: ignore[attr-defined]
                    count += 1
                    continue
                except Exception:
                    pass
            total += sys.getsizeof(current)
        except Exception:
            continue
        count += 1
        if count >= max_objects or depth >= max_depth:
            continue
        if isinstance(current, dict):
            for k, v in current.items():
                stack.append((k, depth + 1))
                stack.append((v, depth + 1))
        elif isinstance(current, (list, tuple, set, frozenset)):
            for item in current:
                stack.append((item, depth + 1))


def describe_object(obj: Any) -> dict[str, Any]:
    typename = type(obj).__name__
    module = getattr(type(obj), "__module__", "")
    name_hint = ""
    if isinstance(obj, dict):
        name_hint = f"dict(len={len(obj)})"
        # try to detect frame/image dicts
        if obj:
            sample = next(iter(obj.values()))
            if hasattr(sample, "shape") and hasattr(sample, "nbytes"):
                name_hint = f"dict(len={len(obj)}, value_shape={getattr(sample, 'shape', None)})"
    elif isinstance(obj, list):
        name_hint = f"list(len={len(obj)})"
        if obj and isinstance(obj[0], (bytes, bytearray)):
            name_hint = f"list(len={len(obj)}, item_bytes≈{len(obj[0])})"
    elif hasattr(obj, "shape"):
        name_hint = f"{typename}(shape={getattr(obj, 'shape', None)})"
    else:
        name_hint = typename

    peak = approx_deep_size(obj)
    return {
        "type": f"{module}.{typename}" if module else typename,
        "name_hint": name_hint,
        "peak_bytes": peak,
        "shallow_bytes": _safe_sizeof(obj),
    }


def _safe_sizeof(obj: Any) -> int:
    try:
        return sys.getsizeof(obj)
    except Exception:
        return 0


def collect_large_objects(top_n: int = 15, min_bytes: int = 256 * 1024) -> list[dict[str, Any]]:
    """Scan gc objects for large containers; return top-N by approximate peak size."""
    candidates: list[Any] = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        return _collect_large_objects_impl(top_n, min_bytes)


def _collect_large_objects_impl(top_n: int, min_bytes: int) -> list[dict[str, Any]]:
    candidates: list[Any] = []
    for obj in gc.get_objects():
        try:
            if isinstance(obj, dict) and len(obj) >= 8:
                candidates.append(obj)
            elif isinstance(obj, list) and len(obj) >= 32:
                candidates.append(obj)
            elif hasattr(obj, "nbytes"):
                try:
                    if int(obj.nbytes) >= min_bytes:  # type: ignore[attr-defined]
                        candidates.append(obj)
                except Exception:
                    pass
            elif type(obj).__name__ == "Tensor":
                candidates.append(obj)
        except Exception:
            continue

    scored: list[dict[str, Any]] = []
    # Cap candidates before deep sizing
    for obj in candidates[:5000]:
        try:
            shallow = _safe_sizeof(obj)
            if hasattr(obj, "nbytes"):
                try:
                    shallow = max(shallow, int(obj.nbytes))  # type: ignore[attr-defined]
                except Exception:
                    pass
            if isinstance(obj, dict) and obj:
                sample = next(iter(obj.values()))
                if hasattr(sample, "nbytes"):
                    try:
                        shallow = max(shallow, int(sample.nbytes) * len(obj))  # type: ignore[attr-defined]
                    except Exception:
                        pass
            if shallow < min_bytes and not (isinstance(obj, dict) and len(obj) >= 50):
                continue
            info = describe_object(obj)
            if info["peak_bytes"] >= min_bytes:
                scored.append(info)
        except Exception:
            continue

    scored.sort(key=lambda x: x["peak_bytes"], reverse=True)
    # Dedup by (type, peak_bytes, name_hint)
    unique: list[dict[str, Any]] = []
    seen_keys: set[tuple] = set()
    for item in scored:
        key = (item["type"], item["peak_bytes"], item["name_hint"])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        unique.append(item)
        if len(unique) >= top_n:
            break
    return unique


def collect_tracemalloc_hotspots(top_n: int = 15) -> list[dict[str, Any]]:
    if not tracemalloc.is_tracing():
        return []
    snapshot = tracemalloc.take_snapshot()
    stats = snapshot.statistics("traceback")
    results: list[dict[str, Any]] = []
    for stat in stats[:top_n]:
        frames = []
        for fr in stat.traceback:
            frames.append(f"{fr.filename}:{fr.lineno}")
        results.append(
            {
                "peak_bytes": stat.size,
                "count": stat.count,
                "traceback": frames[:8],
            }
        )
    return results


def scan_namespace_objects(
    namespace: dict,
    min_bytes: int = 256 * 1024,
    top_n: int = 15,
    script_path: str = "",
) -> list[dict[str, Any]]:
    """Inspect a script namespace (e.g. runpy result) for large retained objects."""
    if not namespace:
        return []
    found: list[dict[str, Any]] = []
    filename = script_path or str(namespace.get("__file__", "") or "")
    for name, obj in list(namespace.items()):
        if name.startswith("__"):
            continue
        try:
            if isinstance(obj, dict) and len(obj) >= 8:
                info = describe_object(obj)
            elif isinstance(obj, list) and len(obj) >= 8:
                info = describe_object(obj)
            elif hasattr(obj, "nbytes"):
                info = describe_object(obj)
            elif isinstance(obj, (bytes, bytearray)) and len(obj) >= min_bytes:
                info = {
                    "type": type(obj).__name__,
                    "name_hint": f"{name}={type(obj).__name__}(len={len(obj)})",
                    "peak_bytes": sys.getsizeof(obj),
                    "shallow_bytes": sys.getsizeof(obj),
                }
            else:
                continue
            if info.get("peak_bytes", 0) < min_bytes and not (
                isinstance(obj, list) and len(obj) >= 32
            ):
                # still re-estimate lists of buffers
                if isinstance(obj, list) and obj and isinstance(obj[0], (bytes, bytearray)):
                    info["peak_bytes"] = sys.getsizeof(obj) + sum(len(x) for x in obj)
                else:
                    continue
            if info.get("peak_bytes", 0) < min_bytes:
                continue
            info = dict(info)
            info["name_hint"] = f"{name}=" + str(info.get("name_hint", type(obj).__name__)).split("=", 1)[-1]
            if not str(info["name_hint"]).startswith(name):
                info["name_hint"] = f"{name}={info.get('name_hint')}"
            info["function"] = "<module>"
            info["filename"] = filename
            info["lineno"] = 0
            info["source"] = "script_namespace"
            info["object_id"] = id(obj)
            found.append(info)
        except Exception:
            continue
    found.sort(key=lambda x: x.get("peak_bytes", 0), reverse=True)
    return found[:top_n]
