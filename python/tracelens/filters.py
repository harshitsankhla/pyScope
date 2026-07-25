"""Noise filtering for low-value frames (print, logging, etc.)."""

from __future__ import annotations

import os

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
    "tracelens",
    "importlib",
    "zipimport",
    "_frozen_importlib",
    "_frozen_importlib_external",
    "pkgutil",
    "runpy",
    "asyncio.events",
    "inspect",
)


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
