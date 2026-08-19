"""Reshape raw profiler trees into a script-first / project-first view for the UI."""

from __future__ import annotations

import os
import re
from typing import Any, Optional

from pyscope.profiler import SpanNode
from pyscope.project import (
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


def _file_stem(filename: str) -> str:
    if not filename or filename.startswith("<"):
        return ""
    return os.path.splitext(os.path.basename(filename))[0]


def origin_of(node: SpanNode, ctx: ProjectContext) -> str:
    """Short package/file origin for UI tags (cv2, numpy, utils, calibrate)."""
    fn = node.filename or ""
    if fn.startswith("<extension"):
        mod = (node.module or "").strip()
        if mod:
            return mod.split(".", 1)[0]
        # Labels like cv2.findChessboardCorners
        name = node.name or ""
        if "." in name:
            return name.split(".", 1)[0]
        return "native"
    if ctx.is_user_code(fn) and not fn.startswith("<extension"):
        stem = _file_stem(fn)
        if stem:
            return stem
        if ctx.script_path:
            return _file_stem(ctx.script_path) or "script"
        return "app"
    mod = (node.module or "").strip()
    if mod:
        return mod.split(".", 1)[0]
    stem = _file_stem(fn)
    if stem:
        return stem
    name = node.name or ""
    if "." in name:
        return name.split(".", 1)[0]
    return "lib"


def display_label(node: SpanNode, ctx: ProjectContext) -> str:
    """Human-friendly block label.

    User code: ``utils.fn`` / ``calibrate.fn`` (file stem + function).
    Extensions: keep ``cv2.findChessboardCorners``-style names.
    """
    raw = node.name or ""
    if (node.filename or "").startswith("<extension"):
        return raw
    user = ctx.is_user_code(node.filename)
    if user:
        if raw in ("<module>", "__main__"):
            return ctx.rel_label(node.filename) or os.path.basename(ctx.script_path) or "script"
        stem = _file_stem(node.filename or "")
        # Qualify with source file so utils.foo vs calibrate.foo is obvious
        if stem and raw and not raw.startswith(stem + ".") and stem != raw:
            return f"{stem}.{raw}"
        return raw
    # library / other Python
    mod = (node.module or "").strip()
    base = os.path.basename(node.filename or "")
    if raw in ("<module>",) and mod:
        return mod
    if mod and raw and raw not in ("<module>",):
        root = mod.split(".", 1)[0]
        if raw.startswith(root + "."):
            return raw
        return f"{root}.{raw}"
    if base and raw:
        stem = _file_stem(node.filename or "")
        if stem:
            return f"{stem}.{raw}"
        return f"{base}:{raw}"
    return raw or "unknown"


def _clone_shallow(
    node: SpanNode, label: str, *, is_user: bool, kind: str, origin: str = ""
) -> SpanNode:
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
    out._origin = origin  # type: ignore[attr-defined]
    return out


def _is_extension_span(node: SpanNode) -> bool:
    fn = node.filename or ""
    return fn.startswith("<extension")


def _other_label(count: int) -> str:
    if count > 1:
        return f"(other: {count} functions)"
    return "(other)"


def _merge_into(target: SpanNode, other: SpanNode) -> None:
    """Fold ``other`` into ``target``, combining counts, time, and children."""
    target.calls += other.calls
    target.inclusive_ns += other.inclusive_ns
    target.exclusive_ns += other.exclusive_ns
    for key, child in other.children.items():
        existing = target.children.get(key)
        if existing is None:
            target.children[key] = child
        else:
            _merge_into(existing, child)


def _project_node(node: SpanNode, ctx: ProjectContext, *, expand_library: bool = False) -> SpanNode:
    label = display_label(node, ctx)
    if _is_extension_span(node):
        # Prefer the already-qualified C span label (e.g. cv2.cvtColor)
        label = node.name or label
        user = False
        kind = "extension"
    else:
        user = ctx.is_user_code(node.filename)
        kind = "user" if user else "library"
    origin = origin_of(node, ctx)
    out = _clone_shallow(node, label, is_user=user, kind=kind, origin=origin)

    user_children: list[SpanNode] = []
    lib_ns = 0
    lib_calls = 0
    lib_subs: list[SpanNode] = []

    for child in node.children.values():
        if ctx.is_user_code(child.filename) and not _is_extension_span(child):
            user_children.append(_project_node(child, ctx, expand_library=expand_library))
        else:
            promoted = _extract_user_descendants(child, ctx, expand_library=expand_library)
            user_children.extend(promoted)
            lib_proj = _project_library(child, ctx, expand_library=expand_library)
            if lib_proj is not None:
                lib_subs.append(lib_proj)
                lib_ns += child.inclusive_ns
                lib_calls += child.calls

    # Merge duplicates before attaching. The same function can arrive here more
    # than once — directly, and again promoted out of different library subtrees —
    # and keying on id() would keep those as separate siblings, splitting one
    # function's call count across several rows.
    user_children.sort(key=lambda n: n.inclusive_ns, reverse=True)
    for c in user_children:
        key = f"user:{c.name}:{c.filename}:{c.lineno}"
        existing = out.children.get(key)
        if existing is None:
            out.children[key] = c
        else:
            _merge_into(existing, c)

    if lib_subs:
        lib_subs.sort(key=lambda n: n.inclusive_ns, reverse=True)
        # Library mode: attach top callees directly under the user function so
        # OpenCV/torch/etc. are visible without an extra bucket click.
        if expand_library:
            for i, s in enumerate(lib_subs[:40]):
                out.children[f"lib:{i}:{s.name}"] = s
            other = lib_ns - sum(s.inclusive_ns for s in lib_subs[:40])
            if other > 0:
                other_node = SpanNode(
                    name="(other library)",
                    calls=0,
                    inclusive_ns=other,
                    exclusive_ns=other,
                )
                other_node._is_user_code = False  # type: ignore[attr-defined]
                other_node._kind = "library"  # type: ignore[attr-defined]
                out.children["lib:other"] = other_node
        else:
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


def _extract_user_descendants(
    node: SpanNode, ctx: ProjectContext, *, expand_library: bool = False
) -> list[SpanNode]:
    found: list[SpanNode] = []
    if ctx.is_user_code(node.filename) and not _is_extension_span(node):
        found.append(_project_node(node, ctx, expand_library=expand_library))
        return found
    for child in node.children.values():
        found.extend(_extract_user_descendants(child, ctx, expand_library=expand_library))
    return found


def _project_library(
    node: SpanNode, ctx: ProjectContext, *, expand_library: bool = False
) -> Optional[SpanNode]:
    if ctx.is_user_code(node.filename) and not _is_extension_span(node):
        return None
    if _is_extension_span(node):
        label = node.name
        out = _clone_shallow(
            node, label, is_user=False, kind="extension", origin=origin_of(node, ctx)
        )
    else:
        label = display_label(node, ctx)
        out = _clone_shallow(
            node, label, is_user=False, kind="library", origin=origin_of(node, ctx)
        )
    for child in node.children.values():
        if ctx.is_user_code(child.filename) and not _is_extension_span(child):
            continue
        sub = _project_library(child, ctx, expand_library=expand_library)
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


def shape_script_tree(
    root: SpanNode,
    script_path: str = "",
    project_root: str = "",
    exclude_dirs: Optional[list[str]] = None,
    *,
    expand_library: bool = False,
) -> SpanNode:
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
        shaped._kind = "user"  # type: ignore[attr-defined]
        shaped._origin = _file_stem(ctx.script_path) or "script"  # type: ignore[attr-defined]
        shaped.children["raw"] = root
        return shaped

    projected = _project_node(entry, ctx, expand_library=expand_library)
    if entry.name in ("<module>", "__main__") or getattr(entry, "module", "") in ("__main__",):
        projected.name = title
    projected._is_user_code = True  # type: ignore[attr-defined]
    projected._kind = "user"  # type: ignore[attr-defined]
    if not getattr(projected, "_origin", None):
        projected._origin = _file_stem(ctx.script_path) or origin_of(entry, ctx)  # type: ignore[attr-defined]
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
    origin = getattr(node, "_origin", None) or origin_of(node, ctx)
    kids_sorted = sorted(node.children.values(), key=lambda c: c.inclusive_ns, reverse=True)
    children_out = []
    if depth < max_depth:
        other_ns = 0
        other_calls = 0
        other_count = 0
        for i, c in enumerate(kids_sorted):
            too_small = c.inclusive_ns / 1e6 < 0.01 and c.name not in ("Library code",)
            if i >= 40 or too_small:
                # Roll pruned children up rather than dropping them, so the time
                # and call counts still add up against the parent.
                other_ns += c.inclusive_ns
                other_calls += c.calls
                other_count += 1
                continue
            children_out.append(
                span_to_ui_dict(c, depth=depth + 1, max_depth=max_depth, ctx=ctx)
            )
        if other_count:
            children_out.append(
                {
                    "name": _other_label(other_count),
                    "label": _other_label(other_count),
                    "module": "",
                    "filename": "",
                    "lineno": 0,
                    "calls": other_calls,
                    "duration_ms": round(other_ns / 1e6, 3),
                    "self_ms": round(other_ns / 1e6, 3),
                    "is_user_code": False,
                    "kind": "other",
                    "origin": "other",
                    "children": [],
                }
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
        "origin": origin,
        "children": children_out,
    }


def flatten_hotspots_script_first(
    root: SpanNode,
    script_path: str = "",
    project_root: str = "",
    exclude_dirs: Optional[list[str]] = None,
    top_n: int = 25,
    *,
    library_mode: bool = False,
) -> list[dict[str, Any]]:
    ctx = ProjectContext(script_path=script_path, project_root=project_root, exclude_dirs=exclude_dirs or [])
    rows: list[dict[str, Any]] = []

    def walk(node: SpanNode, depth: int) -> None:
        if node.name not in ("<root>",):
            user = bool(getattr(node, "_is_user_code", ctx.is_user_code(node.filename)))
            kind = getattr(node, "_kind", "user" if user else "library")
            origin = getattr(node, "_origin", None) or origin_of(node, ctx)
            if node.name == "Library code":
                user = False
                kind = "library_bucket"
                origin = "lib"
            if _is_extension_span(node):
                user = False
                kind = "extension"
                origin = origin_of(node, ctx)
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
                    "kind": kind,
                    "origin": origin,
                }
            )
        for child in node.children.values():
            walk(child, depth + 1)

    walk(root, 0)

    def sort_key(r: dict[str, Any]) -> tuple:
        # Library mode: pure cost ranking so extension/lib frames can top the list.
        if library_mode:
            return (-r.get("self_ms", 0), -r.get("duration_ms", 0))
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
