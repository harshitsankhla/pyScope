/* TraceLens report viewer — schema 1.0 */

const state = {
  report: null,
  root: null,
  focus: null,
  stack: [],
  selectedId: null,
  colorMode: "self",
  idMap: new Map(),
};

const $ = (id) => document.getElementById(id);

function fmtMs(ms) {
  if (ms == null || Number.isNaN(ms)) return "—";
  if (ms < 1) return `${ms.toFixed(3)} ms`;
  if (ms < 1000) return `${ms.toFixed(1)} ms`;
  return `${(ms / 1000).toFixed(2)} s`;
}

function fmtBytes(n) {
  if (n == null || n === 0) return "—";
  const u = ["B", "KiB", "MiB", "GiB", "TiB"];
  let i = 0;
  let v = Number(n);
  while (v >= 1024 && i < u.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${u[i]}`;
}

function heatColor(t, mode) {
  // t in [0,1]
  const x = Math.max(0, Math.min(1, t));
  // cool blue -> cyan -> yellow -> red
  const stops = [
    [48, 92, 180],
    [61, 214, 140],
    [240, 180, 41],
    [255, 123, 114],
  ];
  const pos = x * (stops.length - 1);
  const i = Math.floor(pos);
  const f = pos - i;
  const a = stops[i];
  const b = stops[Math.min(i + 1, stops.length - 1)];
  const r = Math.round(a[0] + (b[0] - a[0]) * f);
  const g = Math.round(a[1] + (b[1] - a[1]) * f);
  const bl = Math.round(a[2] + (b[2] - a[2]) * f);
  return `rgb(${r},${g},${bl})`;
}

function annotateTree(node, parentId = null, path = []) {
  const id = (path.concat(node.name || "node")).join("/") + "#" + Math.random().toString(36).slice(2, 7);
  node._id = id;
  node._parentId = parentId;
  node._path = path.concat(node.name || "");
  state.idMap.set(id, node);
  const children = node.children || [];
  let childTotal = 0;
  children.forEach((c) => {
    annotateTree(c, id, node._path);
    childTotal += c.duration_ms || 0;
  });
  node._childTotal = childTotal;
  return node;
}

function maxMetric(node, mode) {
  let m = metricOf(node, mode);
  for (const c of node.children || []) {
    m = Math.max(m, maxMetric(c, mode));
  }
  return m || 1;
}

function metricOf(node, mode) {
  if (mode === "total") return node.duration_ms || 0;
  if (mode === "memory") return node._memBytes || 0;
  return node.self_ms || 0;
}

function attachMemoryHints(report) {
  // Best-effort: map memory hotspots to function names on nodes
  const byFn = new Map();
  for (const m of report.memory_hotspots || []) {
    const fn = m.function;
    if (!fn) continue;
    byFn.set(fn, (byFn.get(fn) || 0) + (m.peak_bytes || 0));
  }
  function walk(n) {
    n._memBytes = byFn.get(n.name) || 0;
    (n.children || []).forEach(walk);
  }
  walk(report.tree);
}

function loadReport(report) {
  state.idMap = new Map();
  state.report = report;
  state.root = annotateTree(structuredClone(report.tree || { name: "<root>", children: [] }));
  attachMemoryHints({ ...report, tree: state.root });
  state.focus = state.root;
  state.stack = [state.root];
  state.selectedId = null;
  $("emptyState").classList.add("hidden");
  $("app").classList.remove("hidden");
  renderAll();
}

function renderAll() {
  renderSummary();
  renderIcicle();
  renderHotspots();
  renderMemory();
  renderDetail(state.selectedId ? state.idMap.get(state.selectedId) : null);
}

function renderSummary() {
  const r = state.report;
  const s = r.summary || {};
  const cmd = (r.command || []).join(" ");
  const cards = [
    { label: "Wall time", value: fmtMs(s.wall_time_ms) },
    { label: "Peak RSS", value: fmtBytes(s.peak_rss_bytes), sub: "process-level" },
    { label: "CPU time", value: fmtMs(s.cpu_time_ms), sub: "process-level" },
    { label: "Mode", value: r.mode || "—", sub: `schema ${r.schema_version || "?"}` },
    { label: "Exit", value: String(r.exit_code ?? "—") },
    {
      label: "Device",
      value: r.device_info?.mps_available
        ? "MPS available"
        : r.device_info?.cuda_available
          ? "CUDA available"
          : "CPU",
      sub: r.device_info?.torch ? `torch ${r.device_info.torch}` : "",
    },
  ];
  $("summary").innerHTML =
    cards
      .map(
        (c) => `<div class="stat"><div class="label">${c.label}</div><div class="value">${c.value}</div>${
          c.sub ? `<div class="sub">${c.sub}</div>` : ""
        }</div>`
      )
      .join("") +
    `<div class="stat" style="grid-column: 1 / -1"><div class="label">Command</div><div class="sub">${escapeHtml(
      cmd
    )}</div></div>`;
}

function escapeHtml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function visibleChildren(node) {
  const kids = (node.children || []).slice().sort((a, b) => (b.duration_ms || 0) - (a.duration_ms || 0));
  return kids;
}

function renderIcicle() {
  const host = $("icicle");
  const focus = state.focus || state.root;
  const mode = state.colorMode;
  const maxM = maxMetric(focus, mode === "memory" ? "self" : mode) || 1;
  const width = Math.max(host.clientWidth - 16, 640);
  const rowH = 28;
  const maxDepth = 12;

  const rects = [];
  function layout(node, depth, x, w) {
    if (depth > maxDepth || w < 1) return;
    const m = metricOf(node, mode === "memory" ? "self" : mode);
    const t = mode === "memory" ? (node._memBytes || 0) / (maxMetric(focus, "memory") || 1) : m / maxM;
    rects.push({ node, depth, x, w, t: Math.max(0.05, t) });
    const kids = visibleChildren(node);
    const total = kids.reduce((a, c) => a + (c.duration_ms || 0), 0) || 1;
    let cx = x;
    for (const child of kids) {
      const cw = w * ((child.duration_ms || 0) / total);
      if (cw < 2) continue;
      layout(child, depth + 1, cx, cw);
      cx += cw;
    }
  }
  layout(focus, 0, 0, width);
  const height = (Math.max(...rects.map((r) => r.depth), 0) + 1) * rowH + 8;

  const svg = [
    `<svg viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img">`,
  ];
  for (const r of rects) {
    const y = r.depth * rowH + 4;
    const fill = heatColor(r.t);
    const label = (r.node.name || "").slice(0, Math.max(4, Math.floor(r.w / 7)));
    const active = r.node._id === state.selectedId ? 'stroke="#fff" stroke-width="2"' : 'stroke="rgba(0,0,0,0.35)" stroke-width="1"';
    svg.push(
      `<g class="span" data-id="${r.node._id}" style="cursor:pointer">
        <title>${escapeHtml(r.node.name)} — self ${fmtMs(r.node.self_ms)} / total ${fmtMs(r.node.duration_ms)}</title>
        <rect x="${r.x.toFixed(2)}" y="${y}" width="${Math.max(r.w - 1, 1).toFixed(2)}" height="${rowH - 2}" rx="5" fill="${fill}" ${active}></rect>
        ${r.w > 36 ? `<text x="${(r.x + 6).toFixed(2)}" y="${y + 18}" fill="#0b1020" font-size="11" font-weight="700">${escapeHtml(label)}</text>` : ""}
      </g>`
    );
  }
  svg.push("</svg>");
  host.innerHTML = svg.join("");

  host.querySelectorAll("g.span").forEach((g) => {
    g.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = g.getAttribute("data-id");
      const node = state.idMap.get(id);
      state.selectedId = id;
      // zoom into node if it has children and not root focus already
      if (node && (node.children || []).length && node !== state.focus) {
        state.focus = node;
        state.stack.push(node);
      }
      renderIcicle();
      renderDetail(node);
      highlightHotspot(node);
    });
  });

  // breadcrumb
  const bc = $("breadcrumb");
  bc.innerHTML = state.stack
    .map((n, i) => `<button type="button" data-idx="${i}">${escapeHtml(n.name || "root")}</button>`)
    .join('<span style="opacity:.4"> / </span>');
  bc.querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.getAttribute("data-idx"));
      state.stack = state.stack.slice(0, idx + 1);
      state.focus = state.stack[state.stack.length - 1];
      renderIcicle();
    });
  });
}

function renderDetail(node) {
  const el = $("detail");
  if (!node) {
    el.className = "detail muted";
    el.textContent = "Select a span in the graph.";
    return;
  }
  el.className = "detail";
  const totalWall = state.report?.summary?.wall_time_ms || node.duration_ms || 1;
  const pct = (((node.duration_ms || 0) / totalWall) * 100).toFixed(1);
  el.innerHTML = `
    <div style="margin-bottom:0.5rem"><span class="pill">${escapeHtml(node.name || "")}</span></div>
    <dl>
      <dt>Module</dt><dd>${escapeHtml(node.module || "—")}</dd>
      <dt>File</dt><dd>${escapeHtml(node.filename || "—")}${node.lineno ? ":" + node.lineno : ""}</dd>
      <dt>Calls</dt><dd>${node.calls ?? "—"}</dd>
      <dt>Total time</dt><dd>${fmtMs(node.duration_ms)} (${pct}% of wall)</dd>
      <dt>Self time</dt><dd>${fmtMs(node.self_ms)}</dd>
      <dt>Children</dt><dd>${(node.children || []).length}</dd>
    </dl>
    <div class="bar" title="Self vs total"><span style="width:${Math.min(100, ((node.self_ms || 0) / (node.duration_ms || 1)) * 100)}%"></span></div>
  `;
}

function renderHotspots() {
  const list = $("hotspots");
  const rows = state.report.hotspots || [];
  if (!rows.length) {
    list.innerHTML = `<div class="detail muted">No hotspots in this report.</div>`;
    return;
  }
  list.innerHTML = rows
    .map(
      (h, i) => `<div class="row" data-name="${escapeHtml(h.name)}" data-idx="${i}">
        <div class="rank">${h.rank ?? i + 1}</div>
        <div><div class="name">${escapeHtml(h.name)}</div><div class="meta">${escapeHtml(h.module || h.filename || "")}</div></div>
        <div class="metric">${fmtMs(h.self_ms)}<div class="meta">self</div></div>
      </div>`
    )
    .join("");
  list.querySelectorAll(".row").forEach((row) => {
    row.addEventListener("click", () => {
      const name = row.getAttribute("data-name");
      const node = findNodeByName(state.root, name);
      if (node) {
        state.selectedId = node._id;
        renderDetail(node);
        renderIcicle();
      }
      list.querySelectorAll(".row").forEach((r) => r.classList.remove("active"));
      row.classList.add("active");
    });
  });
}

function highlightHotspot(node) {
  if (!node) return;
  $("hotspots").querySelectorAll(".row").forEach((r) => {
    r.classList.toggle("active", r.getAttribute("data-name") === node.name);
  });
}

function findNodeByName(node, name) {
  if (node.name === name) return node;
  for (const c of node.children || []) {
    const f = findNodeByName(c, name);
    if (f) return f;
  }
  return null;
}

function renderMemory() {
  const list = $("memory");
  const rows = state.report.memory_hotspots || [];
  if (!rows.length) {
    list.innerHTML = `<div class="detail muted">${
      state.report.mode === "fast"
        ? "Fast mode omits per-object memory detail."
        : "No memory hotspots recorded."
    }</div>`;
    return;
  }
  list.innerHTML = rows
    .map(
      (m, i) => `<div class="row">
        <div class="rank">${i + 1}</div>
        <div><div class="name">${escapeHtml(m.name_hint || m.type || "object")}</div>
        <div class="meta">${escapeHtml(m.function || "")} ${escapeHtml(m.source || "")}</div></div>
        <div class="metric">${fmtBytes(m.peak_bytes)}</div>
      </div>`
    )
    .join("");
}

// Events
$("fileInput").addEventListener("change", async (e) => {
  const file = e.target.files?.[0];
  if (!file) return;
  const text = await file.text();
  loadReport(JSON.parse(text));
});

$("colorMode").addEventListener("change", (e) => {
  state.colorMode = e.target.value;
  renderIcicle();
});

$("zoomOutBtn").addEventListener("click", () => {
  if (state.stack.length > 1) {
    state.stack.pop();
    state.focus = state.stack[state.stack.length - 1];
    renderIcicle();
  }
});

// Optional sample loader when served from repo root / web with ../reports
async function initSamples() {
  const select = $("sampleSelect");
  const candidates = [
    "rsa_fast.json",
    "rsa_detailed.json",
    "video_fast.json",
    "video_detailed.json",
    "mnist_fast.json",
  ];
  const found = [];
  for (const name of candidates) {
    try {
      const res = await fetch(`../reports/${name}`, { method: "HEAD" });
      if (res.ok) found.push(name);
    } catch (_) {
      /* ignore */
    }
  }
  // Also try /reports from web server cwd variants
  if (!found.length) {
    for (const name of candidates) {
      try {
        const res = await fetch(`/reports/${name}`, { method: "HEAD" });
        if (res.ok) found.push(name);
      } catch (_) {}
    }
  }
  for (const name of found) {
    const opt = document.createElement("option");
    opt.value = name;
    opt.textContent = name;
    select.appendChild(opt);
  }
  select.addEventListener("change", async () => {
    const name = select.value;
    if (!name) return;
    const urls = [`../reports/${name}`, `/reports/${name}`, `reports/${name}`];
    for (const url of urls) {
      try {
        const res = await fetch(url);
        if (res.ok) {
          loadReport(await res.json());
          return;
        }
      } catch (_) {}
    }
    alert("Could not load sample: " + name);
  });
}

initSamples();
