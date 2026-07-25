/* pyScope report viewer — schema 1.1 (script-first) */

const state = {
  report: null,
  root: null,
  focus: null,
  stack: [],
  selectedId: null,
  colorMode: "total",
  showLibrary: false,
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

function heatColor(t) {
  const x = Math.max(0, Math.min(1, t));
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

function nodeLabel(node) {
  return node.label || node.name || "—";
}

/** Short origin tag: cv2, numpy, utils, calibrate — not "yours"/"native". */
function originOf(item) {
  if (!item) return "";
  if (item.origin) return String(item.origin);
  const fn = item.filename || "";
  if (String(fn).startsWith("<extension")) {
    if (item.module) return String(item.module).split(".")[0];
    const n = item.label || item.name || "";
    if (n.includes(".")) return n.split(".")[0];
    return "ext";
  }
  if (item.module && !item.is_user_code) {
    return String(item.module).split(".")[0];
  }
  if (fn && !String(fn).startsWith("<")) {
    const base = String(fn).split(/[/\\]/).pop() || "";
    return base.replace(/\.[^.]+$/, "") || "";
  }
  const n = item.label || item.name || "";
  if (n.includes(".")) return n.split(".")[0];
  return item.is_user_code ? "app" : "lib";
}

function originTagHtml(item) {
  const o = originOf(item);
  if (!o || o === "Library code") return "";
  const cls = item.is_user_code
    ? "origin-tag origin-app"
    : item.kind === "extension"
      ? "origin-tag origin-ext"
      : "origin-tag origin-lib";
  return `<span class="${cls}">${escapeHtml(o)}</span>`;
}

function annotateTree(node, parentId = null, path = [], parentNode = null) {
  const id =
    (path.concat(nodeLabel(node))).join("/") + "#" + Math.random().toString(36).slice(2, 7);
  node._id = id;
  node._parentId = parentId;
  node._parent = parentNode;
  node._path = path.concat(nodeLabel(node));
  state.idMap.set(id, node);
  (node.children || []).forEach((c) => annotateTree(c, id, node._path, node));
  return node;
}

function metricOf(node, mode) {
  if (mode === "total") return node.duration_ms || 0;
  if (mode === "memory") return node._memBytes || 0;
  return node.self_ms || 0;
}

function maxMetric(node, mode) {
  let m = metricOf(node, mode);
  for (const c of visibleChildren(node)) {
    m = Math.max(m, maxMetric(c, mode));
  }
  return m || 1;
}

function attachMemoryHints(report) {
  const byFn = new Map();
  for (const m of report.memory_hotspots || []) {
    const fn = m.function;
    if (!fn) continue;
    byFn.set(fn, Math.max(byFn.get(fn) || 0, m.peak_bytes || 0));
  }
  function walk(n) {
    const key = n.name;
    n._memBytes = byFn.get(key) || byFn.get(nodeLabel(n)) || 0;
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
  state.selectedId = state.root._id;
  // Library mode reports should show extension/library children by default
  const showLib =
    report.ui_hints?.show_library_default === true || report.mode === "library";
  state.showLibrary = showLib;
  const libToggle = $("showLibrary");
  if (libToggle) libToggle.checked = showLib;
  $("emptyState").classList.add("hidden");
  $("app").classList.remove("hidden");
  const note = report.ui_hints?.graph_note;
  if (note) $("graphHint").textContent = note;
  renderAll();
}

function renderAll() {
  renderSummary();
  renderIcicle();
  renderHotspots();
  renderMemory();
  renderDetail(state.selectedId ? state.idMap.get(state.selectedId) : state.root);
}

function renderSummary() {
  const r = state.report;
  const s = r.summary || {};
  const labels = r.ui_hints?.labels || {};
  const cmd = (r.command || []).join(" ");
  const cards = [
    {
      label: labels.wall_time_ms || "Total runtime",
      value: fmtMs(s.wall_time_ms),
    },
    {
      label: labels.peak_rss_bytes || "Peak memory",
      value: fmtBytes(s.peak_rss_bytes),
    },
    {
      label: labels.cpu_time_ms || "CPU used",
      value: fmtMs(s.cpu_time_ms),
    },
    {
      label: labels.mode || "Profile mode",
      value: r.mode || "—",
    },
    {
      label: labels.exit_code || "Exit status",
      value: String(r.exit_code ?? "—"),
    },
    {
      label: "Device",
      value: r.device_info?.mps_available
        ? "MPS available"
        : r.device_info?.cuda_available
          ? "CUDA available"
          : Object.keys(r.device_info || {}).length
            ? "CPU"
            : "—",
    },
  ];
  $("summary").innerHTML =
    cards
      .map(
        (c) =>
          `<div class="stat"><div class="label">${c.label}</div><div class="value">${c.value}</div></div>`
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
  let kids = (node.children || []).slice();
  if (!state.showLibrary) {
    kids = kids.filter((c) => {
      if (c.kind === "library_bucket" || c.name === "Library code") return false;
      if (c.kind === "extension") return false;
      if (c.is_user_code === false && (c.kind === "library" || c.kind === "extension"))
        return false;
      return true;
    });
  }
  kids.sort((a, b) => (b.duration_ms || 0) - (a.duration_ms || 0));
  return kids;
}

function renderIcicle() {
  const host = $("icicle");
  const focus = state.focus || state.root;
  const mode = state.colorMode;
  const maxM = maxMetric(focus, mode === "memory" ? "memory" : mode) || 1;
  const width = Math.max(host.clientWidth - 16, 640);
  const rowH = 30;
  const maxDepth = 14;

  const rects = [];
  function layout(node, depth, x, w) {
    if (depth > maxDepth || w < 1) return;
    const m = metricOf(node, mode === "memory" ? "memory" : mode);
    const t =
      mode === "memory"
        ? (node._memBytes || 0) / (maxMetric(focus, "memory") || 1)
        : m / maxM;
    rects.push({ node, depth, x, w, t: Math.max(0.08, Math.min(1, t || 0.08)) });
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

  const svg = [`<svg viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img">`];
  for (const r of rects) {
    const y = r.depth * rowH + 4;
    const fill = heatColor(r.t);
    const label = nodeLabel(r.node).slice(0, Math.max(4, Math.floor(r.w / 7)));
    const active =
      r.node._id === state.selectedId
        ? 'stroke="#fff" stroke-width="2"'
        : 'stroke="rgba(0,0,0,0.35)" stroke-width="1"';
    const title = `${nodeLabel(r.node)} — self ${fmtMs(r.node.self_ms)} / total ${fmtMs(r.node.duration_ms)}`;
    svg.push(
      `<g class="span" data-id="${r.node._id}" style="cursor:pointer">
        <title>${escapeHtml(title)}</title>
        <rect x="${r.x.toFixed(2)}" y="${y}" width="${Math.max(r.w - 1, 1).toFixed(2)}" height="${rowH - 3}" rx="5" fill="${fill}" ${active}></rect>
        ${
          r.w > 40
            ? `<text x="${(r.x + 6).toFixed(2)}" y="${y + 19}" fill="#0b1020" font-size="11" font-weight="700">${escapeHtml(
                label
              )}</text>`
            : ""
        }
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
      if (node && visibleChildren(node).length && node !== state.focus) {
        state.focus = node;
        state.stack.push(node);
      }
      renderIcicle();
      renderDetail(node);
      highlightHotspot(node);
    });
  });

  const bc = $("breadcrumb");
  bc.innerHTML = state.stack
    .map((n, i) => `<button type="button" data-idx="${i}">${escapeHtml(nodeLabel(n))}</button>`)
    .join('<span style="opacity:.4"> → </span>');
  bc.querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.getAttribute("data-idx"));
      state.stack = state.stack.slice(0, idx + 1);
      state.focus = state.stack[state.stack.length - 1];
      state.selectedId = state.focus._id;
      renderIcicle();
      renderDetail(state.focus);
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
  const parent = node._parent;
  const kids = visibleChildren(node);
  const originTag = originTagHtml(node);

  const childLinks = kids
    .slice(0, 12)
    .map(
      (c) =>
        `<li><button type="button" data-id="${c._id}">${escapeHtml(nodeLabel(c))}</button> · ${fmtMs(
          c.duration_ms
        )}</li>`
    )
    .join("");

  const fileDisplay =
    node.filename && String(node.filename).startsWith("<extension")
      ? originOf(node) || "extension"
      : node.filename || "—";

  el.innerHTML = `
    <div style="margin-bottom:0.5rem">
      <span class="pill">${escapeHtml(nodeLabel(node))}</span>${originTag}
    </div>
    <dl>
      <dt>Called from</dt>
      <dd>${
        parent
          ? `<button type="button" class="linkish" data-id="${parent._id}" style="background:none;border:none;color:var(--accent);cursor:pointer;padding:0;font:inherit">${escapeHtml(
              nodeLabel(parent)
            )}</button>`
          : "— (top of view)"
      }</dd>
      <dt>Origin</dt><dd>${escapeHtml(originOf(node) || "—")}</dd>
      <dt>File</dt><dd>${escapeHtml(fileDisplay)}${
        node.lineno && !String(node.filename || "").startsWith("<extension")
          ? ":" + node.lineno
          : ""
      }</dd>
      <dt>Calls</dt><dd>${node.calls ?? "—"}</dd>
      <dt>Total time</dt><dd>${fmtMs(node.duration_ms)} (${pct}% of runtime)</dd>
      <dt>Self time</dt><dd>${fmtMs(node.self_ms)}</dd>
    </dl>
    <div class="bar" title="Self vs total"><span style="width:${Math.min(
      100,
      ((node.self_ms || 0) / (node.duration_ms || 1)) * 100
    )}%"></span></div>
    ${
      childLinks
        ? `<div style="margin-top:0.85rem;font-size:0.8rem;color:var(--muted)">Calls (nested)</div><ul class="calls-list">${childLinks}</ul>`
        : `<div style="margin-top:0.85rem;color:var(--muted);font-size:0.85rem">No nested calls in this view</div>`
    }
  `;

  el.querySelectorAll("button[data-id]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = btn.getAttribute("data-id");
      const n = state.idMap.get(id);
      if (!n) return;
      state.selectedId = id;
      // If navigating to parent already in stack, trim; if child, zoom
      const stackIdx = state.stack.findIndex((s) => s._id === id);
      if (stackIdx >= 0) {
        state.stack = state.stack.slice(0, stackIdx + 1);
        state.focus = n;
      } else if (n._parentId === state.focus?._id || n === state.focus) {
        if (visibleChildren(n).length && n !== state.focus) {
          state.focus = n;
          state.stack.push(n);
        }
      } else {
        // jump: rebuild stack from root path if possible
        state.selectedId = id;
      }
      renderIcicle();
      renderDetail(n);
      highlightHotspot(n);
    });
  });
}

function renderHotspots() {
  const list = $("hotspots");
  let rows = state.report.hotspots || [];
  if (!state.showLibrary) {
    const userRows = rows.filter((h) => h.is_user_code);
    if (userRows.length) rows = userRows;
  }
  if (!rows.length) {
    list.innerHTML = `<div class="detail muted">No hotspots in this report.</div>`;
    return;
  }
  list.innerHTML = rows
    .map((h, i) => {
      const meta = h.filename && String(h.filename).startsWith("<extension")
        ? originOf(h)
        : h.filename
          ? String(h.filename).split(/[/\\]/).pop()
          : originOf(h);
      return `<div class="row" data-name="${escapeHtml(h.name)}" data-idx="${i}">
        <div class="rank">${h.rank ?? i + 1}</div>
        <div><div class="name">${escapeHtml(h.label || h.name)}${originTagHtml(h)}</div>
        <div class="meta">${escapeHtml(meta || "")}</div></div>
        <div class="metric">${fmtMs(h.self_ms)}<div class="meta">self</div></div>
      </div>`;
    })
    .join("");
  list.querySelectorAll(".row").forEach((row) => {
    row.addEventListener("click", () => {
      const name = row.getAttribute("data-name");
      const node = findNodeByName(state.root, name);
      if (node) {
        state.selectedId = node._id;
        // zoom path: focus parent if any
        if (node._parent) {
          state.focus = node._parent;
          state.stack = buildStackTo(node._parent);
        }
        renderDetail(node);
        renderIcicle();
      }
      list.querySelectorAll(".row").forEach((r) => r.classList.remove("active"));
      row.classList.add("active");
    });
  });
}

function buildStackTo(node) {
  const chain = [];
  let n = node;
  while (n) {
    chain.push(n);
    n = n._parent;
  }
  return chain.reverse();
}

function highlightHotspot(node) {
  if (!node) return;
  $("hotspots").querySelectorAll(".row").forEach((r) => {
    r.classList.toggle("active", r.getAttribute("data-name") === node.name);
  });
}

function findNodeByName(node, name) {
  if (node.name === name || node.label === name) return node;
  for (const c of node.children || []) {
    const f = findNodeByName(c, name);
    if (f) return f;
  }
  return null;
}

function renderMemory() {
  const list = $("memory");
  const hint = $("memHint");
  const rows = state.report.memory_hotspots || [];
  if (!rows.length) {
    list.innerHTML = `<div class="detail muted">${
      state.report.mode === "fast"
        ? "Fast mode omits per-object memory detail. Use detailed or library mode for largest objects."
        : "No memory hotspots recorded."
    }</div>`;
    hint.textContent = "";
    return;
  }
  list.innerHTML = rows
    .map((m, i) => {
      const file = m.filename ? String(m.filename).split(/[/\\]/).pop() : "";
      const loc =
        file && m.lineno
          ? `${file}:${m.lineno}`
          : file
            ? file
            : m.function || "—";
      const fn = m.function ? ` · ${m.function}` : "";
      return `<div class="row">
        <div class="rank">${i + 1}</div>
        <div><div class="name">${escapeHtml(m.name_hint || m.type || "object")}</div>
        <div class="meta">${escapeHtml(loc)}${escapeHtml(fn)}</div></div>
        <div class="metric">${fmtBytes(m.peak_bytes)}</div>
      </div>`;
    })
    .join("");
  hint.textContent = "Sizes are estimates of retained data; duplicates are merged when possible.";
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

$("showLibrary").addEventListener("change", (e) => {
  state.showLibrary = e.target.checked;
  renderIcicle();
  renderHotspots();
  renderDetail(state.selectedId ? state.idMap.get(state.selectedId) : state.root);
});

$("zoomOutBtn").addEventListener("click", () => {
  if (state.stack.length > 1) {
    state.stack.pop();
    state.focus = state.stack[state.stack.length - 1];
    state.selectedId = state.focus._id;
    renderIcicle();
    renderDetail(state.focus);
  }
});

async function initSamples() {
  const select = $("sampleSelect");
  const candidates = [
    "test0_detailed.json",
    "test0_fast.json",
    "rsa_fast.json",
    "video_detailed.json",
    "video_fast.json",
    "mnist_fast.json",
  ];
  const found = [];
  for (const name of candidates) {
    for (const base of [`../reports/${name}`, `/reports/${name}`]) {
      try {
        const res = await fetch(base, { method: "HEAD" });
        if (res.ok) {
          found.push(name);
          break;
        }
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
    for (const url of [`../reports/${name}`, `/reports/${name}`, `reports/${name}`]) {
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
