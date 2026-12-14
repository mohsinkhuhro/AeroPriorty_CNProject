#!/usr/bin/env python3
"""Validate tools/netemu.py: delivered goodput vs configured rate, RTT vs configured delay,
and loss -> TCP retransmissions (TCP_INFO) vs emulator-observed retransmissions.
Requires: tools/netns_setup.sh up  and  tools/netemu.py running.
Usage: python validate_netemu.py <out.json>"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from netemu import control  # noqa: E402
from tcpinfo import tcp_info  # noqa: E402

CTRL = "/run/netemu.sock"


def enter(ns: str):
    fd = os.open(f"/var/run/netns/{ns}", os.O_RDONLY)
    os.setns(fd, os.CLONE_NEWNET)
    os.close(fd)


def bulk(nbytes: int, port: int) -> dict:
    result = {}
    ready = threading.Event()

    def server():
        enter("apr")
        ls = socket.socket()
        ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        ls.bind(("10.77.0.2", port))
        ls.listen(1)
        ready.set()
        conn, _ = ls.accept()
        got = 0
        first = None
        while got < nbytes:
            chunk = conn.recv(65536)
            if not chunk:
                break
            if first is None:
                first = time.perf_counter()
            got += len(chunk)
        result["recv_done"] = time.perf_counter()
        result["recv_first"] = first
        conn.sendall(b"k")
        conn.close()
        ls.close()

    def client():
        enter("aps")
        ready.wait()
        s = socket.create_connection(("10.77.0.2", port))
        result["send_start"] = time.perf_counter()
        s.sendall(b"\x00" * nbytes)
        s.recv(1)
        result["acked"] = time.perf_counter()
        result["tcp"] = tcp_info(s)
        s.close()

    threads = [threading.Thread(target=server), threading.Thread(target=client)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    result["goodput_kbps"] = nbytes * 8 / 1000 / (result["recv_done"] - result["send_start"])
    return result


def main():
    out = []
    port = 5300
    cases = [(r, d, 0.0) for r in (100, 350, 1500, 8000) for d in (10, 40)] + \
            [(1500, 25, l) for l in (1.0, 2.0, 5.0, 10.0)] + [(350, 40, 2.0)]
    for rate, delay, loss in cases:
        nbytes = int(min(400_000, max(60_000, rate * 125 * 4)))  # ~4 s of data, bounded
        spec = {"rate_kbps": rate, "delay_ms": delay, "loss_pct": loss,
                "queue_bytes": int(max(24_000, rate * 125 * 0.25))}
        control(CTRL, {"cmd": "configure", "fwd": spec, "rev": spec, "seed": 11})
        port += 1
        r = bulk(nbytes, port)
        st = control(CTRL, {"cmd": "stats"})
        f = st["forward"]
        row = {"rate_kbps": rate, "delay_ms": delay, "loss_pct": loss, "bytes": nbytes,
               "goodput_kbps": r["goodput_kbps"], "utilisation": r["goodput_kbps"] / rate,
               "ideal_s": nbytes * 8 / (rate * 1000) * 1500 / 1448 + 2 * delay / 1000,
               "measured_s": r["recv_done"] - r["send_start"],
               "tcpi_rtt_ms": r["tcp"]["rtt_us"] / 1000, "tcpi_min_rtt_ms": r["tcp"]["min_rtt_us"] / 1000,
               "tcpi_total_retrans": r["tcp"]["total_retrans"], "tcpi_bytes_retrans": r["tcp"]["bytes_retrans"],
               "tcpi_bytes_sent": r["tcp"]["bytes_sent"],
               "emu_loss_drops": f["drop_loss_pkts"], "emu_queue_drops": f["drop_queue_pkts"],
               "emu_retrans_pkts": f["tcp_retrans_pkts"], "emu_retrans_bytes": f["tcp_retrans_bytes"],
               "emu_wire_bytes_fwd": f["bytes_in"], "emu_wire_bytes_rev": st["reverse"]["bytes_in"]}
        out.append(row)
        print(json.dumps({k: round(v, 3) if isinstance(v, float) else v for k, v in row.items()}), flush=True)
    # ICMP-free RTT probe: small request/response over TCP
    Path(sys.argv[1]).write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
