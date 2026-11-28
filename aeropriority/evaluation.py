from __future__ import annotations

import csv
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from threading import Event

import numpy as np
from PIL import Image
from skimage.metrics import structural_similarity

from .core import Annotation, Detection, STRATEGIES, TransferConfig, iou
from .datasets import Sample, load
from .protocol import Cancelled, Network
from .transport import Prepared, quiet, receive_from, sender_socket, serve_once


def match(detections, targets, threshold=.5):
    used = set()
    trace = []
    for d in sorted(detections, key=lambda item: -item.confidence):
        overlap, index = max(((iou(d.box, target.box), i) for i, target in enumerate(targets)
                              if i not in used and d.label == target.label), default=(0, -1))
        positive = overlap >= threshold
        if positive:
            used.add(index)
        trace.append((d.confidence, positive))
    return trace


def accuracy(detections, targets, confidence):
    if targets is None:
        return {"precision": None, "recall": None, "tp": None, "fp": None, "fn": None}
    trace = match([d for d in detections if d.confidence >= confidence], targets)
    tp = sum(flag for _, flag in trace)
    fp, fn = len(trace) - tp, len(targets) - tp
    return {"precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None, "tp": tp, "fp": fp, "fn": fn}


def mean_average_precision(rows: list[dict], thresholds=(.5,)) -> float | None:
    cases = [([Detection(**d) for d in row["predictions"]], [Annotation(**a) for a in row["annotations"]])
             for row in rows if row["annotations"] is not None]
    labels = {t.label for _, targets in cases for t in targets}
    aps = []
    for threshold in thresholds:
        for label in labels:
            total = sum(t.label == label for _, targets in cases for t in targets)
            ranked = sorted((prediction for detections, targets in cases
                             for prediction in match([d for d in detections if d.label == label],
                                                     [a for a in targets if a.label == label], threshold)),
                            key=lambda item: -item[0])
            if not ranked:
                aps.append(0.)
                continue
            true_positives = np.cumsum([flag for _, flag in ranked])
            precision = true_positives / np.arange(1, len(ranked) + 1)
            recall = true_positives / total
            aps.append(float(np.mean([np.max(precision[recall >= level], initial=0)
                                      for level in np.linspace(0, 1, 101)])))
    return float(np.mean(aps)) if aps else None


def quality(original: Image.Image, received: Image.Image) -> tuple[float | None, float | None, bool]:
    a, b = np.asarray(original), np.asarray(received)
    peak = 65535 if original.mode == "I;16" else 255
    mse = float(np.mean((a.astype(np.float32) - b.astype(np.float32)) ** 2))
    psnr = float(10 * np.log10(peak ** 2 / mse)) if mse else None
    window = min(7, min(original.size))
    window -= 1 - window % 2
    ssim = None
    if window >= 3:
        ssim = float(structural_similarity(a, b, data_range=peak, win_size=window,
                                          channel_axis=-1 if a.ndim == 3 else None))
    return psnr, ssim, mse == 0


def roi_quality(original, reconstructed, targets):
    values = []
    for item in targets or ():
        crop = (int(np.floor(item.box[0])), int(np.floor(item.box[1])),
                int(np.ceil(item.box[2])), int(np.ceil(item.box[3])))
        values.append(quality(original.crop(crop), reconstructed.crop(crop)))
    psnr = [p for p, _, _ in values if p is not None]
    ssim = [s for _, s, _ in values if s is not None]
    return {"roi_psnr": avg(psnr), "roi_ssim": avg(ssim), "roi_exact_count": sum(exact for _, _, exact in values),
            "roi_count": len(values)}


def avg(values):
    values = [value for value in values if value is not None]
    return sum(values) / len(values) if values else None


def evaluate(samples: list[Sample], config: TransferConfig, network: Network, detector,
             repeats: int, output: Path, stop: Event, emit=quiet) -> dict:
    if not samples or not 1 <= repeats <= 30:
        raise ValueError("Select at least one sample and 1–30 repeats")
    rows = []
    began = datetime.now(timezone.utc).isoformat()
    # Keep one source image in memory and warm the model before the first timed run.
    first_image = load(samples[0])
    detector.predict(first_image, config.confidence, config.classes)
    total = len(samples) * repeats * len(STRATEGIES)
    for index, sample in enumerate(samples):
        original = first_image if index == 0 else load(sample)
        targets = None if sample.annotations is None else tuple(a for a in sample.annotations if a.label in config.classes)
        for repetition in range(repeats):
            offset = (repetition + index) % len(STRATEGIES)
            order = STRATEGIES[offset:] + STRATEGIES[:offset]
            condition = replace(network, seed=network.seed + repetition)
            for strategy in order:
                if stop.is_set():
                    raise Cancelled("Experiment stopped")
                settings = replace(config, strategy=strategy)
                emit(status="Running", completed=len(rows), total=total,
                     message=f"{sample.path.name} · {strategy} · repeat {repetition + 1}")
                prepared = Prepared(sample.path.name, original, settings, detector, sample.dataset, sample.modality)
                with sender_socket("127.0.0.1", 0) as listener, ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(serve_once, listener, prepared, condition, stop, quiet, 10)
                    try:
                        received = receive_from("127.0.0.1", listener.getsockname()[1], detector, stop)
                        sender = future.result(timeout=65)
                    except BaseException:
                        stop.set()
                        raise
                first = next((point for point in received.checkpoints if any(
                    d.confidence >= settings.recognition and (targets is None or any(
                        t.label == d.label and iou(d.box, t.box) >= .5 for t in targets))
                    for d in point["detections"])), None)
                psnr, ssim, exact = quality(original, received.image)
                rows.append({
                    "session": received.session, "image": sample.path.name, "image_path": str(sample.path),
                    "dataset": sample.dataset, "modality": sample.modality, "strategy": strategy,
                    "repeat": repetition + 1, "width": original.width, "height": original.height,
                    "model": getattr(detector, "name", "test-double"), "model_sha256": getattr(detector, "sha256", None),
                    "configuration": asdict(settings), "network": asdict(condition),
                    "netem": sender["netem"], "completion_reason": sender["completion_reason"],
                    "time_s": sender["elapsed_s"], "recognition_s": first["seconds"] if first else None,
                    "recognition_stage": first["stage"] if first else None,
                    "bytes_before_recognition": first["bytes"] if first else None,
                    "recognition_basis": "ground-truth IoU≥0.50" if targets is not None else "detector confidence only",
                    "tx_bytes": sender["bytes_sent"], "rx_bytes": received.report["bytes_received"],
                    "tiles": sender["acknowledged_count"], "tiles_total": received.report["total_tiles"],
                    "application_retries": sender["application_retries"],
                    "application_recovery_bytes": sender["application_recovery_bytes"],
                    "simulated_recovery_bytes": sender["simulated_recovery_bytes"] + received.report["simulated_recovery_bytes"],
                    "psnr": psnr, "ssim": ssim, "image_exact": exact,
                    **roi_quality(original, received.image, targets), **accuracy(received.detections, targets, settings.recognition),
                    "predictions": [asdict(d) for d in received.detections],
                    "annotations": [asdict(a) for a in targets] if targets is not None else None,
                    "tile_order": sender["tile_order"], "windows": sender["batches"],
                })
    unique = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    result = {"id": unique, "created": began, "runs": rows, "summary": summarize(rows)}
    output.mkdir(parents=True, exist_ok=True)
    target = output / f"{unique}.json"
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, allow_nan=False, indent=2), encoding="utf-8")
    temporary.replace(target)
    emit(status="Complete", completed=total, total=total, experiment=unique, message=f"Saved {total} trials")
    return result


def summarize(rows: list[dict]):
    fields = ("time_s", "recognition_s", "bytes_before_recognition", "tx_bytes", "rx_bytes", "tiles",
              "psnr", "ssim", "roi_psnr", "roi_ssim", "application_retries", "application_recovery_bytes",
              "simulated_recovery_bytes")
    result = []
    for strategy in STRATEGIES:
        trials = [r for r in rows if r["strategy"] == strategy]
        tp, fp, fn = (sum(row.get(key) or 0 for row in trials) for key in ("tp", "fp", "fn"))
        result.append({"strategy": strategy, "count": len(trials),
                       "recognized": sum(r["recognition_s"] is not None for r in trials),
                       "labeled_count": sum(r["annotations"] is not None for r in trials),
                       "image_exact_count": sum(r["image_exact"] for r in trials),
                       "roi_exact_count": sum(r["roi_exact_count"] for r in trials),
                       "roi_count": sum(r["roi_count"] for r in trials),
                       "precision": tp / (tp + fp) if tp + fp else None,
                       "recall": tp / (tp + fn) if tp + fn else None,
                       "map50": mean_average_precision(trials),
                       "map50_95": mean_average_precision(trials, np.linspace(.5, .95, 10)),
                       **{field: avg([r[field] for r in trials]) for field in fields}})
    return result


def csv_report(result: dict) -> str:
    buffer = StringIO()
    skip = {"predictions", "annotations", "tile_order", "windows"}
    fields = [k for k in result["runs"][0] if k not in skip]
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    for row in result["runs"]:
        writer.writerow({key: json.dumps(row[key], ensure_ascii=False) if isinstance(row[key], (list, dict))
                         else row[key] for key in fields})
    return buffer.getvalue()


def markdown_report(result: dict) -> str:
    keys = ("time_s", "recognition_s", "bytes_before_recognition", "tx_bytes", "precision", "recall",
            "map50", "map50_95", "psnr", "ssim", "roi_psnr", "roi_ssim", "tiles", "application_recovery_bytes",
            "simulated_recovery_bytes")
    def show(value):
        return f"{value:.3f}" if value is not None else "—"
    lines = ["# AeroPriority experiment", "", f"Run {result['id']} · {result['created']}", "",
             "| Strategy | Trials | Recognized | Time (s) | Recognition (s) | Bytes at recognition | Sent bytes | Precision | Recall | mAP50 | mAP50–95 | PSNR | SSIM | ROI PSNR | ROI SSIM | Tiles | App retry bytes | Simulated recovery bytes |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for row in result["summary"]:
        values = [row["strategy"], str(row["count"]), str(row["recognized"]), *[show(row[key]) for key in keys]]
        lines.append("| " + " | ".join(values) + " |")
    example = result["runs"][0]
    lines += ["", f"Detector {example['model']}. Recognition is averaged over successful trials.",
              "Detection scores use labeled trials. Exact reconstructions have infinite PSNR and are excluded from finite PSNR means.",
              "", "## Trial conditions", "",
              f"- Datasets and modalities: {', '.join(sorted({r['dataset'] + '/' + r['modality'] for r in result['runs']}))}",
              f"- Source images: {len(set(r['image_path'] for r in result['runs']))}",
              f"- Network: `{json.dumps(example['network'], ensure_ascii=False)}`",
              f"- Transfer settings: `{json.dumps({k: v for k, v in example['configuration'].items() if k != 'strategy'}, ensure_ascii=False)}`",
              "", "The CSV contains per-trial measurements and the JSON also contains source annotations, receiver detections, tile order, and window decisions.", ""]
    return "\n".join(lines)
