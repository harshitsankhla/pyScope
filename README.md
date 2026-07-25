# pyScope

**Profile Python programs. Find real bottlenecks. Explore results in the browser.**

<p align="center">
  <img src="docs/images/landing.png" alt="pyScope landing page — open a report, explore Resources, Timeline, and Graph" width="920" />
</p>

pyScope runs your script, records timing and memory signals, writes a **JSON** report, and opens it in a static web UI—call hierarchy, chronological timeline, and who-calls-whom graph.

| | |
|---|---|
| **Language** | Python |
| **Platforms** | macOS · Linux |
| **Dependencies** | None for the tool itself (C++17 + stdlib) |

---

## Quick start

```bash
# Build
cmake -S . -B build && cmake --build build

# Profile
./build/pyscope run --mode library --output report.json -- python3 myscript.py

# View
python3 -m http.server 8765
# → http://localhost:8765/web/  → Open report
```

Everything after `--` is the command you want to profile.

---

## Modes

| Mode | Best for | Overhead |
|------|----------|----------|
| **fast** (default) | Quick overview via stack sampling | Low |
| **detailed** | Full project call tree + memory hotspots | Higher |
| **library** | Same as detailed, plus **C-extension APIs** (OpenCV, NumPy, PyTorch, …) as children of your functions | Highest |

Library mode needs no changes to your code. Native work shows up as spans like `cv2.findChessboardCorners`.

Optional:

| Variable | Effect |
|----------|--------|
| `PYSCOPE_NO_TIMELINE=1` | Skip chronological timeline data |
| `PYSCOPE_LIBRARY_PYTHON=1` | Also record third-party Python frames (noisier) |

---

## CLI

```bash
./build/pyscope run [options] -- python3 script.py [args...]
./build/pyscope run [options] -- path/to/script.py
./build/pyscope run --project-root pkg -- python3 -m pkg.main
```

| Flag | Description |
|------|-------------|
| `--mode fast\|detailed\|library` | How deep to profile (default: `fast`) |
| `--output PATH` | Write JSON report to `PATH` |
| `--python PATH` | Interpreter when the target is a bare `.py` file |
| `--project-root PATH` | Your app code root (default: directory of the entry script) |
| `--exclude-dir LIST` | Comma-separated dirs under the root to ignore as app code |

The binary looks for `python/pyscope` next to itself, or uses `PYSCOPE_PYTHONPATH`.

---

## Web UI

Serve the repo (or copy `web/` + your report) and open the viewer:

```bash
python3 -m http.server 8765   # from repo root
# http://localhost:8765/web/
```

### Views

| Tab | What you see |
|-----|----------------|
| **Resources** | **Time slices** (hierarchical cost), details, bottlenecks, memory hotspots |
| **Timeline** | Execution over wall time; each block is one call (`#k/N`); locals on user spans |
| **Graph** | Who calls whom; edges labeled `×N`; siblings ordered by first call when timeline data exists |

### Metrics (summary)

| Metric | Meaning |
|--------|---------|
| **Total runtime** | Wall-clock duration of the run |
| **Peak memory** | Process peak RSS (whole process, not one variable) |
| **CPU used** | Process CPU time (can exceed wall time if multi-threaded) |
| **Self time** | Time in a function **excluding** callees |
| **Total time** | Time **including** nested calls |

---

## Multi-file projects

Frames under **project root** count as your code. Default root is the entry script’s directory.

```bash
# App package
./build/pyscope run --mode detailed --output app.json -- python3 app/main.py

# Wider root, exclude harness folders
./build/pyscope run --project-root . --exclude-dir tests,.venv -- \
  python3 app/main.py
```

Only **executed** code appears. See `test_scripts/multiapp/` for a small multi-module example.

---

## Examples

Sample scripts live in `test_scripts/` (optional third-party deps in `test_scripts/requirements.txt`):

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r test_scripts/requirements.txt

./build/pyscope run --mode fast --output reports/demo.json -- \
  .venv/bin/python test_scripts/test0_simple.py
```

| Script | Focus |
|--------|--------|
| `test0_simple.py` | Minimal demo (no third-party deps) |
| `rsa_crypto.py` | CPU-heavy nested work |
| `video_frames_memory.py` | Large retained structures |
| `torch_mnist_train.py` | Training loop / MPS when available |
| `multiapp/` | Multi-module layout |

---

## Report format

JSON reports include summary metrics, a shaped call **tree**, **hotspots**, optional **memory** data, **device** hints, and a **timeline** of spans (`schema_version` 1.4+). The UI loads any matching report file.

---

## License

TBD
