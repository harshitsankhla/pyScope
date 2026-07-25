"""Reshape raw profiler trees into a script-first / project-first view for the UI."""

from __future__ import annotations

import os
import re
from typing import Any, Optional

from tracelens.profiler import SpanNode
from tracelens.project import (
    ProjectContext,
    default_project_root,
    parse_exclude_dirs,
    _norm,
)

# Re-export for callers
__all__ = [
    "ProjectContext",
    "default_project_root",
    "parse_exclude_dirs",
    "shape_script_tree",
    "span_to_ui_dict",
    "flatten_hotspots_script_first",
    "dedupe_memory_hotspots",
    "is_user_script_file",
    "display_label",
]


def is_user_script_file(filename: str, script_path: str) -> bool:
    return ProjectContext(script_path=script_path).is_user_code(filename)


def display_label(node: SpanNode, ctx: ProjectContext) -> str:
    """Human-friendly block label."""
    raw = node.name or ""
    user = ctx.is_user_code(node.filename)
    if user:
        if raw in ("<module>", "__main__"):
            return ctx.rel_label(node.filename) or os.path.basename(ctx.script_path) or "script"
        # Multi-file app: qualify with module/file stem when not the entry module
        stem = os.path.splitext(os.path.basename(node.filename or ""))[0]
        entry_stem = os.path.splitext(os.path.basename(ctx.script_path or ""))[0]
        if stem and entry_stem and stem != entry_stem and stem != raw:
            return f"{stem}.{raw}"
        return raw
    # library / other
    mod = (node.module or "").strip()
    base = os.path.basename(node.filename or "")
    if raw in ("<module>",) and mod:
        return mod
    if mod and raw and raw not in ("<module>",):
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
    out._is_user_code = is_user  # type: ignore[attr-defined]
    out._kind = kind  # type: ignore[attr-defined]
    out._raw_name = node.name  # type: ignore[attr-defined]
    return out


def _project_node(node: SpanNode, ctx: ProjectContext) -> SpanNode:
    label = display_label(node, ctx)
    user = ctx.is_user_code(node.filename)
    out = _clone_shallow(node, label, is_user=user, kind="user" if user else "library")

    user_children: list[SpanNode] = []
    lib_ns = 0
    lib_calls = 0
    lib_subs: list[SpanNode] = []

    for child in node.children.values():
        if ctx.is_user_code(child.filename):
            user_children.append(_project_node(child, ctx))
        else:
            promoted = _extract_user_descendants(child, ctx)
            user_children.extend(promoted)
            lib_proj = _project_library(child, ctx)
            if lib_proj is not None:
                lib_subs.append(lib_proj)
                lib_ns += child.inclusive_ns
                lib_calls += child.calls

    user_children.sort(key=lambda n: n.inclusive_ns, reverse=True)
    for c in user_children:
        key = f"user:{c.name}:{c.filename}:{c.lineno}:{id(c)}"
        out.children[key] = c

    if lib_subs:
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

    child_sum = sum(c.inclusive_ns for c in out.children.values())
    out.exclusive_ns = max(0, out.inclusive_ns - child_sum)
    return out


def _extract_user_descendants(node: SpanNode, ctx: ProjectContext) -> list[SpanNode]:
    found: list[SpanNode] = []
    if ctx.is_user_code(node.filename):
        found.append(_project_node(node, ctx))
        return found
    for child in node.children.values():
        found.extend(_extract_user_descendants(child, ctx))
    return found


def _project_library(node: SpanNode, ctx: ProjectContext) -> Optional[SpanNode]:
    if ctx.is_user_code(node.filename):
        return None
    label = display_label(node, ctx)
    out = _clone_shallow(node, label, is_user=False, kind="library")
    for child in node.children.values():
        if ctx.is_user_code(child.filename):
            continue
        sub = _project_library(child, ctx)
        if sub is not None:
            out.children[f"l:{sub.name}:{len(out.children)}"] = sub
    child_sum = sum(c.inclusive_ns for c in out.children.values())
    out.exclusive_ns = max(0, out.inclusive_ns - child_sum)
    return out


def find_script_entry(root: SpanNode, ctx: ProjectContext) -> Optional[SpanNode]:
    matches: list[SpanNode] = []

    def walk(n: SpanNode) -> None:
        if ctx.is_user_code(n.filename):
            matches.append(n)
        for c in n.children.values():
            walk(c)

    walk(root)
    if not matches:
        return None

    # Prefer entry script module
    for n in matches:
        if ctx.script_path and _norm(n.filename) == ctx.script_path:
            if n.name in ("<module>", "__main__") or n.module in ("__main__",):
                return n
    for n in matches:
        if ctx.script_path and _norm(n.filename) == ctx.script_path and n.name == "main":
            return n
    for n in matches:
        if n.name in ("<module>", "__main__") or n.module in ("__main__",):
            return n
    for n in matches:
        if n.name == "main":
            return n
    return max(matches, key=lambda n: n.inclusive_ns)


def shape_script_tree(root: SpanNode, script_path: str = "", project_root: str = "", exclude_dirs: Optional[list[str]] = None) -> SpanNode:
    ctx = ProjectContext(
        script_path=script_path,
        project_root=project_root,
        exclude_dirs=exclude_dirs or [],
    )
    entry = find_script_entry(root, ctx)
    title = ctx.rel_label(ctx.script_path) if ctx.script_path else (os.path.basename(ctx.project_root) or "<script>")

    if entry is None:
        shaped = SpanNode(name=title or "<script>", inclusive_ns=root.inclusive_ns)
        shaped._is_user_code = True  # type: ignore[attr-defined]
        shaped.children["raw"] = root
        return shaped

    projected = _project_node(entry, ctx)
    if entry.name in ("<module>", "__main__") or getattr(entry, "module", "") in ("__main__",):
        projected.name = title
    projected._is_user_code = True  # type: ignore[attr-defined]
    return projected


def span_to_ui_dict(
    node: SpanNode,
    script_path: str = "",
    project_root: str = "",
    exclude_dirs: Optional[list[str]] = None,
    depth: int = 0,
    max_depth: int = 20,
    ctx: Optional[ProjectContext] = None,
) -> dict[str, Any]:
    if ctx is None:
        ctx = ProjectContext(script_path=script_path, project_root=project_root, exclude_dirs=exclude_dirs or [])
    is_user = bool(getattr(node, "_is_user_code", ctx.is_user_code(node.filename)))
    kind = getattr(node, "_kind", "user" if is_user else "library")
    kids_sorted = sorted(node.children.values(), key=lambda c: c.inclusive_ns, reverse=True)
    children_out = []
    if depth < max_depth:
        for c in kids_sorted[:40]:
            if c.inclusive_ns / 1e6 < 0.01 and c.name not in ("Library code",):
                continue
            children_out.append(
                span_to_ui_dict(c, depth=depth + 1, max_depth=max_depth, ctx=ctx)
            )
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
    script_path: str = "",
    project_root: str = "",
    exclude_dirs: Optional[list[str]] = None,
    top_n: int = 25,
) -> list[dict[str, Any]]:
    ctx = ProjectContext(script_path=script_path, project_root=project_root, exclude_dirs=exclude_dirs or [])
    rows: list[dict[str, Any]] = []

    def walk(node: SpanNode, depth: int) -> None:
        if node.name not in ("<root>",):
            user = bool(getattr(node, "_is_user_code", ctx.is_user_code(node.filename)))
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
        return (0 if r.get("is_user_code") else 1, -r.get("self_ms", 0))

    rows.sort(key=sort_key)
    out = rows[:top_n]
    for i, row in enumerate(out):
        row["rank"] = i + 1
    return out


_SHAPE_RE = re.compile(r"value_shape=(\([^)]+\))|shape=(\([^)]+\))|len=(\d+)")


def dedupe_memory_hotspots(items: list[dict[str, Any]], top_n: int = 15) -> list[dict[str, Any]]:
    if not items:
        return []

    def fingerprint(m: dict[str, Any]) -> str:
        if m.get("object_id") is not None:
            return f"id:{m['object_id']}"
        hint = str(m.get("name_hint") or "")
        typ = str(m.get("type") or "")
        peak = int(m.get("peak_bytes") or 0)
        peak_bucket = peak // (256 * 1024)
        shapes = _SHAPE_RE.findall(hint)
        shape_key = shapes[0] if shapes else ""
        return f"{typ}|{peak_bucket}|{shape_key}"

    def score(m: dict[str, Any]) -> tuple:
        hint = str(m.get("name_hint") or "")
        named = 1 if "=" in hint and not hint.startswith("dict(") else 0
        live = 1 if m.get("source") == "live_locals" else 0
        has_loc = 1 if m.get("lineno") else 0
        return (named, live, has_loc, int(m.get("peak_bytes") or 0))

    best: dict[str, dict[str, Any]] = {}
    for m in items:
        fp = fingerprint(m)
        prev = best.get(fp)
        if prev is None or score(m) > score(prev):
            if prev is not None:
                m = dict(m)
                m["peak_bytes"] = max(int(m.get("peak_bytes") or 0), int(prev.get("peak_bytes") or 0))
                if not m.get("lineno") and prev.get("lineno"):
                    m["lineno"] = prev.get("lineno")
                    m["filename"] = m.get("filename") or prev.get("filename")
            best[fp] = m

    merged = sorted(best.values(), key=lambda x: int(x.get("peak_bytes") or 0), reverse=True)
    by_var: dict[str, dict[str, Any]] = {}
    rest: list[dict[str, Any]] = []
    for m in merged:
        hint = str(m.get("name_hint") or "")
        if "=" in hint:
            var = hint.split("=", 1)[0].strip().lower()
            prev = by_var.get(var)
            if prev is None or int(m.get("peak_bytes") or 0) > int(prev.get("peak_bytes") or 0):
                by_var[var] = m
        else:
            rest.append(m)

    out = list(by_var.values()) + rest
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
