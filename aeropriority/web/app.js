"use strict";

const $ = id => document.getElementById(id);
const all = selector => [...document.querySelectorAll(selector)];
const labels = {full: "Full image", fixed: "Fixed ROI", adaptive: "AeroPriority adaptive"};
const shortLabels = {full: "Full image", fixed: "Fixed ROI", adaptive: "Adaptive"};
const modes = {application: "Application simulation", direct: "Direct TCP", netem: "Linux tc/netem"};
const views = {overview: "Overview", sender: "Sender", receiver: "Receiver", detection: "AI detection",
  network: "Network", experiments: "Experiments", history: "History"};
const glyph = "—";
let defaults, catalog = [], state = {}, records = [], loadedExperiment, sessionPoints = [], pointSession;
let currentView = "overview", noticeTimer, pollBusy = false, catalogSequence = 0;

function node(tag, content, className) {
  const item = document.createElement(tag);
  if (content != null) item.textContent = content;
  if (className) item.className = className;
  return item;
}

function set(id, value) {
  const target = $(id);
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
  currentView = views[requested] ? requested : "overview";
  all("[data-view]").forEach(section => { section.hidden = section.dataset.view !== currentView; });
  all("nav a").forEach(link => {
    if (link.hash === "#" + currentView) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  set("breadcrumb", views[currentView]);
  if (currentView === "history" || currentView === "experiments") safe(loadHistory)();
  render();
}

function currentSample() {
  return catalog.find(item => item.id === $("source").value);
}

function catalogOptions(preferred = "") {
  optionList($("source"), [["", "Select an image"], ...catalog.map(item => [item.id, item.name])],
    preferred || catalog[0]?.id || "");
  optionList($("experiment-images"), catalog.map(item => [item.id, item.name + (item.annotation ? " · labeled" : "")]),
    $("source").value);
  render();
}

function setModalities() {
  optionList($("modality"), defaults.modalities[$("dataset").value].map(name => [name, name]));
  $("maritime").hidden = $("dataset").value !== "afo";
  $("split").disabled = $("dataset").value !== "afo";
}

async function scanCatalog() {
  const sequence = ++catalogSequence;
  const dataset = $("dataset").value;
  const params = new URLSearchParams({dataset, modality: $("modality").value, root: $("root").value,
    split: dataset === "afo" ? $("split").value : "all"});
  set("catalog-note", "Scanning local files…");
  const response = await api("/api/catalog?" + params);
  if (catalogSequence !== sequence) return;
  catalog = response.items;
  set("catalog-note", response.warnings.length ? response.warnings[0] :
    response.items.length + " available · " + response.items.filter(item => item.annotation).length + " labeled");
  catalogOptions();
}

async function uploadImage() {
  const file = $("upload").files[0];
  if (!file) return;
  const form = new FormData();
  form.append("image", file);
  const item = await api("/api/upload", {method: "POST", body: form});
  ++catalogSequence;
  $("dataset").value = "local";
  $("root").value = "";
  setModalities();
  catalog = [item];
  set("catalog-note", "Uploaded image · no ground-truth annotations");
  catalogOptions(item.id);
}

function number(id) {
  const field = $(id);
  const result = Number(field.value);
  if (!field.value.trim() || !Number.isFinite(result) || !field.checkValidity()) {
    throw new Error("Check the value for " + field.closest("label").firstChild.textContent.trim() + ".");
  }
  return result;
}

function configuration() {
  const config = {strategy: $("strategy").value, completion: $("completion").value,
    classes: $("classes").value.split(",").map(value => value.trim()).filter(Boolean),
    weights: $("weights").value.split(",").map(Number)};
  for (const id of ["tile_width", "tile_height", "tile_budget", "confidence", "recognition",
    "preview_edge", "quality", "analysis_every", "max_batch", "ack_timeout", "ack_retries",
    "detail_budget_s"]) config[id] = number(id);
  return config;
}

function networkSettings() {
  const network = {mode: $("mode").value, interface: $("interface").value.trim() || "lo", schedule: []};
  for (const id of ["kbps", "delay_ms", "loss_pct", "jitter_ms", "seed"]) network[id] = number(id);
  if ($("schedule").value.trim()) {
    network.schedule = $("schedule").value.split(",").map(pair => {
      const values = pair.split(":").map(value => Number(value.trim()));
      if (values.length !== 2 || values.some(value => !Number.isFinite(value))) {
        throw new Error("Use seconds:kbps pairs for the bandwidth schedule.");
      }
      return values;
    });
  }
  return network;
}

async function start(name) {
  const image = currentSample();
  let body;
  if (name === "receiver") {
    body = {host: $("host").value, port: number("receiver-port")};
  } else {
    body = {config: configuration(), network: networkSettings()};
    if (name === "experiment") {
      body.images = [...$("experiment-images").selectedOptions].map(item => item.value);
      body.repeats = number("repeats");
      if (!body.images.length) throw new Error("Select one or more images for the comparison.");
    } else {
      if (!image) throw new Error("Select an image in Sender first.");
      body = {...body, image: image.id, image_name: image.name, host: $("listen").value, port: number("port")};
    }
  }
  await api("/api/start/" + name, {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body)});
  await poll();
}

async function stop(name) {
  await api("/api/stop/" + name, {method: "POST"});
  await poll();
}

function chip(id, value) {
  const target = $(id);
  const style = ["Connected", "Transmitting", "Receiving", "Complete", "Running"].includes(value) ? "up" :
    ["Error"].includes(value) ? "fail" : value === "Idle" ? "" : "warn";
  if (target.dataset.value === value) return;
  target.className = "chip " + style;
  target.replaceChildren(node("i", null, "dot"), document.createTextNode(value));
  target.dataset.value = value;
}

function format(value, digits = 1) {
  return value == null ? glyph : Number(value).toLocaleString(undefined, {maximumFractionDigits: digits});
}

function bytes(value) {
  if (value == null) return glyph;
  return value >= 1e6 ? format(value / 1e6, 2) + " MB" :
    value >= 1e3 ? format(value / 1e3, 1) + " KB" : format(value, 0) + " B";
}

function units(value, suffix, digits = 1) {
  return value == null ? glyph : format(value, digits) + " " + suffix;
}

function writeLog(id, logs) {
  const item = $(id);
  const latest = (logs || []).slice(-14).reverse();
  if (!latest.length) {
    item.classList.add("empty");
    set(id, id === "overview-log" ? "Session events appear here after a transfer starts." : "No session events.");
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
  const picture = stage.querySelector("img");
  stage.overlayData = overlays;
  stage.querySelector(".image-empty").hidden = Boolean(url);
  if (picture.getAttribute("src") !== (url || null)) {
    if (url) picture.src = url;
    else picture.removeAttribute("src");
  }
  paintOverlay(stage);
}

function paintOverlay(stage) {
  const img = stage.querySelector("img");
  const canvas = stage.querySelector("canvas");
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
  function coordinates(x, y, w, h) {
    return [dx + x * ratio, dy + y * ratio, w * ratio, h * ratio];
  }
  function tileBox(i) {
    const columns = Math.ceil(data.width / data.tile_width);
    const x = i % columns * data.tile_width, y = Math.floor(i / columns) * data.tile_height;
    return coordinates(x, y, Math.min(data.tile_width, data.width - x), Math.min(data.tile_height, data.height - y));
  }
  if (data.coverage && data.total_tiles) {
    const high = new Set(data.received_ids || []);
    const requested = new Set(data.requested_ids || []);
    for (let id = 0; id < data.total_tiles; id++) {
      const box = tileBox(id);
      ctx.setLineDash(requested.has(id) ? [4, 3] : []);
      ctx.fillStyle = requested.has(id) ? "#f7c36539" : high.has(id) ? "#53ddc119" : "#0d131d43";
      ctx.strokeStyle = requested.has(id) ? "#ffcf73" : high.has(id) ? "#53ddc184" : "#8399b45e";
      ctx.lineWidth = requested.has(id) ? 1.4 : .6;
      ctx.fillRect(...box);
      ctx.strokeRect(...box);
    }
  }
  for (const detection of data.detections || []) {
    const [x1, y1, x2, y2] = detection.box;
    const box = coordinates(x1, y1, x2 - x1, y2 - y1);
    const warning = detection.confidence < data.recognition_threshold;
    ctx.strokeStyle = ctx.fillStyle = warning ? "#ffd27e" : "#ffa49e";
    ctx.setLineDash(warning ? [4, 3] : []);
    ctx.lineWidth = 1.6;
    ctx.strokeRect(...box);
    ctx.font = "11px monospace";
    const caption = detection.label + " " + Math.round(detection.confidence * 100) + "%";
    const top = Math.max(dy, box[1] - 16);
    ctx.fillRect(box[0], top, ctx.measureText(caption).width + 8, 15);
    ctx.fillStyle = "#151319";
    ctx.fillText(caption, box[0] + 4, top + 11);
  }
}

function imageURL(side, label) {
  const index = state[side]?.images?.[label];
  return index == null ? "" : "/api/image/" + side + "/" + label + "?rev=" + index;
}

function table(id, headings, rows, empty) {
  const target = $(id);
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

function detectionTable(id, list, threshold, includeTiles) {
  const headings = ["Class", "Confidence", "Coordinates (x₁, y₁, x₂, y₂)", "Detail"];
  if (includeTiles) headings.push("Overlapping tiles");
  table(id, headings, (list || []).map(d => {
    const confidence = d.confidence < threshold ? node("span", "Uncertain", "uncertain") : "Above threshold";
    const row = [d.label, format(d.confidence * 100, 1) + "%", d.box.map(n => Math.round(n)).join(", "), confidence];
    if (includeTiles) row.push(d.tiles.join(", ") || glyph);
    return row;
  }), "No detections to display.");
}

function render() {
  if (!defaults) return;
  const s = state.sender || {}, r = state.receiver || {}, e = state.experiment || {};
  const selection = currentSample();
  const receiverOnly = defaults.role === "receiver";
  const senderOnly = defaults.role === "sender";
  const active = r.active ? r : s.active ? s : r.session ? r : s;
  const paired = s.session && r.session && s.session === r.session;
  const shown = selection ? "/api/catalog/" + selection.id + "/image" : "";
  const recon = imageURL("receiver", "reconstruction");
  const original = imageURL("sender", "source");
  const hasTiles = active.total_tiles > 0;
  const doneTiles = active === r ? r.received_count || 0 : s.acknowledged_count || 0;
  const sessionCoverage = hasTiles ? Math.round(doneTiles / active.total_tiles * 100) :
    active.session ? active.status === "Complete" ? 100 : 0 : null;
  let network = active.network;
  if (!network) {
    try { network = networkSettings(); } catch (error) { network = {mode: $("mode").value}; }
  }
  const localDataset = selection ? defaults.datasets[$("dataset").value] : null;
  const activeDataset = defaults.datasets[active.dataset] || active.dataset;
  const log = [...(s.logs || []), ...(r.logs || [])].sort((a, b) => a.time - b.time);
  chip("global-status", active.status || "Idle");
  set("stat-bytes", bytes(s.bytes_sent));
  set("stat-sent", s.acknowledged_count ?? r.received_count);
  set("stat-sent-sub", s.sent_count == null ? "Waiting for transfer" : s.sent_count + " sent this session");
  set("stat-remaining", active.session && hasTiles ? active.total_tiles - doneTiles : null);
  set("stat-detections", r.detections?.length);
  set("context-strategy", labels[active.strategy || $("strategy").value]);
  set("context-dataset", activeDataset || localDataset || defaults.datasets[$("dataset").value]);
  set("context-mode", modes[network.mode]);
  set("context-rate", network.mode === "application" ?
    network.kbps ? format(network.kbps, 0) + " kbps configured" : "Unlimited" : network.mode === "netem" ? "External qdisc" : "Unshaped");
  set("context-delay", network.mode === "application" ? format(network.delay_ms) + " ms configured" : glyph);
  set("progress-value", sessionCoverage == null ? glyph : sessionCoverage + "%");
  $("progress-fill").style.width = (sessionCoverage || 0) + "%";
  $("progress-fill").parentElement.setAttribute("aria-valuenow", sessionCoverage || 0);
  const receiverRelevant = Boolean(recon && (!s.active || paired));
  const shownFeed = receiverRelevant ? recon : original || shown;
  set("feed-name", (receiverRelevant ? r.name : s.name || selection?.name) || "Select a source image");
  const completionLabel = {roi: "ROI complete", bandwidth: "Bandwidth budget reached"};
  set("feed-badge", receiverRelevant ? r.status === "Complete" ? (completionLabel[r.completion_reason] || "Reconstructed") : "Receiving" :
    shownFeed ? "Source image" : "Standby");
  set("feed-caption", receiverRelevant ? r.width + " × " + r.height + " px" :
    original ? s.width + " × " + s.height + " px" : shown ? localDataset : glyph);
  $("feed-legend").hidden = !receiverRelevant || !r.total_tiles;
  showPicture("overview-image", shownFeed, receiverRelevant ? {...r, coverage: true} : {});
  showPicture("sender-image", shown || original);
  showPicture("receiver-image", recon, $("overlay").checked ? {...r, coverage: true} : {});
  showPicture("receiver-preview", imageURL("receiver", "preview"));
  showPicture("detection-image", original, {...s, detections: s.source_detections});
  chip("sender-status", s.status || "Idle");
  chip("receiver-status", r.status || "Idle");
  chip("experiment-status", e.status || "Idle");
  set("receiver-count", r.session && r.strategy === "full" ? "Full-image transfer" : (r.received_count || 0) + " tiles received");
  set("receiver-pending", r.session && r.total_tiles ? (r.requested_ids?.length || 0) + " requested · " +
    (r.total_tiles - (r.received_count || 0)) + " still at preview detail" : "");
  set("detection-model", s.model || "CPU YOLO");
  set("net-tx", bytes(s.bytes_sent));
  set("net-rx", bytes(r.bytes_received));
  set("net-speed", units(r.current_kbps, "kbps"));
  set("net-time", units(active.elapsed_s, "s", 2));
  set("net-observed", active.netem || (r.session ? "Measured receiver application throughput" : "Waiting for a session"));
  set("experiment-note", e.total ? e.completed + " / " + e.total + " trials" : e.error || "Images and transfer settings are selected in Sender.");
  writeLog("overview-log", log);
  writeLog("sender-log", s.logs);
  writeLog("receiver-log", r.logs);
  detectionTable("source-table", s.source_detections, s.recognition_threshold, true);
  detectionTable("receiver-table", r.detections, r.recognition_threshold, false);
  all("[data-start]").forEach(button => {
    const kind = button.dataset.start;
    button.hidden = kind === "local" ? defaults.role !== "both" :
      kind === "receiver" ? senderOnly : receiverOnly;
    button.disabled = kind === "local" ? s.active || r.active :
      Boolean(state[kind]?.active);
  });
  all("[data-stop]").forEach(button => {
    const kind = button.dataset.stop;
    button.hidden = kind === "receiver" ? senderOnly : receiverOnly;
    button.disabled = !state[kind]?.active;
  });
  if (r.session !== pointSession) {
    sessionPoints = [];
    pointSession = r.session;
  }
  if (r.current_kbps != null && r.elapsed_s != null && sessionPoints.at(-1)?.[0] !== r.elapsed_s) {
    sessionPoints.push([r.elapsed_s, r.current_kbps]);
    sessionPoints = sessionPoints.slice(-150);
  }
  if (currentView === "network") lineChart();
  if (e.experiment && e.experiment !== loadedExperiment) {
    loadedExperiment = e.experiment;
    safe(loadHistory)();
  }
}

const metricRows = [
  ["time_s", "Completion time", value => units(value, "s", 2)],
  ["recognition_s", "Time to first recognition", value => units(value, "s", 2)],
  ["bytes_before_recognition", "Bytes before recognition", bytes],
  ["tx_bytes", "Total sent bytes", bytes],
  ["precision", "Precision @ IoU 0.50", value => format(value, 3)],
  ["recall", "Recall @ IoU 0.50", value => format(value, 3)],
  ["map50", "mAP50", value => format(value, 3)],
  ["map50_95", "mAP50–95", value => format(value, 3)],
  ["psnr", "Final PSNR", value => units(value, "dB", 2)],
  ["ssim", "Final SSIM", value => format(value, 3)],
  ["roi_psnr", "ROI PSNR", value => units(value, "dB", 2)],
  ["roi_ssim", "ROI SSIM", value => format(value, 3)],
  ["tiles", "Acknowledged tiles per trial", value => format(value, 1)],
  ["application_retries", "Application retries", value => format(value, 2)],
  ["application_recovery_bytes", "Application recovery bytes", bytes],
  ["simulated_recovery_bytes", "Simulated recovery bytes", bytes],
];

function lineChart() {
  const canvas = $("network-chart");
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!width || !height) return;
  canvas.width = width * devicePixelRatio;
  canvas.height = height * devicePixelRatio;
  const context = canvas.getContext("2d");
  context.scale(devicePixelRatio, devicePixelRatio);
  const left = 42, bottom = height - 22, right = width - 12, top = 12;
  const max = Math.max(10, ...sessionPoints.map(pair => pair[1]));
  const start = sessionPoints[0]?.[0] || 0;
  const end = sessionPoints.at(-1)?.[0] || 0;
  context.font = "10px monospace";
  for (let level = 0; level <= 4; level++) {
    const y = bottom - (bottom - top) * level / 4;
    context.beginPath();
    context.moveTo(left, y);
    context.lineTo(right, y);
    context.strokeStyle = "#293546";
    context.stroke();
    context.fillStyle = "#9aabbd";
    context.fillText(format(max * level / 4, 0), 2, y + 3);
  }
  if (!sessionPoints.length) {
    context.fillText("No throughput samples", left + 8, (top + bottom) / 2);
    return;
  }
  context.beginPath();
  sessionPoints.forEach(([seconds, rate], index) => {
    const x = left + (right - left) * (seconds - start) / Math.max(.001, end - start);
    const y = bottom - (bottom - top) * rate / max;
    if (!index) context.moveTo(x, y);
    else context.lineTo(x, y);
  });
  context.strokeStyle = "#53ddc1";
  context.lineWidth = 2;
  context.stroke();
  context.fillText(format(start) + " s", left, height - 5);
  context.fillText(format(end) + " s", right - 34, height - 5);
}

function comparison() {
  const experiment = records.find(item => item.id === $("comparison-run").value);
  const charts = $("comparison-charts");
  charts.replaceChildren();
  const values = experiment?.summary || [];
  if (values.length) {
    metricRows.slice(0, 3).forEach(([key, heading, renderer]) => {
      const block = node("div", null, "chart");
      block.append(node("h3", heading));
      const top = Math.max(1e-9, ...values.map(row => row[key] || 0));
      values.forEach(row => {
        const item = node("div", null, "chart-row");
        const track = node("span", null, "chart-track");
        const mark = node("i");
        mark.style.width = (row[key] || 0) / top * 100 + "%";
        if (row.strategy === "adaptive") mark.style.background = "var(--teal)";
        if (row.strategy === "full") mark.style.background = "#95a8bd";
        track.append(mark);
        item.append(node("span", shortLabels[row.strategy]), track, node("strong", renderer(row[key])));
        block.append(item);
      });
      charts.append(block);
    });
  }
  const rows = values.length ? [
    ["Recognized trials", ...values.map(row => row.recognized + " / " + row.count)],
    ["Labeled trials", ...values.map(row => row.labeled_count)],
    ["Pixel-exact reconstructions", ...values.map(row => row.image_exact_count)],
    ["Pixel-exact ROI crops", ...values.map(row => row.roi_exact_count + " / " + row.roi_count)],
    ...metricRows.map(([key, title, renderer]) => [title, ...values.map(row => renderer(row[key]))]),
  ] : [];
  table("comparison-table", ["Metric", ...values.map(row => labels[row.strategy])], rows,
    "Run a comparison to see measured results.");
}

function compareHistory() {
  const a = records.find(item => item.id === $("history-a").value);
  const b = records.find(item => item.id === $("history-b").value);
  const rows = a && b ? a.summary.map(sa => {
    const sb = b.summary.find(row => row.strategy === sa.strategy);
    return [labels[sa.strategy], units(sa.time_s, "s", 2), units(sb.time_s, "s", 2),
      sa.recognized + " / " + sa.count, sb.recognized + " / " + sb.count,
      bytes(sa.tx_bytes), bytes(sb.tx_bytes), format(sa.map50, 3), format(sb.map50, 3)];
  }) : [];
  table("history-compare", ["Strategy", "A completion", "B completion", "A recognized", "B recognized",
    "A sent bytes", "B sent bytes", "A mAP50", "B mAP50"], rows, "Save at least two runs to compare them.");
}

function downloads(id) {
  const container = node("div");
  for (const [kind, label] of [["csv", "CSV"], ["report", "Report"]]) {
    const link = node("a", label, "download");
    link.href = "/api/history/" + id + "/" + kind;
    container.append(link);
  }
  return container;
}

async function loadHistory() {
  records = await api("/api/history");
  const options = records.map(item => [item.id, new Date(item.created).toLocaleString() + " · " + item.count + " trials"]);
  optionList($("comparison-run"), options);
  optionList($("history-a"), options);
  optionList($("history-b"), [["", "Select run B"], ...options],
    $("history-b").value || records[1]?.id || "");
  table("history-table", ["Run", "Started", "Images", "Trials", "Exports"], records.map(item => [
    item.id, new Date(item.created).toLocaleString(), item.images, item.count, downloads(item.id),
  ]), "No completed experiments yet.");
  comparison();
  compareHistory();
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
  optionList($("dataset"), Object.entries(defaults.datasets), "nomad");
  const footer = $("model-footer");
  $("model-dot").classList.add(defaults.model_ready ? "up" : "warn");
  footer.replaceChildren(document.createTextNode(defaults.model_ready ? "YOLO detector ready" : "YOLO model missing"),
    node("small", defaults.model_ready ? "CPU inference" : "Run aeropriority model"));
  for (const stage of all(".image-stage")) {
    const resize = new ResizeObserver(() => paintOverlay(stage));
    resize.observe(stage);
    stage.querySelector("img").addEventListener("load", () => paintOverlay(stage));
  }
  window.addEventListener("hashchange", setView);
  all("[data-go]").forEach(button => {
    button.addEventListener("click", () => { location.hash = button.dataset.go; });
  });
  all("[data-start]").forEach(button => button.addEventListener("click", safe(() => start(button.dataset.start))));
  all("[data-stop]").forEach(button => button.addEventListener("click", safe(() => stop(button.dataset.stop))));
  $("dataset").addEventListener("change", safe(async () => {
    $("root").value = "";
    $("classes").value = $("dataset").value === "afo" ? "person, boat" : "person";
    setModalities();
    await scanCatalog();
  }));
  $("modality").addEventListener("change", safe(scanCatalog));
  $("split").addEventListener("change", safe(scanCatalog));
  $("scan").addEventListener("click", safe(scanCatalog));
  $("upload").addEventListener("change", safe(uploadImage));
  $("source").addEventListener("change", () => {
    if ($("source").value) $("experiment-images").value = $("source").value;
    render();
  });
  for (const id of ["mode", "kbps", "delay_ms", "strategy", "overlay"]) $(id).addEventListener("change", render);
  $("port").addEventListener("change", () => { $("receiver-port").value = $("port").value; });
  $("maritime-classes").addEventListener("click", () => {
    $("classes").value = "person, boat, kayak, buoy, sailboat, wind/sup-board";
  });
  $("check-netem").addEventListener("click", safe(async () => {
    const response = await api("/api/network?interface=" + encodeURIComponent($("interface").value));
    set("netem-note", response.status);
  }));
  $("refresh-history").addEventListener("click", safe(loadHistory));
  $("comparison-run").addEventListener("change", comparison);
  $("history-a").addEventListener("change", compareHistory);
  $("history-b").addEventListener("change", compareHistory);
  if (defaults.role === "receiver") {
    ["sender", "detection", "experiments"].forEach(name => { document.querySelector("nav a[href='#" + name + "']").hidden = true; });
    all("[data-go]").forEach(button => { button.hidden = true; });
    if (!location.hash) location.hash = "receiver";
  } else if (defaults.role === "sender") {
    document.querySelector("nav a[href='#receiver']").hidden = true;
    if (!location.hash) location.hash = "sender";
  }
  setModalities();
  setView();
  if (defaults.role !== "receiver") await safe(scanCatalog)();
  await safe(poll)();
  setInterval(safe(poll), 450);
}

safe(init)();
