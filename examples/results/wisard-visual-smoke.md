# AeroPriority experiment

Run 20261120T052635Z-9cd5e7d3 · 2026-11-20T05:26:05.950762+00:00

| Strategy | Trials | Recognized | Time (s) | Recognition (s) | Bytes at recognition | Sent bytes | Precision | Recall | mAP50 | mAP50–95 | PSNR | SSIM | ROI PSNR | ROI SSIM | Tiles | App retry bytes | Simulated recovery bytes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| full | 1 | 0 | 0.460 | — | — | 2506508.000 | — | 0.000 | 0.000 | 0.000 | 38.933 | 0.983 | 39.013 | 0.985 | 0.000 | 0.000 | 0.000 |
| fixed | 1 | 0 | 7.252 | — | — | 2597092.000 | — | 0.000 | 0.000 | 0.000 | 38.933 | 0.983 | 39.013 | 0.985 | 135.000 | 0.000 | 0.000 |
| adaptive | 1 | 0 | 8.148 | — | — | 2597365.000 | — | 0.000 | 0.000 | 0.000 | 38.933 | 0.983 | 39.013 | 0.985 | 135.000 | 0.000 | 0.000 |

Detector yolov8n.onnx. Recognition is averaged over successful trials.
Detection scores use labeled trials. Exact reconstructions have infinite PSNR and are excluded from finite PSNR means.

## Trial conditions

- Datasets and modalities: wisard/visual
- Source images: 1
- Network: `{"mode": "direct", "kbps": 1500, "delay_ms": 25, "jitter_ms": 0, "loss_pct": 0, "seed": 1729, "interface": "lo", "schedule": []}`
- Transfer settings: `{"tile_width": 256, "tile_height": 256, "preview_edge": 384, "quality": 84, "confidence": 0.15, "recognition": 0.5, "classes": ["person"], "weights": [0.28, 0.17, 0.32, 0.13, 0.1], "completion": "all", "tile_budget": 24, "max_batch": 8, "ack_timeout": 2, "ack_retries": 2, "analysis_every": 8}`

The CSV contains per-trial measurements and the JSON also contains source annotations, receiver detections, tile order, and window decisions.
