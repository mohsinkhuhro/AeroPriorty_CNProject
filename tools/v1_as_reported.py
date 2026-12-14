#!/usr/bin/env python3
"""Reproduce the originally reported behaviour with the UNMODIFIED v1 code exactly as the web
/api/compare endpoint ran it (in-process loopback TCP, v1 "application" link shaper, web presets,
tile 128, detail_budget_s 0.35, classes person/boat/car/truck, long edge <= 1024 px).
Records how long each endpoint was blocked inside Wire.send (the shaper's per-frame sleeps) and
inside Wire.receive on the sender (waiting for HELLO/READY/ACK/FEEDBACK/DONE_ACK).
Usage: python v1_as_reported.py <orig_project_dir> <frames.json> <n_frames> <out.jsonl>"""
import json
import sys
import threading
import time
from pathlib import Path

orig = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(orig))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import app as webapp  # noqa: E402  (the original Flask module: same code path as /api/compare)
from aeropriority import protocol, transport  # noqa: E402
from aeropriority.core import TransferConfig  # noqa: E402
from aeropriority.detection import get_detector  # noqa: E402
from expcommon import load_frame  # noqa: E402

PRESETS = {"good": (8000, 10, 0), "moderate": (1500, 25, 0), "poor": (350, 40, 2)}
lock = threading.Lock()
acc = {}
osend, orecv = protocol.Wire.send, protocol.Wire.receive


def send(self, kind, body=b"", **f):
    t = time.perf_counter()
    try:
        return osend(self, kind, body, **f)
    finally:
        side = "sender" if kind in ("INIT", "PREVIEW", "FULL", "TILE", "POLL", "DONE") else "receiver"
        with lock:
            acc[f"{side}_send_block_s"] = acc.get(f"{side}_send_block_s", 0) + time.perf_counter() - t
            acc[f"{side}_frames"] = acc.get(f"{side}_frames", 0) + 1


def receive(self, timeout=30):
    t = time.perf_counter()
    try:
        return orecv(self, timeout)
    finally:
        if getattr(self, "_role", None) == "sender":
            with lock:
                acc["sender_wait_s"] = acc.get("sender_wait_s", 0) + time.perf_counter() - t


protocol.Wire.send = transport.Wire.send = send
protocol.Wire.receive = transport.Wire.receive = receive
_serve = transport.serve_once


def serve_once(listener, prepared, network, stop, emit=transport.quiet, wait_seconds=300):
    _init = protocol.Wire.__init__

    def init(self, *a, **k):
        _init(self, *a, **k)
        self._role = "sender"
    transport.Wire.__init__ = init
    try:
        return _serve(listener, prepared, network, stop, emit, wait_seconds)
    finally:
        transport.Wire.__init__ = _init


webapp.serve_once = serve_once
frames = json.loads(Path(sys.argv[2]).read_text())["frames"][:int(sys.argv[3])]
det = get_detector(webapp.MODEL_PATH)
with open(sys.argv[4], "w") as fh:
    for fr in frames:
        img = load_frame(fr["image"], 1024)
        det.predict(img, .15, ("person",))
        for preset, (kbps, delay, loss) in PRESETS.items():
            for strat in ("full", "fixed", "adaptive"):
                acc.clear()
                cfg = TransferConfig(strategy=strat, completion="all", tile_width=128, tile_height=128, preview_edge=384,
                                     quality=84, confidence=.15, recognition=.5, detail_budget_s=0.35,
                                     classes=("person", "boat", "car", "truck"))
                net = protocol.Network(mode="application", kbps=kbps, delay_ms=delay, loss_pct=loss, seed=1729)
                r = webapp._run_loopback_transfer(fr["frame"], img, cfg, net, det)
                row = {"frame": fr["frame"], "condition": preset, "method": strat, "rate_kbps": kbps, "delay_ms": delay,
                       "loss_pct": loss, **{k: r[k] for k in ("elapsed_s", "end_to_end_s", "bytes_sent", "source_bytes",
                                                             "data_reduction_pct", "mean_tx_kbps", "full_psnr", "full_ssim",
                                                             "acknowledged_count", "total_tiles", "recognition_s")},
                       **acc, "utilisation_pct": 100 * r["mean_tx_kbps"] / kbps}
                fh.write(json.dumps(row) + "\n")
                fh.flush()
                print(json.dumps({k: (round(v, 3) if isinstance(v, float) else v) for k, v in row.items()}), flush=True)
