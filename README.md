# pyScope

Utility for easy **profiling and execution analysis** of programs.

Run a program, collect timing and resource signals, emit a **JSON** report, and inspect results in a web UI (execution graph + bottlenecks).

**Primary target (MVP):** Python · **Developed on:** macOS · **Also targets:** Linux/Ubuntu  

Scope and roadmap: **[docs/PROJECT.md](docs/PROJECT.md)**

---

## Fidelity modes

| Mode | Default | What to expect |
|------|---------|----------------|
| **Fast** | Yes | Lower overhead (stack sampling). Timings, process peak RAM/CPU, bottlenecks by time. Little or no per-object memory detail. |
| **Detailed** | No | Higher overhead (call instrumentation). Richer call tree of **your project code** plus **top memory hotspots**. C/OpenCV/torch work is folded into the calling function’s **self time**. |
| **Library** | No | Highest overhead. Project call tree plus **C-extension entry points** called from your functions (e.g. `cv2.findChessboardCorners`, `torch.mm`, `numpy.dot`) — no target-code changes. Optional full third-party Python frames via `PYSCOPE_LIBRARY_PYTHON=1`. |

### All modes

- Focus on **real costs**: slow work and large retained data (e.g. a large dict of video frames).
- **De-emphasize noise** such as `print` and common logging/import plumbing so they do not dominate the report.
- Metrics are labeled honestly (**process-level** vs **per-function**).
- **Library mode** uses `sys.setprofile` (including `c_call` / `c_return`) so it is slower than detailed; use it when you need to split time inside helpers that call OpenCV, PyTorch, SciPy, NumPy, etc.

---

## Build (CLI)

```bash
cmake -S . -B build
cmake --build build
```

Binary: `build/pyscope`  
Python agent: `python/pyscope` (discovered next to the binary or via `PYSCOPE_PYTHONPATH`)

The pyScope application itself has **no pip dependencies** (stdlib + C++17).

---

## Usage

```bash
# Fast mode (default)
./build/pyscope run --output reports/out.json -- python3 myscript.py --flag value

# Detailed mode (project code only)
./build/pyscope run --mode detailed --output reports/out.json -- python3 myscript.py

# Library mode (project + third-party Python + C-extension APIs)
./build/pyscope run --mode library --output reports/out.json -- python3 myscript.py
```

Everything after `--` is the command to run. MVP supports **Python scripts** only:

```bash
pyscope run [options] -- python3 script.py [script args...]
# or
pyscope run [options] -- path/to/script.py [args...]
```

### Options

| Flag | Description |
|------|-------------|
| `--mode fast\|detailed\|library` | Fidelity mode (default `fast`). Use `library` to attribute time to OpenCV/torch/numpy/… entry points |
| `--output PATH` | Write JSON report to PATH |
| `--python PATH` | Interpreter when the command is a bare `.py` file (default `python3`) |
| `--project-root PATH` | Directory treated as **your application code** (default: folder of the entry script) |
| `--exclude-dir LIST` | Comma-separated subdirs of project root that are **not** app code (e.g. `tests,test_scripts`) |

---

## Web UI

Static viewer in `web/`:

```bash
# from repo root (so sample reports resolve)
python3 -m http.server 8765
# open http://localhost:8765/web/
```

Open a report JSON via **Open report**, or pick a file from `reports/` when served from the repo.

### Dashboard metrics

| Label | Meaning |
|-------|---------|
| **Total runtime** | Real wall-clock time from start to end of the profiled run |
| **Peak memory** | Highest process memory (RSS) observed by the OS for the whole process — not a single variable |
| **CPU used** | CPU time spent by the process (can differ from total runtime if the program waited on I/O/GPU) |
| **Profile mode** | `fast` (lighter sampling) or `detailed` (richer tree + memory objects) |
| **Exit status** | Process exit code (`0` usually means success) |
| **Device** | Accelerators detected in the run when a framework like PyTorch was loaded (e.g. MPS/CUDA); otherwise empty/CPU |
| **Total time** (details) | Time in a function **including** nested calls |
| **Self time** (details) | Time in a function **excluding** nested calls |
| **Bottlenecks** | Functions ranked mainly by self time (your script first when possible) |
| **Memory hotspots** | Largest retained objects (detailed mode), with function and file:line when known |

The execution graph is a **call hierarchy** (who called whom): wider = more time including callees; top rows are your script; click to go deeper. It is **not** left-to-right execution order.

---


---

## Multi-module / project code

pyScope marks frames as **your code** when their source file lives under the **project root**.

| Situation | How pyScope treats it |
|-----------|-------------------------|
| Default | Project root = **directory of the entry script** |
| OOP modules imported from that folder (or subfolders) | **Your code** — show up as first-class blocks (e.g. `worker.heavy`) |
| Third-party / stdlib | **Library code** (folded; optional to show) |
| Loose scripts in another folder (e.g. repo-level `test_scripts/`) | **Not** under default project root when you profile `app/main.py` — ignored as app code |
| You point root at the whole repo | Use `--exclude-dir test_scripts,tests,venv` so harness folders are not treated as the product |

**Important:** only **executed** code appears in the graph. Files that sit under the project root but are never imported/run never show up. Classification only affects frames that actually run.

Examples:

```bash
# App layout: app/main.py imports app/worker.py, app/data_mod.py
./build/pyscope run --mode detailed --output reports/app.json -- \
  python3 app/main.py

# Explicit root + exclude harness dirs when root is wider
./build/pyscope run --project-root . --exclude-dir test_scripts,tests,.venv -- \
  python3 app/main.py

# Module form
./build/pyscope run --project-root path/to/pkg -- python3 -m pkg.main
```

Multi-module sample: `test_scripts/multiapp/` (`main.py`, `worker.py`, `data_mod.py`).

## Test scripts

Sample workloads live in `test_scripts/` (separate deps from the app):

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r test_scripts/requirements.txt

./build/pyscope run --mode fast --output reports/rsa_fast.json -- \
  .venv/bin/python test_scripts/rsa_crypto.py --rounds 1 --messages 40

./build/pyscope run --mode detailed --output reports/video_detailed.json -- \
  .venv/bin/python test_scripts/video_frames_memory.py --max-frames 80

./build/pyscope run --mode detailed --output reports/mnist_detailed.json -- \
  .venv/bin/python test_scripts/torch_mnist_train.py --max-batches 30
```

| Script | Validates |
|--------|-----------|
| `test0_simple.py` | Minimal demo: 2 functions, ~5s CPU, large list (no third-party deps) |
| `rsa_crypto.py` | CPU-heavy nested crypto work |
| `video_frames_memory.py` | Large in-memory frame dict (~MiB × frames) |
| `torch_mnist_train.py` | Small training loop; **MPS** on Apple Silicon when available |

Video default path: `/Users/harshit/Scratch/trackerEvaluation/testvideos/test1.mp4` (override with `--video`).

---

## JSON report (schema 1.0)

Top-level fields include: `pyscope_version`, `schema_version`, `mode`, `platform`, `command`, `exit_code`, `summary` (wall/peak RSS/CPU), `tree`, `hotspots`, `memory_hotspots`, `allocation_hotspots`, `device_info`.

---

## Status

- **M1 MVP collector + JSON:** implemented  
- **M2 Web UI:** basic static viewer in `web/`  
- **M3+** Linux packaging, GPU metrics, polish — see project doc  

---

## License

TBD
