#!/usr/bin/env python3
"""Select the frame subset for real-time runs from the content pass (fixed seed, documented criterion).
Criterion: >= 1 ground-truth person and the ORIGINAL (uncompressed, 1024 px) frame yields a GT-matched
person detection at the recognition threshold, so that Time-to-Recognition is defined.
Usage: python select_frames.py content_pass.jsonl annotations_dir out.json [n] [seed]"""
import json, random, sys
from pathlib import Path
rows = [json.loads(l) for l in open(sys.argv[1])]
ann = Path(sys.argv[2])
n = int(sys.argv[4]) if len(sys.argv) > 4 else 20
seed = int(sys.argv[5]) if len(sys.argv) > 5 else 2026
eligible = [r for r in rows if r["n_gt"] >= 1 and r["original"]["recognised"]]
rng = random.Random(seed)
pick = sorted(eligible, key=lambda r: r["frame"])
rng.shuffle(pick)
frames = []
for r in pick[:n]:
    m = r["methods"]
    frames.append({"frame": r["frame"], "image": r["image"], "annotation": str(ann / f"{r['frame']}.txt"),
                   "scale": r["scale"], "n_gt": r["n_gt"], "fixed_bytes_sufficient": m["fixed@sufficient"]["bytes"],
                   "fixed_bytes_constrained": m["fixed@constrained"]["bytes"], "full_bytes": m["full"]["bytes"],
                   "baselines_constrained": {k: m[f"{k}@constrained"]["params"] for k in ("jpeg_lowq", "downscaled", "progressive")}})
out = {"criterion": "n_gt>=1 and original frame recognised (conf>=0.5, IoU>=0.5)", "seed": seed,
       "n_total_frames": len(rows), "n_eligible": len(eligible), "frames": frames}
Path(sys.argv[3]).write_text(json.dumps(out, indent=1))
print(f"{len(rows)} frames in content pass, {len(eligible)} eligible, selected {len(frames)}")
