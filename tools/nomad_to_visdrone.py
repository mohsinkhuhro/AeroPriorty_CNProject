#!/usr/bin/env python3
"""Convert a local NOMAD release into the flat layout used by the experiment tools.

NOMAD (Russell Bernal et al., WACV 2024) ships images/Actor###/Actor###_a##/*.jpg and a Detectron2
annotations/annotations.json (bbox_mode 1 = absolute XYWH, visibility strings "0".."100").  This writes
    <out>/images/<file>.jpg          (symlinks to the originals)
    <out>/annotations/<stem>.txt     (VisDrone rows: x,y,w,h,1,1,0,occlusion)
so that content_pass.py / select_frames.py / experiment_runner.py run unchanged:
    python tools/nomad_to_visdrone.py --nomad-root /data/NOMAD --out data/nomad_flat [--actors 81-100]
    python tools/content_pass.py --images data/nomad_flat/images --annotations data/nomad_flat/annotations ...
Occlusion: visibility >= 80 -> 0 (none), 40-79 -> 1 (partial), < 40 -> 2 (heavy).
True-negative sequences (*_TN) have no boxes and are skipped unless --keep-negatives is given.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path


def parse_actors(spec: str | None):
    if not spec:
        return None
    keep = set()
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            keep.update(range(int(a), int(b) + 1))
        else:
            keep.add(int(part))
    return keep


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--nomad-root", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--actors", default=None, help="e.g. 81-100 for a held-out actor split")
    ap.add_argument("--keep-negatives", action="store_true")
    args = ap.parse_args()
    root = Path(args.nomad_root)
    records = json.loads((root / "annotations" / "annotations.json").read_text())
    images = {p.name: p for p in (root / "images").rglob("*.jpg")}
    actors = parse_actors(args.actors)
    out_img, out_ann = Path(args.out) / "images", Path(args.out) / "annotations"
    out_img.mkdir(parents=True, exist_ok=True)
    out_ann.mkdir(parents=True, exist_ok=True)
    written = missing = skipped = 0
    for rec in records:
        name = Path(rec["file_name"]).name
        m = re.match(r"Actor(\d+)_", name)
        if actors is not None and (not m or int(m.group(1)) not in actors):
            continue
        if name not in images:
            missing += 1
            continue
        anns = rec.get("annotations", [])
        if not anns and not args.keep_negatives:
            skipped += 1
            continue
        rows = []
        from PIL import Image
        with Image.open(images[name]) as im:          # boxes follow the record's declared size;
            sx = im.width / float(rec.get("width", im.width))     # rescale if the local copy is resized
            sy = im.height / float(rec.get("height", im.height))
        for a in anns:
            x, y, w, h = map(float, a["bbox"])
            if a.get("bbox_mode", 1) in (0, "XYXY_ABS"):
                w, h = w - x, h - y
            x, y, w, h = x * sx, y * sy, w * sx, h * sy
            try:
                vis = float(a.get("visibility", 100))
            except (TypeError, ValueError):
                vis = 100.0
            occl = 0 if vis >= 80 else (1 if vis >= 40 else 2)
            rows.append(f"{round(x)},{round(y)},{max(1, round(w))},{max(1, round(h))},1,1,0,{occl}")
        stem = Path(name).stem
        (out_ann / f"{stem}.txt").write_text("\n".join(rows) + ("\n" if rows else ""))
        link = out_img / name
        if not link.exists():
            os.symlink(images[name].resolve(), link)
        written += 1
    print(f"wrote {written} frames ({missing} annotation records without a local image, {skipped} negatives skipped)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
