#!/usr/bin/env python3
"""Content pass: deterministic methods over every labelled frame (no link shaping).

For each frame (VisDrone2019-DET-val by default, resized to MAX_EDGE) and each link regime this
runs the real v2 sender/receiver over loopback TCP and evaluates the receiver's reconstruction:
bytes on the wire, PSNR/SSIM/ROI-PSNR, receiver detections vs ground truth.  It also searches the
equal-byte parameters of the three conventional baselines (low-quality JPEG, downscaled JPEG,
progressive JPEG) so that their transmitted bytes match Fixed ROI's transmitted bytes.
Timing is NOT measured here (see experiment_runner.py); content is identical under any link.

Usage: python content_pass.py --images DIR --annotations DIR --out results.jsonl [--limit N]
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from expcommon import (MAX_EDGE, OP_THRESHOLD, REC_THRESHOLD, dets_to_list, dumps, frame_scale,  # noqa: E402
                       load_frame, prf, psnr_ssim, recognised, roi_psnr, visdrone_gt)
from aeropriority.core import TransferConfig  # noqa: E402
from aeropriority.detection import YoloDetector  # noqa: E402
from aeropriority.transport_v2 import HEADER, ReceiverV2, SenderV2, jpeg_bytes  # noqa: E402

REGIMES = {"sufficient": 8000, "constrained": 1500}   # link_kbps used for the sender's capacity rule
FRAMING = 120   # INIT + IMAGE + END framing of a full-frame baseline (measured, approx.)


def base_cfg(**kw) -> TransferConfig:
    params = dict(strategy="adaptive", completion="all", tile_width=128, tile_height=128, preview_edge=384,
                  quality=84, confidence=.15, recognition=REC_THRESHOLD, detail_budget_s=.35, classes=("person",))
    params.update(kw)
    return TransferConfig(**params)


def loopback_transfer(img, cfg, det, method, kbps, baseline=None, options=None):
    ls = socket.create_server(("127.0.0.1", 0))
    a = socket.create_connection(ls.getsockname())
    b, _ = ls.accept()
    ls.close()
    rx = ReceiverV2(det, progressive_analysis=False)
    out = {}
    th = threading.Thread(target=lambda: out.update(rx.run(b)))
    th.start()
    s = SenderV2(img, cfg, det, method=method, link_kbps=kbps, baseline=baseline, **(options or {}))
    s.prepare()
    log = s.transmit(a)
    th.join()
    a.close()
    b.close()
    return s, log, rx


def match_budget(img, method: str, target: int) -> dict:
    """Closest-size encoding parameters for a conventional baseline."""
    payload_target = max(256, target - FRAMING)

    def size_q(q):
        return len(jpeg_bytes(img, q, optimize=True, subsampling=2, progressive=method == "progressive"))

    if method in ("jpeg_lowq", "progressive"):
        lo, hi = 1, 95
        sizes = {}
        while lo < hi:
            mid = (lo + hi + 1) // 2
            sizes[mid] = size_q(mid)
            if sizes[mid] <= payload_target:
                lo = mid
            else:
                hi = mid - 1
        cands = {q: sizes.get(q) or size_q(q) for q in {lo, min(95, lo + 1)}}
        q = min(cands, key=lambda k: abs(cands[k] - payload_target))
        return {"quality": int(q), "scale": 1.0, "subsampling": 2, "payload": int(cands[q])}
    # downscaled: keep quality 84, choose the scale factor
    def size_s(s):
        im = img.resize((max(8, round(img.width * s)), max(8, round(img.height * s))), Image.Resampling.LANCZOS)
        return len(jpeg_bytes(im, 84, optimize=True, subsampling=2))
    from PIL import Image  # noqa: F401
    lo, hi = 0.05, 1.0
    if size_s(1.0) <= payload_target:
        return {"quality": 84, "scale": 1.0, "subsampling": 2, "payload": size_s(1.0)}
    for _ in range(14):
        mid = (lo + hi) / 2
        if size_s(mid) <= payload_target:
            lo = mid
        else:
            hi = mid
    cands = {lo: size_s(lo), hi: size_s(hi)}
    s = min(cands, key=lambda k: abs(cands[k] - payload_target))
    return {"quality": 84, "scale": round(s, 5), "subsampling": 2, "payload": int(cands[s])}


from PIL import Image  # noqa: E402


def evaluate_rx(img, rx, gt, ignore):
    gt_boxes = [g["box"] for g in gt]
    final = dets_to_list(rx.final_detections)
    p, s = psnr_ssim(img, rx.canvas)
    row = {"psnr": p, "ssim": s, "roi_psnr": roi_psnr(img, rx.canvas, gt_boxes), "final_dets": final,
           "recognised": recognised(final, gt_boxes, ignore)}
    for thr in (0.15, OP_THRESHOLD, REC_THRESHOLD):
        tp, fp, fn = prf(final, gt_boxes, ignore, thr)
        row[f"tp@{thr}"], row[f"fp@{thr}"], row[f"fn@{thr}"] = tp, fp, fn
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", required=True)
    ap.add_argument("--annotations", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--model", default=str(HERE.parent / "models" / "yolov8n.onnx"))
    args = ap.parse_args()
    det = YoloDetector(Path(args.model))
    done = set()
    if os.path.exists(args.out):
        done = {json.loads(l)["frame"] for l in open(args.out)}
    files = sorted(Path(args.images).glob("*.jpg"))
    if args.limit:
        files = files[:args.limit]
    cfg = base_cfg()
    with open(args.out, "a") as fh:
        for i, f in enumerate(files):
            if f.stem in done:
                continue
            t_start = time.perf_counter()
            scale = frame_scale(str(f))
            img = load_frame(str(f), MAX_EDGE)
            gt, ignore = visdrone_gt(str(Path(args.annotations) / f"{f.stem}.txt"), scale)
            gt_boxes = [g["box"] for g in gt]
            heights = [b[3] - b[1] for b in gt_boxes]
            orig_dets = dets_to_list(det.predict(img, .15, ("person",)))
            rec = {"frame": f.stem, "image": str(f), "size": img.size, "scale": scale, "n_gt": len(gt),
                   "n_gt_h32": sum(h >= 32 for h in heights), "n_ignore": len(ignore),
                   "original": {"final_dets": orig_dets, "recognised": recognised(orig_dets, gt_boxes, ignore),
                                **{f"{k}@{thr}": v for thr in (0.15, OP_THRESHOLD, REC_THRESHOLD)
                                   for k, v in zip(("tp", "fp", "fn"), prf(orig_dets, gt_boxes, ignore, thr))}},
                   "methods": {}}
            s, log, rx = loopback_transfer(img, cfg, det, "full", REGIMES["constrained"])
            rec["methods"]["full"] = {"bytes": log.stats["app_bytes_sent"], **evaluate_rx(img, rx, gt, ignore)}
            for regime, kbps in REGIMES.items():
                s, log, rx = loopback_transfer(img, cfg, det, "fixed", kbps)
                fixed_bytes = log.stats["app_bytes_sent"]
                rec["methods"][f"fixed@{regime}"] = {
                    "bytes": fixed_bytes, "roi_tiles": log.stats["roi_tiles"], "tiles_sent": log.stats["tiles_sent"],
                    "skipped": log.stats.get("tiles_skipped_preview_covered"), "preview_bytes": log.stats["preview_bytes"],
                    "hints": len(s.hints), "capacity_ratio": log.stats.get("capacity_ratio_initial"),
                    **evaluate_rx(img, rx, gt, ignore)}
                if regime != "constrained":
                    continue   # equal-byte baselines at the sufficient budget are computed by the timed runner
                for m in ("jpeg_lowq", "downscaled", "progressive"):
                    params = match_budget(img, m, fixed_bytes)
                    s2, log2, rx2 = loopback_transfer(img, cfg, det, m, kbps, baseline=params)
                    rec["methods"][f"{m}@{regime}"] = {"bytes": log2.stats["app_bytes_sent"], "params": params,
                                                       "budget": fixed_bytes, **evaluate_rx(img, rx2, gt, ignore)}
            rec["elapsed_s"] = time.perf_counter() - t_start
            fh.write(dumps(rec) + "\n")
            fh.flush()
            if i % 10 == 0:
                print(f"[{i + 1}/{len(files)}] {f.stem} gt={len(gt)} {rec['elapsed_s']:.2f}s", flush=True)


if __name__ == "__main__":
    main()
