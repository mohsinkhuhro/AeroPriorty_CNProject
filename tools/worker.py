#!/usr/bin/env python3
"""Endpoint worker for the experiment runner.

Started by tools/experiment_runner.py inside a network namespace, e.g.
    ip netns exec aps taskset -c 0 python3 tools/worker.py --role sender --impl v2 --project .
Commands arrive as JSON lines on stdin; results are written as JSON lines on stdout.
Each endpoint owns one CPU core and one ONNX Runtime thread, modelling two separate devices.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import traceback
from pathlib import Path
from threading import Event

clock = time.perf_counter


def out(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":"), default=float) + "\n")
    sys.stdout.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", choices=["sender", "receiver"], required=True)
    ap.add_argument("--impl", choices=["v1", "v2"], default="v2")
    ap.add_argument("--project", required=True, help="path of the package root to import (v1 or v2)")
    ap.add_argument("--threads", type=int, default=1)
    args = ap.parse_args()
    os.environ["AEROPRIORITY_ORT_THREADS"] = str(args.threads)
    sys.path.insert(0, str(Path(args.project).resolve()))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from expcommon import dets_to_list, load_frame  # noqa: E402
    from tcpinfo import tcp_info  # noqa: E402
    from aeropriority.core import TransferConfig  # noqa: E402
    from aeropriority.detection import YoloDetector  # noqa: E402
    import onnxruntime as ort  # noqa: E402

    model = Path(args.project) / "models" / "yolov8n.onnx"
    detector = YoloDetector(model)
    so = ort.SessionOptions()
    so.intra_op_num_threads = args.threads
    so.inter_op_num_threads = 1
    detector.session = ort.InferenceSession(str(model), sess_options=so, providers=["CPUExecutionProvider"])
    from PIL import Image
    warm = Image.new("RGB", (1024, 576), (90, 110, 90))
    for _ in range(3):
        detector.predict(warm, .15, ("person",))
    state: dict = {}
    out({"event": "ready", "role": args.role, "impl": args.impl, "pid": os.getpid()})

    if args.impl == "v1":
        from aeropriority import protocol as P
        from aeropriority import transport as T1
        original_send = P.Wire.send

        def send_unshaped(self, kind, body=b"", **fields):
            # v1 over a real (emulated) link: keep v1's rate-aware decisions (Network.application with
            # the configured kbps) but bypass v1's in-process sleep, because the emulator shapes the link.
            if getattr(self, "_bypass", False) and self.network.mode == "application":
                saved = self.network
                self.network = P.Network(mode="direct", kbps=0, delay_ms=0)
                try:
                    return original_send(self, kind, body, **fields)
                finally:
                    self.network = saved
            return original_send(self, kind, body, **fields)

        P.Wire.send = send_unshaped
        T1.Wire.send = send_unshaped
        original_init = P.Wire.__init__

        def wire_init(self, *a, **k):
            original_init(self, *a, **k)
            self._bypass = state.get("bypass", True)

        P.Wire.__init__ = wire_init
        T1.Wire.__init__ = wire_init
        original_receive = P.Wire.receive

        def timed_receive(self, timeout=30):
            # Sender-side time blocked waiting for HELLO/READY/ACK/FEEDBACK/DONE_ACK (v1 stop-and-wait).
            t = clock()
            try:
                return original_receive(self, timeout)
            finally:
                if args.role == "sender":
                    state["v1_wait_s"] = state.get("v1_wait_s", 0.0) + clock() - t
                    state["v1_receives"] = state.get("v1_receives", 0) + 1

        P.Wire.receive = timed_receive
        T1.Wire.receive = timed_receive

    for line in sys.stdin:
        if not line.strip():
            continue
        cmd = json.loads(line)
        try:
            if cmd["cmd"] == "quit":
                out({"event": "bye"})
                return
            if args.impl == "v2":
                if cmd["cmd"] == "trial" and args.role == "sender":
                    out(v2_sender(cmd, detector, load_frame, tcp_info, TransferConfig))
                elif cmd["cmd"] == "trial":
                    out(v2_receiver(cmd, detector, tcp_info, dets_to_list, state))
                elif cmd["cmd"] == "replay":
                    out(v2_replay(cmd, detector, dets_to_list, state))
                elif cmd["cmd"] == "save_canvas":
                    rx = state.get("rx")
                    rx.canvas.save(cmd["path"])
                    out({"event": "saved"})
            else:
                state["bypass"] = bool(cmd.get("bypass_v1_shaping", True))
                if cmd["cmd"] == "trial" and args.role == "sender":
                    state["v1_wait_s"] = 0.0
                    state["v1_receives"] = 0
                    res = v1_sender(cmd, detector, load_frame, TransferConfig)
                    res["v1_wait_s"] = state["v1_wait_s"]
                    res["v1_receives"] = state["v1_receives"]
                    out(res)
                elif cmd["cmd"] == "trial":
                    out(v1_receiver(cmd, detector, dets_to_list, state))
                elif cmd["cmd"] == "save_canvas":
                    state["rx1"].image.save(cmd["path"])
                    out({"event": "saved"})
        except Exception as exc:  # report and continue; the runner records the failure
            out({"event": "error", "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-2000:]})


def _listen(host, port):
    ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ls.bind((host, port))
    ls.listen(1)
    ls.settimeout(60)
    return ls


def _connect(host, port, timeout=30):
    end = clock() + timeout
    while True:
        try:
            return socket.create_connection((host, port), timeout=5)
        except OSError:
            if clock() > end:
                raise
            time.sleep(0.01)


def v2_sender(cmd, detector, load_frame, tcp_info, TransferConfig):
    from aeropriority.transport_v2 import SenderV2
    img = load_frame(cmd["image"], cmd["max_edge"])
    cfg = TransferConfig(**cmd["cfg"])
    ls = _listen(cmd["host"], cmd["port"])
    out({"event": "listening"})
    conn, _ = ls.accept()
    ls.close()
    t_accept = clock()
    sender = SenderV2(img, cfg, detector, method=cmd["method"], link_kbps=cmd["link_kbps"], name=cmd["name"],
                      baseline=cmd.get("baseline"), **cmd.get("options", {}))
    sender.prepare()
    log = sender.transmit(conn)
    info = tcp_info(conn)
    conn.close()
    log.stats["encode_cpu_total_s"] = sender.encode_s
    return {"event": "result", "t_accept": t_accept, "t": log.t, "frames": log.frames, "feedback": log.feedback,
            "stats": log.stats, "tcp": info}


def v2_receiver(cmd, detector, tcp_info, dets_to_list, state):
    from aeropriority.transport_v2 import ReceiverV2
    sock = _connect(cmd["host"], cmd["port"])
    t_conn = clock()
    rx = ReceiverV2(detector, progressive_analysis=cmd.get("progressive_analysis", True))
    res = rx.run(sock)
    info = tcp_info(sock)
    sock.close()
    state["rx"] = rx
    state["replay_cache"] = {}
    cps = [{"stage": c["stage"], "t_start": c["t_start"], "t_end": c["t_end"], "tiles_hq": c.get("tiles_hq"),
            "rx_bytes": c.get("rx_bytes"), "dets": dets_to_list(c["detections"])} for c in rx.checkpoints]
    return {"event": "result", "t_conn": t_conn, "t": res["t"], "frames": res["frames"], "decode_s": res["decode_s"],
            "reconstruct_s": res["reconstruct_s"], "app_bytes_received": res["app_bytes_received"],
            "roi_tiles": res["roi_tiles"], "hq_tiles": res["hq_tiles"], "checkpoints": cps,
            "final_dets": dets_to_list(rx.final_detections), "tcp": info}


def v2_replay(cmd, detector, dets_to_list, state):
    rx = state["rx"]
    cache = state["replay_cache"]
    res = []
    for d in cmd["deadlines"]:
        cutoff = cmd["t0"] + d
        canvas, hq, sig = rx.canvas_at(cutoff)
        stream_bytes = rx._offset_at(cutoff)
        if canvas is None:
            res.append({"deadline": d, "has_image": False, "dets": [], "hq_tiles": [], "stream_bytes": stream_bytes})
            continue
        if sig not in cache:
            cache[sig] = dets_to_list(detector.predict(canvas, .15, ("person",)))
        res.append({"deadline": d, "has_image": True, "dets": cache[sig], "hq_tiles": sorted(hq),
                    "stream_bytes": stream_bytes})
    return {"event": "replay", "results": res}


def v1_sender(cmd, detector, load_frame, TransferConfig):
    from aeropriority.protocol import Network
    from aeropriority.transport import Prepared, sender_socket, serve_once
    img = load_frame(cmd["image"], cmd["max_edge"])
    cfg = TransferConfig(**cmd["cfg"])
    net = Network(**cmd["v1_network"])
    t0 = clock()
    prepared = Prepared(cmd["name"], img, cfg, detector)
    t_prepared = clock()
    listener = sender_socket(cmd["host"], cmd["port"])
    out({"event": "listening"})
    try:
        summary = serve_once(listener, prepared, net, Event(), wait_seconds=60)
    finally:
        listener.close()
    keep = {k: v for k, v in summary.items() if k not in ("batches",)}
    return {"event": "result", "t0": t0, "t_prepared": t_prepared, "summary": keep,
            "hints": [[*d.box, d.confidence] for d in prepared.detections]}


def v1_receiver(cmd, detector, dets_to_list, state):
    from aeropriority.transport import receive_from
    received = receive_from(cmd["host"], cmd["port"], detector, Event(), connect_seconds=60)
    state["rx1"] = received
    cps = [{"stage": c["stage"], "seconds": c["seconds"], "bytes": c["bytes"], "dets": dets_to_list(c["detections"])}
           for c in received.checkpoints]
    rep = {k: v for k, v in received.report.items() if k not in ("netem",)}
    return {"event": "result", "report": rep, "checkpoints": cps, "final_dets": dets_to_list(received.detections)}


if __name__ == "__main__":
    main()
