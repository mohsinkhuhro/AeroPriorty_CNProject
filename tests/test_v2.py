"""Tests for protocol v2, the pipelined application shaper and the link proxy."""
from __future__ import annotations

import socket
import threading
import time
import unittest
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

from aeropriority.core import Detection, TransferConfig, grid
from aeropriority.protocol import Network, Wire
from aeropriority.transport_v2 import (FULLFRAME, ReceiverV2, SenderV2, jpeg_bytes, make_preview, preview_size,
                                       split_jpeg)

ROOT = Path(__file__).resolve().parent.parent


class FakeDetector:
    """Deterministic detector: one 'person' at a fixed location, confidence 0.9."""
    name = "fake"

    def predict(self, image, confidence, classes):
        w, h = image.size
        return [Detection((0.40 * w, 0.40 * h, 0.46 * w, 0.52 * h), "person", 0.9)]


def textured(w=512, h=288, seed=3):
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 255, (h // 8, w // 8, 3), dtype=np.uint8)
    return Image.fromarray(base).resize((w, h), Image.Resampling.BICUBIC)


def cfg(**kw):
    p = dict(strategy="adaptive", completion="all", tile_width=128, tile_height=128, preview_edge=192, quality=84,
             confidence=.15, recognition=.5, detail_budget_s=.35, classes=("person",))
    p.update(kw)
    return TransferConfig(**p)


def transfer(img, method, kbps, **kw):
    ls = socket.create_server(("127.0.0.1", 0))
    a = socket.create_connection(ls.getsockname())
    b, _ = ls.accept()
    ls.close()
    rx = ReceiverV2(FakeDetector())
    out = {}
    th = threading.Thread(target=lambda: out.update(rx.run(b)))
    th.start()
    s = SenderV2(img, cfg(), FakeDetector(), method=method, link_kbps=kbps, **kw)
    s.prepare()
    log = s.transmit(a)
    th.join(30)
    a.close()
    b.close()
    return s, log, rx, out


class JpegHeaderSharingTests(unittest.TestCase):
    def test_split_roundtrip_and_shared_headers_are_lossless(self):
        img = textured()
        headers = set()
        for t in grid(*img.size, 128, 128):
            data = jpeg_bytes(img.crop(t.box), 84, optimize=False)
            head, scan = split_jpeg(data)
            headers.add((t.width, t.height, head))
            a = np.asarray(Image.open(BytesIO(head + scan)))
            b = np.asarray(Image.open(BytesIO(data)))
            self.assertTrue((a == b).all())
        self.assertEqual(len({(w, h) for w, h, _ in headers}), len(headers))  # one header per tile size


class ProtocolV2Tests(unittest.TestCase):
    def test_sufficient_bandwidth_reconstructs_every_tile_at_full_quality(self):
        img = textured()
        s, log, rx, out = transfer(img, "fixed", 8000)
        self.assertEqual(log.stats["tiles_sent"], len(s.tiles))
        mosaic = Image.new("RGB", img.size)
        for t in s.tiles:
            mosaic.paste(Image.open(BytesIO(jpeg_bytes(img.crop(t.box), 84, optimize=False))), (t.x, t.y))
        self.assertTrue((np.asarray(mosaic) == np.asarray(rx.canvas)).all())
        self.assertEqual(out["app_bytes_received"], log.stats["app_bytes_sent"])

    def test_constrained_link_sends_roi_and_skips_redundant_background(self):
        img = textured()
        s, log, rx, _ = transfer(img, "fixed", 100)
        roi = set(s.roi_ids)
        sent = {f[1] for f in log.frames if f[0] == "TILE"}
        self.assertTrue(roi and sent == roi)           # only ROI/context tiles
        self.assertEqual(log.stats["tiles_skipped_preview_covered"], len(s.tiles) - len(roi))
        # preview pixels remain in skipped regions
        pw, ph = preview_size(img.size, 192)
        self.assertLess(1 / 6, pw / img.width + 1e-9)

    def test_background_divisor_override_without_skip_sends_all_tiles(self):
        img = textured()
        s, log, rx, _ = transfer(img, "fixed", 100, bg_div=2, skip_redundant_background=False)
        self.assertEqual(log.stats["tiles_sent"], len(s.tiles))
        divs = {f[6] for f in log.frames if f[0] == "TILE"}
        self.assertEqual(divs, {1, 2})

    def test_full_frame_methods_and_deadline_replay(self):
        img = textured()
        for method in FULLFRAME:
            base = None if method == "full" else {"quality": 30, "scale": 0.5 if method == "downscaled" else 1.0}
            s, log, rx, out = transfer(img, method, 1500, baseline=base)
            self.assertEqual(rx.canvas.size, img.size)
            t0 = log.t["t0"]
            before, _, _ = rx.canvas_at(t0 - 1.0)
            after, _, _ = rx.canvas_at(time.perf_counter())
            self.assertIsNone(before)
            self.assertIsNotNone(after)
            self.assertTrue((np.asarray(after) == np.asarray(rx.canvas)).all())

    def test_adaptive_feedback_round_trip(self):
        img = textured()
        s, log, rx, _ = transfer(img, "adaptive", 350)
        self.assertGreaterEqual(len(rx.checkpoints), 2)   # preview + final at least
        self.assertEqual(rx.checkpoints[-1]["stage"], "final")


class PipelinedShaperTests(unittest.TestCase):
    def test_application_link_pipelines_propagation_delay(self):
        """20 small frames over a 100 ms one-way link must take ~1 delay, not 20 delays."""
        a, b = socket.socketpair()
        from threading import Event
        net = Network(mode="application", kbps=0, delay_ms=100)
        wa, wb = Wire(a, Event(), net), Wire(b, Event(), Network(mode="direct", kbps=0, delay_ms=0))
        t0 = time.monotonic()
        for i in range(20):
            wa.send("X", b"x" * 100, i=i)
        got = [wb.receive(5)[0]["i"] for _ in range(20)]
        elapsed = time.monotonic() - t0
        self.assertEqual(got, list(range(20)))
        self.assertLess(elapsed, 0.6)       # v1 shaper: >= 2.0 s
        self.assertGreater(elapsed, 0.09)


if __name__ == "__main__":
    unittest.main()
