"use strict";

const $ = id => document.getElementById(id);
const all = selector => [...document.querySelectorAll(selector)];
const labels = {full: "Full Image", fixed: "Fixed ROI", adaptive: "Adaptive AeroPriority"};
const shortLabels = {full: "Full", fixed: "Fixed ROI", adaptive: "Adaptive"};
const strategyColors = {full: "#64748B", fixed: "#D97706", adaptive: "#2563EB"};
const views = {setup: "Setup & Transmit", live: "Live Transmission", results: "Results"};
const glyph = "—";

let defaults, catalog = [], state = {}, records = [], loadedExperiment;
let currentView = "setup", noticeTimer, pollBusy = false, selectedMeta = {};

function node(tag, content, className) {
  const item = document.createElement(tag);
  if (content != null) item.textContent = content;
  if (className) item.className = className;
  return item;
}

function set(id, value) {
  const target = $(id);
  if (!target) return;
  const next = String(value ?? glyph);
  if (target.textContent !== next) target.textContent = next;
}

function alertUser(message) {
  set("notice", message);
  $("notice").hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 6000);
}

async function api(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.error || "Request failed (" + response.status + ")");
  }
  return response.json();
}

const safe = action => async (...args) => {
  try { await action(...args); }
  catch (error) { alertUser(error.message); }
};

function optionList(target, items, keep = target.value) {
  target.replaceChildren(...items.map(([key, value]) => new Option(value, key)));
  if (items.some(([key]) => key === keep)) target.value = keep;
}

function setView() {
  const requested = location.hash.slice(1);
  currentView = views[requested] ? requested : "setup";
  all("[data-view]").forEach(section => { section.hidden = section.dataset.view !== currentView; });
  all("nav a").forEach(link => {
    if (link.hash === "#" + currentView) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  set("breadcrumb", views[currentView]);
  if (currentView === "results") safe(loadHistory)();
  render();
}

function currentSample() {
  return catalog.find(item => item.id === $("source").value);
}

async function scanCatalog() {
  let response = await api("/api/catalog?dataset=local");
  if (!response.items.length) {
    response = await api("/api/catalog?dataset=nomad");
  }
  catalog = response.items;
  optionList($("source"), [["", "Select an image"], ...catalog.map(item => [item.id, item.name])], catalog[0]?.id || "");
  await refreshSelectedImageMeta();
  render();
}

async function uploadImage() {
  const file = $("upload").files[0];
  if (!file) return;
  const form = new FormData();
  form.append("image", file);
  const item = await api("/api/upload", {method: "POST", body: form});
  catalog = [item, ...catalog.filter(c => c.id !== item.id)];
  selectedMeta[item.id] = {
    width: item.width,
    height: item.height,
    file_size: item.file_size,
    mode: item.mode,
    format: item.format,
  };
  optionList($("source"), [["", "Select an image"], ...catalog.map(c => [c.id, c.name])], item.id);
  await refreshSelectedImageMeta();
  render();
}

async function refreshSelectedImageMeta() {
  const sample = currentSample();
  if (!sample) {
    set("meta-dims", glyph);
    set("meta-size", glyph);
    set("meta-format", glyph);
    set("tx-preview-name", "No image selected");
    set("tx-preview-caption", "Upload or select an image");
    return;
  }
  let meta = selectedMeta[sample.id];
  if (!meta) {
    const res = await fetch("/api/catalog/" + sample.id + "/image");
    if (res.ok) {
      meta = {
        width: Number(res.headers.get("X-Image-Width")),
        height: Number(res.headers.get("X-Image-Height")),
        mode: res.headers.get("X-Image-Mode") || "RGB",
        file_size: Number(res.headers.get("X-Image-Size")),
        format: res.headers.get("X-Image-Format") || "IMG",
      };
      selectedMeta[sample.id] = meta;
    }
  }
  if (meta) {
    set("meta-dims", meta.width + " × " + meta.height + " px");
    set("meta-size", bytes(meta.file_size));
    set("meta-format", meta.format + " (" + meta.mode + ")");
    set("tx-preview-name", sample.name);
    set("tx-preview-caption", meta.width + " × " + meta.height + " px · " + meta.mode);
  }
}

function number(id) {
  const field = $(id);
  const result = Number(field.value);
  if (!field.value.trim() || !Number.isFinite(result) || !field.checkValidity()) {
    throw new Error("Invalid value for " + field.closest("label").firstChild.textContent.trim() + ".");
  }
  return result;
}

function buildConfig(strategyOverride = null) {
  const strategy = strategyOverride || $("strategy").value;
  return {
    strategy,
    completion: "all",
    tile_width: 256,
    tile_height: 256,
    preview_edge: 384,
    quality: 84,
    detail_budget_s: 0.35,
    confidence: 0.15,
    recognition: 0.50,
    classes: ["person", "boat", "car", "truck"],
  };
}

function buildNetwork() {
  return {
    mode: "application",
    kbps: number("kbps"),
    delay_ms: number("delay_ms"),
    loss_pct: number("loss_pct"),
    jitter_ms: 0,
    seed: 1729,
  };
}

async function startTransmission() {
  const image = currentSample();
  if (!image) throw new Error("Upload or select an image first.");
  await api("/api/start/local", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      image: image.id,
      image_name: image.name,
      host: "127.0.0.1",
      port: 8765,
      config: buildConfig(),
      network: buildNetwork(),
    }),
  });
  location.hash = "live";
  await poll();
}

async function runComparison() {
  const image = currentSample();
  if (!image) throw new Error("Upload or select an image first.");
  await api("/api/start/experiment", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      images: [image.id],
      repeats: 1,
      config: buildConfig("adaptive"),
      network: buildNetwork(),
    }),
  });
  location.hash = "results";
  await poll();
}

async function stop(name) {
  await api("/api/stop/" + name, {method: "POST"});
  await poll();
}

function chip(id, value, prefix = "") {
  const target = $(id);
  if (!target) return;
  const style = ["Connected", "Transmitting", "Receiving", "Complete", "Running"].includes(value) ? "up" :
    ["Error"].includes(value) ? "fail" : (value === "Idle" || value === "Standby") ? "" : "warn";
  const label = prefix ? prefix + value : value;
  if (target.dataset.value === label) return;
  target.className = "chip " + style;
  target.replaceChildren(node("i", null, "dot"), document.createTextNode(label));
  target.dataset.value = label;
}

function format(value, digits = 1) {
  return value == null ? glyph : Number(value).toLocaleString(undefined, {maximumFractionDigits: digits});
}

function bytes(value) {
  if (value == null) return glyph;
  return value >= 1e6 ? format(value / 1e6, 2) + " MB" :
    value >= 1e3 ? format(value / 1e3, 1) + " KB" : format(value, 0) + " B";
}

function units(value, suffix, digits = 2) {
  return value == null ? glyph : format(value, digits) + " " + suffix;
}

function writeLog(id, logs) {
  const item = $(id);
  const latest = (logs || []).slice(-18).reverse();
  if (!latest.length) {
    item.classList.add("empty");
    set(id, "Session events appear here once transmission starts.");
    return;
  }
  item.classList.remove("empty");
  item.replaceChildren(...latest.map(entry => {
    const row = node("div");
    const clock = node("time", new Date(entry.time * 1000).toLocaleTimeString([], {hour12: false}));
    row.append(clock, node("span", entry.text));
    return row;
  }));
}

function showPicture(id, url, overlays = {}) {
  const stage = $(id);
  if (!stage) return;
  const picture = stage.querySelector("img");
  stage.overlayData = overlays;
  const empty = stage.querySelector(".image-empty");
  if (empty) empty.hidden = Boolean(url);
  if (picture.getAttribute("src") !== (url || null)) {
    if (url) picture.src = url;
    else picture.removeAttribute("src");
  }
  paintOverlay(stage);
}

function paintOverlay(stage) {
  const img = stage.querySelector("img");
  const canvas = stage.querySelector("canvas");
  if (!canvas) return;
  const {width, height} = stage.getBoundingClientRect();
  if (!width || !height) return;
  const scale = Math.min(devicePixelRatio || 1, 2);
  const cw = Math.round(width * scale), ch = Math.round(height * scale);
  if (canvas.width !== cw || canvas.height !== ch) {
    canvas.width = cw;
    canvas.height = ch;
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  ctx.clearRect(0, 0, width, height);
  const data = stage.overlayData;
  if (!data?.width || !img.complete || !img.naturalWidth) return;
  const ratio = Math.min(width / data.width, height / data.height);
  const dx = (width - ratio * data.width) / 2, dy = (height - ratio * data.height) / 2;
  const coordinates = (x, y, w, h) => [dx + x * ratio, dy + y * ratio, w * ratio, h * ratio];
  const tileBox = i => {
    const cols = Math.ceil(data.width / data.tile_width);
    const x = (i % cols) * data.tile_width, y = Math.floor(i / cols) * data.tile_height;
    return coordinates(x, y, Math.min(data.tile_width, data.width - x), Math.min(data.tile_height, data.height - y));
  };

  if (data.coverage && data.total_tiles) {
    const received = new Set(data.received_ids || []);
    const requested = new Set(data.requested_ids || []);
    const inFlight = new Set(data.in_flight_ids || []);
    const qualities = data.tile_qualities || {};
    for (let id = 0; id < data.total_tiles; id++) {
      const box = tileBox(id);
      if (inFlight.has(id)) {
        ctx.setLineDash([]);
        ctx.fillStyle = "rgba(37, 99, 235, 0.24)";
        ctx.strokeStyle = "#2563EB";
        ctx.lineWidth = 2;
      } else if (requested.has(id)) {
        ctx.setLineDash([4, 3]);
        ctx.fillStyle = "rgba(217, 119, 6, 0.20)";
        ctx.strokeStyle = "#D97706";
        ctx.lineWidth = 1.5;
      } else if (received.has(id)) {
        const isLow = qualities[String(id)] === "low" || qualities[id] === "low";
        ctx.setLineDash([]);
        ctx.fillStyle = isLow ? "rgba(100, 116, 139, 0.18)" : "rgba(22, 163, 74, 0.14)";
        ctx.strokeStyle = isLow ? "rgba(100, 116, 139, 0.70)" : "rgba(22, 163, 74, 0.75)";
        ctx.lineWidth = 0.8;
      } else {
        ctx.setLineDash([]);
        ctx.fillStyle = "rgba(148, 163, 184, 0.08)";
        ctx.strokeStyle = "rgba(148, 163, 184, 0.35)";
        ctx.lineWidth = 0.5;
      }
      ctx.fillRect(...box);
      ctx.strokeRect(...box);
    }
  }

  for (const d of data.detections || []) {
    const [x1, y1, x2, y2] = d.box;
    const box = coordinates(x1, y1, x2 - x1, y2 - y1);
    const warning = d.confidence < (data.recognition_threshold || 0.5);
    ctx.strokeStyle = ctx.fillStyle = warning ? "#D97706" : "#DC2626";
    ctx.setLineDash(warning ? [4, 3] : []);
    ctx.lineWidth = 2;
    ctx.strokeRect(...box);
    ctx.font = "11px monospace";
    const caption = d.label + " " + Math.round(d.confidence * 100) + "%";
    const top = Math.max(dy, box[1] - 16);
    ctx.fillRect(box[0], top, ctx.measureText(caption).width + 8, 15);
    ctx.fillStyle = "#FFFFFF";
    ctx.fillText(caption, box[0] + 4, top + 11);
  }
}

function imageURL(side, label) {
  const index = state[side]?.images?.[label];
  return index == null ? "" : "/api/image/" + side + "/" + label + "?rev=" + index;
}

function table(id, headings, rows, empty) {
  const target = $(id);
  if (!target) return;
  if (!rows.length) {
    target.replaceChildren(node("p", empty, "empty"));
    return;
  }
  const contents = node("table");
  const head = contents.createTHead().insertRow();
  headings.forEach(title => { const th = node("th", title); th.scope = "col"; head.append(th); });
  const body = contents.createTBody();
  rows.forEach(values => {
    const row = body.insertRow();
    values.forEach(value => {
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? glyph;
    });
  });
  target.replaceChildren(contents);
}

function render() {
  if (!defaults) return;
  const s = state.sender || {}, r = state.receiver || {}, e = state.experiment || {};
  const selection = currentSample();
  const active = r.active ? r : s.active ? s : (s.session && !r.session) ? s : r.session ? r : s;
  const paired = Boolean(s.session && r.session && s.session === r.session);
  const sScoped = active === s || paired ? s : {};
  const rScoped = active === r || paired ? r : {};
  const tcpState = (s.active || r.active) ? "Connected" :
    (s.status === "Listening" || r.status === "Connecting") ? "Listening" :
    (s.status === "Complete" || r.status === "Complete") ? "Complete" : "Standby";

  chip("hdr-tcp", tcpState, "TCP: ");
  chip("hdr-sender", s.status || "Idle", "Sender: ");
  chip("hdr-receiver", r.status || "Idle", "Receiver: ");

  // Setup preview
  const shown = selection ? "/api/catalog/" + selection.id + "/image" : "";
  showPicture("transmit-preview-stage", shown);

  // Live Transmission
  const recon = imageURL("receiver", "reconstruction");
  const original = imageURL("sender", "source") || shown;
  const totalTiles = rScoped.total_tiles || sScoped.total_tiles || 0;
  const doneTiles = rScoped.session ? (rScoped.received_count ?? 0) : (sScoped.acknowledged_count ?? 0);
  const pct = totalTiles > 0 ? Math.round(doneTiles / totalTiles * 100) : (active.status === "Complete" ? 100 : 0);

  set("mon-progress", active.session ? pct + "%" : "0%");
  set("mon-tiles-sub", active.strategy === "full" ? "Full image frame" : totalTiles + " total · " + doneTiles + " received");
  set("mon-bytes", bytes(sScoped.bytes_sent ?? rScoped.bytes_received ?? 0));
  set("mon-retries", "Retries: " + (sScoped.application_retries ?? 0));
  const activeRate = active.status === "Complete"
    ? (rScoped.mean_rx_kbps ?? sScoped.mean_tx_kbps)
    : (rScoped.current_kbps ?? sScoped.current_kbps ?? rScoped.mean_rx_kbps);
  set("mon-speed", units(activeRate, "kbps", 1));
  const net = active.network || buildNetwork();
  set("mon-link-cfg", (active.status === "Complete" ? "Avg rate · " : "Live · ") +
    "Limit: " + (net.kbps ? format(net.kbps, 0) + " kbps" : "Unlimited") + " · " + net.delay_ms + " ms");
  set("mon-time", units(active.elapsed_s ?? 0, "s", 2));
  set("mon-recog-status", "Recognition: " + (rScoped.recognition_status || "none"));
  set("mon-src-name", sScoped.name || selection?.name || "Sender source");
  chip("mon-strategy-chip", labels[active.strategy || $("strategy").value] || glyph);
  set("mon-recon-status", rScoped.completion_reason ? "Complete (" + rScoped.completion_reason + ")" : (rScoped.status || "Waiting"));

  showPicture("mon-original-stage", original, sScoped.source_detections ? {...sScoped, detections: sScoped.source_detections} : {});
  showPicture("mon-recon-stage", recon, $("overlay").checked && rScoped.session ? {
    ...rScoped,
    in_flight_ids: sScoped.in_flight_ids || [],
    coverage: true,
  } : {});

  table("receiver-table", ["Class", "Confidence", "Bounding Box (x₁, y₁, x₂, y₂)"],
    (rScoped.detections || []).map(d => [d.label, format(d.confidence * 100, 1) + "%", d.box.map(n => Math.round(n)).join(", ")]),
    "No objects detected yet.");

  const reqItems = (rScoped.requested_details || sScoped.feedback_requests || [])
    .slice(0, 12)
    .map(req => "Tile #" + req.id + " (u=" + req.urgency + ")");
  const reqBox = $("mon-req-list");
  if (!reqItems.length) {
    reqBox.className = "pill-list empty";
    reqBox.textContent = "No active tile requests";
  } else {
    reqBox.className = "pill-list";
    reqBox.replaceChildren(...reqItems.map(t => node("span", t, "pill")));
  }

  const log = [...(sScoped.logs || []), ...(rScoped.logs || [])].sort((a, b) => a.time - b.time);
  writeLog("monitor-log", log);

  all("[data-stop]").forEach(btn => {
    btn.disabled = btn.dataset.stop === "local" ? !(s.active || r.active) : !state[btn.dataset.stop]?.active;
  });

  // Results section
  set("res-time", units(rScoped.elapsed_s ?? sScoped.elapsed_s, "s", 2));
  set("res-strategy", labels[active.strategy] || "Latest session");
  const txBytes = sScoped.bytes_sent ?? rScoped.bytes_received;
  const origBytes = rScoped.source_bytes ?? sScoped.source_bytes;
  set("res-bytes", txBytes != null ? bytes(txBytes) + (origBytes ? " / " + bytes(origBytes) : "") : glyph);
  const red = rScoped.data_reduction_pct;
  set("res-reduction", red != null ? "Data reduction: " + format(red, 1) + "%" :
    (totalTiles ? doneTiles + " / " + totalTiles + " tiles" : glyph));
  const avgKbps = rScoped.mean_rx_kbps ?? sScoped.mean_tx_kbps;
  set("res-avg-kbps", units(avgKbps, "kbps", 1));
  set("res-retries", "Retries: " + (sScoped.application_retries ?? 0) + " · Loss: " + format(net.loss_pct, 1) + "%");
  set("res-roi-q", rScoped.roi_psnr != null ? units(rScoped.roi_psnr, "dB", 2) + " (ROI)" :
    (rScoped.full_psnr != null ? units(rScoped.full_psnr, "dB", 2) + " (Full)" : glyph));
  set("res-bg-q", rScoped.bg_psnr != null ? "Background PSNR: " + units(rScoped.bg_psnr, "dB", 2) :
    (rScoped.full_ssim != null ? "SSIM: " + format(rScoped.full_ssim, 4) : "Background PSNR: —"));
  set("res-recog", rScoped.recognition ? units(rScoped.recognition.seconds, "s", 2) : (rScoped.status === "Complete" ? "Not recognized" : glyph));
  set("res-reason", "Completion: " + (rScoped.completion_reason || glyph));
  set("res-dims", rScoped.width ? rScoped.width + " × " + rScoped.height + " px" : glyph);
  set("res-exp-note", e.total ? "Comparison: " + e.completed + " / " + e.total + " trials" : "Click Compare All 3 Strategies");
  set("res-img-meta", rScoped.width ? rScoped.width + " × " + rScoped.height + " px" : "Latest completed transfer");
  $("btn-download-recon").hidden = !recon;
  showPicture("res-final-stage", recon);

  if (e.experiment && e.experiment !== loadedExperiment) {
    loadedExperiment = e.experiment;
    safe(loadHistory)();
  }
}

async function loadHistory() {
  records = await api("/api/history");
  const latest = records[0];
  const charts = $("comparison-charts");
  const exportWrap = $("res-export-wrap");
  charts.replaceChildren();
  exportWrap.replaceChildren();
  if (!latest || !latest.summary?.length) {
    table("comparison-table", ["Strategy", "Time", "Bytes", "Recognition"], [], "Run Compare All 3 Strategies to see side-by-side results.");
    return;
  }
  const link = node("a", "Export CSV", "download");
  link.href = "/api/history/" + latest.id + "/csv";
  exportWrap.append(link);

  const values = latest.summary;
  [["recognition_s", "Time to Recognition", v => units(v, "s", 2)],
   ["tx_bytes", "Total Bytes Transmitted", bytes]].forEach(([key, title, renderer]) => {
    const block = node("div", null, "chart");
    block.append(node("h3", title));
    const top = Math.max(1e-9, ...values.map(r => r[key] || 0));
    values.forEach(r => {
      const row = node("div", null, "chart-row");
      const track = node("span", null, "chart-track");
      const bar = node("i");
      bar.style.width = ((r[key] || 0) / top * 100) + "%";
      bar.style.background = strategyColors[r.strategy] || "#64748B";
      track.append(bar);
      row.append(node("span", shortLabels[r.strategy]), track, node("strong", renderer(r[key])));
      block.append(row);
    });
    charts.append(block);
  });

  table("comparison-table",
    ["Strategy", "Total Time", "Bytes Sent", "Time to Recognition", "PSNR", "SSIM"],
    values.map(r => [
      labels[r.strategy],
      units(r.time_s, "s", 2),
      bytes(r.tx_bytes),
      r.recognition_s != null ? units(r.recognition_s, "s", 2) : "N/A",
      r.psnr != null ? units(r.psnr, "dB", 2) : "N/A",
      r.ssim != null ? format(r.ssim, 3) : "N/A",
    ]),
    "No comparison data yet.");
}

async function poll() {
  if (pollBusy) return;
  pollBusy = true;
  try {
    state = await api("/api/state");
    render();
  } finally {
    pollBusy = false;
  }
}

async function init() {
  defaults = await api("/api/config");
  $("model-dot").classList.add(defaults.model_ready ? "up" : "warn");
  $("model-footer").replaceChildren(
    document.createTextNode(defaults.model_ready ? "YOLO model ready" : "YOLO model missing"),
    node("small", defaults.model_ready ? "CPU ONNX Runtime" : "Run aeropriority model"),
  );

  for (const stage of all(".image-stage")) {
    const resize = new ResizeObserver(() => paintOverlay(stage));
    resize.observe(stage);
    const img = stage.querySelector("img");
    if (img) img.addEventListener("load", () => paintOverlay(stage));
  }

  window.addEventListener("hashchange", setView);
  all("[data-go]").forEach(btn => btn.addEventListener("click", () => { location.hash = btn.dataset.go; }));
  all("[data-stop]").forEach(btn => btn.addEventListener("click", safe(() => stop(btn.dataset.stop))));

  $("btn-start-transmission").addEventListener("click", safe(startTransmission));
  $("btn-compare-all").addEventListener("click", safe(runComparison));
  $("btn-run-comparison").addEventListener("click", safe(runComparison));

  all(".strategy-card").forEach(card => {
    card.addEventListener("click", () => {
      all(".strategy-card").forEach(c => c.classList.remove("selected"));
      card.classList.add("selected");
      $("strategy").value = card.dataset.strategy;
      render();
    });
  });

  const presets = {
    good: {kbps: 8000, delay_ms: 10, loss_pct: 0},
    moderate: {kbps: 1500, delay_ms: 35, loss_pct: 1},
    poor: {kbps: 350, delay_ms: 90, loss_pct: 3},
  };
  all(".preset-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const p = presets[btn.dataset.preset];
      if (!p) return;
      $("kbps").value = p.kbps;
      $("delay_ms").value = p.delay_ms;
      $("loss_pct").value = p.loss_pct;
      render();
    });
  });

  $("upload").addEventListener("change", safe(uploadImage));
  $("source").addEventListener("change", safe(async () => {
    await refreshSelectedImageMeta();
    render();
  }));
  $("overlay").addEventListener("change", render);

  setView();
  await safe(scanCatalog)();
  await safe(loadHistory)();
  await safe(poll)();
  setInterval(safe(poll), 450);
}

safe(init)();
