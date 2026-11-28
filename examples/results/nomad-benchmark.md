# AeroPriority experiment

Run 20261120T052911Z-83da3282 · 2026-11-20T05:27:59.055002+00:00

| Strategy | Trials | Recognized | Time (s) | Recognition (s) | Bytes at recognition | Sent bytes | Precision | Recall | mAP50 | mAP50–95 | PSNR | SSIM | ROI PSNR | ROI SSIM | Tiles | App retry bytes | Simulated recovery bytes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| full | 8 | 0 | 1.357 | — | — | 936947.500 | 0.000 | 0.000 | 0.627 | 0.322 | 33.684 | 0.956 | 32.961 | 0.967 | 0.000 | 0.000 | 10950.000 |
| fixed | 8 | 8 | 2.848 | 0.629 | 199774.000 | 989245.000 | 0.000 | 0.000 | 0.627 | 0.322 | 33.684 | 0.956 | 32.961 | 0.967 | 40.000 | 0.000 | 11715.375 |
| adaptive | 8 | 8 | 2.940 | 0.593 | 194779.000 | 989640.750 | 0.000 | 0.000 | 0.627 | 0.322 | 33.684 | 0.956 | 32.961 | 0.967 | 40.000 | 0.000 | 11695.000 |

Detector yolov8n.onnx. Recognition is averaged over successful trials.
Detection scores use labeled trials. Exact reconstructions have infinite PSNR and are excluded from finite PSNR means.

## Trial conditions

- Datasets and modalities: nomad/visual
- Source images: 4
- Network: `{"mode": "application", "kbps": 6500.0, "delay_ms": 6.0, "jitter_ms": 3.0, "loss_pct": 1.0, "seed": 1729, "interface": "lo", "schedule": [[0.5, 4500.0], [1.5, 8000.0]]}`
- Transfer settings: `{"tile_width": 256, "tile_height": 256, "preview_edge": 384, "quality": 84, "confidence": 0.15, "recognition": 0.5, "classes": ["person"], "weights": [0.28, 0.17, 0.32, 0.13, 0.1], "completion": "all", "tile_budget": 24, "max_batch": 8, "ack_timeout": 2, "ack_retries": 2, "analysis_every": 8}`

The CSV contains per-trial measurements and the JSON also contains source annotations, receiver detections, tile order, and window decisions.
