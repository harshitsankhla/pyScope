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

### Reading times under instrumentation

`detailed` and `library` hook **every call and return**, so the run takes longer than it
would unprofiled — often several times longer for call-heavy code. This is inherent to
instrumented profiling, not a defect, but it changes how you should read the numbers:

- **Relative cost is trustworthy.** If `process_image` is 70% of the run, that holds.
- **Absolute wall time is not.** "Total runtime" in an instrumented report includes
  pyScope's own cost. Use **fast** mode when you need real end-to-end timing.
- **Overhead is not spread evenly.** It lands per *call*, so a function called a million
  times looks worse relative to one slow call than it really is. When a hotspot has a
  huge call count, confirm it against a fast-mode run before optimizing.

Cheapest first when a profiled run is too slow: use `fast`, then `detailed` over `library`,
then the knobs below.

Optional:

| Variable | Effect |
|----------|--------|
| `PYSCOPE_NO_TIMELINE=1` | Skip chronological timeline data (~15% less overhead) |
| `PYSCOPE_TRACK_LOCALS=0` | Skip large-object discovery in locals; drops memory hotspots |
| `PYSCOPE_LIBRARY_PYTHON=1` | Also record third-party Python frames (noisier) |
| `PYSCOPE_TIMELINE_MIN_MS` | Duration floor for a timeline block (default `0.05`) |
| `PYSCOPE_TIMELINE_MIN_PER_SYMBOL` | Blocks kept per function even when below the floor (default `3`) |
| `PYSCOPE_TIMELINE_MAX` | Cap on recorded timeline spans (default `100000`) |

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
| **Timeline** | Execution over wall time; each block is one call; locals on user spans |
| **Graph** | Who calls whom; edges labeled `×N`; siblings ordered by first call when timeline data exists |

The timeline is **filtered, not complete**. Calls shorter than
`PYSCOPE_TIMELINE_MIN_MS` are not drawn, so a function called 1000 times may show
only a few blocks. Labels say so: `#7 of 1000 (3 shown)` means this is the 7th of
1000 invocations and 3 of them have blocks. The bar above the chart reports how
many calls were hidden.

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

## Tests

```bash
python3 -m unittest discover -s tests
```

---

## Report format

JSON reports include summary metrics, a shaped call **tree**, **hotspots**, optional **memory** data, **device** hints, and a **timeline** of spans (`schema_version` 1.4+). The UI loads any matching report file.

---

## License

TBD
