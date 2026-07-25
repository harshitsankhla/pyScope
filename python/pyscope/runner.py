"""Bootstrap: run a target Python script/module under pyScope profiling."""

from __future__ import annotations

import argparse
import importlib.util
import os
import runpy
import sys
import time
import traceback
from typing import Any, Optional

from pyscope.profiler import DetailedProfiler, SamplingProfiler
from pyscope.report import build_report, read_native_metrics, write_report
from pyscope.project import default_project_root, parse_exclude_dirs


def _resource_peak_rss_bytes() -> Optional[int]:
    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF)
        rss = usage.ru_maxrss
        if sys.platform == "darwin":
            return int(rss)
        return int(rss) * 1024
    except Exception:
        return None


def _cpu_time_s() -> Optional[float]:
    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF)
        return float(usage.ru_utime + usage.ru_stime)
    except Exception:
        return None


def _device_info() -> dict:
    info: dict = {}
    torch = sys.modules.get("torch")
    if torch is None:
        return info
    try:
        info["torch"] = getattr(torch, "__version__", "unknown")
        backends = getattr(torch, "backends", None)
        mps = getattr(backends, "mps", None) if backends is not None else None
        info["mps_available"] = bool(mps is not None and mps.is_available())
        info["cuda_available"] = bool(torch.cuda.is_available())
    except Exception:
        pass
    return info


def _resolve_module_file(module: str) -> str:
    spec = importlib.util.find_spec(module)
    if spec is None:
        raise FileNotFoundError(f"module not found: {module}")
    if spec.origin and spec.origin not in ("built-in", "frozen"):
        return os.path.abspath(spec.origin)
    # package without origin — try __main__ submodule path
    if spec.submodule_search_locations:
        for loc in spec.submodule_search_locations:
            candidate = os.path.join(loc, "__main__.py")
            if os.path.isfile(candidate):
                return os.path.abspath(candidate)
    raise FileNotFoundError(f"could not resolve file for module: {module}")


def run_script(script: str, script_args: list[str]) -> tuple[int, dict[str, Any]]:
    sys.argv = [script] + script_args
    script_dir = os.path.dirname(os.path.abspath(script))
    if script_dir and script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    # Parent of package dir often needed for multi-module apps
    parent = os.path.dirname(script_dir)
    if parent and parent not in sys.path:
        sys.path.insert(0, parent)
    namespace: dict[str, Any] = {}
    try:
        namespace = runpy.run_path(script, run_name="__main__")
        return 0, namespace
    except SystemExit as e:
        code = e.code
        if code is None:
            return 0, namespace
        if isinstance(code, int):
            return code, namespace
        return 1, namespace
    except Exception:
        traceback.print_exc()
        return 1, namespace


def run_module(module: str, script_args: list[str]) -> tuple[int, dict[str, Any], str]:
    script_path = _resolve_module_file(module)
    # Put project-ish roots on path: cwd already usually present
    sys.argv = [script_path] + script_args
    try:
        runpy.run_module(module, run_name="__main__", alter_sys=True)
        return 0, {}, script_path
    except SystemExit as e:
        code = e.code
        if code is None:
            return 0, {}, script_path
        if isinstance(code, int):
            return code, {}, script_path
        return 1, {}, script_path
    except Exception:
        traceback.print_exc()
        return 1, {}, script_path


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pyscope-runner", description="pyScope Python runner")
    parser.add_argument(
        "--mode",
        choices=["fast", "detailed", "library"],
        default=os.environ.get("PYSCOPE_MODE", "fast"),
        help="fast=sampling; detailed=user code; library=user+third-party+C extensions",
    )
    parser.add_argument("--output", default=os.environ.get("PYSCOPE_OUTPUT", ""), help="Write JSON report to this path")
    parser.add_argument(
        "--metrics-file",
        default=os.environ.get("PYSCOPE_METRICS_FILE", ""),
        help="Native metrics JSON written by C++ monitor",
    )
    parser.add_argument(
        "--project-root",
        default=os.environ.get("PYSCOPE_PROJECT_ROOT", ""),
        help="Directory of application code (default: directory of entry script)",
    )
    parser.add_argument(
        "--exclude-dir",
        default=os.environ.get("PYSCOPE_EXCLUDE_DIR", ""),
        help="Comma-separated dirs under project root to treat as non-app (e.g. test_scripts,tests)",
    )
    parser.add_argument("--sample-interval-ms", type=float, default=5.0, help="Fast-mode sample interval")
    parser.add_argument("--module", default=os.environ.get("PYSCOPE_MODULE", ""), help="Run python -m MODULE")
    parser.add_argument("script", nargs="?", default="", help="Python script path (unless --module)")
    parser.add_argument("script_args", nargs=argparse.REMAINDER, help="Args for the script/module")
    args = parser.parse_args(argv)

    script_args = args.script_args
    if script_args and script_args[0] == "--":
        script_args = script_args[1:]

    module = (args.module or "").strip()
    script = (args.script or "").strip()
    if not module and not script:
        print("pyscope: provide a script path or --module", file=sys.stderr)
        return 2
    if module and script:
        print("pyscope: use either a script path or --module, not both", file=sys.stderr)
        return 2
    if script and not os.path.isfile(script):
        print(f"pyscope: script not found: {script}", file=sys.stderr)
        return 2

    mode = args.mode
    # Resolve paths early so the profiler can filter to project (user) code only
    if module:
        try:
            script_path = _resolve_module_file(module)
        except FileNotFoundError as e:
            print(f"pyscope: {e}", file=sys.stderr)
            return 2
        command = [sys.executable, "-m", module, *script_args]
    else:
        script_path = os.path.abspath(script)
        command = [sys.executable, script_path, *script_args]

    project_root = args.project_root.strip() or default_project_root(script_path)
    exclude_dirs = parse_exclude_dirs(args.exclude_dir)

    if mode in ("detailed", "library"):
        if os.environ.get("PYSCOPE_TRACEMALLOC") == "1":
            import tracemalloc

            tracemalloc.start(1)
        library_mode = mode == "library"
        # Library mode: project frames + Python→C extension entry points
        # (cv2/torch/numpy/…). Optional full third-party Python via env.
        include_lib_py = library_mode and os.environ.get("PYSCOPE_LIBRARY_PYTHON", "0") == "1"
        profiler: DetailedProfiler | SamplingProfiler = DetailedProfiler(
            project_root=project_root,
            script_path=script_path,
            exclude_dirs=exclude_dirs,
            # Always attribute to project Python frames; library mode adds C entry points.
            user_code_only=True,
            track_c_calls=library_mode,
            include_library_python=include_lib_py,
        )
    else:
        profiler = SamplingProfiler(interval_s=max(args.sample_interval_ms, 1.0) / 1000.0)

    t0 = time.perf_counter()
    profiler.start()
    if module:
        exit_code, target_ns, script_path = run_module(module, script_args)
    else:
        exit_code, target_ns = run_script(script_path, script_args)
    profiler.stop()
    wall = time.perf_counter() - t0

    memory_hotspots: list = []
    allocation_hotspots: list = []
    if mode in ("detailed", "library"):
        from pyscope.memory import (
            collect_large_objects,
            collect_tracemalloc_hotspots,
            scan_namespace_objects,
        )
        from pyscope.tree_shape import dedupe_memory_hotspots

        live = profiler.live_object_hotspots(top_n=15) if hasattr(profiler, "live_object_hotspots") else []
        ns_objs = scan_namespace_objects(target_ns, script_path=script_path)
        post = collect_large_objects(top_n=15)
        memory_hotspots = dedupe_memory_hotspots(list(post) + list(live) + list(ns_objs), top_n=15)
        import tracemalloc

        if tracemalloc.is_tracing():
            allocation_hotspots = collect_tracemalloc_hotspots(top_n=15)
            tracemalloc.stop()

    native = read_native_metrics(args.metrics_file or None)
    peak = native.get("peak_rss_bytes") or _resource_peak_rss_bytes()
    cpu = native.get("cpu_time_s")
    if cpu is None:
        cpu = _cpu_time_s()

    timeline_data = None
    if hasattr(profiler, "timeline") and profiler.timeline is not None:
        try:
            timeline_data = profiler.timeline.to_dict(
                mode=mode, wall_time_ms=wall * 1000.0
            )
        except Exception:
            timeline_data = None

    report = build_report(
        mode=mode,
        command=command,
        exit_code=exit_code,
        wall_time_s=wall,
        root=profiler.root,
        script_path=script_path,
        project_root=project_root,
        exclude_dirs=exclude_dirs,
        peak_rss_bytes=peak,
        cpu_time_s=cpu,
        memory_hotspots=memory_hotspots,
        allocation_hotspots=allocation_hotspots,
        device_info=_device_info(),
        native_metrics=native,
        timeline=timeline_data,
    )

    out_path = args.output or None
    text = write_report(report, out_path)
    if out_path:
        print(f"pyscope: report written to {out_path}", file=sys.stderr)
    else:
        print(text)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
