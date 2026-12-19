"""Vercel-compatible serverless Flask entrypoint for AeroPriority CNProject."""

from __future__ import annotations

import base64
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from io import BytesIO
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_from_directory
from PIL import Image
from werkzeug.exceptions import HTTPException

from aeropriority.core import (
    STRATEGIES,
    TransferConfig,
    display_rgb,
    encode,
    open_image,
    validate_image_size,
)
from aeropriority.detection import DEFAULT_MODEL, get_detector
from aeropriority.evaluation import background_quality, quality, roi_quality
from aeropriority.protocol import Network
from aeropriority.transport import Prepared, preview_of, receive_from, sender_socket, serve_once
from aeropriority.transport_v2 import METHODS as V2_METHODS, ReceiverV2, SenderV2
from aeropriority.linkproxy import LinkProxy
import socket as _socket

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"
UPLOADS_DIR = ROOT / "uploads"
MODEL_PATH = Path(os.environ.get("AEROPRIORITY_MODEL_PATH", str(DEFAULT_MODEL)))
MAX_UPLOAD_BYTES = 10 << 20  # 10 MiB
MAX_SIM_EDGE = int(os.environ.get("AEROPRIORITY_MAX_EDGE", "1024"))


def _to_data_url(image: Image.Image, fmt: str = "jpeg", max_edge: int = 1200) -> str:
    vis = preview_of(display_rgb(image), max_edge) if max_edge else display_rgb(image)
    raw = encode(vis, 88, fmt)
    mime = "image/jpeg" if fmt == "jpeg" else "image/png"
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def _to_png_b64(image: Image.Image) -> str:
    return base64.b64encode(encode(image, 100, "png")).decode("ascii")


def _sample_catalog() -> dict[str, Path]:
    if not UPLOADS_DIR.is_dir():
        return {}
    return {
        p.stem: p
        for p in sorted(UPLOADS_DIR.iterdir())
        if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff")
    }


def _load_input_image() -> tuple[str, Image.Image, int, tuple[int, int]]:
    if request.files and "image" in request.files:
        incoming = request.files["image"]
        raw = incoming.read()
        if not raw:
            raise ValueError("Uploaded image file is empty")
        if len(raw) > MAX_UPLOAD_BYTES:
            raise ValueError(f"Uploaded file exceeds {MAX_UPLOAD_BYTES >> 20} MiB limit")
        img = open_image(BytesIO(raw), orient=True)
        name = Path((incoming.filename or "uploaded.png").replace("\\", "/")).name or "uploaded.png"
        file_bytes = len(raw)
    else:
        data = request.get_json(silent=True) or request.form or {}
        sample_id = str(data.get("sample_id", "")).strip()
        catalog = _sample_catalog()
        if not sample_id or sample_id not in catalog:
            raise ValueError("Provide a valid uploaded image or sample_id")
        path = catalog[sample_id]
        img = open_image(path, orient=True)
        name = path.name
        file_bytes = path.stat().st_size

    validate_image_size(img.width, img.height)
    orig_dims = img.size
    if MAX_SIM_EDGE > 0 and max(img.size) > MAX_SIM_EDGE:
        img = preview_of(img, MAX_SIM_EDGE)
    return name, img, file_bytes, orig_dims


def _protocol() -> str:
    data = request.get_json(silent=True) or request.form or {}
    proto = str(data.get("protocol", os.environ.get("AEROPRIORITY_PROTOCOL", "v2"))).strip().lower()
    if proto not in ("v1", "v2"):
        raise ValueError("protocol must be 'v1' or 'v2'")
    return proto


def _elapsed(t: dict, start: str, end: str) -> float:
    """Return a non-negative elapsed interval when both monotonic timestamps exist."""
    if start not in t or end not in t:
        return 0.0
    return max(0.0, float(t[end]) - float(t[start]))


def _parse_params() -> tuple[TransferConfig, Network]:
    data = request.get_json(silent=True) or request.form or {}
    strategy = str(data.get("strategy", "adaptive")).strip().lower()
    if strategy not in STRATEGIES:
        raise ValueError(f"Invalid strategy {strategy!r}; choose from {', '.join(STRATEGIES)}")

    kbps = float(data.get("kbps", 1500))
    delay_ms = float(data.get("delay_ms", 25))
    loss_pct = float(data.get("loss_pct", 0))
    seed = int(float(data.get("seed", 1729)))
    tile_w = int(float(data.get("tile_width", 128)))
    tile_h = int(float(data.get("tile_height", 128)))
    confidence = float(data.get("confidence", 0.15))
    detail_budget_s = float(data.get("detail_budget_s", 0.35))

    cfg = TransferConfig(
        strategy=strategy,
        completion="all",
        tile_width=tile_w,
        tile_height=tile_h,
        preview_edge=384,
        quality=84,
        confidence=confidence,
        recognition=0.50,
        detail_budget_s=detail_budget_s,
        classes=("person", "boat", "car", "truck"),
    )
    net = Network(
        mode="direct" if kbps == 0 else "application",
        kbps=kbps,
        delay_ms=delay_ms,
        loss_pct=loss_pct,
        jitter_ms=0.0,
        seed=seed,
    )
    return cfg, net


def _run_loopback_transfer(name: str, image: Image.Image, cfg: TransferConfig, net: Network, detector) -> dict:
    prep = Prepared(name, image, cfg, detector)
    events: list[dict] = []
    stop = threading.Event()

    with sender_socket("127.0.0.1", 0) as listener:
        port = listener.getsockname()[1]
        with ThreadPoolExecutor(max_workers=2) as pool:
            s_fut = pool.submit(serve_once, listener, prep, net, stop, lambda **kw: events.append(kw))
            r_fut = pool.submit(receive_from, "127.0.0.1", port, detector, stop)
            received = r_fut.result(timeout=45)
            sender_summary = s_fut.result(timeout=45)

    full_psnr, full_ssim, _ = quality(image, received.image)
    boxes = [d.box for d in prep.detections] or [d.box for d in received.detections]
    roi_m = roi_quality(image, received.image, [type("_B", (), {"box": b})() for b in boxes])
    bg_psnr = background_quality(image, received.image, boxes)

    tx_bytes = int(sender_summary["bytes_sent"])
    src_bytes = int(prep.source_bytes)
    reduction_pct = ((src_bytes - tx_bytes) / src_bytes * 100.0) if src_bytes > 0 else 0.0

    last_qualities = {}
    for ev in events:
        if "tile_qualities" in ev:
            last_qualities = {str(k): v for k, v in ev["tile_qualities"].items()}

    preview_img = preview_of(image, cfg.preview_edge) if cfg.strategy != "full" else None

    return {
        "strategy": cfg.strategy,
        "name": name,
        "width": image.width,
        "height": image.height,
        "mode": image.mode,
        "tile_width": cfg.tile_width,
        "tile_height": cfg.tile_height,
        "total_tiles": len(prep.tiles),
        "acknowledged_count": int(sender_summary["acknowledged_count"]),
        "completion_reason": sender_summary["completion_reason"],
        "elapsed_s": round(float(sender_summary["elapsed_s"]), 4),
        "end_to_end_s": round(float(sender_summary["end_to_end_s"]), 4),
        "source_bytes": src_bytes,
        "bytes_sent": tx_bytes,
        "data_reduction_pct": round(reduction_pct, 2),
        "mean_tx_kbps": round(float(sender_summary["mean_tx_kbps"]), 2),
        "application_retries": int(sender_summary["application_retries"]),
        "simulated_recovery_bytes": int(sender_summary["simulated_recovery_bytes"]),
        # This web path has no ground-truth annotations. Report first detection,
        # not verified Time-to-Recognition.
        "first_detection_s": (
            round(float(received.report["first_detection"]["seconds"]), 4)
            if received.report.get("first_detection")
            else None
        ),
        "first_detection_status": received.report.get("recognition_status", "none"),
        "full_psnr": round(full_psnr, 2) if full_psnr is not None else None,
        "full_ssim": round(full_ssim, 4) if full_ssim is not None else None,
        "roi_psnr": round(roi_m["roi_psnr"], 2) if roi_m["roi_psnr"] is not None else None,
        "roi_ssim": round(roi_m["roi_ssim"], 4) if roi_m["roi_ssim"] is not None else None,
        "bg_psnr": round(bg_psnr, 2) if bg_psnr is not None else None,
        "tile_qualities": last_qualities,
        "tile_order": sender_summary["tile_order"],
        "source_detections": [asdict(d) for d in prep.detections],
        "receiver_detections": [asdict(d) for d in received.detections],
        "original_data_url": _to_data_url(image, "jpeg"),
        "preview_data_url": _to_data_url(preview_img, "jpeg") if preview_img is not None else None,
        "reconstructed_data_url": _to_data_url(received.image, "jpeg"),
        "reconstructed_png_b64": _to_png_b64(received.image),
    }


def _run_loopback_transfer_v2(name: str, image: Image.Image, cfg: TransferConfig, net: Network, detector) -> dict:
    """Protocol v2 (pipelined) over loopback TCP through the in-process LinkProxy link model."""
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    listener = _socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    out: dict = {}

    def sender_job():
        conn, _ = listener.accept()
        listener.close()
        sender = SenderV2(image, cfg, detector, method=cfg.strategy, link_kbps=net.kbps if net.mode == "application" else 0,
                          name=name)
        sender.prepare()
        out["log"] = sender.transmit(conn)
        out["sender"] = sender
        conn.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(sender_job)
        proxy = LinkProxy(("127.0.0.1", port), net) if net.mode == "application" else None
        sock = _socket.create_connection(proxy.address if proxy else ("127.0.0.1", port), timeout=60)
        rx = ReceiverV2(detector)
        res = rx.run(sock)
        sock.close()
        fut.result(timeout=120)
    if proxy is not None:
        proxy.close()
    log, sender = out["log"], out["sender"]
    t0 = log.t["t0"]
    e2e = res["t"]["final_end"] - t0
    transfer = max(1e-6, res["t"]["last_data_rx"] - log.t["tx_start"])
    full_psnr, full_ssim, _ = quality(image, rx.canvas)
    boxes = [d.box for d in sender.hints] or [d.box for d in rx.final_detections]
    roi_m = roi_quality(image, rx.canvas, [type("_B", (), {"box": b})() for b in boxes])
    bg_psnr = background_quality(image, rx.canvas, boxes)
    tx_bytes = int(log.stats["app_bytes_sent"])
    src_bytes = len(encode(image, cfg.quality, "jpeg"))   # reference size of the Full Image JPEG (not timed)
    first_detection = next(
        (c for c in sorted(rx.checkpoints, key=lambda c: c["t_end"])
         if any(d.confidence >= cfg.recognition for d in c["detections"])),
        None,
    )
    # perf_counter is shared by sender/receiver in this same-process loopback demo.
    t = log.t
    latency_breakdown = {
        "sender_preparation_s": round(_elapsed(t, "t0", "tx_start"), 6),
        "detection_s": round(_elapsed(t, "det_start", "det_end"), 6),
        "roi_selection_s": round(_elapsed(t, "roi_start", "roi_end"), 6),
        "tiling_s": round(_elapsed(t, "tile_start", "tile_end"), 6),
        "encoding_preparation_s": round(_elapsed(t, "enc_start", "enc_end"), 6),
        # Tile JPEG encoding is lazy and overlaps the transmission interval.
        "tile_encode_cpu_s": round(float(log.stats.get("tile_encode_cpu_s", 0.0)), 6),
        "preview_encode_cpu_s": round(max(
            0.0,
            float(log.stats.get("encode_cpu_total_s", 0.0)) -
            float(log.stats.get("tile_encode_cpu_s", 0.0))
        ), 6),
        "transmission_s": round(transfer, 6),
        "feedback_wait_s": 0.0,
        "receiver_post_s": round(max(0.0, float(res["t"]["final_end"]) - float(res["t"]["last_data_rx"])), 6),
        "final_detection_s": round(_elapsed(res["t"], "final_start", "final_end"), 6),
        "progressive_inference_s": round(sum(
            max(0.0, float(c["t_end"]) - float(c["t_start"]))
            for c in rx.checkpoints if c.get("stage") != "final"
        ), 6),
        "end_to_end_s": round(e2e, 6),
    }
    # Every tile is labelled: "high" only if a native-resolution tile arrived; preview-covered or
    # downsampled tiles show preview/background quality ("low"), so the overlay never paints them green.
    high = {ident for kind, ident, _, _, _, q, div in log.frames if kind == "TILE" and div == 1}
    qualities = {str(t.id): ("high" if t.id in high else "low") for t in sender.tiles}
    return {
        "protocol": "v2", "strategy": cfg.strategy, "name": name, "width": image.width, "height": image.height,
        "mode": image.mode, "tile_width": cfg.tile_width, "tile_height": cfg.tile_height,
        "total_tiles": len(sender.tiles), "acknowledged_count": int(log.stats["tiles_sent"]),
        "completion_reason": "all", "elapsed_s": round(e2e, 4), "end_to_end_s": round(e2e, 4),
        "transfer_s": round(transfer, 4), "source_bytes": src_bytes, "bytes_sent": tx_bytes,
        "data_reduction_pct": round((src_bytes - tx_bytes) / src_bytes * 100.0, 2) if src_bytes else 0.0,
        "mean_tx_kbps": round(tx_bytes * 8 / 1000 / transfer, 2), "application_retries": 0,
        "simulated_recovery_bytes": int((proxy.stats() if proxy else {}).get("simulated_retransmitted_bytes", 0)),
        "first_detection_s": round(first_detection["t_end"] - t0, 4) if first_detection else None,
        "first_detection_status": "confidence_threshold_met" if first_detection else "none",
        "latency_breakdown": latency_breakdown,
        "full_psnr": round(full_psnr, 2) if full_psnr is not None else None,
        "full_ssim": round(full_ssim, 4) if full_ssim is not None else None,
        "roi_psnr": round(roi_m["roi_psnr"], 2) if roi_m["roi_psnr"] is not None else None,
        "roi_ssim": round(roi_m["roi_ssim"], 4) if roi_m["roi_ssim"] is not None else None,
        "bg_psnr": round(bg_psnr, 2) if bg_psnr is not None else None,
        "tile_qualities": qualities, "tile_order": [f[1] for f in log.frames if f[0] == "TILE"],
        "adaptive_diagnostics": {
            "feedback_messages": log.stats.get("feedback_messages", 0),
            "feedback_requested_tiles": log.stats.get("feedback_requested_tiles", 0),
            "feedback_detected_objects": log.stats.get("feedback_detected_objects", 0),
            "order_rebuilds": log.stats.get("adaptive_order_rebuilds", 0),
            "tile_encode_cpu_s": log.stats.get("tile_encode_cpu_s", 0),
            "encode_cpu_total_s": log.stats.get("encode_cpu_total_s", 0),
            "roi_tile_bytes": log.stats.get("roi_tile_bytes", 0),
            "background_tile_bytes": log.stats.get("background_tile_bytes", 0)
        },
        "source_detections": [asdict(d) for d in sender.hints],
        "receiver_detections": [asdict(d) for d in rx.final_detections],
        "original_data_url": _to_data_url(image, "jpeg"),
        "preview_data_url": _to_data_url(preview_of(image, cfg.preview_edge), "jpeg") if cfg.strategy != "full" else None,
        "reconstructed_data_url": _to_data_url(rx.canvas, "jpeg"),
        "reconstructed_png_b64": _to_png_b64(rx.canvas),
    }


def create_serverless_app() -> Flask:
    application = Flask(__name__, static_folder=None)
    application.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + (1 << 20)

    @application.errorhandler(ValueError)
    @application.errorhandler(TypeError)
    @application.errorhandler(KeyError)
    def handle_bad_request(err):
        return jsonify(error=str(err)), 400

    @application.errorhandler(FileNotFoundError)
    def handle_not_found(err):
        return jsonify(error=str(err)), 404

    @application.errorhandler(Exception)
    def handle_server_error(err):
        if isinstance(err, HTTPException):
            return jsonify(error=err.description), err.code
        log.exception("Unhandled error in serverless app")
        return jsonify(error=f"Internal server error: {err}"), 500

    @application.get("/")
    def index():
        return send_from_directory(WEB_DIR, "index.html")

    @application.get("/static/<path:filename>")
    def static_assets(filename: str):
        return send_from_directory(WEB_DIR, filename)

    @application.get("/api/health")
    def health():
        return jsonify(
            status="ok",
            runtime="serverless",
            model_ready=MODEL_PATH.is_file(),
            model_path=MODEL_PATH.name,
            strategies=list(STRATEGIES),
        )

    @application.get("/api/samples")
    def samples():
        items = []
        for sid, path in _sample_catalog().items():
            try:
                img = open_image(path, orient=True)
                items.append(
                    {
                        "id": sid,
                        "name": path.name,
                        "width": img.width,
                        "height": img.height,
                        "mode": img.mode,
                        "file_size": path.stat().st_size,
                        "preview_url": f"/api/samples/{sid}/image",
                    }
                )
            except Exception as exc:
                log.warning("Skipping invalid sample %s: %s", path.name, exc)
        resp = jsonify(items=items)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @application.get("/api/samples/<sample_id>/image")
    def sample_preview(sample_id: str):
        catalog = _sample_catalog()
        if sample_id not in catalog:
            return jsonify(error="Sample not found"), 404
        img = open_image(catalog[sample_id], orient=True)
        return Response(encode(preview_of(display_rgb(img), 1200), 88, "jpeg"), mimetype="image/jpeg")

    @application.post("/api/simulate")
    def simulate():
        if not MODEL_PATH.is_file():
            return jsonify(error=f"YOLO ONNX model not found at {MODEL_PATH}"), 500
        name, img, file_bytes, orig_dims = _load_input_image()
        cfg, net = _parse_params()
        detector = get_detector(MODEL_PATH)
        runner = _run_loopback_transfer_v2 if _protocol() == "v2" else _run_loopback_transfer
        result = runner(name, img, cfg, net, detector)
        result["uploaded_file_bytes"] = file_bytes
        result["original_dimensions"] = list(orig_dims)
        result["network"] = {
            "mode": net.mode,
            "kbps": net.kbps,
            "delay_ms": net.delay_ms,
            "loss_pct": net.loss_pct,
        }
        return jsonify(result)

    @application.post("/api/compare")
    def compare():
        if not MODEL_PATH.is_file():
            return jsonify(error=f"YOLO ONNX model not found at {MODEL_PATH}"), 500
        name, img, file_bytes, orig_dims = _load_input_image()
        base_cfg, net = _parse_params()
        detector = get_detector(MODEL_PATH)
        runs = []
        for strat in STRATEGIES:
            cfg = TransferConfig(
                strategy=strat,
                completion="all",
                tile_width=base_cfg.tile_width,
                tile_height=base_cfg.tile_height,
                preview_edge=base_cfg.preview_edge,
                quality=base_cfg.quality,
                confidence=base_cfg.confidence,
                recognition=base_cfg.recognition,
                detail_budget_s=base_cfg.detail_budget_s,
                classes=base_cfg.classes,
            )
            runner = _run_loopback_transfer_v2 if _protocol() == "v2" else _run_loopback_transfer
            runs.append(runner(name, img, cfg, net, detector))

        # Compare actual application bytes against the Full Image strategy, not
        # against a raw JPEG reference that excludes protocol framing.
        full_row = next((r for r in runs if r.get("strategy") == "full"), None)
        full_bytes = int(full_row["bytes_sent"]) if full_row else 0
        for row in runs:
            row["full_image_bytes"] = full_bytes
            row["bytes_vs_full_image_pct"] = (
                round((full_bytes - int(row["bytes_sent"])) / full_bytes * 100.0, 2)
                if full_bytes else None
            )
            row["bytes_vs_full_image_delta"] = int(row["bytes_sent"]) - full_bytes if full_bytes else None

        return jsonify(
            name=name,
            uploaded_file_bytes=file_bytes,
            original_dimensions=list(orig_dims),
            simulated_dimensions=[img.width, img.height],
            network={"mode": net.mode, "kbps": net.kbps, "delay_ms": net.delay_ms, "loss_pct": net.loss_pct},
            results=runs,
        )

    return application


app = create_serverless_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8000")), debug=False)
