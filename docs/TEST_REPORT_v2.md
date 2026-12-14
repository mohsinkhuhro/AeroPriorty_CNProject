# Test report (protocol v2 and fixes)

Command: `python -m pytest -q`
Environment: Linux 6.18 (x86-64), Python 3.13, onnxruntime 1.29, Pillow 13.0, numpy 2.5, scikit-image 0.26, Flask 3.1

Result: **42 passed, 1 skipped, 20 subtests passed**.

* The skip is pre-existing. `test_real_yolov8n_onnx_inference_and_coordinates` needs
  `uploads/ab6fa376e86f4525a0f8dc0bbfdca7e9.png`, which was never in the repository.
* The dashboard test that failed on the original code (unknown job → 400 instead of 404) now passes.
* New tests (`tests/test_v2.py`):
  * JPEG header sharing is lossless;
  * the sufficient-bandwidth mosaic is pixel-identical;
  * a constrained link sends exactly the ROI tiles and skips preview-covered background;
  * the downsampling override sends every tile;
  * all full-frame methods work, and deadline replay rebuilds the canvas before and after delivery;
  * the adaptive feedback round trip works;
  * the pipelined application shaper delivers 20 frames over a 100 ms link in < 0.6 s (the v1 shaper needed ≥ 2 s).
