"use strict";

const $ = id => document.getElementById(id);
const all = selector => [...document.querySelectorAll(selector)];
const labels = {full: "Full Image", fixed: "Fixed ROI", adaptive: "Adaptive AeroPriority"};
const shortLabels = {full: "Full", fixed: "Fixed ROI", adaptive: "Adaptive"};
const strategyColors = {full: "#64748B", fixed: "#D97706", adaptive: "#2563EB"};
const views = {setup: "Configure & Run", results: "Transmission Result", compare: "Strategy Comparison"};
const glyph = "—";

let samples = [], uploadedFile = null, lastSim = null, lastCompare = null, busy = false, noticeTimer;

function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (className) el.className = className;
  return el;
}

function set(id, val) {
  const el = $(id);
  if (el) el.textContent = String(val ?? glyph);
}

function showError(msg) {
  set("notice", msg);
  $("notice").hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 6000);
}

async function api(path, options) {
  const res = await fetch(path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || "Request failed (" + res.status + ")");
  return data;
}

function bytes(v) {
  if (v == null) return glyph;
  return v >= 1e6 ? (v / 1e6).toFixed(2) + " MB" : v >= 1e3 ? (v / 1e3).toFixed(1) + " KB" : v + " B";
}

function setView() {
  const req = location.hash.slice(1);
  const view = views[req] ? req : "setup";
  all("[data-view]").forEach(s => { s.hidden = s.dataset.view !== view; });
  all("nav a").forEach(a => {
    if (a.hash === "#" + view) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  set("breadcrumb", views[view]);
}

function setLoading(isBusy, label = "") {
  busy = isBusy;
  for (const id of ["btn-run-sim", "btn-compare-all", "btn-run-compare-page"]) {
    const btn = $(id);
    if (btn) btn.disabled = isBusy;
  }
  if (isBusy) {
    $("hdr-runtime").className = "chip warn";
    $("hdr-runtime").replaceChildren(node("i", null, "dot"), document.createTextNode(label || "Running…"));
  } else {
    $("hdr-runtime").className = "chip up";
    $("hdr-runtime").replaceChildren(node("i", null, "dot"), document.createTextNode("Serverless Ready"));
  }
}

function readParams() {
  const kbpsRaw = $("kbps").value.trim();
  const delayRaw = $("delay_ms").value.trim();
  const lossRaw = $("loss_pct").value.trim();
  if (!kbpsRaw) throw new Error("Bandwidth is required.");
  if (!delayRaw) throw new Error("Delay is required.");
  if (!lossRaw) throw new Error("Packet loss is required.");
  const kbps = Number(kbpsRaw);
  const delay_ms = Number(delayRaw);
  const loss_pct = Number(lossRaw);
  if (!Number.isFinite(kbps) || kbps < 0) throw new Error("Bandwidth must be >= 0 kbps.");
  if (!Number.isFinite(delay_ms) || delay_ms < 0) throw new Error("Delay must be >= 0 ms.");
  if (!Number.isFinite(loss_pct) || loss_pct < 0 || loss_pct >= 100) throw new Error("Packet loss must be 0–99.9%.");
  return {strategy: $("strategy").value, kbps, delay_ms, loss_pct};
}

function resizeForUpload(file) {
  return new Promise(resolve => {
    const isTiff = /\.tiff?$/i.test(file.name) || file.type === "image/tiff";
    if (isTiff || file.size <= 3.5 * 1024 * 1024) {
      resolve(file);
      return;
    }
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      const maxEdge = 1024;
      const scale = Math.min(1, maxEdge / Math.max(img.naturalWidth, img.naturalHeight));
      const w = Math.max(1, Math.round(img.naturalWidth * scale));
      const h = Math.max(1, Math.round(img.naturalHeight * scale));
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      canvas.getContext("2d").drawImage(img, 0, 0, w, h);
      URL.revokeObjectURL(url);
      canvas.toBlob(blob => {
        if (!blob) { resolve(file); return; }
        const name = file.name.replace(/\.[^.]+$/, "") + ".jpg";
        resolve(new File([blob], name, {type: "image/jpeg"}));
      }, "image/jpeg", 0.9);
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      resolve(file);
    };
    img.src = url;
  });
}

async function buildPayload() {
  const params = readParams();
  const form = new FormData();
  if (uploadedFile) {
    const readyFile = await resizeForUpload(uploadedFile);
    form.append("image", readyFile);
  } else if ($("sample-select").value) {
    form.append("sample_id", $("sample-select").value);
  } else {
    throw new Error("Upload an image or select a sample image first.");
  }
  for (const [k, v] of Object.entries(params)) form.append(k, String(v));
  return form;
}

function showStage(stageId, url, overlay = null) {
  const stage = $(stageId);
  const img = stage.querySelector("img");
  const empty = stage.querySelector(".image-empty");
  if (empty) empty.hidden = Boolean(url);
  if (url) img.src = url;
  else img.removeAttribute("src");
  stage.overlayData = overlay;
  if (stage.querySelector("canvas")) paintOverlay(stage);
}

function paintOverlay(stage) {
  const canvas = stage.querySelector("canvas");
  const img = stage.querySelector("img");
  if (!canvas || !img) return;
  const {width, height} = stage.getBoundingClientRect();
  if (!width || !height) return;
  const scale = Math.min(devicePixelRatio || 1, 2);
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  ctx.clearRect(0, 0, width, height);
  const data = stage.overlayData;
  if (!data || !$("overlay-toggle").checked || !img.complete || !img.naturalWidth) return;

  const ratio = Math.min(width / data.width, height / data.height);
  const dx = (width - ratio * data.width) / 2;
  const dy = (height - ratio * data.height) / 2;
  const coords = (x, y, w, h) => [dx + x * ratio, dy + y * ratio, w * ratio, h * ratio];

  if (data.total_tiles > 0) {
    const cols = Math.ceil(data.width / data.tile_width);
    const qMap = data.tile_qualities || {};
    for (let id = 0; id < data.total_tiles; id++) {
      const x = (id % cols) * data.tile_width;
      const y = Math.floor(id / cols) * data.tile_height;
      const box = coords(x, y, Math.min(data.tile_width, data.width - x), Math.min(data.tile_height, data.height - y));
      const isLow = qMap[String(id)] === "low";
      ctx.fillStyle = isLow ? "rgba(100, 116, 139, 0.16)" : "rgba(22, 163, 74, 0.14)";
      ctx.strokeStyle = isLow ? "rgba(100, 116, 139, 0.65)" : "rgba(22, 163, 74, 0.75)";
      ctx.lineWidth = 0.8;
      ctx.fillRect(...box);
      ctx.strokeRect(...box);
    }
  }

  for (const d of data.receiver_detections || []) {
    const [x1, y1, x2, y2] = d.box;
    const box = coords(x1, y1, x2 - x1, y2 - y1);
    ctx.strokeStyle = ctx.fillStyle = "#DC2626";
    ctx.lineWidth = 2;
    ctx.strokeRect(...box);
    ctx.font = "11px monospace";
    const cap = d.label + " " + Math.round(d.confidence * 100) + "%";
    const top = Math.max(dy, box[1] - 16);
    ctx.fillRect(box[0], top, ctx.measureText(cap).width + 8, 15);
    ctx.fillStyle = "#FFFFFF";
    ctx.fillText(cap, box[0] + 4, top + 11);
  }
}

function renderTable(id, headers, rows, emptyMsg) {
  const wrap = $(id);
  if (!rows.length) {
    wrap.replaceChildren(node("p", emptyMsg, "empty"));
    return;
  }
  const tbl = node("table");
  const thead = tbl.createTHead().insertRow();
  headers.forEach(h => thead.append(node("th", h)));
  const tbody = tbl.createTBody();
  rows.forEach(r => {
    const tr = tbody.insertRow();
    r.forEach(cell => tr.insertCell().textContent = cell ?? glyph);
  });
  wrap.replaceChildren(tbl);
}

function renderLatencyBreakdown(data) {
  const target = $("latency-breakdown");
  if (!data) {
    target.replaceChildren(node("p", "Detailed stage timing is available with protocol v2.", "empty"));
    return;
  }
  const rows = [
    ["Sender preparation", data.sender_preparation_s],
    ["  Detection", data.detection_s],
    ["  ROI selection", data.roi_selection_s],
    ["  Tiling", data.tiling_s],
    ["  Preview / planning encoding", data.encoding_preparation_s],
    ["Preview JPEG encode CPU", data.preview_encode_cpu_s],
    ["Tile JPEG encode CPU (overlaps transmission)", data.tile_encode_cpu_s],
    ["Transmission", data.transmission_s],
    ["Feedback / ACK waiting", data.feedback_wait_s],
    ["Receiver after last data", data.receiver_post_s],
    ["  Final detection", data.final_detection_s],
    ["Progressive inference CPU (overlaps transmission)", data.progressive_inference_s],
    ["End-to-end", data.end_to_end_s]
  ].map(([label, seconds]) => [label, seconds == null ? "—" : (seconds * 1000).toFixed(1) + " ms"]);
  renderTable("latency-breakdown", ["Stage", "Time"], rows, "No timing data.");
}


function renderSimulation(res) {
  lastSim = res;
  const transferTime = res.transfer_s ?? res.elapsed_s;
  const endToEndTime = res.end_to_end_s ?? res.elapsed_s;
  set("res-time", transferTime.toFixed(2) + " s");
  set("res-e2e-time", "End-to-end: " + endToEndTime.toFixed(2) + " s");
  set("res-strategy", "Strategy: " + labels[res.strategy]);
  set("res-bytes", bytes(res.bytes_sent) + " / " + bytes(res.source_bytes));
  set("res-reduction", "vs reference JPEG: " + res.data_reduction_pct.toFixed(1) + "%");
  set("res-kbps", res.mean_tx_kbps.toFixed(1) + " kbps");
  set("res-retries", "Retries: " + res.application_retries + " · Recovery: " + bytes(res.simulated_recovery_bytes));
  set("res-roi-psnr", res.roi_psnr != null ? res.roi_psnr.toFixed(2) + " dB (ROI)" :
    (res.full_psnr != null ? res.full_psnr.toFixed(2) + " dB (Full)" : glyph));
  set("res-bg-psnr", res.bg_psnr != null ? "Background PSNR: " + res.bg_psnr.toFixed(2) + " dB" :
    (res.full_ssim != null ? "SSIM: " + res.full_ssim.toFixed(4) : "Background PSNR: —"));
  set("res-orig-dims", res.width + " × " + res.height + " px");
  set("res-recon-dims", res.width + " × " + res.height + " px · " + res.completion_reason);
  set("res-recog-time", res.first_detection_s != null
    ? "First confidence-qualified detection: " + res.first_detection_s.toFixed(2) + " s"
    : "First detection: —");
  renderLatencyBreakdown(res.latency_breakdown);

  showStage("res-orig-stage", res.original_data_url);
  showStage("res-recon-stage", res.reconstructed_data_url, res);
  $("btn-download-png").disabled = !res.reconstructed_png_b64;

  renderTable("detections-table",
    ["Class", "Confidence", "Bounding Box (x₁, y₁, x₂, y₂)"],
    (res.receiver_detections || []).map(d => [d.label, (d.confidence * 100).toFixed(1) + "%", d.box.map(n => Math.round(n)).join(", ")]),
    "No objects detected above threshold.");
}

function renderComparison(data) {
  lastCompare = data;
  const rows = data.results || [];
  const charts = $("compare-charts");
  charts.replaceChildren();
  [
  ["transfer_s", "Transfer Time", v => v.toFixed(2) + " s"],
  ["bytes_sent", "Bytes Transmitted", bytes],
  ["roi_psnr", "ROI Quality (PSNR)", v =>
    v != null ? v.toFixed(2) + " dB" : "N/A"
  ]].forEach(([key, title, fmt]) => {
    const card = node("div", null, "chart");
    card.append(node("h3", title));
    const getValue = r =>
    key === "transfer_s"
      ? (r.transfer_s ?? r.elapsed_s)
      : (r[key] ?? 0);

    const maxVal = Math.max(
      1e-9,
      ...rows.map(getValue)
    );
    rows.forEach(r => {
      const row = node("div", null, "chart-row");
      const track = node("span", null, "chart-track");
      const bar = node("i");
      bar.style.width = (getValue(r) / maxVal * 100) + "%";
      bar.style.background = strategyColors[r.strategy];
      track.append(bar);
      row.append(node("span", shortLabels[r.strategy]), track, node("strong", getValue(r)));
      card.append(row);
    });
    charts.append(card);
  });

  set("compare-meta", data.name + " · " + data.simulated_dimensions.join("×") + " px · " +
    data.network.kbps + " kbps, " + data.network.delay_ms + " ms, " + data.network.loss_pct + "% loss");
  
  renderTable("compare-table",
    [
      "Strategy",
      "Transfer Time",
      "End-to-End Time",
      "Bytes Sent",
      "Bytes vs Full Image",
      "Avg kbps",
      "ROI PSNR",
      "BG PSNR",
      "Full SSIM"
    ],
    rows.map(r => [
      labels[r.strategy],
      (r.transfer_s ?? r.elapsed_s).toFixed(2) + " s",
      (r.end_to_end_s ?? r.elapsed_s).toFixed(2) + " s",
      bytes(r.bytes_sent),
      r.bytes_vs_full_image_pct == null ? "N/A" :
        (r.bytes_vs_full_image_pct >= 0
          ? r.bytes_vs_full_image_pct.toFixed(1) + "% fewer"
          : Math.abs(r.bytes_vs_full_image_pct).toFixed(1) + "% more"),
      r.mean_tx_kbps.toFixed(1),
      r.roi_psnr != null ? r.roi_psnr.toFixed(2) + " dB" : "N/A",
      r.bg_psnr != null ? r.bg_psnr.toFixed(2) + " dB" : "N/A",
      r.full_ssim != null ? r.full_ssim.toFixed(4) : "N/A",
    ]),
    "Run a comparison to view results."
  );

  $("btn-export-csv").disabled = !rows.length;
}

async function runSimulation() {
  if (busy) return;
  try {
    setLoading(true, "Transmitting…");
    const payload = await buildPayload();
    const res = await api("/api/simulate", {method: "POST", body: payload});
    renderSimulation(res);
    location.hash = "results";
  } catch (err) {
    showError(err.message);
  } finally {
    setLoading(false);
  }
}

async function runComparison() {
  if (busy) return;
  try {
    setLoading(true, "Comparing 3 strategies…");
    const payload = await buildPayload();
    const res = await api("/api/compare", {method: "POST", body: payload});
    renderComparison(res);
    location.hash = "compare";
  } catch (err) {
    showError(err.message);
  } finally {
    setLoading(false);
  }
}

function downloadPng() {
  if (!lastSim?.reconstructed_png_b64) return;
  const bin = atob(lastSim.reconstructed_png_b64);
  const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  const blob = new Blob([arr], {type: "image/png"});
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = (lastSim.name.replace(/\.[^.]+$/, "") || "reconstructed") + "-" + lastSim.strategy + ".png";
  link.click();
  URL.revokeObjectURL(link.href);
}

function exportCsv() {
  if (!lastCompare?.results?.length) return;
  const cols = ["strategy", "elapsed_s", "bytes_sent", "source_bytes", "data_reduction_pct", "mean_tx_kbps", "roi_psnr", "bg_psnr", "full_psnr", "full_ssim", "application_retries"];
  const lines = [cols.join(","), ...lastCompare.results.map(r => cols.map(c => r[c] ?? "").join(","))];
  const blob = new Blob([lines.join("\n")], {type: "text/csv"});
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "aeropriority-comparison.csv";
  link.click();
  URL.revokeObjectURL(link.href);
}

function updateSamplePreview() {
  uploadedFile = null;
  const item = samples.find(s => s.id === $("sample-select").value);
  if (!item) return;
  set("meta-dims", item.width + " × " + item.height + " px");
  set("meta-size", bytes(item.file_size));
  set("meta-format", item.mode);
  set("preview-name", item.name);
  set("preview-caption", item.width + " × " + item.height + " px · " + item.mode);
  showStage("setup-preview-stage", item.preview_url);
}

async function init() {
  window.addEventListener("hashchange", setView);
  all("[data-go]").forEach(b => b.addEventListener("click", () => { location.hash = b.dataset.go; }));

  all(".strategy-card").forEach(card => {
    card.addEventListener("click", () => {
      all(".strategy-card").forEach(c => c.classList.remove("selected"));
      card.classList.add("selected");
      $("strategy").value = card.dataset.strategy;
    });
  });

  const presets = {
    good: {kbps: 8000, delay_ms: 10, loss_pct: 0},
    moderate: {kbps: 1500, delay_ms: 25, loss_pct: 0},
    poor: {kbps: 350, delay_ms: 40, loss_pct: 2},
  };
  all(".preset-btn").forEach(btn => btn.addEventListener("click", () => {
    const p = presets[btn.dataset.preset];
    $("kbps").value = p.kbps;
    $("delay_ms").value = p.delay_ms;
    $("loss_pct").value = p.loss_pct;
  }));

  $("upload").addEventListener("change", () => {
    const file = $("upload").files[0];
    if (!file) return;
    uploadedFile = file;
    const url = URL.createObjectURL(file);
    const probe = new Image();
    probe.onload = () => {
      set("meta-dims", probe.naturalWidth + " × " + probe.naturalHeight + " px");
      set("preview-caption", probe.naturalWidth + " × " + probe.naturalHeight + " px · Local Upload");
    };
    probe.src = url;
    set("meta-size", bytes(file.size));
    set("meta-format", file.type || "Image");
    set("preview-name", file.name);
    showStage("setup-preview-stage", url);
  });

  $("sample-select").addEventListener("change", updateSamplePreview);
  $("overlay-toggle").addEventListener("change", () => paintOverlay($("res-recon-stage")));
  $("res-recon-stage").querySelector("img").addEventListener("load", () => paintOverlay($("res-recon-stage")));
  new ResizeObserver(() => paintOverlay($("res-recon-stage"))).observe($("res-recon-stage"));

  $("btn-run-sim").addEventListener("click", runSimulation);
  $("btn-compare-all").addEventListener("click", runComparison);
  $("btn-run-compare-page").addEventListener("click", runComparison);
  $("btn-download-png").addEventListener("click", downloadPng);
  $("btn-export-csv").addEventListener("click", exportCsv);

  setView();
  try {
    const health = await api("/api/health");
    $("model-dot").classList.add(health.model_ready ? "up" : "warn");
    $("model-footer").replaceChildren(
      document.createTextNode(health.model_ready ? "YOLO model ready" : "YOLO model missing"),
      node("small", "ONNX CPU Runtime"),
    );
    setLoading(false);

    const sData = await api("/api/samples");
    samples = sData.items || [];
    $("sample-select").replaceChildren(...samples.map(s => new Option(s.name + " (" + s.width + "×" + s.height + ")", s.id)));
    if (samples.length) updateSamplePreview();
  } catch (err) {
    showError(err.message);
  }
}

init();
