"""Noise filtering for low-value frames (print, logging, etc.)."""

from __future__ import annotations

import os
import sys
from typing import Any, Optional

# Function names treated as noise when seen as the leaf/span name.
NOISE_FUNCNAMES = frozenset(
    {
        "print",
        "write",
        "flush",
        "debug",
        "info",
        "warning",
        "error",
        "critical",
        "exception",
        "log",
        "_log",
        "isEnabledFor",
        "findCaller",
        "makeRecord",
        "handle",
        "callHandlers",
        "emit",
        "format",
        "getMessage",
        # import / docstring plumbing (high volume, low signal)
        "bootstrap",
        "cleandoc",
        "add_newdoc",
        "__load_extra_py_code_for_module",
        "_load_unlocked",
        "exec_module",
        "create_module",
        "find_spec",
    }
)

# Modules whose frames are skipped by default.
NOISE_MODULE_PREFIXES = (
    "logging",
    "pyscope",
    "importlib",
    "zipimport",
    "_frozen_importlib",
    "_frozen_importlib_external",
    "pkgutil",
    "runpy",
    "asyncio.events",
    "inspect",
)

# C-extension modules that are almost always noise for app profiling.
BORING_C_MODULES = frozenset(
    {
        "builtins",
        "sys",
        "os",
        "io",
        "time",
        "math",
        "gc",
        "errno",
        "posix",
        "nt",
        "marshal",
        "itertools",
        "functools",
        "operator",
        "_operator",
        "_thread",
        "_imp",
        "_io",
        "_abc",
        "_codecs",
        "_collections",
        "_collections_abc",
        "_weakref",
        "_weakrefset",
        "_stat",
        "_signal",
        "_sre",
        "_string",
        "_struct",
        "_warnings",
        "_functools",
        "select",
        "array",
        "binascii",
        "codecs",
        "atexit",
        "faulthandler",
        "traceback",
    }
)

# Packages we always surface when seen as C-entry or Python library frames.
INTERESTING_LIB_PREFIXES = (
    "cv2",
    "cv",
    "torch",
    "numpy",
    "np",
    "scipy",
    "sklearn",
    "pandas",
    "PIL",
    "Pillow",
    "tensorflow",
    "tf",
    "jax",
    "numba",
    "cupy",
    "skimage",
    "opencv",
    "keras",
    "mxnet",
    "onnxruntime",
    "pyarrow",
    "h5py",
    "numexpr",
    "matplotlib",
    "cv2.",
)

# C function names that are never useful as spans.
BORING_C_NAMES = frozenset(
    {
        "len",
        "isinstance",
        "issubclass",
        "hasattr",
        "getattr",
        "setattr",
        "delattr",
        "iter",
        "next",
        "repr",
        "str",
        "hash",
        "id",
        "abs",
        "min",
        "max",
        "sum",
        "any",
        "all",
        "sorted",
        "list",
        "dict",
        "set",
        "tuple",
        "range",
        "enumerate",
        "zip",
        "map",
        "filter",
        "print",
        "open",
        "format",
        "ord",
        "chr",
        "hex",
        "bin",
        "oct",
        "round",
        "divmod",
        "pow",
        "index",
        "append",
        "extend",
        "insert",
        "pop",
        "get",
        "items",
        "keys",
        "values",
        "update",
        "setdefault",
        "add",
        "remove",
        "discard",
        "clear",
        "copy",
        "encode",
        "decode",
        "join",
        "split",
        "replace",
        "strip",
        "startswith",
        "endswith",
        "setprofile",
        "settrace",
        "getprofile",
        "gettrace",
        "__enter__",
        "__exit__",
        "__new__",
        "__init__",
        "__call__",
        "__getitem__",
        "__setitem__",
        "__len__",
        "__iter__",
        "__next__",
        "__bool__",
        "__eq__",
        "__ne__",
        "__lt__",
        "__le__",
        "__gt__",
        "__ge__",
        "__hash__",
        "__repr__",
        "__str__",
        # NumPy / lazy-import internals that show up as C or tiny helpers
        "_make_extobj",
        "get_handler",
        "implement_array_function",
        "maketrans",
        "translate",
        "add_docstring",
        "add_newdoc",
        "add_newdoc_ufunc",
    }
)

# Library Python frames that are almost always import / lazy-load noise.
NOISE_LIB_FUNCNAMES = frozenset(
    {
        "__getattr__",
        "__getattribute__",
        "_lazyimport",
        "_load",
        "load_module",
        "_load_module",
        "_find_and_load",
        "_find_and_load_unlocked",
        "_handle_fromlist",
        "exec_module",
        "create_module",
        "find_spec",
        "_add_docstring",
        "add_newdoc",
        "add_docstring",
    }
)

# Cache: id(func) -> (module, name)
_C_FUNC_ORIGIN_CACHE: dict[int, tuple[str, str]] = {}


def is_noise_frame(module: str, funcname: str, filename: str = "") -> bool:
    """Return True if this frame should be omitted from the call tree."""
    if funcname in NOISE_FUNCNAMES:
        return True
    if funcname.startswith("<") and funcname.endswith(">"):
        # keep <module> root-like frames; skip other synthetic noise
        if funcname not in ("<module>", "<listcomp>", "<dictcomp>", "<genexpr>", "<lambda>"):
            return True
    mod = module or ""
    for prefix in NOISE_MODULE_PREFIXES:
        if mod == prefix or mod.startswith(prefix + "."):
            return True
    # stdlib codecs / io used mainly by print
    base = os.path.basename(filename or "")
    if base in ("codecs.py", "threading.py") and funcname in NOISE_FUNCNAMES:
        return True
    return False


def _norm_path(filename: str) -> str:
    return (filename or "").replace("\\", "/")


def is_stdlib_path(filename: str) -> bool:
    """Heuristic: CPython stdlib file (not site-packages / user code)."""
    norm = _norm_path(filename)
    if not norm or norm.startswith("<"):
        return False
    if "site-packages" in norm or "dist-packages" in norm:
        return False
    if "/lib/python" in norm or "/lib64/python" in norm:
        return True
    if "/Python.framework/" in norm and "/lib/" in norm:
        return True
    return False


def is_third_party_path(filename: str) -> bool:
    norm = _norm_path(filename)
    return "site-packages" in norm or "dist-packages" in norm


def is_pyscope_agent_path(filename: str) -> bool:
    norm = _norm_path(filename)
    return (
        "/python/pyscope/" in norm
        or "/site-packages/pyscope/" in norm
        or norm.endswith("/pyscope/runner.py")
        or norm.endswith("/pyscope/profiler.py")
        or norm.endswith("/pyscope/filters.py")
        or norm.endswith("/pyscope/memory.py")
        or norm.endswith("/pyscope/report.py")
        or norm.endswith("/pyscope/tree_shape.py")
        or norm.endswith("/pyscope/project.py")
    )


def is_interesting_lib_module(module: str) -> bool:
    mod = (module or "").strip()
    if not mod:
        return False
    root = mod.split(".", 1)[0]
    if root in INTERESTING_LIB_PREFIXES or mod in INTERESTING_LIB_PREFIXES:
        return True
    for prefix in INTERESTING_LIB_PREFIXES:
        if mod == prefix or mod.startswith(prefix + "."):
            return True
    return False


def resolve_c_function(func: Any) -> tuple[str, str]:
    """Return (module, name) for a C-extension callable seen via setprofile c_call.

    OpenCV often exposes builtins with ``__module__ is None``; we resolve those by
    identity-scanning loaded modules (cached per function object id).
    """
    if func is None:
        return "", "?"
    fid = id(func)
    cached = _C_FUNC_ORIGIN_CACHE.get(fid)
    if cached is not None:
        return cached

    name = getattr(func, "__name__", None) or getattr(func, "__qualname__", None) or "?"
    mod = getattr(func, "__module__", None) or ""

    if not mod:
        self_obj = getattr(func, "__self__", None)
        if self_obj is not None:
            # Bound method on a module or class instance
            self_mod = getattr(self_obj, "__name__", None)
            if isinstance(self_obj, type(sys)):
                mod = getattr(self_obj, "__name__", "") or ""
            elif self_mod and not isinstance(self_obj, type):
                # e.g. tensor method — use type module
                typ = type(self_obj)
                mod = getattr(typ, "__module__", "") or ""
                if name == "?" or not name:
                    name = getattr(func, "__name__", None) or name
            else:
                typ = type(self_obj)
                mod = getattr(typ, "__module__", "") or ""

    if not mod and name and name != "?":
        # Identity scan of loaded modules (handles cv2.cvtColor etc.)
        for modname, module in list(sys.modules.items()):
            if module is None or not modname or modname.startswith("pyscope"):
                continue
            try:
                # Fast path: same attribute name on the module
                obj = getattr(module, name, None)
                if obj is func:
                    mod = modname
                    break
            except Exception:
                continue
        if not mod:
            # Slow path: full dict scan once for this function
            for modname, module in list(sys.modules.items()):
                if module is None or not modname or modname.startswith("pyscope"):
                    continue
                try:
                    d = getattr(module, "__dict__", None)
                    if not d:
                        continue
                    for k, v in d.items():
                        if v is func:
                            mod = modname
                            name = k
                            break
                    if mod:
                        break
                except Exception:
                    continue

    result = (mod or "", str(name))
    _C_FUNC_ORIGIN_CACHE[fid] = result
    # Bound cache size
    if len(_C_FUNC_ORIGIN_CACHE) > 50_000:
        _C_FUNC_ORIGIN_CACHE.clear()
    return result


def should_record_c_call(
    module: str,
    name: str,
    *,
    caller_is_user: bool,
    caller_is_interesting_lib: bool = False,
) -> bool:
    """Decide whether a Python→C call should become a span."""
    mod = module or ""
    fname = name or ""
    if fname in BORING_C_NAMES:
        return False
    if fname.startswith("__") and fname.endswith("__"):
        return False
    root = mod.split(".", 1)[0] if mod else ""
    if mod in BORING_C_MODULES or root in BORING_C_MODULES:
        return False
    if is_interesting_lib_module(mod):
        return True
    # Unknown extension called directly from user code: keep (OpenCV-resolved, custom .so)
    if caller_is_user and mod:
        return True
    if caller_is_user and not mod and fname and fname[0].islower():
        # Unresolved C name from user code — keep; often OpenCV before cache fills
        return True
    # From inside library Python: only keep interesting packages (handled above)
    if caller_is_interesting_lib and mod:
        return True
    return False


def c_span_label(module: str, name: str) -> str:
    if module and name:
        # Prefer short package root for readability: cv2.cvtColor, torch.mm
        root = module.split(".", 1)[0]
        if name.startswith(root + "."):
            return name
        return f"{root}.{name}"
    return name or "native"
