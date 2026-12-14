> **Superseded (audit, Dec 2026).** This document describes the original v1 measurements and is kept for reference. See `final_submission/reports/Code_Audit.md` and `Experimental_Results.md` for the corrected evaluation.

# AeroPriority Test Report

**Execution Command:**
```bash
python -m pytest -v
```

**Environment:** Windows 11, Python 3.14.7, `pytest 9.2.0`, `onnxruntime 1.32.0`, `Pillow 13.0.0`, `numpy 2.5.4`, `Flask 3.1.3` (with pure-NumPy SSIM fallback active due to Windows Application Control blocking `scipy._lib._ccallback_c`).

## Summary

- **Total Tests:** 27 passed (including 20 subtests)
- **Failures:** 0
- **Duration:** 25.12 s

## Test Inventory & Results

| Suite | Test Case | Scope | Status |
|---|---|---|---|
| `ProtocolTests` | `test_fragmented_and_coalesced_frames` | TCP framing, partial reads, coalesced frames | PASSED |
| `ProtocolTests` | `test_rejects_excessive_frame` | Header payload limit enforcement | PASSED |
| `SchedulerTests` | `test_roi_overlap_feedback_dedup_and_link_budget` | Tile grid, ROI overlap, dedup, adaptive window | PASSED |
| `TransportTests` | `test_16_bit_thermal_and_partial_budget` | 16-bit lossless transport & tile budget | PASSED |
| `TransportTests` | `test_all_strategies_reconstruct_exactly_for_lossless_rgba` | Full, Fixed, Adaptive exact RGBA (3 subtests) | PASSED |
| `TransportTests` | `test_bandwidth_adds_background_after_critical_detail` | Bandwidth-limited critical-first scheduling | PASSED |
| `TransportTests` | `test_missing_ack_is_retried_without_duplicate_reconstruction` | Application ACK retry & dedup | PASSED |
| `TransportTests` | `test_receiver_waits_when_sender_starts_later` | Receiver connection retry | PASSED |
| `DatasetAndMetricTests` | `test_nomad_detectron2_boxes_and_visibility` | NOMAD Detectron2 parsing | PASSED |
| `DatasetAndMetricTests` | `test_repeated_detection_does_not_double_count_and_exact_psnr` | Precision/mAP/PSNR/SSIM metrics | PASSED |
| `DatasetAndMetricTests` | `test_wisard_native_visual_and_thermal_are_separate` | WiSARD modality separation | PASSED |
| `ThermalAndImageTests` | `test_16bit_big_and_little_endian_tiff_exact_preservation` | Big/little-endian 16-bit TIFF intensity preservation | PASSED |
| `ThermalAndImageTests` | `test_16bit_thermal_end_to_end_lossless_transport` | Full-range 16-bit thermal TCP roundtrip | PASSED |
| `ThermalAndImageTests` | `test_unsupported_float_image_raises_value_error` | Graceful rejection of float32 TIFF | PASSED |
| `ConfigValidationTests` | `test_rejects_invalid_types_and_values` | Strict int/float/bool/weight/policy checks (15 subtests) | PASSED |
| `ConfigValidationTests` | `test_single_string_class_is_normalized_not_split_into_chars` | `classes="person"` normalization | PASSED |
| `ConfigValidationTests` | `test_network_rejects_bool_and_unsafe_interface` | Network bool & interface injection guard | PASSED |
| `FullImageModeTests` | `test_full_image_3000x3000_with_16x16_tile_config_succeeds` | Full-image mode independent of tile grid | PASSED |
| `RecognitionAndRoiFallbackTests` | `test_verified_recognition_prevents_4x4_preview_false_positive_stop` | Verified vs confidence-only stopping policy | PASSED |
| `RecognitionAndRoiFallbackTests` | `test_verified_recognition_stops_after_detail_and_stability` | Multi-checkpoint detail-verified stop | PASSED |
| `RecognitionAndRoiFallbackTests` | `test_roi_fallback_strict_vs_uniform_exploration` | `no_roi_detected` vs `search_budget_exhausted` | PASSED |
| `FeedbackFusionAndSchedulerTests` | `test_sender_hints_remain_eligible_when_receiver_requests_exist` | Receiver request + sender hint fusion | PASSED |
| `FeedbackFusionAndSchedulerTests` | `test_ablation_and_aging_prevent_starvation` | Priority aging & anti-starvation | PASSED |
| `DatasetErrorHandlingTests` | `test_corrupted_record_does_not_abort_valid_records` | Tolerant vs strict scan, negative vs corrupted | PASSED |
| `YoloOnnxIntegrationTests` | `test_real_yolov8n_onnx_inference_and_coordinates` | Real `yolov8n.onnx` CPU inference on 3024×4032 image | PASSED |
| `DashboardAndEvaluationTests` | `test_dashboard_api_endpoints_and_error_handling` | Flask API `/api/config`, `/api/state`, 404 guards | PASSED |
| `DashboardAndEvaluationTests` | `test_evaluation_records_end_to_end_and_f1_metrics` | End-to-end timing & F1 evaluation | PASSED |

## Remaining Untested Scenarios

- Interactive browser DOM/canvas rendering tests (verified via static review of `aeropriority/web/app.js` and Flask test client API checks; no headless browser runner executed).
- Live Linux `tc/netem` kernel qdisc shaping (not available on Windows host).
