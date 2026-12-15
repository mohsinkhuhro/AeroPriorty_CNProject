"""Comprehensive unit, integration, regression, and edge-case tests for AeroPriority."""

from __future__ import annotations

import io
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import tifffile
from PIL import Image

from aeropriority.core import (
    Annotation,
    Detection,
    TransferConfig,
    display_rgb,
    grid,
    open_image,
)
from aeropriority.dashboard import create_app
from aeropriority.datasets import RejectedRecord, scan
from aeropriority.detection import YoloDetector
from aeropriority.evaluation import evaluate
from aeropriority.protocol import Network
from aeropriority.scheduling import adaptive_window, make_feedback
from aeropriority.transport import Prepared, receive_from, sender_socket, serve_once


class EmptyDetector:
    name = "empty-double"

    def predict(self, *_args):
        return []


class SmallPreviewFalsePositiveDetector:
    """Returns a 4x4 high-confidence detection on preview, empty on native detail."""

    name = "fp-double"

    def predict(self, image: Image.Image, *_args):
        if image.width <= 384:
            return [Detection((20, 20, 24, 24), "person", 0.92)]
        return []


class PersistentDetector:
    """Consistently detects a 60x80 person in native coordinates."""

    name = "persistent-double"

    def predict(self, image: Image.Image, *_args):
        if image.width <= 384:
            # Scaled to preview (384 / 512 = 0.75)
            return [Detection((96, 96, 141, 156), "person", 0.88)]
        return [Detection((128, 128, 188, 208), "person", 0.91)]


class DelayedDiscoveryDetector:
    """Finds nothing on preview, discovers person once tile 5 (256..384, 128..256) arrives."""

    name = "delayed-double"

    def predict(self, image: Image.Image, *_args):
        if image.width <= 384:
            return []
        arr = np.asarray(image)
        if arr.ndim == 3 and arr[140:180, 270:310, 0].mean() > 200:
            return [Detection((265, 135, 315, 195), "person", 0.85)]
        return []


class ThermalAndImageTests(unittest.TestCase):
    def test_16bit_big_and_little_endian_tiff_exact_preservation(self):
        expected = np.array([[0, 256], [1000, 65535]], dtype=np.uint16)
        for endian in (">u2", "<u2"):
            with self.subTest(endian=endian):
                buf = io.BytesIO()
                tifffile.imwrite(buf, expected.astype(endian))
                buf.seek(0)
                img = open_image(buf)
                self.assertEqual(img.mode, "I;16")
                np.testing.assert_array_equal(np.asarray(img), expected)
                # display_rgb must not mutate original 16-bit pixels
                rgb = display_rgb(img)
                self.assertEqual(rgb.mode, "RGB")
                np.testing.assert_array_equal(np.asarray(img), expected)

    def test_16bit_thermal_end_to_end_lossless_transport(self):
        arr = np.linspace(0, 65535, 256 * 128, dtype=">u2").reshape(128, 256)
        buf = io.BytesIO()
        tifffile.imwrite(buf, arr)
        buf.seek(0)
        source = open_image(buf)
        cfg = TransferConfig(strategy="adaptive", completion="all")
        prepared = Prepared("thermal.tif", source, cfg, EmptyDetector())
        stop = threading.Event()
        with sender_socket("127.0.0.1", 0) as listener, ThreadPoolExecutor() as ex:
            fut = ex.submit(serve_once, listener, prepared, Network(mode="direct"), stop)
            try:
                rec = receive_from("127.0.0.1", listener.getsockname()[1], EmptyDetector(), stop)
                fut.result(timeout=10)
            finally:
                stop.set()
        self.assertEqual(rec.image.mode, "I;16")
        np.testing.assert_array_equal(np.asarray(rec.image), arr.astype(np.uint16))

    def test_unsupported_float_image_raises_value_error(self):
        arr = np.zeros((32, 32), dtype=np.float32)
        buf = io.BytesIO()
        tifffile.imwrite(buf, arr)
        buf.seek(0)
        with self.assertRaises(ValueError):
            open_image(buf)


class ConfigValidationTests(unittest.TestCase):
    def test_rejects_invalid_types_and_values(self):
        invalid_cases = [
            {"tile_width": 128.5},
            {"tile_height": 64.2},
            {"tile_width": True},
            {"max_batch": 2.5},
            {"max_batch": False},
            {"tile_budget": True},
            {"classes": ("",)},
            {"classes": ("   ",)},
            {"classes": ()},
            {"weights": (float("nan"), 1, 1, 1, 1)},
            {"weights": (-0.1, 1, 1, 1, 1)},
            {"weights": (0, 0, 0, 0, 0)},
            {"confidence": 0.8, "recognition": 0.5},
            {"recognition_policy": "magic"},
            {"roi_fallback": "random_walk"},
        ]
        for kwargs in invalid_cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    TransferConfig(**kwargs)

    def test_single_string_class_is_normalized_not_split_into_chars(self):
        cfg = TransferConfig(classes="person")
        self.assertEqual(cfg.classes, ("person",))

    def test_network_rejects_bool_and_unsafe_interface(self):
        with self.assertRaises(ValueError):
            Network(kbps=True)
        with self.assertRaises(ValueError):
            Network(interface="lo; rm -rf /")


class FullImageModeTests(unittest.TestCase):
    def test_full_image_3000x3000_with_16x16_tile_config_succeeds(self):
        img = Image.new("RGB", (3000, 3000), (20, 40, 60))
        cfg = TransferConfig(strategy="full", tile_width=16, tile_height=16)
        prepared = Prepared("large.png", img, cfg, EmptyDetector())
        self.assertEqual(prepared.tiles, [])
        stop = threading.Event()
        with sender_socket("127.0.0.1", 0) as listener, ThreadPoolExecutor() as ex:
            fut = ex.submit(serve_once, listener, prepared, Network(mode="direct"), stop)
            try:
                rec = receive_from("127.0.0.1", listener.getsockname()[1], EmptyDetector(), stop)
                sender = fut.result(timeout=15)
            finally:
                stop.set()
        self.assertEqual(rec.image.size, (3000, 3000))
        self.assertEqual(sender["completion_reason"], "all")
        self.assertEqual(sender["acknowledged_count"], 0)


class RecognitionAndRoiFallbackTests(unittest.TestCase):
    def _transfer(self, image, cfg, sender_det, receiver_det, network=None):
        prepared = Prepared("scene.png", image, cfg, sender_det)
        stop = threading.Event()
        with sender_socket("127.0.0.1", 0) as listener, ThreadPoolExecutor() as ex:
            fut = ex.submit(serve_once, listener, prepared, network or Network(mode="direct"), stop)
            try:
                rec = receive_from("127.0.0.1", listener.getsockname()[1], receiver_det, stop)
                sender = fut.result(timeout=10)
            finally:
                stop.set()
        return rec, sender

    def test_verified_recognition_prevents_4x4_preview_false_positive_stop(self):
        img = Image.new("RGB", (512, 512), (30, 30, 30))
        # Verified policy must NOT stop at preview on a 4x4 false positive
        cfg_verified = TransferConfig(
            strategy="adaptive", completion="recognized", recognition_policy="verified", max_batch=4
        )
        rec_v, sender_v = self._transfer(
            img, cfg_verified, EmptyDetector(), SmallPreviewFalsePositiveDetector()
        )
        self.assertNotEqual(sender_v["completion_reason"], "recognized")
        self.assertGreater(sender_v["acknowledged_count"], 0)
        self.assertIsNone(rec_v.report["recognition"])

        # Confidence-only baseline mode reproduces the premature stop for comparison
        cfg_legacy = TransferConfig(
            strategy="adaptive", completion="recognized", recognition_policy="confidence_only"
        )
        rec_l, sender_l = self._transfer(
            img, cfg_legacy, EmptyDetector(), SmallPreviewFalsePositiveDetector()
        )
        self.assertEqual(sender_l["completion_reason"], "recognized")
        self.assertEqual(sender_l["acknowledged_count"], 0)
        self.assertIsNotNone(rec_l.report["recognition"])

    def test_verified_recognition_stops_after_detail_and_stability(self):
        img = Image.new("RGB", (512, 512), (40, 80, 120))
        cfg = TransferConfig(
            strategy="adaptive",
            completion="recognized",
            recognition_policy="verified",
            analysis_every=1,
            max_batch=4,
            stability_checkpoints=2,
        )
        rec, sender = self._transfer(img, cfg, PersistentDetector(), PersistentDetector())
        self.assertEqual(sender["completion_reason"], "recognized")
        self.assertGreater(sender["acknowledged_count"], 0)
        self.assertLess(sender["acknowledged_count"], 16)
        self.assertEqual(rec.report["recognition_status"], "stable_recognition")

    def test_roi_fallback_strict_vs_uniform_exploration(self):
        img = Image.new("RGB", (512, 384), (10, 20, 30))
        # Paint a bright object in tile 5 (x=256..384, y=128..256) that preview misses
        img.paste((240, 240, 240), (270, 140, 310, 180))

        strict_cfg = TransferConfig(strategy="adaptive", completion="roi", roi_fallback="strict")
        _, strict_sender = self._transfer(img, strict_cfg, EmptyDetector(), EmptyDetector())
        self.assertEqual(strict_sender["completion_reason"], "no_roi_detected")
        self.assertEqual(strict_sender["acknowledged_count"], 0)

        explore_cfg = TransferConfig(
            strategy="adaptive", completion="roi", roi_fallback="uniform",
            roi_explore_budget=4, max_batch=2, analysis_every=1
        )
        _, explore_sender = self._transfer(img, explore_cfg, EmptyDetector(), EmptyDetector())
        self.assertEqual(explore_sender["completion_reason"], "search_budget_exhausted")
        self.assertEqual(explore_sender["acknowledged_count"], 4)


class FeedbackFusionAndSchedulerTests(unittest.TestCase):
    def test_sender_hints_remain_eligible_when_receiver_requests_exist(self):
        tiles = grid(512, 512, 128, 128)
        rx_det = [Detection((10, 10, 50, 50), "person", 0.20)]
        tx_hint = [Detection((400, 400, 460, 460), "person", 0.85)]
        fb = make_feedback(tiles, rx_det, tx_hint, set(), 0.50, 0.25)
        hint_tile_id = 15  # (384, 384, 512, 512)
        self.assertIn(hint_tile_id, fb)
        self.assertGreater(fb[0], fb[hint_tile_id])

    def test_ablation_and_aging_prevent_starvation(self):
        tiles = grid(512, 512, 128, 128)
        sizes = {t.id: 1024 for t in tiles}
        cfg = TransferConfig(weights=(0.28, 0.17, 0.32, 0.13, 0.10), max_batch=2)
        ages = {15: 20}
        win = adaptive_window(tiles, [], {}, sizes, 5000, cfg, ages=ages)
        self.assertEqual(win[0].id, 15)


class DatasetErrorHandlingTests(unittest.TestCase):
    def test_corrupted_record_does_not_abort_valid_records(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            vis = root / "flight_VIS_01"
            vis.mkdir()
            # Valid image + valid annotation
            Image.new("RGB", (100, 100)).save(vis / "a_valid.jpg")
            (vis / "a_valid.txt").write_text("0 0.5 0.5 0.2 0.2\n")
            # Valid image + corrupted annotation
            Image.new("RGB", (100, 100)).save(vis / "b_bad_label.jpg")
            (vis / "b_bad_label.txt").write_text("99 0.5 0.5 0.2 0.2\n")
            # Corrupted image file
            (vis / "c_corrupt.jpg").write_bytes(b"not-a-jpeg")
            (vis / "c_corrupt.txt").write_text("0 0.5 0.5 0.2 0.2\n")
            # Valid negative image (empty label file)
            Image.new("RGB", (100, 100)).save(vis / "d_negative.jpg")
            (vis / "d_negative.txt").write_text("")
            # Another valid image after errors
            Image.new("RGB", (100, 100)).save(vis / "e_valid2.jpg")
            (vis / "e_valid2.txt").write_text("0 0.3 0.3 0.2 0.2\n")

            rejected: list[RejectedRecord] = []
            samples, errors = scan("wisard", root, modality="visual", rejected=rejected)
            names = [s.path.name for s in samples]
            self.assertEqual(names, ["a_valid.jpg", "d_negative.jpg", "e_valid2.jpg"])
            self.assertEqual(samples[1].annotations, ())
            self.assertEqual(len(rejected), 2)
            self.assertTrue(any(r.reason == "invalid_annotation" for r in rejected))
            self.assertTrue(any(r.reason == "corrupted_image" for r in rejected))

            with self.assertRaises(ValueError):
                scan("wisard", root, modality="visual", strict=True)


class YoloOnnxIntegrationTests(unittest.TestCase):
    def test_real_yolov8n_onnx_inference_and_coordinates(self):
        model_path = Path("models/yolov8n.onnx")
        img_path = Path("uploads/visdrone_01.jpg")
        if not model_path.is_file() or not img_path.is_file():
            self.skipTest("Bundled yolov8n.onnx or sample upload image missing")
        detector = YoloDetector(model_path)
        img = open_image(img_path)
        classes = ("person", "car", "truck")
        preds = detector.predict(img, 0.25, classes)
        self.assertGreaterEqual(len(preds), 1)
        for d in preds:
            self.assertIn(d.label, classes)
            self.assertGreaterEqual(d.confidence, 0.25)
            self.assertTrue(0 <= d.box[0] < d.box[2] <= img.width)
            self.assertTrue(0 <= d.box[1] < d.box[3] <= img.height)


class DashboardAndEvaluationTests(unittest.TestCase):
    def test_dashboard_api_endpoints_and_error_handling(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root / "data", Path("models/yolov8n.onnx"), root / "runs", role="both")
            client = app.test_client()
            cfg_resp = client.get("/api/config")
            self.assertEqual(cfg_resp.status_code, 200)
            self.assertIn("datasets", cfg_resp.get_json())
            state_resp = client.get("/api/state")
            self.assertEqual(state_resp.status_code, 200)
            self.assertEqual(client.get("/api/image/unknown/source").status_code, 404)
            self.assertEqual(client.post("/api/stop/unknown").status_code, 404)

    def test_evaluation_records_end_to_end_and_f1_metrics(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            img_path = root / "sample.png"
            Image.new("RGB", (256, 256), (20, 30, 40)).save(img_path)
            from aeropriority.datasets import Sample

            sample = Sample(img_path, "local", "visual", (Annotation((128, 128, 188, 208), "person"),))
            res = evaluate(
                [sample],
                TransferConfig(tile_width=128, tile_height=128),
                Network(mode="direct"),
                PersistentDetector(),
                repeats=1,
                output=root / "runs",
                stop=threading.Event(),
            )
            self.assertEqual(len(res["runs"]), 3)
            for run in res["runs"]:
                self.assertIn("end_to_end_s", run)
                self.assertGreaterEqual(run["end_to_end_s"], run["time_s"])
                self.assertIn("f1", run)


class BandwidthQualityAndLossTests(unittest.TestCase):
    def _textured_rgb(self, width: int = 512, height: int = 512) -> Image.Image:
        rng = np.random.default_rng(42)
        arr = rng.integers(30, 180, size=(height, width, 3), dtype=np.uint8)
        # Bright patch inside tile 5 (256..384, 128..256) for DelayedDiscoveryDetector
        arr[140:180, 270:310, 0] = 240
        arr[140:180, 270:310, 1] = 60
        arr[140:180, 270:310, 2] = 60
        return Image.fromarray(arr, mode="RGB")

    def _run_pair(self, image: Image.Image, cfg: TransferConfig, net: Network, sender_det, receiver_det):
        prep = Prepared("scene.jpg", image, cfg, sender_det)
        stop = threading.Event()
        events = []
        with sender_socket("127.0.0.1", 0) as listener:
            port = listener.getsockname()[1]
            with ThreadPoolExecutor(max_workers=2) as pool:
                s_fut = pool.submit(serve_once, listener, prep, net, stop, lambda **kw: events.append(kw))
                r_fut = pool.submit(receive_from, "127.0.0.1", port, receiver_det, stop)
                return r_fut.result(timeout=20), s_fut.result(timeout=20), events

    def test_high_vs_low_bandwidth_quality_allocation(self):
        img = self._textured_rgb()
        cfg = TransferConfig(strategy="fixed", completion="all", tile_width=128, tile_height=128, detail_budget_s=0.1)
        det = PersistentDetector()

        rec_high, send_high, ev_high = self._run_pair(img, cfg, Network(mode="direct"), det, det)
        rec_low, send_low, ev_low = self._run_pair(img, cfg, Network(kbps=150, delay_ms=0), det, det)

        self.assertEqual(rec_high.image.size, img.size)
        self.assertEqual(rec_low.image.size, img.size)
        # Low-bandwidth mode reduces background tile quality and transmits fewer total bytes
        self.assertLess(send_low["bytes_sent"], send_high["bytes_sent"])
        last_q_low = [e["tile_qualities"] for e in ev_low if "tile_qualities" in e][-1]
        self.assertIn("high", last_q_low.values())
        self.assertIn("low", last_q_low.values())

    def test_high_packet_loss_recovery_and_adaptive_feedback(self):
        img = self._textured_rgb()
        cfg = TransferConfig(strategy="adaptive", completion="all", tile_width=128, tile_height=128,
                             detail_budget_s=0.1, analysis_every=2, max_batch=2)
        rec, send_rep, _ = self._run_pair(
            img,
            cfg,
            Network(kbps=400, delay_ms=0, loss_pct=15.0, seed=99),
            EmptyDetector(),
            DelayedDiscoveryDetector(),
        )
        self.assertEqual(rec.image.size, img.size)
        self.assertGreater(send_rep["simulated_recovery_bytes"], 0)
        self.assertEqual(send_rep["acknowledged_count"], 16)

    def test_changing_network_and_high_delay_adapt_dynamically(self):
        img = self._textured_rgb()
        cfg = TransferConfig(strategy="adaptive", completion="all", tile_width=128, tile_height=128,
                             detail_budget_s=0.1, max_batch=2)
        net = Network(kbps=50000, delay_ms=60, schedule=((0.0, 50000), (0.05, 300)), seed=123)
        rec, send_rep, events = self._run_pair(img, cfg, net, PersistentDetector(), PersistentDetector())
        self.assertEqual(rec.image.size, img.size)
        self.assertEqual(send_rep["acknowledged_count"], 16)
        last_q = [e["tile_qualities"] for e in events if "tile_qualities" in e][-1]
        self.assertIn("high", last_q.values())
        self.assertIn("low", last_q.values())


if __name__ == "__main__":
    unittest.main()
