import json
import socket
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from aeropriority.core import Annotation, Detection, TransferConfig, grid
from aeropriority.datasets import pairs, scan
from aeropriority.evaluation import accuracy, mean_average_precision, quality
from aeropriority.protocol import HEADER, Network, ProtocolError, Wire
from aeropriority.scheduling import adaptive_window, associate, fixed_order, make_feedback, parse_requests
from aeropriority.transport import Prepared, receive_from, sender_socket, serve_once


class EmptyDetector:
    def predict(self, *_args):
        return []


class CriticalTileDetector:
    def predict(self, *_args):
        return [Detection((145, 128, 175, 132), "person", .9)]


class ProtocolTests(unittest.TestCase):
    def test_fragmented_and_coalesced_frames(self):
        left, right = socket.socketpair()
        with left, right:
            receiver = Wire(right, threading.Event(), Network(mode="direct"))
            payload = b'{"type":"TILE"}'
            frame = HEADER.pack(len(payload), 3) + payload + b"abc"
            left.sendall(frame[:5])
            with self.assertRaises(TimeoutError):
                receiver.receive(.05)
            left.sendall(frame[5:] + frame)
            self.assertEqual(receiver.receive(), ({"type": "TILE"}, b"abc"))
            self.assertEqual(receiver.receive(), ({"type": "TILE"}, b"abc"))
            self.assertEqual(receiver.rx, 2 * len(frame))

    def test_rejects_excessive_frame(self):
        left, right = socket.socketpair()
        with left, right:
            left.sendall(HEADER.pack(8 << 20, 0))
            with self.assertRaises(ProtocolError):
                Wire(right, threading.Event(), Network(mode="direct")).receive()


class SchedulerTests(unittest.TestCase):
    def test_roi_overlap_feedback_dedup_and_link_budget(self):
        tiles = grid(259, 175, 128, 128)
        self.assertEqual(tiles[-1].box, (256, 128, 259, 175))
        object_ = Detection((131, 12, 186, 80), "person", .30)
        associate(tiles, [object_])
        self.assertEqual(fixed_order(tiles)[0].id, 1)
        asks = make_feedback(tiles, [object_], [], set(), .50, .2)
        self.assertEqual(next(iter(asks)), 1)
        duplicate = parse_requests([[3, .3], [3, 1.]], len(tiles))
        self.assertEqual(duplicate, {3: 1.})
        sizes = {tile.id: 2048 for tile in tiles}
        cfg = TransferConfig(weights=(0, 0, 1, 0, .05))
        self.assertEqual(adaptive_window(tiles, [object_], duplicate, sizes, 16, cfg)[0].id, 3)
        self.assertEqual(len(adaptive_window(tiles, [], {}, sizes, 16, cfg)), 1)
        self.assertGreater(len(adaptive_window(tiles, [], {}, sizes, 512, cfg)), 1)
        tiles[3].acknowledged = True
        self.assertNotIn(3, [t.id for t in adaptive_window(tiles, [object_], duplicate, sizes, 512, cfg)])


class TransportTests(unittest.TestCase):
    def transfer(self, config, network=None, mode="RGBA", sender_detector=None):
        image = Image.new(mode, (261, 133))
        for x in range(image.width):
            if mode == "I;16":
                image.paste(x * 200, (x, 0, x + 1, image.height))
            else:
                image.paste((x % 256, 100, 0, x % 256), (x, 0, x + 1, image.height))
        prepared = Prepared("test.png", image, config, sender_detector or EmptyDetector())
        stop = threading.Event()
        with sender_socket("127.0.0.1", 0) as listener, ThreadPoolExecutor() as executor:
            future = executor.submit(serve_once, listener, prepared, network or Network(mode="direct"), stop)
            try:
                result = receive_from("127.0.0.1", listener.getsockname()[1], EmptyDetector(), stop)
                sender = future.result(timeout=5)
            finally:
                stop.set()
        return image, result, sender

    def test_all_strategies_reconstruct_exactly_for_lossless_rgba(self):
        for strategy in ("full", "fixed", "adaptive"):
            with self.subTest(strategy=strategy):
                source, received, sender = self.transfer(TransferConfig(strategy=strategy))
                self.assertEqual(source.tobytes(), received.image.tobytes())
                self.assertEqual(sender["bytes_sent"], received.report["bytes_received"])
                self.assertEqual(sender["acknowledged_count"], 0 if strategy == "full" else 6)
                stages = [point["stage"] for point in received.checkpoints]
                self.assertEqual(stages[0], "final" if strategy == "full" else "preview")

    def test_16_bit_thermal_and_partial_budget(self):
        source, received, sender = self.transfer(TransferConfig(), mode="I;16")
        self.assertEqual(received.image.mode, "I;16")
        self.assertEqual(source.tobytes(), received.image.tobytes())
        _, result, sender = self.transfer(TransferConfig(completion="budget", tile_budget=2))
        self.assertEqual(result.report["received_count"], 2)
        self.assertEqual(sender["completion_reason"], "budget")

    def test_bandwidth_adds_background_after_critical_detail(self):
        config = TransferConfig(completion="bandwidth", detail_budget_s=.1)
        low, medium, high = [
            self.transfer(config, Network(kbps=rate, delay_ms=0),
                          sender_detector=CriticalTileDetector())
            for rate in (25, 200, 5000)
        ]
        critical = grid(261, 133, 128, 128)[4]
        for source, received, sender in (low, medium, high):
            self.assertEqual(sender["tile_order"][0], critical.id)
            self.assertEqual(received.image.crop(critical.box).tobytes(),
                             source.crop(critical.box).tobytes())
        self.assertEqual(low[2]["tile_order"], [critical.id])
        self.assertNotEqual(low[0].tobytes(), low[1].image.tobytes())
        self.assertLess(low[1].report["received_count"], medium[1].report["received_count"])
        self.assertLess(medium[1].report["received_count"], high[1].report["received_count"])
        self.assertEqual(medium[2]["completion_reason"], "bandwidth")
        self.assertEqual(high[2]["completion_reason"], "all")
        self.assertEqual(high[0].tobytes(), high[1].image.tobytes())

    def test_missing_ack_is_retried_without_duplicate_reconstruction(self):
        original = Wire.send
        omitted = threading.Event()

        def drop_first_ack(wire, kind, body=b"", **payload):
            if kind == "ACK" and not omitted.is_set():
                omitted.set()
                return 0
            return original(wire, kind, body, **payload)

        with patch.object(Wire, "send", drop_first_ack):
            source, receiver, sender = self.transfer(TransferConfig(ack_timeout=.05, max_batch=2))
        self.assertEqual(source.tobytes(), receiver.image.tobytes())
        self.assertEqual(sender["application_retries"], 1)
        self.assertGreater(sender["application_recovery_bytes"], 0)
        self.assertEqual(len(set(sender["tile_order"])), 6)

    def test_receiver_waits_when_sender_starts_later(self):
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        stop = threading.Event()
        with ThreadPoolExecutor() as workers:
            future = workers.submit(receive_from, "127.0.0.1", port, EmptyDetector(), stop)
            try:
                time.sleep(.15)
                image = Image.new("RGB", (64, 64))
                prepared = Prepared("test.jpg", image, TransferConfig(strategy="full"), EmptyDetector())
                with sender_socket("127.0.0.1", port) as listener:
                    serve_once(listener, prepared, Network(mode="direct"), stop)
                self.assertEqual(future.result(timeout=5).image.size, image.size)
            finally:
                stop.set()


class DatasetAndMetricTests(unittest.TestCase):
    def test_nomad_detectron2_boxes_and_visibility(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            image = root / "images/Actor001/Actor001_a10/Actor001_a10_f0001.jpg"
            image.parent.mkdir(parents=True)
            Image.new("RGB", (100, 50)).save(image)
            labels = root / "annotations/annotations.json"
            labels.parent.mkdir()
            labels.write_text(json.dumps([{"file_name": image.name, "width": 200, "height": 100,
                                           "annotations": [{"bbox": [20, 10, 40, 30],
                                                            "bbox_mode": 1, "visibility": "80"}]}]))
            samples, errors = scan("nomad", root)
            self.assertEqual(errors, [])
            self.assertEqual(samples[0].annotations[0], Annotation((10, 5, 30, 20), "person", "80"))

    def test_wisard_native_visual_and_thermal_are_separate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for mode in ("VIS", "IR"):
                directory = root / f"flight_{mode}_0001"
                directory.mkdir()
                Image.new("RGB", (100, 50)).save(directory / "frame.jpeg")
                (directory / "frame.txt").write_text("0 0.5 0.5 0.2 0.4\n")
            visual, errors = scan("wisard", root, modality="visual")
            thermal, other = scan("wisard", root, modality="thermal")
            self.assertEqual(errors + other, [])
            self.assertEqual(visual[0].annotations[0].box, (40, 15, 60, 35))
            self.assertEqual(thermal[0].modality, "thermal")
            self.assertEqual(pairs(visual, thermal), [])

    def test_repeated_detection_does_not_double_count_and_exact_psnr(self):
        box = (0, 0, 10, 10)
        targets = [Annotation(box, "person")]
        predictions = [Detection(box, "person", .9), Detection(box, "person", .8)]
        self.assertEqual(accuracy(predictions, targets, .5)["precision"], .5)
        data = [{"predictions": [dict(box=box, label="person", confidence=.9)],
                 "annotations": [dict(box=box, label="person")]}]
        self.assertEqual(mean_average_precision(data), 1.)
        image = Image.new("RGB", (8, 8))
        self.assertEqual(quality(image, image), (None, 1., True))


if __name__ == "__main__":
    unittest.main()
