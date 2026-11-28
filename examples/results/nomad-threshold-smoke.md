# AeroPriority experiment

Run 20261120T051627Z-cdddbfd4 · 2026-11-20T05:16:08.808038+00:00

| Strategy | Trials | Recognized | Time (s) | Recognition (s) | Bytes at recognition | Sent bytes | Precision | Recall | mAP50 | mAP50–95 | PSNR | SSIM | ROI PSNR | ROI SSIM | Tiles | App retry bytes | Simulated recovery bytes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| full | 2 | 1 | 1.696 | 1.687 | 941030.000 | 938988.000 | 0.333 | 0.500 | 0.500 | 0.200 | 33.670 | 0.956 | 33.235 | 0.961 | 0.000 | 0.000 | 0.000 |
| fixed | 2 | 2 | 2.768 | 0.199 | 37387.000 | 991337.500 | 0.333 | 0.500 | 0.500 | 0.200 | 33.670 | 0.956 | 33.235 | 0.961 | 40.000 | 0.000 | 0.000 |
| adaptive | 2 | 2 | 2.785 | 0.197 | 37651.500 | 991771.000 | 0.333 | 0.500 | 0.500 | 0.200 | 33.670 | 0.956 | 33.235 | 0.961 | 40.000 | 0.000 | 0.000 |

Detector yolov8n.onnx. Recognition is averaged over successful trials.
Detection scores use labeled trials. Exact reconstructions have infinite PSNR and are excluded from finite PSNR means.

## Trial conditions

- Datasets and modalities: nomad/visual
- Source images: 2
- Network: `{"mode": "application", "kbps": 5000, "delay_ms": 8, "jitter_ms": 0, "loss_pct": 0, "seed": 1729, "interface": "lo", "schedule": []}`
- Transfer settings: `{"tile_width": 256, "tile_height": 256, "preview_edge": 384, "quality": 84, "confidence": 0.15, "recognition": 0.35, "classes": ["person"], "weights": [0.28, 0.17, 0.32, 0.13, 0.1], "completion": "all", "tile_budget": 24, "max_batch": 8, "ack_timeout": 2, "ack_retries": 2, "analysis_every": 8}`

The CSV contains per-trial measurements and the JSON also contains source annotations, receiver detections, tile order, and window decisions.
