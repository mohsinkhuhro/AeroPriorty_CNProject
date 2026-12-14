> **Superseded (audit, Dec 2026).** This document describes the original v1 measurements and is kept for reference. See `final_submission/reports/Code_Audit.md` and `Experimental_Results.md` for the corrected evaluation.

# AeroPriority Benchmark & Ablation Report

## Experimental Setup

- **Hardware / OS:** Windows 11 x64, CPU execution (`CPUExecutionProvider`)
- **Model:** `models/yolov8n.onnx` (YOLOv8n raw-output float32 NCHW, 640×640 input, 80 COCO classes)
- **Images:**
  - `uploads/ab6fa376e86f4525a0f8dc0bbfdca7e9.png` (3024×4032 RGB, contains multiple `person` instances)
  - `uploads/cdfbb0ab84334899a526e228c1b6ff63.png` (640×360 RGB, empty scene / no `person` detections)
- **Network Condition:** Application simulation, `4000 kbps`, `10 ms` one-way frame delay, `0%` loss, `seed=1729`
- **Transfer Config:** `tile_width=512`, `tile_height=512`, `completion="all"`, `analysis_every=8`, `confidence=0.15`, `recognition=0.50`

---

## Measured Strategy Comparison (2 Images, Identical Conditions)

| Strategy | Trials | Recognized | Comm. Time `time_s` | End-to-End `end_to_end_s` | Recognition Time `recognition_s` | Sent Bytes `tx_bytes` | Sender Inf. (s) | Receiver Inf. (s) | Scheduler (s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `full` | 2 | 1 / 2 | 2.7683 | 2.8758 | 5.1678 | 1,239,337 | 0.0000 | 0.1393 | 0.00000 |
| `fixed` | 2 | 1 / 2 | 4.9410 | 5.1187 | 0.4246 | 1,276,440 | 0.1063 | 1.3757 | 0.00000 |
| `adaptive` | 2 | 1 / 2 | 5.3046 | 5.5030 | 0.4758 | 1,277,197 | 0.1039 | 1.2565 | 0.00394 |

### Key Observations

1. **Time-to-Recognition Advantage:** On the target-containing 3024×4032 image, `fixed` (0.425 s) and `adaptive` (0.476 s) recognized the `person` target **~10.9× faster** than `full` (5.168 s) because recognition occurred at the preview/early-detail stage rather than waiting for the entire 1.24 MB frame.
2. **End-to-End Overhead:** Measuring `end_to_end_s` exposes ~0.18–0.20 s of sender preparation/inference overhead that `time_s` previously excluded.
3. **Full-Coverage Completion Penalty:** Under `completion="all"`, `full` completes faster overall (2.768 s vs 4.941 s / 5.305 s) due to single-frame transmission without per-window `POLL`/`FEEDBACK` round-trips or repeated progressive YOLO passes (`1.26–1.38 s` receiver inference vs `0.14 s`). Partial completion policies (`recognized`, `bandwidth`, `roi`) are therefore essential when early termination is the goal.
4. **Lazy Tile Encoding:** On the 3024×4032 image (48 tiles of 512×512), lazy encoding reduced pre-transmission encoded tiles from 48 to 0 (`pre_encoding_s = 0.1812 s` for preview only).

---

## Priority Weight Ablation (`ab6fa376e86f4525a0f8dc0bbfdca7e9.png`, 48 Tiles)

| Configuration | Weights $(w_1, w_2, w_3, w_4, w_5)$ | Top-2 Selected Tiles | Scheduler Time (ms) |
|---|---|---|---:|
| `full_adaptive` | `(0.28, 0.17, 0.32, 0.13, 0.10)` | `[23, 21]` | 0.529 |
| `no_importance` | `(0.00, 0.17, 0.32, 0.13, 0.10)` | `[23, 18]` | 0.492 |
| `no_uncertainty` | `(0.28, 0.00, 0.32, 0.13, 0.10)` | `[21, 23]` | 0.506 |
| `no_request` | `(0.28, 0.17, 0.00, 0.13, 0.10)` | `[23, 21]` | 0.517 |
| `no_spatial` | `(0.28, 0.17, 0.32, 0.00, 0.10)` | `[23, 18]` | 0.512 |
| `no_bandwidth` | `(0.28, 0.17, 0.32, 0.13, 0.00)` | `[23, 21]` | 0.796 |

Zeroing `importance` or `spatial` shifts the second-selected tile from `21` to `18`, confirming that both semantic importance and spatial relevance actively shape tile ordering.

---

## Research Limitations

- The bundled repository contains 2 representative usable images in `uploads/` (`ab6fa376e86f4525a0f8dc0bbfdca7e9.png` and `cdfbb0ab84334899a526e228c1b6ff63.png` with people/empty scenes) and no full multi-sequence NOMAD/AFO/WiSARD dataset download; larger-scale statistical confidence intervals require running `aeropriority experiment` against full local datasets.
- Network measurements used cross-platform application simulation rather than kernel `tc/netem`.
