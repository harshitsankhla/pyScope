"""Reshape raw profiler trees into a script-first view for the UI."""

from __future__ import annotations

import os
import re
from typing import Any, Optional

from tracelens.profiler import SpanNode


def _norm(path: str) -> str:
    try:
        return os.path.abspath(path)
    except Exception:
        return path or ""


def is_user_script_file(filename: str, script_path: str) -> bool:
    if not filename or not script_path:
        return False
    if filename.startswith("<"):  # <stdin>, etc.
        return False
    fn = _norm(filename)
    sp = _norm(script_path)
    if fn == sp:
        return True
    return os.path.basename(fn) == os.path.basename(sp) and os.path.basename(sp) != ""


def display_label(node: SpanNode, script_path: str) -> str:
    """Human-friendly block label."""
    script_base = os.path.basename(script_path) if script_path else ""
    user = is_user_script_file(node.filename, script_path)
    raw = node.name or ""
    if user:
        if raw in ("<module>", "__main__"):
            return script_base or "script"
        return raw
    # library / other
    mod = (node.module or "").strip()
    base = os.path.basename(node.filename or "")
    if raw in ("<module>",) and mod:
        return mod
    if mod and raw and raw not in ("<module>",):
        # avoid tracelens.runner.run_target style for non-user if still present
        short_mod = mod.split(".")[-1]
        return f"{short_mod}.{raw}"
    if base and raw:
        return f"{base}:{raw}"
    return raw or "unknown"


def _clone_shallow(node: SpanNode, label: str, *, is_user: bool, kind: str) -> SpanNode:
    out = SpanNode(
        name=label,
        module=node.module,
        filename=node.filename,
        lineno=node.lineno,
        calls=node.calls,
        inclusive_ns=node.inclusive_ns,
        exclusive_ns=node.exclusive_ns,
    )
    # stash metadata via dynamic attrs used by to_dict override... use name only
    out._is_user_code = is_user  # type: ignore[attr-defined]
    out._kind = kind  # type: ignore[attr-defined]
    out._raw_name = node.name  # type: ignore[attr-defined]
    return out


def _project_node(node: SpanNode, script_path: str) -> SpanNode:
    """
    Project a node into UI form:
    - User-script children stay as first-class functions
    - Non-user children collapse into a single 'Library code' bucket (optional detail)
      unless they contain nested user functions (then promote those).
    """
    label = display_label(node, script_path)
    user = is_user_script_file(node.filename, script_path)
    out = _clone_shallow(node, label, is_user=user, kind="user" if user else "library")

    user_children: list[SpanNode] = []
    lib_ns = 0
    lib_calls = 0
    lib_subs: list[SpanNode] = []

    for child in node.children.values():
        child_user = is_user_script_file(child.filename, script_path)
        if child_user:
            user_children.append(_project_node(child, script_path))
        else:
            # Promote any user descendants nested under library frames
            promoted = _extract_user_descendants(child, script_path)
            user_children.extend(promoted)
            # Remainder as library detail under this user frame
            lib_proj = _project_library(child, script_path)
            if lib_proj is not None:
                lib_subs.append(lib_proj)
                lib_ns += child.inclusive_ns
                lib_calls += child.calls

    # Prefer stable order: user functions by inclusive time, then library bucket
    user_children.sort(key=lambda n: n.inclusive_ns, reverse=True)
    for c in user_children:
        key = f"user:{c.name}:{c.lineno}:{id(c)}"
        out.children[key] = c

    if lib_subs:
        # One bucket so the top view stays script-centric
        bucket = SpanNode(
            name="Library code",
            module="",
            filename="",
            lineno=0,
            calls=lib_calls,
            inclusive_ns=lib_ns,
            exclusive_ns=max(0, lib_ns - sum(s.inclusive_ns for s in lib_subs)),
        )
        bucket._is_user_code = False  # type: ignore[attr-defined]
        bucket._kind = "library_bucket"  # type: ignore[attr-defined]
        lib_subs.sort(key=lambda n: n.inclusive_ns, reverse=True)
        for i, s in enumerate(lib_subs[:25]):
            bucket.children[f"lib:{i}:{s.name}"] = s
        other = lib_ns - sum(s.inclusive_ns for s in lib_subs[:25])
        if other > 0:
            bucket.children["lib:other"] = SpanNode(
                name="(other library)",
                calls=0,
                inclusive_ns=other,
                exclusive_ns=other,
            )
        out.children["library_bucket"] = bucket

    # Recompute exclusive for projected node
    child_sum = sum(c.inclusive_ns for c in out.children.values())
    out.exclusive_ns = max(0, out.inclusive_ns - child_sum)
    return out


def _extract_user_descendants(node: SpanNode, script_path: str) -> list[SpanNode]:
    found: list[SpanNode] = []
    if is_user_script_file(node.filename, script_path):
        found.append(_project_node(node, script_path))
        return found
    for child in node.children.values():
        found.extend(_extract_user_descendants(child, script_path))
    return found


def _project_library(node: SpanNode, script_path: str) -> Optional[SpanNode]:
    """Library subtree with user nodes stripped (already promoted)."""
    if is_user_script_file(node.filename, script_path):
        return None
    label = display_label(node, script_path)
    out = _clone_shallow(node, label, is_user=False, kind="library")
    for child in node.children.values():
        if is_user_script_file(child.filename, script_path):
            continue
        sub = _project_library(child, script_path)
        if sub is not None:
            out.children[f"l:{sub.name}:{len(out.children)}"] = sub
    child_sum = sum(c.inclusive_ns for c in out.children.values())
    out.exclusive_ns = max(0, out.inclusive_ns - child_sum)
    # Drop empty tiny leaves? keep for structure
    return out


def find_script_entry(root: SpanNode, script_path: str) -> Optional[SpanNode]:
    """Find the best root node representing the target script."""
    matches: list[SpanNode] = []

    def walk(n: SpanNode) -> None:
        if is_user_script_file(n.filename, script_path):
            matches.append(n)
        for c in n.children.values():
            walk(c)

    walk(root)
    if not matches:
        return None

    # Prefer module entry
    for n in matches:
        if n.name in ("<module>", "__main__") or n.module in ("__main__",):
            return n
    # Prefer main()
    for n in matches:
        if n.name == "main":
            return n
    # Highest inclusive among script nodes that look like tops
    return max(matches, key=lambda n: n.inclusive_ns)


def shape_script_tree(root: SpanNode, script_path: str) -> SpanNode:
    """
    Build UI-facing tree rooted at the user script.
    Falls back to original root if script frames are missing.
    """
    if not script_path:
        return root

    entry = find_script_entry(root, script_path)
    script_base = os.path.basename(script_path)

    if entry is None:
        # Synthetic root: gather any script-looking leaves under a placeholder
        shaped = SpanNode(name=script_base or "<script>", inclusive_ns=root.inclusive_ns)
        shaped._is_user_code = True  # type: ignore[attr-defined]
        # keep original as library for inspection
        shaped.children["raw"] = root
        return shaped

    projected = _project_node(entry, script_path)
    # Rename module entry to script file name for clarity
    if entry.name in ("<module>", "__main__") or projected.name in ("<module>", "__main__"):
        projected.name = script_base
    projected._is_user_code = True  # type: ignore[attr-defined]
    return projected


def span_to_ui_dict(node: SpanNode, script_path: str = "", depth: int = 0, max_depth: int = 20) -> dict[str, Any]:
    """Serialize with UI fields: label, is_user_code, kind."""
    is_user = bool(getattr(node, "_is_user_code", is_user_script_file(node.filename, script_path)))
    kind = getattr(node, "_kind", "user" if is_user else "library")
    kids_sorted = sorted(node.children.values(), key=lambda c: c.inclusive_ns, reverse=True)
    children_out = []
    if depth < max_depth:
        for c in kids_sorted[:40]:
            if c.inclusive_ns / 1e6 < 0.01 and c.name not in ("Library code",):
                continue
            children_out.append(span_to_ui_dict(c, script_path, depth + 1, max_depth))
    return {
        "name": node.name,
        "label": node.name,
        "module": node.module,
        "filename": node.filename,
        "lineno": node.lineno,
        "calls": node.calls,
        "duration_ms": round(node.inclusive_ns / 1e6, 3),
        "self_ms": round(node.exclusive_ns / 1e6, 3),
        "is_user_code": is_user,
        "kind": kind,
        "children": children_out,
    }


def flatten_hotspots_script_first(
    root: SpanNode,
    script_path: str,
    top_n: int = 25,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def walk(node: SpanNode, depth: int) -> None:
        if node.name not in ("<root>",):
            user = is_user_script_file(node.filename, script_path) or bool(
                getattr(node, "_is_user_code", False)
            )
            if node.name == "Library code":
                user = False
            rows.append(
                {
                    "name": node.name,
                    "label": node.name,
                    "module": node.module,
                    "filename": node.filename,
                    "lineno": node.lineno,
                    "calls": node.calls,
                    "duration_ms": round(node.inclusive_ns / 1e6, 3),
                    "self_ms": round(node.exclusive_ns / 1e6, 3),
                    "depth": depth,
                    "criticality": round(node.exclusive_ns / 1e6, 3),
                    "is_user_code": user,
                }
            )
        for child in node.children.values():
            walk(child, depth + 1)

    walk(root, 0)

    def sort_key(r: dict[str, Any]) -> tuple:
        # User code first, then by self time
        return (0 if r.get("is_user_code") else 1, -r.get("self_ms", 0))

    rows.sort(key=sort_key)
    out = rows[:top_n]
    for i, row in enumerate(out):
        row["rank"] = i + 1
    return out


_SHAPE_RE = re.compile(r"value_shape=(\([^)]+\))|shape=(\([^)]+\))|len=(\d+)")


def dedupe_memory_hotspots(items: list[dict[str, Any]], top_n: int = 15) -> list[dict[str, Any]]:
    """
    Collapse duplicate views of the same retained data.
    Prefer named variables (foo=dict...) over anonymous dict(len=...).
    """
    if not items:
        return []

    def fingerprint(m: dict[str, Any]) -> str:
        # Prefer explicit object_id when present
        if m.get("object_id") is not None:
            return f"id:{m['object_id']}"
        hint = str(m.get("name_hint") or "")
        typ = str(m.get("type") or "")
        peak = int(m.get("peak_bytes") or 0)
        # bucket peak to absorb estimate jitter
        peak_bucket = peak // (256 * 1024)  # 256 KiB buckets
        shapes = _SHAPE_RE.findall(hint)
        shape_key = shapes[0] if shapes else ""
        return f"{typ}|{peak_bucket}|{shape_key}"

    def score(m: dict[str, Any]) -> tuple:
        hint = str(m.get("name_hint") or "")
        named = 1 if "=" in hint and not hint.startswith("dict(") else 0
        live = 1 if m.get("source") == "live_locals" else 0
        # prefer shorter clear names
        return (named, live, int(m.get("peak_bytes") or 0))

    best: dict[str, dict[str, Any]] = {}
    for m in items:
        fp = fingerprint(m)
        prev = best.get(fp)
        if prev is None or score(m) > score(prev):
            # if replacing anonymous with named, keep max peak
            if prev is not None:
                m = dict(m)
                m["peak_bytes"] = max(int(m.get("peak_bytes") or 0), int(prev.get("peak_bytes") or 0))
            best[fp] = m

    merged = sorted(best.values(), key=lambda x: int(x.get("peak_bytes") or 0), reverse=True)
    # Second pass: same variable basename
    by_var: dict[str, dict[str, Any]] = {}
    rest: list[dict[str, Any]] = []
    for m in merged:
        hint = str(m.get("name_hint") or "")
        if "=" in hint:
            var = hint.split("=", 1)[0].strip()
            # normalize frames_dict / FRAMES_DICT style — keep first best size
            key = var.lower()
            prev = by_var.get(key)
            if prev is None or int(m.get("peak_bytes") or 0) > int(prev.get("peak_bytes") or 0):
                # prefer the name with more context
                by_var[key] = m
        else:
            rest.append(m)

    out = list(by_var.values()) + rest
    # Drop anonymous duplicates that match a named var peak (~same size)
    named_peaks = {int(m.get("peak_bytes") or 0) // (512 * 1024) for m in by_var.values()}
    filtered = []
    for m in out:
        hint = str(m.get("name_hint") or "")
        peak_b = int(m.get("peak_bytes") or 0) // (512 * 1024)
        if "=" not in hint and peak_b in named_peaks:
            continue
        filtered.append(m)
    filtered.sort(key=lambda x: int(x.get("peak_bytes") or 0), reverse=True)
    return filtered[:top_n]
