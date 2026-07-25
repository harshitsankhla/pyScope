# pyScope — Project Document

**Status:** Draft for MVP  
**Platforms:** macOS (primary development), Linux/Ubuntu (supported target)  
**First language target:** Python  

---

## 1. Purpose

pyScope is a utility for **profiling and execution analysis** of programs. It runs a target program, collects timing and resource data, and emits a structured **JSON** report for a web UI (and for CI/headless use).

**Primary goal of early versions:** help users find *real* costs — slow functions and large in-memory objects (e.g. a ~100 MB dict from loading a folder of HD images) — without drowning in noise from prints, logging, or other trivial calls.

---

## 2. Goals and non-goals

### Goals

- Run a Python program from a simple CLI and produce a versioned JSON report.
- Build a **nested call tree** (function spans with children).
- Report wall time (inclusive + exclusive where possible).
- Report process-level **peak RAM** and useful CPU-related signals.
- Support **fidelity modes** (fast vs detailed) with clear expectations documented for users.
- Filter or de-emphasize **low-value frames** (e.g. `print`, logging helpers) so signal stays high.
- Surface **large object / allocation hotspots** when in detailed mode (peak sizes, not every tiny allocation).
- Visualize results in a **web UI**: call-tree icicle, chronological timeline flame chart, detail panel, bottlenecks by criticality.
- Keep collector overhead reasonable; prefer honest approximation over fake precision.
- Stay portable across **macOS and Linux** (abstract OS metrics behind a small platform layer).

### Non-goals (for now)

- Perfect zero-overhead full instrumentation.
- Deep sizeof every Python object on every allocation in fast mode.
- Automatic true per-function GPU ownership without framework hooks (process-level GPU peaks only in early roadmap).
- Multi-language targets beyond Python in MVP.
- Distributed / multi-host tracing.
- Replacing specialized tools (e.g. full CUDA profilers, `perf` GUIs) for every use case.

---

## 3. Fidelity modes

Users choose cost vs detail. **README must document expected behavior for each mode** (see also root `README.md`).

| Mode | Intent | Typical overhead | What users should expect |
|------|--------|------------------|---------------------------|
| **Fast** (default) | Low overhead, actionable overview | Low–moderate | Sampled or light call tree; process peak RSS / CPU; hotspots by time; little or no per-object detail |
| **Detailed** | Deeper diagnosis of **app** code | Higher | Richer call tree for project files; selective memory / top large objects; C/library work folded into caller self time |
| **Library** | Attribute cost to library APIs | Highest | Project frames + Python→C extension entry points (OpenCV, torch, numpy, scipy, …) via `setprofile` `c_call`/`c_return`; no target-code changes. Optional `PYSCOPE_LIBRARY_PYTHON=1` for third-party Python frames |

### Shared rules (both modes)

- Prefer **signal over completeness**: skip or collapse trivial frames (prints, common logging paths) unless they dominate runtime.
- Label metrics clearly: **process-level** vs **per-span** so the UI never implies false precision.
- Report schema is versioned (`schema_version`) so the UI can evolve safely.

### Fast mode — expected outputs

- Nested or sampled function spans with durations.
- Total wall time; peak process RSS; basic CPU summary where available.
- Bottleneck ranking primarily by time.
- Objects / deep memory: **not required** (may be empty or omitted).

### Detailed mode — expected outputs

- Stronger call tree (instrumentation-oriented).
- Same process-level peaks, plus **memory hotspots**: top large objects or allocation sites by peak bytes (e.g. large dict/list/tensor-like structures).
- Still **capped** (top-N) — not a full heap dump.
- Noise filtering still applied so logs/prints do not dominate the tree.

---

## 4. Product behavior

### CLI (intended shape)

Pass-through invocation so script flags stay unambiguous:

```bash
pyscope run [--mode fast|detailed] -- python mycode.py --arg1 value1
# equivalent forms may be supported later
```

- pyScope flags come before `--`.
- Everything after `--` is the command to execute.

### JSON report (consumer contract)

Logical contents (exact field names fixed during MVP implementation):

- Metadata: tool version, schema version, mode, platform, command, exit code, timestamps.
- Summary: wall time, peak RSS, CPU summary, optional GPU peaks (later).
- Tree: list/tree of spans (`name`, location if known, `duration_ms`, `self_ms`, `children`, optional metrics).
- Hotspots: flat ranked list for the bottlenecks panel.
- Objects / memory (detailed): top-N by peak size with type/name hints when available.
- Optional: estimated self-overhead note.

### Noise policy

**Do not** treat as first-class bottlenecks by default:

- `print` / trivial I/O wrappers used only for logging-style output.
- Standard logging module call paths (and similar).

**Do** surface:

- User and library functions that consume meaningful time.
- Large retained structures (e.g. loading many HD images into a dict and keeping it alive).

Implementation may use allow/deny heuristics (module/name patterns) configurable later; MVP can ship a small default denylist.

### Memory story (aligned with product intent)

- **Process peak RSS:** always useful; both modes.
- **Large-object discovery (detailed):** aim to answer “what grew huge?” — e.g. a dict holding decoded images totaling ~100 MB — via peak size tracking / snapshots / top allocation lines, not full object graphs for every local variable.
- Growth over time: report **peak** size for tracked entities when size increases; avoid noisy per-tick spam in JSON.

### GPU (roadmap, not MVP-critical)

- Early: process-level NVIDIA util/mem when available (NVML), marked optional.
- Later: framework-aware attribution (e.g. PyTorch) and `device` fields with honest `cpu` / `gpu` / `mixed` / `unknown`.

---

## 5. Architecture and stack

```
pyscope CLI (C++)
  → launches target process
  → Python instrumentation / sampling hooks (Python + Python C API as needed)
  → OS metrics layer (macOS + Linux)
  → JSON writer
  → Web UI (static SPA) consumes JSON
```

| Layer | Technology | Notes |
|-------|------------|--------|
| CLI, process control, OS metrics | C++ | Peak RSS, CPU; platform abstraction for macOS/Linux |
| Python function / memory hooks | Python (+ C API if needed) | Injected at launch; mode selects depth |
| Report | Versioned JSON | Single contract for UI and tooling |
| Web UI | Static SPA (e.g. React/Svelte/Vue — chosen at UI milestone) | Flame/icicle + detail + bottlenecks |
| Tests | `test_scripts/` Python programs | Known patterns (slow fn, large dict, nested calls, noisy prints) |

**Portability:** develop and validate on macOS; keep OS-specific code isolated so Ubuntu/Linux builds cleanly (CI target once MVP stabilizes).

---

## 6. Web UI (scope)

### MVP UI (minimal viable visualization)

- Load a JSON report (file or local path).
- **Summary strip:** wall time, peak RSS, mode, command.
- **Execution view:** flamegraph or icicle (width ∝ time; color ∝ cost).
- **Detail panel:** click a span → times, % of parent, location, optional memory.
- **Bottlenecks:** ranked list by criticality; click jumps to span.

### Later UI

- Color modes (time vs memory).
- Memory timeline (RSS over wall clock).
- Compare two runs.
- GPU summary cards when data present.

---

## 7. Development scope by phase

### Phase 0 — Foundation (docs & repo)

- Project document (this file).
- README: product overview + **fidelity mode expectations**.
- Repo layout agreed; no feature scope creep into docs-only work.

### Phase 1 — MVP (collector + JSON)

**In scope**

- C++ CLI: `pyscope run [--mode …] -- <command…>`.
- Run Python targets on **macOS**; design for Linux portability.
- Fast mode: usable call tree or samples + durations + process peak RSS + summary.
- Detailed mode: richer tree + top-N memory/large-object signals.
- Default noise filtering for print/logging-style frames.
- Versioned JSON written to stdout and/or file (`--output`).
- `test_scripts/`: scripts for manual and automated validation (provided/iterated with product owner).
- Basic automated checks (build + run against test scripts where possible).

**Out of scope for MVP**

- Polished production web app (see Phase 2).
- GPU metrics.
- Multi-language targets.
- Configurable policy UI (hardcoded defaults OK).

**MVP success criteria**

1. Can profile agreed `test_scripts` end-to-end and emit valid JSON.
2. Nested or hierarchical timing is visible for nested Python calls.
3. A deliberately large in-memory structure (e.g. image-folder → large dict) appears as a **memory hotspot in detailed mode**.
4. Print/logging-heavy scripts do not bury real work in the top bottlenecks.
5. Fast mode completes with noticeably less overhead/detail than detailed mode (qualitative OK for MVP).
6. README accurately describes both modes.

### Phase 2 — Web UI MVP

- Static UI consuming Phase 1 JSON.
- Flame/icicle + detail + bottlenecks + summary.
- Works offline from a report file.

### Phase 3 — Hardening & Linux

- Ubuntu/Linux validation and packaging notes.
- Schema stability, better error messages, overhead notes in report.
- Expand denylist/allowlist; optional config file.

### Phase 4 — Deeper resources

- GPU peaks (NVML) when present.
- Optional framework hooks.
- Sampling vs instrumented tuning; compare runs.

### Phase 5 — Polish

- Packaging (install story on macOS/Linux).
- UI color modes, memory timeline, export.
- Broader Python versions / edge cases (threading, multiprocessing — as prioritized).

---

## 8. Roadmap (summary)

| Milestone | Deliverable | Platform focus |
|-----------|-------------|----------------|
| **M0** | Project doc + README modes | — |
| **M1** | MVP CLI + JSON + modes + noise filter + test_scripts validation | macOS first |
| **M2** | Web UI MVP (graph + bottlenecks) | macOS/Linux viewers |
| **M3** | Linux parity + packaging notes | Ubuntu + macOS |
| **M4** | GPU summary + deeper memory options | as available |
| **M5** | Polish, config, compare runs | both |

Exact dates are intentionally omitted; order is fixed unless product owner reprioritizes.

---

## 9. Validation strategy

- **`test_scripts/`** holds small Python programs with known behavior, for example:
  - Nested functions with predictable relative costs.
  - Large retained structure (simulate or load heavy data into a dict/list).
  - Noisy prints/logging around real work.
  - Simple baseline “almost empty” script for overhead sanity.
- Owner will supply concrete cases; maintainers add them under `test_scripts/` and use them as the acceptance suite for M1+.
- No implementation of production collector logic is validated without at least one script from this folder.

---

## 10. Risks and mitigations

| Risk | Mitigation |
|------|------------|
| Full object tracking too slow | Top-N + detailed mode only; process RSS always |
| Instrumentation skews timing | Prefer exclusive time + document mode; optional sampling path |
| Noise frames pollute tree | Default denylist; collapse short trivial spans |
| macOS-only APIs creep in | Platform interface; Linux build early after MVP |
| JSON schema churn breaks UI | `schema_version`; keep UI tolerant of unknown fields |

---

## 11. Immediate next steps

1. ~~Project document~~ (this file).
2. Align README with fidelity modes and product summary.
3. Owner shares test cases → add under `test_scripts/`.
4. Implement **M1 MVP** (CLI + collection + JSON) against those scripts.
5. Only after M1 acceptance → M2 UI.

---

## 12. Decisions log

| Decision | Choice |
|----------|--------|
| First target language | Python |
| Core systems language | C++ |
| Report format | JSON (versioned) |
| Visualization | Separate web UI consuming JSON |
| Modes | Fast (default) + Detailed |
| Dev OS | macOS; deploy target includes Ubuntu/Linux |
| Object memory | Peak / top-N in detailed; not full heap always |
| Trivial I/O frames | Filter/de-emphasize by default |
