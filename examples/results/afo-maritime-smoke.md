# AeroPriority experiment

Run 20261120T052635Z-ec9ab05e · 2026-11-20T05:26:05.906386+00:00

| Strategy | Trials | Recognized | Time (s) | Recognition (s) | Bytes at recognition | Sent bytes | Precision | Recall | mAP50 | mAP50–95 | PSNR | SSIM | ROI PSNR | ROI SSIM | Tiles | App retry bytes | Simulated recovery bytes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| full | 1 | 0 | 0.455 | — | — | 1306575.000 | — | 0.000 | 0.000 | 0.000 | 43.973 | 0.982 | 39.387 | 0.983 | 0.000 | 0.000 | 0.000 |
| fixed | 1 | 0 | 8.072 | — | — | 1378866.000 | — | 0.000 | 0.000 | 0.000 | 43.973 | 0.982 | 39.387 | 0.983 | 135.000 | 0.000 | 0.000 |
| adaptive | 1 | 0 | 8.296 | — | — | 1379139.000 | — | 0.000 | 0.000 | 0.000 | 43.973 | 0.982 | 39.387 | 0.983 | 135.000 | 0.000 | 0.000 |

Detector yolov8n.onnx. Recognition is averaged over successful trials.
Detection scores use labeled trials. Exact reconstructions have infinite PSNR and are excluded from finite PSNR means.

## Trial conditions

- Datasets and modalities: afo/visual
- Source images: 1
- Network: `{"mode": "direct", "kbps": 1500, "delay_ms": 25, "jitter_ms": 0, "loss_pct": 0, "seed": 1729, "interface": "lo", "schedule": []}`
- Transfer settings: `{"tile_width": 256, "tile_height": 256, "preview_edge": 384, "quality": 84, "confidence": 0.15, "recognition": 0.5, "classes": ["person", "boat"], "weights": [0.28, 0.17, 0.32, 0.13, 0.1], "completion": "all", "tile_budget": 24, "max_batch": 8, "ack_timeout": 2, "ack_retries": 2, "analysis_every": 8}`

The CSV contains per-trial measurements and the JSON also contains source annotations, receiver detections, tile order, and window decisions.
