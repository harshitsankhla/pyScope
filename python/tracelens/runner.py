"""Bootstrap: run a target Python script under TraceLens profiling."""

from __future__ import annotations

import argparse
import os
import runpy
import sys
import time
import traceback
from typing import Any, Optional

from tracelens.profiler import DetailedProfiler, SamplingProfiler
from tracelens.report import build_report, read_native_metrics, write_report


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
    """Only report torch/accelerator info if torch is already loaded by the target."""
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


def run_target(script: str, script_args: list[str]) -> tuple[int, dict[str, Any]]:
    sys.argv = [script] + script_args
    script_dir = os.path.dirname(os.path.abspath(script))
    if script_dir and script_dir not in sys.path:
        sys.path.insert(0, script_dir)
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


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="tracelens-runner", description="TraceLens Python runner")
    parser.add_argument("--mode", choices=["fast", "detailed"], default=os.environ.get("TRACELENS_MODE", "fast"))
    parser.add_argument("--output", default=os.environ.get("TRACELENS_OUTPUT", ""), help="Write JSON report to this path")
    parser.add_argument(
        "--metrics-file",
        default=os.environ.get("TRACELENS_METRICS_FILE", ""),
        help="Native metrics JSON written by C++ monitor",
    )
    parser.add_argument("--sample-interval-ms", type=float, default=5.0, help="Fast-mode sample interval")
    parser.add_argument("script", help="Python script path")
    parser.add_argument("script_args", nargs=argparse.REMAINDER, help="Args for the script")
    args = parser.parse_args(argv)

    script_args = args.script_args
    if script_args and script_args[0] == "--":
        script_args = script_args[1:]

    if not os.path.isfile(args.script):
        print(f"tracelens: script not found: {args.script}", file=sys.stderr)
        return 2

    mode = args.mode
    if mode == "detailed":
        # tracemalloc is optional: tracking every allocation makes tight Python loops
        # extremely slow. Enable with TRACELENS_TRACEMALLOC=1 when needed.
        if os.environ.get("TRACELENS_TRACEMALLOC") == "1":
            import tracemalloc

            tracemalloc.start(1)
        profiler: DetailedProfiler | SamplingProfiler = DetailedProfiler()
    else:
        profiler = SamplingProfiler(interval_s=max(args.sample_interval_ms, 1.0) / 1000.0)

    command = [sys.executable, args.script, *script_args]
    t0 = time.perf_counter()
    profiler.start()
    exit_code, target_ns = run_target(args.script, script_args)
    profiler.stop()
    wall = time.perf_counter() - t0

    memory_hotspots: list = []
    allocation_hotspots: list = []
    if mode == "detailed":
        from tracelens.memory import (
            collect_large_objects,
            collect_tracemalloc_hotspots,
            scan_namespace_objects,
        )
        from tracelens.tree_shape import dedupe_memory_hotspots

        live = profiler.live_object_hotspots(top_n=15) if hasattr(profiler, "live_object_hotspots") else []
        ns_objs = scan_namespace_objects(target_ns, script_path=os.path.abspath(args.script))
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

    report = build_report(
        mode=mode,
        command=command,
        exit_code=exit_code,
        wall_time_s=wall,
        root=profiler.root,
        script_path=os.path.abspath(args.script),
        peak_rss_bytes=peak,
        cpu_time_s=cpu,
        memory_hotspots=memory_hotspots,
        allocation_hotspots=allocation_hotspots,
        device_info=_device_info(),
        native_metrics=native,
    )

    out_path = args.output or None
    text = write_report(report, out_path)
    if out_path:
        print(f"tracelens: report written to {out_path}", file=sys.stderr)
    else:
        print(text)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
