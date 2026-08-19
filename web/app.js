/* pyScope report viewer — schema 1.4 (tree + chronological timeline) */

const state = {
  report: null,
  root: null,
  focus: null,
  stack: [],
  selectedId: null,
  colorMode: "total",
  showLibrary: false,
  idMap: new Map(),
  view: "tree", // tree | timeline | graph
  timeline: {
    spans: [],
    filtered: [],
    wallMs: 1,
    offsetMs: 0,
    visibleMs: 1,
    rowH: 26,
    padL: 8,
    padR: 8,
    padT: 4,
    selectedId: null,
    hoverId: null,
    showLibrary: true,
    dragging: false,
    lastX: 0,
    dpr: 1,
  },
  callGraph: {
    nodes: [],
    edges: [],
    layout: new Map(), // id -> {x,y,w,h}
    showLibrary: true,
    maxNodes: 80,
    totalNodes: 0,
    scale: 1,
    panX: 0,
    panY: 0,
    selected: null, // {type:'node'|'edge', id}
    hover: null,
    focusId: null,
    dragging: false,
    lastX: 0,
    lastY: 0,
    dpr: 1,
  },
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
  state.timeline.showLibrary = showLib || report.mode === "library";
  const tlLib = $("tlShowLibrary");
  if (tlLib) tlLib.checked = state.timeline.showLibrary;
  state.callGraph.showLibrary = state.timeline.showLibrary;
  const cgLib = $("cgShowLibrary");
  if (cgLib) cgLib.checked = state.callGraph.showLibrary;

  initTimelineFromReport(report);
  rebuildCallGraph();
  if (report.pyscope_version) setHomeVersion(report.pyscope_version);

  $("emptyState").classList.add("hidden");
  $("app").classList.remove("hidden");
  // Prefer hash if present
  const hash = (location.hash || "").replace("#", "");
  if (hash === "timeline" || hash === "tree" || hash === "graph") state.view = hash;
  setView(state.view);
  renderAll();
}

const HELP_COPY = {
  tree:
    "Time slices show hierarchical cost (who called whom by time share). Wider = more inclusive time. Color = cost. Click to go deeper — not left-to-right run order. Bottlenecks and memory sit below.",
  timeline:
    "Time flows left → right. Rows are call depth (root on top). Each block is one invocation (or an approximate sample in fast mode), labeled #k/N. Scroll to pan, wheel to zoom. Open Span details for fields and locals.",
  graph:
    "Who-calls-whom with execution sequence: siblings ordered top→bottom by first call time when a timeline is present. Edge labels show ×N call counts. Drag to pan, wheel to zoom. Double-click a node to focus its neighborhood.",
};

function updateHelpBar(view) {
  const el = $("helpBarBody");
  if (!el) return;
  const r = state.report;
  if (view === "timeline" && r?.ui_hints?.timeline_note) {
    el.textContent = r.ui_hints.timeline_note;
    return;
  }
  if (view === "tree" && r?.ui_hints?.graph_note) {
    el.textContent = r.ui_hints.graph_note;
    return;
  }
  el.innerHTML = HELP_COPY[view] || HELP_COPY.tree;
}

function fieldsHtml(pairs) {
  return `<div class="detail-fields">${pairs
    .map(
      ([k, v]) =>
        `<div class="field"><span class="k">${escapeHtml(k)}</span><span class="v">${v}</span></div>`
    )
    .join("")}</div>`;
}

function renderAll() {
  renderSummary();
  renderViewMeta();
  if (state.view === "timeline") {
    renderTimeline();
    renderTimelineDetail();
  } else if (state.view === "graph") {
    layoutCallGraph();
    // Fit once when pan/scale still default (fresh open or rebuild)
    if (state.callGraph.scale === 1 && state.callGraph.panX === 0 && state.callGraph.panY === 0) {
      callGraphFit();
    }
    renderCallGraph();
    renderCallGraphDetail();
  } else {
    renderIcicle();
    renderHotspots();
    renderMemory();
    renderDetail(state.selectedId ? state.idMap.get(state.selectedId) : state.root);
  }
}

function renderViewMeta() {
  const el = $("viewBarMeta");
  if (!el || !state.report) return;
  const tl = state.report.timeline;
  const n = tl?.span_count ?? tl?.spans?.length ?? 0;
  const mode = state.report.mode || "—";
  if (state.view === "timeline") {
    const approx = tl?.approx ? " · approximate (fast)" : "";
    const trunc = tl?.truncated ? " · truncated at span cap" : "";
    // Short calls are filtered out of the timeline. Without this the view looks
    // like a complete record of the run when it can be a small fraction of it.
    const dropped = Number(tl?.dropped_short) || 0;
    const filtered = dropped
      ? ` · ${dropped.toLocaleString()} call${dropped === 1 ? "" : "s"} under ${
          tl?.min_duration_ms ?? 0
        } ms hidden`
      : "";
    el.textContent = `${n} timeline span${
      n === 1 ? "" : "s"
    } · mode ${mode}${approx}${filtered}${trunc}`;
  } else if (state.view === "graph") {
    const g = state.callGraph;
    const shown = g.nodes.length;
    const total = g.totalNodes;
    const focus = g.focusId ? " · focused" : "";
    const order = g.hasTimelineOrder ? " · ordered by first call" : " · no timeline order";
    el.textContent = `${shown} node${shown === 1 ? "" : "s"}${
      total > shown ? ` of ${total}` : ""
    } · ${g.edges.length} edge${g.edges.length === 1 ? "" : "s"} · mode ${mode}${order}${focus}`;
  } else {
    el.textContent = `mode ${mode} · schema ${state.report.schema_version || "—"}`;
  }
}

function setView(view) {
  if (view === "timeline") state.view = "timeline";
  else if (view === "graph") state.view = "graph";
  else state.view = "tree";
  const treeBtn = $("viewTreeBtn");
  const tlBtn = $("viewTimelineBtn");
  const cgBtn = $("viewGraphBtn");
  if (treeBtn) {
    treeBtn.classList.toggle("active", state.view === "tree");
    treeBtn.setAttribute("aria-selected", state.view === "tree" ? "true" : "false");
  }
  if (tlBtn) {
    tlBtn.classList.toggle("active", state.view === "timeline");
    tlBtn.setAttribute("aria-selected", state.view === "timeline" ? "true" : "false");
  }
  if (cgBtn) {
    cgBtn.classList.toggle("active", state.view === "graph");
    cgBtn.setAttribute("aria-selected", state.view === "graph" ? "true" : "false");
  }
  const treeView = $("treeView");
  const tlView = $("timelineView");
  const cgView = $("graphView");
  if (treeView) treeView.classList.toggle("hidden", state.view !== "tree");
  if (tlView) tlView.classList.toggle("hidden", state.view !== "timeline");
  if (cgView) cgView.classList.toggle("hidden", state.view !== "graph");
  updateHelpBar(state.view);
  try {
    const hash =
      state.view === "timeline" ? "#timeline" : state.view === "graph" ? "#graph" : "#tree";
    history.replaceState(null, "", hash);
  } catch (_) {}
}

/* ─── Call graph (time-agnostic who-calls-whom) ───────── */

function nodeKeyFromTree(n) {
  const name = n.label || n.name || "?";
  const kind = n.kind || (n.is_user_code ? "user" : "library");
  const origin = n.origin || originOf(n) || "";
  let file = n.filename || "";
  if (file && !String(file).startsWith("<")) {
    file = String(file).split(/[/\\]/).pop();
  }
  return `${kind}\0${origin}\0${name}\0${file}`;
}

function isLibKind(kind) {
  return kind === "extension" || kind === "library" || kind === "library_bucket";
}

/** First-seen wall times from timeline (execution sequence). */
function timelineOrderHints(report) {
  const byName = new Map(); // name -> first t0_ms
  const edgeFirst = new Map(); // parentName\0childName -> first t0_ms of child under parent
  const spans = report?.timeline?.spans || [];
  if (!spans.length) return { byName, edgeFirst, hasTimeline: false };
  const byId = new Map(spans.map((s) => [s.id, s]));
  for (const s of spans) {
    const name = s.name || "";
    const t = Number(s.t0_ms);
    if (!Number.isFinite(t)) continue;
    if (!byName.has(name) || t < byName.get(name)) byName.set(name, t);
    const parent = s.parent_id != null ? byId.get(s.parent_id) : null;
    if (parent && parent.name) {
      const ek = `${parent.name}\0${name}`;
      if (!edgeFirst.has(ek) || t < edgeFirst.get(ek)) edgeFirst.set(ek, t);
    }
  }
  return { byName, edgeFirst, hasTimeline: true };
}

function seqKey(v) {
  return Number.isFinite(v) ? v : Number.POSITIVE_INFINITY;
}

function rebuildCallGraph() {
  const g = state.callGraph;
  g.selected = null;
  g.hover = null;
  const root = state.root || state.report?.tree;
  if (!root) {
    g.nodes = [];
    g.edges = [];
    g.totalNodes = 0;
    g.layout = new Map();
    return;
  }

  const hints = timelineOrderHints(state.report);
  g.hasTimelineOrder = hints.hasTimeline;

  const nodeMap = new Map();
  const edgeMap = new Map();
  let walkOrder = 0;

  function ensureNode(n) {
    const id = nodeKeyFromTree(n);
    const name = n.label || n.name || "?";
    let node = nodeMap.get(id);
    if (!node) {
      node = {
        id,
        name,
        origin: n.origin || originOf(n) || "",
        kind: n.kind || (n.is_user_code ? "user" : "library"),
        filename: n.filename || "",
        is_user_code: !!n.is_user_code,
        duration_ms: 0,
        self_ms: 0,
        calls: 0,
        first_t0_ms: hints.byName.has(name) ? hints.byName.get(name) : null,
        discover: walkOrder++,
      };
      nodeMap.set(id, node);
    }
    // Each tree node is one distinct call path into this function, so a function
    // reached from several call sites arrives here more than once. Sum, don't max:
    // max under-reports a helper called from two places, and leaves the node's
    // count disagreeing with the sum of its own incoming edge labels.
    node.duration_ms += n.duration_ms || 0;
    node.self_ms += n.self_ms || 0;
    node.calls += n.calls || 0;
    if (hints.byName.has(name)) {
      const t = hints.byName.get(name);
      if (node.first_t0_ms == null || t < node.first_t0_ms) node.first_t0_ms = t;
    }
    return node;
  }

  function walk(parent, node) {
    if (!node) return;
    const name = node.name || "";
    if (name === "Library code" || name === "(other)" || name === "(other library)") {
      if (state.callGraph.showLibrary) {
        (node.children || []).forEach((c) => walk(parent, c));
      }
      return;
    }
    const kind = node.kind || (node.is_user_code ? "user" : "library");
    if (!state.callGraph.showLibrary && isLibKind(kind) && !node.is_user_code) {
      (node.children || []).forEach((c) => walk(parent, c));
      return;
    }

    const me = ensureNode(node);
    if (parent) {
      const ek = `${parent.id}\0${me.id}`;
      let e = edgeMap.get(ek);
      if (!e) {
        const nameKey = `${parent.name}\0${me.name}`;
        e = {
          id: ek,
          from: parent.id,
          to: me.id,
          calls: 0,
          time_ms: 0,
          first_t0_ms: hints.edgeFirst.has(nameKey) ? hints.edgeFirst.get(nameKey) : null,
        };
        edgeMap.set(ek, e);
      }
      e.calls += node.calls || 1;
      e.time_ms += node.duration_ms || 0;
      const nameKey = `${parent.name}\0${me.name}`;
      if (hints.edgeFirst.has(nameKey)) {
        const t = hints.edgeFirst.get(nameKey);
        if (e.first_t0_ms == null || t < e.first_t0_ms) e.first_t0_ms = t;
      }
      // Fallback: child's first time if edge time unknown
      if (e.first_t0_ms == null && me.first_t0_ms != null) e.first_t0_ms = me.first_t0_ms;
    }
    // Children in tree are cost-sorted; order doesn't matter for walk — sequence comes from timeline
    (node.children || []).forEach((c) => walk(me, c));
  }

  walk(null, root);

  let nodes = Array.from(nodeMap.values());
  g.totalNodes = nodes.length;

  // Keep top N by cost, but layout will order by execution sequence
  nodes.sort(
    (a, b) =>
      Math.max(b.self_ms, b.duration_ms) - Math.max(a.self_ms, a.duration_ms)
  );
  const maxN = g.maxNodes || 80;
  let keep = new Set(nodes.slice(0, maxN).map((n) => n.id));

  if (g.focusId && nodeMap.has(g.focusId)) {
    keep = new Set([g.focusId]);
    for (const e of edgeMap.values()) {
      if (e.from === g.focusId || e.to === g.focusId) {
        keep.add(e.from);
        keep.add(e.to);
      }
    }
  }

  nodes = nodes.filter((n) => keep.has(n.id));
  const edges = Array.from(edgeMap.values()).filter(
    (e) => keep.has(e.from) && keep.has(e.to)
  );

  g.nodes = nodes;
  g.edges = edges;
  g.layout = new Map();
}

function layoutCallGraph() {
  const g = state.callGraph;
  const nodes = g.nodes;
  if (!nodes.length) {
    g.layout = new Map();
    return;
  }
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const children = new Map();
  for (const e of g.edges) {
    if (e.from === e.to) continue;
    if (!children.has(e.from)) children.set(e.from, []);
    children.get(e.from).push(e);
  }
  // Prefer earliest call as tree parent (execution flow); cost as tie-break
  const primaryParent = new Map();
  const inbound = new Map();
  for (const e of g.edges) {
    if (e.from === e.to) continue;
    if (!inbound.has(e.to)) inbound.set(e.to, []);
    inbound.get(e.to).push(e);
  }
  for (const [to, list] of inbound) {
    list.sort(
      (a, b) =>
        seqKey(a.first_t0_ms) - seqKey(b.first_t0_ms) ||
        b.time_ms - a.time_ms ||
        b.calls - a.calls
    );
    primaryParent.set(to, list[0].from);
  }

  // Roots first by execution start
  const roots = nodes
    .filter((n) => !primaryParent.has(n.id) || !byId.has(primaryParent.get(n.id)))
    .sort(
      (a, b) =>
        seqKey(a.first_t0_ms) - seqKey(b.first_t0_ms) ||
        (a.discover ?? 0) - (b.discover ?? 0)
    );
  if (!roots.length) roots.push(nodes[0]);

  const layer = new Map();
  const queue = [];
  for (const r of roots) {
    layer.set(r.id, 0);
    queue.push(r.id);
  }
  while (queue.length) {
    const id = queue.shift();
    const L = layer.get(id) || 0;
    // Expand callees in first-call sequence
    const outs = (children.get(id) || []).slice().sort(
      (a, b) =>
        seqKey(a.first_t0_ms) - seqKey(b.first_t0_ms) ||
        seqKey(byId.get(a.to)?.first_t0_ms) - seqKey(byId.get(b.to)?.first_t0_ms) ||
        b.time_ms - a.time_ms
    );
    for (const e of outs) {
      if (primaryParent.get(e.to) !== id) continue;
      if (!layer.has(e.to)) {
        layer.set(e.to, L + 1);
        queue.push(e.to);
      }
    }
  }
  for (const n of nodes) {
    if (!layer.has(n.id)) layer.set(n.id, 0);
  }

  // Within each layer, order top→bottom by first execution time
  const byLayer = new Map();
  for (const n of nodes) {
    const L = layer.get(n.id) || 0;
    if (!byLayer.has(L)) byLayer.set(L, []);
    byLayer.get(L).push(n);
  }
  for (const arr of byLayer.values()) {
    arr.sort(
      (a, b) =>
        seqKey(a.first_t0_ms) - seqKey(b.first_t0_ms) ||
        (a.discover ?? 0) - (b.discover ?? 0) ||
        b.duration_ms - a.duration_ms
    );
  }

  // Compact nodes so edges stay readable and boxes don't collide
  const gapX = 148;
  const gapY = 46;
  const baseW = 104;
  const baseH = 30;
  g.layout = new Map();
  const layers = Array.from(byLayer.keys()).sort((a, b) => a - b);
  for (const L of layers) {
    const arr = byLayer.get(L) || [];
    arr.forEach((n, i) => {
      const cost = Math.max(n.self_ms, n.duration_ms, 1);
      const scale = 1 + Math.min(0.22, Math.log10(1 + cost) / 14);
      const w = Math.round(baseW * scale);
      const h = baseH;
      g.layout.set(n.id, {
        x: 28 + L * gapX,
        y: 24 + i * gapY,
        w,
        h,
      });
    });
  }
}

function cgWorldToScreen(x, y) {
  const g = state.callGraph;
  return {
    x: x * g.scale + g.panX,
    y: y * g.scale + g.panY,
  };
}

function cgScreenToWorld(sx, sy) {
  const g = state.callGraph;
  return {
    x: (sx - g.panX) / g.scale,
    y: (sy - g.panY) / g.scale,
  };
}

function renderCallGraph() {
  const canvas = $("cgCanvas");
  const wrap = $("cgWrap");
  if (!canvas || !wrap) return;
  const rect = wrap.getBoundingClientRect();
  const w = Math.max(rect.width, 320);
  const h = Math.max(rect.height, 200);
  const dpr = window.devicePixelRatio || 1;
  state.callGraph.dpr = dpr;
  canvas.width = Math.floor(w * dpr);
  canvas.height = Math.floor(h * dpr);
  canvas.style.width = `${w}px`;
  canvas.style.height = `${h}px`;
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const g = state.callGraph;
  if (!g.nodes.length) {
    ctx.fillStyle = "rgba(180,190,210,0.75)";
    ctx.font = "13px system-ui,sans-serif";
    ctx.fillText("No call-graph nodes to show. Try enabling Show library / native.", 16, 28);
    return;
  }

  ctx.save();
  ctx.translate(g.panX, g.panY);
  ctx.scale(g.scale, g.scale);

  const byId = new Map(g.nodes.map((n) => [n.id, n]));

  // Edges first
  for (const e of g.edges) {
    const a = g.layout.get(e.from);
    const b = g.layout.get(e.to);
    if (!a || !b) continue;
    const selected = g.selected?.type === "edge" && g.selected.id === e.id;
    const hover = g.hover?.type === "edge" && g.hover.id === e.id;
    const selfLoop = e.from === e.to;

    ctx.strokeStyle = selected || hover ? "#e8eefc" : "rgba(155,176,211,0.55)";
    ctx.lineWidth = Math.max(1, Math.min(5, 1 + Math.log10(1 + (e.calls || 1)))) / g.scale;
    ctx.fillStyle = ctx.strokeStyle;

    if (selfLoop) {
      const cx = a.x + a.w;
      const cy = a.y;
      ctx.beginPath();
      ctx.arc(cx, cy, 18, 0.2 * Math.PI, 1.6 * Math.PI);
      ctx.stroke();
      drawArrowHead(ctx, cx + 18, cy - 2, Math.PI * 0.55);
    } else {
      const x1 = a.x + a.w;
      const y1 = a.y + a.h / 2;
      const x2 = b.x;
      const y2 = b.y + b.h / 2;
      // Gentle curve only when endpoints differ in y (keeps edges off nodes)
      const dy = y2 - y1;
      const mx = (x1 + x2) / 2;
      const my = (y1 + y2) / 2 + (dy === 0 ? 0 : dy > 0 ? 6 : -6);
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      if (Math.abs(dy) < 2) {
        ctx.lineTo(x2, y2);
      } else {
        ctx.quadraticCurveTo(mx, my, x2, y2);
      }
      ctx.stroke();
      const angle = Math.abs(dy) < 2 ? 0 : Math.atan2(y2 - my, x2 - mx);
      drawArrowHead(ctx, x2 - 1, y2, angle === 0 ? 0 : angle);
      // edge label
      if ((e.calls || 0) > 0) {
        const lx = (x1 + x2) / 2;
        const ly = my;
        ctx.save();
        ctx.font = `${9.5 / g.scale}px system-ui,sans-serif`;
        ctx.fillStyle = selected || hover ? "#fff" : "rgba(200,210,230,0.85)";
        const label = `×${e.calls}`;
        ctx.fillText(label, lx - 6 / g.scale, ly - 3 / g.scale);
        ctx.restore();
      }
    }
  }

  // Nodes
  for (const n of g.nodes) {
    const box = g.layout.get(n.id);
    if (!box) continue;
    const selected = g.selected?.type === "node" && g.selected.id === n.id;
    const hover = g.hover?.type === "node" && g.hover.id === n.id;
    const focused = g.focusId === n.id;
    ctx.fillStyle = originColor(n.origin, n.kind);
    ctx.globalAlpha = selected || hover || focused ? 1 : 0.92;
    ctx.beginPath();
    roundRect(ctx, box.x, box.y, box.w, box.h, 5);
    ctx.fill();
    if (selected || focused) {
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 1.5 / g.scale;
      ctx.stroke();
    } else if (hover) {
      ctx.strokeStyle = "rgba(255,255,255,0.75)";
      ctx.lineWidth = 1.2 / g.scale;
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
    // Single-line compact label
    ctx.fillStyle = "rgba(8,12,22,0.94)";
    ctx.font = `600 ${10.5 / g.scale}px system-ui,sans-serif`;
    const short = (n.name || "").split(".").pop() || n.name || "?";
    const maxChars = Math.max(8, Math.floor(box.w / 6.2));
    const text = short.length > maxChars ? short.slice(0, maxChars - 1) + "…" : short;
    ctx.fillText(text, box.x + 7, box.y + box.h * 0.62);
  }

  ctx.restore();
}

function drawArrowHead(ctx, x, y, angle) {
  const size = 6 / (state.callGraph.scale || 1);
  ctx.beginPath();
  ctx.moveTo(x, y);
  ctx.lineTo(x - size * Math.cos(angle - 0.4), y - size * Math.sin(angle - 0.4));
  ctx.lineTo(x - size * Math.cos(angle + 0.4), y - size * Math.sin(angle + 0.4));
  ctx.closePath();
  ctx.fill();
}

function hitTestCallGraph(clientX, clientY) {
  const canvas = $("cgCanvas");
  if (!canvas) return null;
  const rect = canvas.getBoundingClientRect();
  const sx = clientX - rect.left;
  const sy = clientY - rect.top;
  const { x, y } = cgScreenToWorld(sx, sy);
  const g = state.callGraph;
  // nodes on top
  for (let i = g.nodes.length - 1; i >= 0; i--) {
    const n = g.nodes[i];
    const b = g.layout.get(n.id);
    if (!b) continue;
    if (x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h) {
      return { type: "node", id: n.id, ref: n };
    }
  }
  // crude edge hit: near midpoint
  for (const e of g.edges) {
    const a = g.layout.get(e.from);
    const b = g.layout.get(e.to);
    if (!a || !b) continue;
    const mx = (a.x + a.w + b.x) / 2;
    const my = (a.y + a.h / 2 + b.y + b.h / 2) / 2;
    if (Math.hypot(x - mx, y - my) < 14) {
      return { type: "edge", id: e.id, ref: e };
    }
  }
  return null;
}

function renderCallGraphDetail() {
  const el = $("cgDetail");
  if (!el) return;
  const g = state.callGraph;
  const sel = g.selected;
  if (!sel) {
    el.className = "detail muted";
    el.textContent =
      g.totalNodes > g.nodes.length
        ? `Showing top ${g.nodes.length} of ${g.totalNodes} nodes by cost. Click a node or edge.`
        : "Click a node or edge.";
    return;
  }
  el.className = "detail sel-detail";
  if (sel.type === "node") {
    const n = g.nodes.find((x) => x.id === sel.id);
    if (!n) {
      el.className = "detail muted";
      el.textContent = "Node not found.";
      return;
    }
    const outs = g.edges.filter((e) => e.from === n.id).sort((a, b) => b.calls - a.calls);
    const ins = g.edges.filter((e) => e.to === n.id).sort((a, b) => b.calls - a.calls);
    const nameOf = (id) => g.nodes.find((x) => x.id === id)?.name || "?";
    const listItems = (edges, dir) =>
      edges.length
        ? edges
            .slice(0, 24)
            .map((e) => {
              const label = dir === "out" ? nameOf(e.to) : nameOf(e.from);
              return `<li><span class="sel-list-name">${escapeHtml(label)}</span><span class="sel-list-meta">×${e.calls} · ${fmtMs(e.time_ms)}</span></li>`;
            })
            .join("")
        : `<li class="sel-list-empty">None in this view</li>`;

    el.innerHTML = `
      <div class="sel-title">
        <span class="pill">${escapeHtml(n.name)}</span>${originTagHtml(n)}
      </div>
      <div class="sel-zones">
        <section class="sel-zone">
          <h3 class="sel-zone-head">Properties</h3>
          <table class="sel-table">
            <tbody>
              <tr><th>Origin</th><td>${escapeHtml(n.origin || "—")}</td></tr>
              <tr><th>Kind</th><td>${escapeHtml(n.kind || "—")}</td></tr>
              <tr><th>Calls</th><td>${n.calls ?? "—"}</td></tr>
              <tr><th>Total time</th><td>${fmtMs(n.duration_ms)}</td></tr>
              <tr><th>Self time</th><td>${fmtMs(n.self_ms)}</td></tr>
              <tr><th>First call</th><td>${n.first_t0_ms != null ? fmtMs(n.first_t0_ms) : "—"}</td></tr>
            </tbody>
          </table>
        </section>
        <section class="sel-zone">
          <h3 class="sel-zone-head">Callees</h3>
          <ul class="sel-list">${listItems(outs, "out")}</ul>
        </section>
        <section class="sel-zone">
          <h3 class="sel-zone-head">Callers</h3>
          <ul class="sel-list">${listItems(ins, "in")}</ul>
        </section>
      </div>
    `;
    return;
  }
  const e = g.edges.find((x) => x.id === sel.id);
  if (!e) {
    el.className = "detail muted";
    el.textContent = "Edge not found.";
    return;
  }
  const from = g.nodes.find((x) => x.id === e.from);
  const to = g.nodes.find((x) => x.id === e.to);
  el.innerHTML = `
    <div class="sel-title">
      <span class="pill">${escapeHtml(from?.name || "?")} → ${escapeHtml(to?.name || "?")}</span>
    </div>
    <div class="sel-zones">
      <section class="sel-zone">
        <h3 class="sel-zone-head">Properties</h3>
        <table class="sel-table">
          <tbody>
            <tr><th>Calls</th><td>×${e.calls}</td></tr>
            <tr><th>Callee time</th><td>${fmtMs(e.time_ms)} (sum)</td></tr>
            <tr><th>First call</th><td>${e.first_t0_ms != null ? fmtMs(e.first_t0_ms) : "—"}</td></tr>
          </tbody>
        </table>
      </section>
      <section class="sel-zone">
        <h3 class="sel-zone-head">From</h3>
        <table class="sel-table">
          <tbody>
            <tr><th>Name</th><td>${escapeHtml(from?.name || "—")}</td></tr>
            <tr><th>Origin</th><td>${escapeHtml(from?.origin || "—")}</td></tr>
            <tr><th>Kind</th><td>${escapeHtml(from?.kind || "—")}</td></tr>
          </tbody>
        </table>
      </section>
      <section class="sel-zone">
        <h3 class="sel-zone-head">To</h3>
        <table class="sel-table">
          <tbody>
            <tr><th>Name</th><td>${escapeHtml(to?.name || "—")}</td></tr>
            <tr><th>Origin</th><td>${escapeHtml(to?.origin || "—")}</td></tr>
            <tr><th>Kind</th><td>${escapeHtml(to?.kind || "—")}</td></tr>
          </tbody>
        </table>
      </section>
    </div>
  `;
}

function callGraphFit() {
  const g = state.callGraph;
  const wrap = $("cgWrap");
  if (!wrap || !g.layout.size) {
    g.scale = 1;
    g.panX = 20;
    g.panY = 20;
    return;
  }
  let minX = Infinity,
    minY = Infinity,
    maxX = -Infinity,
    maxY = -Infinity;
  for (const b of g.layout.values()) {
    minX = Math.min(minX, b.x);
    minY = Math.min(minY, b.y);
    maxX = Math.max(maxX, b.x + b.w);
    maxY = Math.max(maxY, b.y + b.h);
  }
  const rect = wrap.getBoundingClientRect();
  const bw = maxX - minX + 80;
  const bh = maxY - minY + 80;
  const sx = rect.width / bw;
  const sy = rect.height / bh;
  g.scale = Math.max(0.25, Math.min(1.6, Math.min(sx, sy) * 0.92));
  g.panX = (rect.width - bw * g.scale) / 2 - minX * g.scale + 20;
  g.panY = (rect.height - bh * g.scale) / 2 - minY * g.scale + 10;
}

function callGraphZoom(factor, cx, cy) {
  const g = state.callGraph;
  const wrap = $("cgWrap");
  const rect = wrap.getBoundingClientRect();
  const sx = cx != null ? cx : rect.width / 2;
  const sy = cy != null ? cy : rect.height / 2;
  const before = cgScreenToWorld(sx, sy);
  g.scale = Math.max(0.2, Math.min(3, g.scale * factor));
  const after = cgScreenToWorld(sx, sy);
  g.panX += (after.x - before.x) * g.scale;
  g.panY += (after.y - before.y) * g.scale;
  renderCallGraph();
}

/* ─── Timeline ─────────────────────────────────────────── */

function initTimelineFromReport(report) {
  const tl = report.timeline || {};
  const spans = Array.isArray(tl.spans) ? tl.spans.slice() : [];
  const wall =
    Number(tl.wall_time_ms) ||
    Number(report.summary?.wall_time_ms) ||
    Math.max(1, ...spans.map((s) => s.t1_ms || 0), 1);
  state.timeline.spans = spans;
  state.timeline.wallMs = wall;
  state.timeline.offsetMs = 0;
  state.timeline.visibleMs = wall;
  state.timeline.selectedId = null;
  state.timeline.hoverId = null;
  filterTimelineSpans();
}

function filterTimelineSpans() {
  const showLib = state.timeline.showLibrary;
  state.timeline.filtered = state.timeline.spans.filter((s) => {
    if (showLib) return true;
    return s.kind === "user" || s.is_user_code === true;
  });
}

function originColor(origin, kind) {
  const o = String(origin || kind || "app");
  // stable hash → hue
  let h = 0;
  for (let i = 0; i < o.length; i++) h = (h * 31 + o.charCodeAt(i)) >>> 0;
  if (kind === "extension" || kind === "library") {
    const hue = 25 + (h % 50); // warm band for native/lib
    return `hsl(${hue} 70% 52%)`;
  }
  const hue = 160 + (h % 80); // cool/teal band for app
  return `hsl(${hue} 55% 48%)`;
}

function tlLayout() {
  const wrap = $("tlWrap");
  if (!wrap) return { w: 800, h: 400 };
  const rect = wrap.getBoundingClientRect();
  return { w: Math.max(rect.width, 320), h: Math.max(rect.height, 200) };
}

function msToX(ms, width) {
  const t = state.timeline;
  const inner = width - t.padL - t.padR;
  return t.padL + ((ms - t.offsetMs) / t.visibleMs) * inner;
}

function xToMs(x, width) {
  const t = state.timeline;
  const inner = width - t.padL - t.padR;
  return t.offsetMs + ((x - t.padL) / inner) * t.visibleMs;
}

function renderTimelineAxis(width) {
  const axis = $("tlAxis");
  if (!axis) return;
  const t = state.timeline;
  const ticks = 8;
  const parts = [];
  for (let i = 0; i <= ticks; i++) {
    const ms = t.offsetMs + (t.visibleMs * i) / ticks;
    const x = msToX(ms, width);
    parts.push(`<span style="left:${x.toFixed(1)}px">${fmtMs(ms)}</span>`);
  }
  axis.innerHTML = parts.join("");
}

function renderTimeline() {
  const canvas = $("tlCanvas");
  const wrap = $("tlWrap");
  if (!canvas || !wrap) return;
  const { w, h } = tlLayout();
  const dpr = window.devicePixelRatio || 1;
  state.timeline.dpr = dpr;
  canvas.width = Math.floor(w * dpr);
  canvas.height = Math.floor(h * dpr);
  canvas.style.width = `${w}px`;
  canvas.style.height = `${h}px`;
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const spans = state.timeline.filtered;
  if (!spans.length) {
    ctx.fillStyle = "rgba(180,190,210,0.7)";
    ctx.font = "13px system-ui,sans-serif";
    ctx.fillText(
      state.timeline.spans.length
        ? "No spans visible (try enabling Show library / native)."
        : "No timeline in this report — re-run with current pyScope to capture chronology.",
      16,
      28
    );
    renderTimelineAxis(w);
    return;
  }

  const t = state.timeline;
  const rowH = t.rowH;
  const maxDepth = Math.max(...spans.map((s) => s.depth || 0), 0);
  // draw depth guides
  for (let d = 0; d <= maxDepth; d++) {
    const y = t.padT + d * rowH;
    ctx.fillStyle = d % 2 === 0 ? "rgba(255,255,255,0.02)" : "transparent";
    ctx.fillRect(0, y, w, rowH);
  }

  const t0 = t.offsetMs;
  const t1 = t.offsetMs + t.visibleMs;
  for (const s of spans) {
    if ((s.t1_ms || 0) < t0 || (s.t0_ms || 0) > t1) continue;
    const x0 = msToX(s.t0_ms || 0, w);
    const x1 = msToX(s.t1_ms || 0, w);
    const bw = Math.max(x1 - x0, 1.5);
    const y = t.padT + (s.depth || 0) * rowH + 2;
    const bh = rowH - 5;
    const selected = s.id === t.selectedId;
    const hover = s.id === t.hoverId;
    ctx.fillStyle = originColor(s.origin, s.kind);
    if (hover || selected) {
      ctx.globalAlpha = 1;
    } else {
      ctx.globalAlpha = 0.88;
    }
    ctx.beginPath();
    const r = 4;
    roundRect(ctx, x0, y, bw, bh, r);
    ctx.fill();
    if (selected) {
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
    if (bw > 36) {
      const label = shortSpanLabel(s);
      ctx.fillStyle = "rgba(8,12,22,0.92)";
      ctx.font = "600 11px system-ui,sans-serif";
      ctx.save();
      ctx.beginPath();
      ctx.rect(x0 + 2, y, bw - 4, bh);
      ctx.clip();
      ctx.fillText(label, x0 + 6, y + bh * 0.68);
      ctx.restore();
    }
  }
  renderTimelineAxis(w);
}

/**
 * Describe which invocation a block represents.
 *
 * call_total counts every invocation; call_kept counts the ones that survived the
 * recorder's min-duration filter and span cap. When they differ, most calls have
 * no block on screen, so "#742/1000" would imply 1000 blocks that are not there.
 * Say how many are actually drawn instead.
 */
function callLabel(s, prefix) {
  const k = s.call_index;
  if (k == null) return "";
  const total = s.call_total;
  const kept = s.call_kept;
  if (total == null) return `${prefix}${k}`;
  if (kept != null && kept < total) {
    return `${prefix}${k} of ${total} (${kept} shown)`;
  }
  return `${prefix}${k}/${total}`;
}

function shortSpanLabel(s) {
  const base = (s.name || "?").split(".").pop();
  const k = s.call_index;
  const n = s.call_total;
  const kept = s.call_kept;
  if (k == null) return base;
  if (n == null) return `${base} #${k}`;
  // Bar labels are tight on space: mark filtered symbols with a "~" rather than
  // spelling out the ratio, which the detail panel and tooltip do in full.
  if (kept != null && kept < n) return `${base} #${k}~`;
  return `${base} #${k}/${n}`;
}

function roundRect(ctx, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

function hitTestTimeline(clientX, clientY) {
  const wrap = $("tlWrap");
  const canvas = $("tlCanvas");
  if (!wrap || !canvas) return null;
  const rect = canvas.getBoundingClientRect();
  const x = clientX - rect.left;
  const y = clientY - rect.top;
  const { w } = tlLayout();
  const t = state.timeline;
  const ms = xToMs(x, w);
  const depth = Math.floor((y - t.padT) / t.rowH);
  let best = null;
  let bestDur = Infinity;
  for (const s of t.filtered) {
    if ((s.depth || 0) !== depth) continue;
    if (ms >= (s.t0_ms || 0) && ms <= (s.t1_ms || 0)) {
      const dur = (s.t1_ms || 0) - (s.t0_ms || 0);
      if (dur < bestDur) {
        best = s;
        bestDur = dur;
      }
    }
  }
  return best;
}

function renderTimelineDetail() {
  const el = $("tlDetail");
  if (!el) return;
  const id = state.timeline.selectedId;
  const span = state.timeline.spans.find((s) => s.id === id);
  if (!span) {
    el.className = "detail detail-spread muted";
    el.textContent = state.timeline.spans.length
      ? "Click a block on the timeline."
      : "No timeline spans in this report.";
    return;
  }
  el.className = "detail detail-spread";
  const dur = (span.t1_ms || 0) - (span.t0_ms || 0);
  const callInfo = callLabel(span, "#") || "—";
  const locals = Array.isArray(span.locals) ? span.locals : null;
  const localsVal = locals && locals.length
    ? locals.map((n) => escapeHtml(n)).join(", ")
    : span.kind === "user"
      ? "None recorded"
      : `N/A (${escapeHtml(span.kind || "native")})`;
  const fileDisplay =
    span.filename && String(span.filename).startsWith("<extension")
      ? span.origin || "extension"
      : span.filename || "—";

  el.innerHTML = `
    <div style="margin-bottom:0.5rem">
      <span class="pill">${escapeHtml(span.name || "—")}</span>${originTagHtml(span)}
      ${span.approx ? '<span class="origin-tag origin-lib">approx</span>' : ""}
    </div>
    ${fieldsHtml([
      ["Origin", escapeHtml(span.origin || "—")],
      ["Kind", escapeHtml(span.kind || "—")],
      ["Call", escapeHtml(callInfo)],
      ["Start", fmtMs(span.t0_ms)],
      ["End", fmtMs(span.t1_ms)],
      ["Duration", fmtMs(dur)],
      ["Depth", String(span.depth ?? "—")],
      ["File", `${escapeHtml(fileDisplay)}${span.lineno ? ":" + span.lineno : ""}`],
      ["Locals", localsVal],
    ])}
  `;
}

function showTlTooltip(span, clientX, clientY) {
  const tip = $("tlTooltip");
  const wrap = $("tlWrap");
  if (!tip || !wrap || !span) {
    if (tip) tip.classList.add("hidden");
    return;
  }
  const dur = (span.t1_ms || 0) - (span.t0_ms || 0);
  const callInfo = callLabel(span, "call #");
  tip.innerHTML = `<strong>${escapeHtml(span.name || "")}</strong><br/>${escapeHtml(
    span.origin || ""
  )} · ${fmtMs(dur)}${callInfo ? " · " + callInfo : ""}${span.approx ? " · approx" : ""}`;
  tip.classList.remove("hidden");
  const rect = wrap.getBoundingClientRect();
  let left = clientX - rect.left + 12;
  let top = clientY - rect.top + 12;
  tip.style.left = `${left}px`;
  tip.style.top = `${top}px`;
}

function timelineZoom(factor, anchorMs) {
  const t = state.timeline;
  const wall = t.wallMs || 1;
  const newVis = Math.min(wall, Math.max(wall / 500, t.visibleMs * factor));
  const anchor = anchorMs != null ? anchorMs : t.offsetMs + t.visibleMs / 2;
  const ratio = (anchor - t.offsetMs) / t.visibleMs;
  t.visibleMs = newVis;
  t.offsetMs = anchor - ratio * newVis;
  t.offsetMs = Math.max(0, Math.min(t.offsetMs, wall - t.visibleMs));
  renderTimeline();
}

function timelineFit() {
  state.timeline.offsetMs = 0;
  state.timeline.visibleMs = state.timeline.wallMs || 1;
  renderTimeline();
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
    el.className = "detail detail-spread muted";
    el.textContent = "Select a span in the chart.";
    return;
  }
  // Side panel: stacked fields (not multi-column grid) for a compact right column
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
        `<li><button type="button" data-id="${c._id}" style="background:none;border:none;color:var(--accent);cursor:pointer;padding:0;font:inherit">${escapeHtml(
          nodeLabel(c)
        )}</button> · ${fmtMs(c.duration_ms)}</li>`
    )
    .join("");

  const fileDisplay =
    node.filename && String(node.filename).startsWith("<extension")
      ? originOf(node) || "extension"
      : node.filename || "—";

  const parentHtml = parent
    ? `<button type="button" data-id="${parent._id}" style="background:none;border:none;color:var(--accent);cursor:pointer;padding:0;font:inherit">${escapeHtml(
        nodeLabel(parent)
      )}</button>`
    : "— (top of view)";

  el.innerHTML = `
    <div style="margin-bottom:0.5rem">
      <span class="pill">${escapeHtml(nodeLabel(node))}</span>${originTag}
    </div>
    <dl>
      <dt>Called from</dt><dd>${parentHtml}</dd>
      <dt>Origin</dt><dd>${escapeHtml(originOf(node) || "—")}</dd>
      <dt>File</dt><dd>${escapeHtml(fileDisplay)}${
        node.lineno && !String(node.filename || "").startsWith("<extension")
          ? ":" + node.lineno
          : ""
      }</dd>
      <dt>Calls</dt><dd>${node.calls ?? "—"}</dd>
      <dt>Total time</dt><dd>${fmtMs(node.duration_ms)} (${pct}%)</dd>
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
async function openReportFile(file) {
  if (!file) return;
  try {
    const text = await file.text();
    loadReport(JSON.parse(text));
  } catch (err) {
    alert("Could not parse report JSON: " + (err?.message || err));
  }
}

$("fileInput")?.addEventListener("change", async (e) => {
  await openReportFile(e.target.files?.[0]);
});

// Landing drop zone
(function bindHomeDrop() {
  const zone = $("homeDrop");
  if (!zone) return;
  const prevent = (e) => {
    e.preventDefault();
    e.stopPropagation();
  };
  ["dragenter", "dragover", "dragleave", "drop"].forEach((ev) =>
    zone.addEventListener(ev, prevent)
  );
  zone.addEventListener("dragenter", () => zone.classList.add("dragover"));
  zone.addEventListener("dragover", () => zone.classList.add("dragover"));
  zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
  zone.addEventListener("drop", async (e) => {
    zone.classList.remove("dragover");
    const file = e.dataTransfer?.files?.[0];
    if (file) await openReportFile(file);
  });
})();

function setColorMode(mode) {
  const next = mode === "self" || mode === "memory" ? mode : "total";
  state.colorMode = next;
  document.querySelectorAll("[data-color-mode]").forEach((btn) => {
    const on = btn.getAttribute("data-color-mode") === next;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
  });
  if (state.view === "tree") renderIcicle();
}

document.querySelectorAll("[data-color-mode]").forEach((btn) => {
  btn.addEventListener("click", () => setColorMode(btn.getAttribute("data-color-mode")));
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

// View toggle
$("viewTreeBtn")?.addEventListener("click", () => {
  setView("tree");
  renderAll();
});
$("viewTimelineBtn")?.addEventListener("click", () => {
  setView("timeline");
  renderAll();
});
$("viewGraphBtn")?.addEventListener("click", () => {
  setView("graph");
  callGraphFit();
  renderAll();
});

// Call graph controls
$("cgShowLibrary")?.addEventListener("change", (e) => {
  state.callGraph.showLibrary = e.target.checked;
  rebuildCallGraph();
  layoutCallGraph();
  callGraphFit();
  renderCallGraph();
  renderCallGraphDetail();
  renderViewMeta();
});
$("cgZoomIn")?.addEventListener("click", () => callGraphZoom(1.2));
$("cgZoomOut")?.addEventListener("click", () => callGraphZoom(1 / 1.2));
$("cgFit")?.addEventListener("click", () => {
  callGraphFit();
  renderCallGraph();
});
$("cgClearFocus")?.addEventListener("click", () => {
  state.callGraph.focusId = null;
  rebuildCallGraph();
  layoutCallGraph();
  callGraphFit();
  renderCallGraph();
  renderCallGraphDetail();
  renderViewMeta();
});

(function bindCallGraphCanvas() {
  const wrap = $("cgWrap");
  const canvas = $("cgCanvas");
  if (!wrap || !canvas) return;

  wrap.addEventListener(
    "wheel",
    (e) => {
      if (state.view !== "graph") return;
      e.preventDefault();
      const rect = canvas.getBoundingClientRect();
      callGraphZoom(e.deltaY > 0 ? 1 / 1.12 : 1.12, e.clientX - rect.left, e.clientY - rect.top);
    },
    { passive: false }
  );

  wrap.addEventListener("pointerdown", (e) => {
    if (state.view !== "graph") return;
    state.callGraph.dragging = true;
    state.callGraph.lastX = e.clientX;
    state.callGraph.lastY = e.clientY;
    wrap.setPointerCapture?.(e.pointerId);
  });
  wrap.addEventListener("pointermove", (e) => {
    if (state.view !== "graph") return;
    if (state.callGraph.dragging) {
      state.callGraph.panX += e.clientX - state.callGraph.lastX;
      state.callGraph.panY += e.clientY - state.callGraph.lastY;
      state.callGraph.lastX = e.clientX;
      state.callGraph.lastY = e.clientY;
      renderCallGraph();
      return;
    }
    const hit = hitTestCallGraph(e.clientX, e.clientY);
    const key = hit ? `${hit.type}:${hit.id}` : null;
    const prev = state.callGraph.hover
      ? `${state.callGraph.hover.type}:${state.callGraph.hover.id}`
      : null;
    if (key !== prev) {
      state.callGraph.hover = hit;
      renderCallGraph();
    }
    const tip = $("cgTooltip");
    if (hit && tip) {
      if (hit.type === "node") {
        const n = hit.ref;
        tip.innerHTML = `<strong>${escapeHtml(n.name)}</strong><br/>${escapeHtml(
          n.origin || ""
        )} · self ${fmtMs(n.self_ms)} · ${n.calls || 0} calls`;
      } else {
        const edge = hit.ref;
        tip.innerHTML = `<strong>×${edge.calls}</strong> calls · ${fmtMs(edge.time_ms)}`;
      }
      tip.classList.remove("hidden");
      const rect = wrap.getBoundingClientRect();
      tip.style.left = `${e.clientX - rect.left + 12}px`;
      tip.style.top = `${e.clientY - rect.top + 12}px`;
    } else if (tip) tip.classList.add("hidden");
  });
  wrap.addEventListener("pointerup", () => {
    state.callGraph.dragging = false;
  });
  wrap.addEventListener("pointerleave", () => {
    state.callGraph.dragging = false;
    state.callGraph.hover = null;
    const tip = $("cgTooltip");
    if (tip) tip.classList.add("hidden");
    if (state.view === "graph") renderCallGraph();
  });
  wrap.addEventListener("click", (e) => {
    if (state.view !== "graph") return;
    const hit = hitTestCallGraph(e.clientX, e.clientY);
    state.callGraph.selected = hit ? { type: hit.type, id: hit.id } : null;
    renderCallGraph();
    renderCallGraphDetail();
  });
  wrap.addEventListener("dblclick", (e) => {
    if (state.view !== "graph") return;
    const hit = hitTestCallGraph(e.clientX, e.clientY);
    if (hit?.type === "node") {
      state.callGraph.focusId = hit.id;
      rebuildCallGraph();
      layoutCallGraph();
      callGraphFit();
      renderCallGraph();
      renderCallGraphDetail();
      renderViewMeta();
    }
  });
  window.addEventListener("resize", () => {
    if (state.view === "graph") renderCallGraph();
  });
})();

// Timeline controls
$("tlShowLibrary")?.addEventListener("change", (e) => {
  state.timeline.showLibrary = e.target.checked;
  filterTimelineSpans();
  renderTimeline();
});
$("tlZoomIn")?.addEventListener("click", () => timelineZoom(0.7));
$("tlZoomOut")?.addEventListener("click", () => timelineZoom(1.4));
$("tlFit")?.addEventListener("click", () => timelineFit());

(function bindTimelineCanvas() {
  const wrap = $("tlWrap");
  const canvas = $("tlCanvas");
  if (!wrap || !canvas) return;

  wrap.addEventListener(
    "wheel",
    (e) => {
      if (state.view !== "timeline") return;
      e.preventDefault();
      const { w } = tlLayout();
      const rect = canvas.getBoundingClientRect();
      const x = e.clientX - rect.left;
      const anchor = xToMs(x, w);
      timelineZoom(e.deltaY > 0 ? 1.15 : 0.87, anchor);
    },
    { passive: false }
  );

  wrap.addEventListener("pointerdown", (e) => {
    if (state.view !== "timeline") return;
    state.timeline.dragging = true;
    state.timeline.lastX = e.clientX;
    wrap.setPointerCapture?.(e.pointerId);
  });
  wrap.addEventListener("pointermove", (e) => {
    if (state.view !== "timeline") return;
    if (state.timeline.dragging) {
      const { w } = tlLayout();
      const dx = e.clientX - state.timeline.lastX;
      state.timeline.lastX = e.clientX;
      const inner = w - state.timeline.padL - state.timeline.padR;
      const dMs = (-dx / inner) * state.timeline.visibleMs;
      const wall = state.timeline.wallMs || 1;
      state.timeline.offsetMs = Math.max(
        0,
        Math.min(state.timeline.offsetMs + dMs, wall - state.timeline.visibleMs)
      );
      renderTimeline();
      return;
    }
    const hit = hitTestTimeline(e.clientX, e.clientY);
    const hid = hit ? hit.id : null;
    if (hid !== state.timeline.hoverId) {
      state.timeline.hoverId = hid;
      renderTimeline();
    }
    if (hit) showTlTooltip(hit, e.clientX, e.clientY);
    else {
      const tip = $("tlTooltip");
      if (tip) tip.classList.add("hidden");
    }
  });
  wrap.addEventListener("pointerup", (e) => {
    if (state.timeline.dragging) {
      state.timeline.dragging = false;
    }
  });
  wrap.addEventListener("pointerleave", () => {
    state.timeline.dragging = false;
    state.timeline.hoverId = null;
    const tip = $("tlTooltip");
    if (tip) tip.classList.add("hidden");
    if (state.view === "timeline") renderTimeline();
  });
  wrap.addEventListener("click", (e) => {
    if (state.view !== "timeline") return;
    const hit = hitTestTimeline(e.clientX, e.clientY);
    state.timeline.selectedId = hit ? hit.id : null;
    renderTimeline();
    renderTimelineDetail();
  });
  window.addEventListener("resize", () => {
    if (state.view === "timeline") renderTimeline();
  });
})();

async function initSamples() {
  const candidates = [
    "test0_detailed.json",
    "test0_fast.json",
    "rsa_fast.json",
    "video_detailed.json",
    "video_fast.json",
    "mnist_fast.json",
    "calibration_library.json",
    "lib_probe.json",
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

  async function loadSample(name) {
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
  }

  function fillSelect(select) {
    if (!select) return;
    for (const name of found) {
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      select.appendChild(opt);
    }
    select.addEventListener("change", () => loadSample(select.value));
  }

  fillSelect($("sampleSelect"));
}

// Show package version on landing badge when available from a loaded report later
function setHomeVersion(v) {
  const el = $("homeVersion");
  if (el && v) el.textContent = v.startsWith("v") ? v : `v${v}`;
}

initSamples();
