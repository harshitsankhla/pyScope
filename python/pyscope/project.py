"""Project root / user-code path classification."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


ALWAYS_EXCLUDE_DIR_NAMES = frozenset(
    {
        "venv",
        ".venv",
        "__pycache__",
        "site-packages",
        "dist-packages",
        ".git",
        "node_modules",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
    }
)


def _norm(path: str) -> str:
    try:
        return os.path.abspath(os.path.expanduser(path))
    except Exception:
        return path or ""


def parse_exclude_dirs(spec: str) -> list[str]:
    if not spec:
        return []
    out: list[str] = []
    for part in spec.split(","):
        p = part.strip().strip("/\\")
        if p:
            out.append(p.replace("\\", "/"))
    return out


def default_project_root(script_path: str) -> str:
    if not script_path:
        return ""
    return os.path.dirname(_norm(script_path)) or _norm(script_path)


def is_under_root(path: str, root: str) -> bool:
    if not path or not root:
        return False
    path_n = _norm(path)
    root_n = _norm(root)
    try:
        return os.path.commonpath([path_n, root_n]) == root_n
    except ValueError:
        return False


def _path_parts_under_root(filename: str, project_root: str) -> list[str]:
    try:
        rel = os.path.relpath(_norm(filename), _norm(project_root))
    except ValueError:
        return []
    if rel.startswith(".."):
        return []
    return [p for p in rel.replace("\\", "/").split("/") if p and p != "."]


def is_excluded_path(filename: str, project_root: str, exclude_dirs: list[str]) -> bool:
    parts = _path_parts_under_root(filename, project_root) if project_root else []
    if not parts:
        abs_parts = _norm(filename).replace("\\", "/").split("/")
        return any(p in ALWAYS_EXCLUDE_DIR_NAMES for p in abs_parts)
    if any(p in ALWAYS_EXCLUDE_DIR_NAMES for p in parts[:-1]):
        return True
    for ex in exclude_dirs:
        ex_parts = [p for p in ex.replace("\\", "/").split("/") if p]
        if not ex_parts:
            continue
        if parts[: len(ex_parts)] == ex_parts:
            return True
    return False


@dataclass
class ProjectContext:
    script_path: str = ""
    project_root: str = ""
    exclude_dirs: list[str] = field(default_factory=list)
    # filename -> verdict. Classification is pure path math on a small, fixed set
    # of filenames, but it sits on the profiler's hot path (several calls per
    # profiled event), so memoize it rather than re-running abspath/commonpath.
    _user_cache: dict = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.script_path = _norm(self.script_path) if self.script_path else ""
        if self.project_root:
            self.project_root = _norm(self.project_root)
        elif self.script_path:
            self.project_root = default_project_root(self.script_path)
        self.exclude_dirs = list(self.exclude_dirs)
        self._user_cache = {}

    def is_user_code(self, filename: str) -> bool:
        cached = self._user_cache.get(filename)
        if cached is not None:
            return cached
        verdict = self._compute_is_user_code(filename)
        # Bound the cache: a runaway generator of synthetic filenames should not
        # grow it without limit.
        if len(self._user_cache) < 50_000:
            self._user_cache[filename] = verdict
        return verdict

    def _compute_is_user_code(self, filename: str) -> bool:
        if not filename or filename.startswith("<"):
            return False
        fn = _norm(filename)
        if self.script_path and fn == self.script_path:
            return True
        if self.project_root:
            if not is_under_root(fn, self.project_root):
                return False
            if is_excluded_path(fn, self.project_root, self.exclude_dirs):
                return False
            return True
        if self.script_path:
            return fn == self.script_path or (
                os.path.basename(fn) == os.path.basename(self.script_path)
                and os.path.basename(self.script_path) != ""
            )
        return False

    def rel_label(self, filename: str) -> str:
        if not filename:
            return ""
        if self.project_root and is_under_root(filename, self.project_root):
            try:
                rel = os.path.relpath(_norm(filename), self.project_root)
                return rel.replace("\\", "/")
            except ValueError:
                pass
        return os.path.basename(filename)
