"""Shared helpers for the experiment runner: frame loading, ground truth, metrics."""
from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

MAX_EDGE = 1024          # identical to AEROPRIORITY_MAX_EDGE used by the web /api/compare path
OP_THRESHOLD = 0.25      # operating threshold for precision / recall / F1
REC_THRESHOLD = 0.50     # project "recognition" threshold (TransferConfig.recognition)
IOU_MATCH = 0.50
PERSON_CATS = (1, 2)     # VisDrone pedestrian, people -> person


def iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def ioa(a, region) -> float:
    """Fraction of box a covered by region."""
    ix = max(0.0, min(a[2], region[2]) - max(a[0], region[0]))
    iy = max(0.0, min(a[3], region[3]) - max(a[1], region[1]))
    area = max(1e-9, (a[2] - a[0]) * (a[3] - a[1]))
    return ix * iy / area


@lru_cache(maxsize=64)
def load_frame(path: str, max_edge: int = MAX_EDGE) -> Image.Image:
    with Image.open(path) as im:
        im = im.convert("RGB")
        s = min(max_edge / max(im.size), 1.0)
        if s < 1.0:
            im = im.resize((round(im.width * s), round(im.height * s)), Image.Resampling.LANCZOS)
        return im.copy()


def frame_scale(path: str, max_edge: int = MAX_EDGE) -> float:
    with Image.open(path) as im:
        return min(max_edge / max(im.size), 1.0)


def visdrone_gt(ann_path: str, scale: float):
    """Return (person boxes, ignore regions) in the resized frame's pixel coordinates."""
    gt, ignore = [], []
    for line in Path(ann_path).read_text().splitlines():
        parts = [p for p in line.strip().split(",") if p != ""]
        if len(parts) < 6:
            continue
        x, y, w, h, score, cat = (int(v) for v in parts[:6])
        occl = int(parts[7]) if len(parts) > 7 else 0
        box = (x * scale, y * scale, (x + w) * scale, (y + h) * scale)
        if cat == 0 or score == 0:
            ignore.append(box)
        elif cat in PERSON_CATS:
            gt.append({"box": box, "occlusion": occl})
    return gt, ignore


def filter_ignored(dets, ignore):
    return [d for d in dets if not any(ioa(d[:4], r) >= 0.5 for r in ignore)]


def match(dets, gt_boxes, thr_iou=IOU_MATCH):
    """Greedy confidence-ordered one-to-one matching. dets: [x1,y1,x2,y2,conf]. Returns [(conf, tp, gt_index)]."""
    used = set()
    out = []
    for d in sorted(dets, key=lambda v: -v[4]):
        best, bi = 0.0, -1
        for i, g in enumerate(gt_boxes):
            if i in used:
                continue
            v = iou(d[:4], g)
            if v > best:
                best, bi = v, i
        if best >= thr_iou:
            used.add(bi)
            out.append((d[4], True, bi))
        else:
            out.append((d[4], False, -1))
    return out


def prf(dets, gt_boxes, ignore, thr):
    dd = filter_ignored([d for d in dets if d[4] >= thr], ignore)
    m = match(dd, gt_boxes)
    tp = sum(1 for _, ok, _ in m if ok)
    fp = len(m) - tp
    fn = len(gt_boxes) - tp
    return tp, fp, fn


def ap_pooled(cases) -> float | None:
    """VOC-style 101-point interpolated AP@0.5 pooled over images.
    cases: iterable of (dets [x1,y1,x2,y2,conf], gt_boxes, ignore)."""
    ranked, total = [], 0
    for dets, gt_boxes, ignore in cases:
        total += len(gt_boxes)
        ranked += [(c, ok) for c, ok, _ in match(filter_ignored(dets, ignore), gt_boxes)]
    if total == 0:
        return None
    if not ranked:
        return 0.0
    ranked.sort(key=lambda v: -v[0])
    tps = np.cumsum([1 if ok else 0 for _, ok in ranked])
    precision = tps / np.arange(1, len(ranked) + 1)
    recall = tps / total
    return float(np.mean([np.max(precision[recall >= r], initial=0) for r in np.linspace(0, 1, 101)]))


def recognised(dets, gt_boxes, ignore, thr=REC_THRESHOLD) -> bool:
    dd = filter_ignored([d for d in dets if d[4] >= thr], ignore)
    return any(ok for _, ok, _ in match(dd, gt_boxes))


def psnr_ssim(a: Image.Image, b: Image.Image):
    from skimage.metrics import structural_similarity
    x = np.asarray(a, dtype=np.uint8)
    y = np.asarray(b, dtype=np.uint8)
    mse = float(np.mean((x.astype(np.float32) - y.astype(np.float32)) ** 2))
    psnr = 10 * math.log10(255 ** 2 / mse) if mse > 0 else float("inf")
    ssim = float(structural_similarity(x, y, data_range=255, win_size=7, channel_axis=-1))
    return psnr, ssim


def roi_psnr(a: Image.Image, b: Image.Image, boxes):
    vals = []
    x = np.asarray(a, dtype=np.float32)
    y = np.asarray(b, dtype=np.float32)
    for bx in boxes:
        x1, y1 = max(0, int(bx[0])), max(0, int(bx[1]))
        x2, y2 = min(x.shape[1], int(math.ceil(bx[2]))), min(x.shape[0], int(math.ceil(bx[3])))
        if x2 - x1 < 2 or y2 - y1 < 2:
            continue
        mse = float(np.mean((x[y1:y2, x1:x2] - y[y1:y2, x1:x2]) ** 2))
        vals.append(10 * math.log10(255 ** 2 / mse) if mse > 0 else 99.0)
    return float(np.mean(vals)) if vals else None


def dets_to_list(dets):
    return [[round(float(v), 2) for v in d.box] + [round(float(d.confidence), 4)] for d in dets]


class Enc(json.JSONEncoder):
    def default(self, o):
        if isinstance(o, (np.integer,)):
            return int(o)
        if isinstance(o, (np.floating,)):
            return float(o)
        if isinstance(o, (set, tuple)):
            return list(o)
        return super().default(o)


def dumps(obj) -> str:
    return json.dumps(obj, cls=Enc, separators=(",", ":"), allow_nan=True)
