#!/usr/bin/env python3
"""User-space link emulator for real kernel TCP (netem substitute).

Why this exists
---------------
The evaluation kernel has no ``sch_netem`` (``tc qdisc add ... netem`` fails with
"Specified qdisc kind is unknown").  Following the Mahimahi design (Netravali et al.,
USENIX ATC 2015) this tool places the sender and receiver in two Linux network
namespaces joined by a pair of TUN devices.  Every IP packet that crosses the
"link" is read by this process and forwarded after an emulated bottleneck:

* droptail queue (bytes)            -> real congestion losses when TCP overshoots
* serialisation at rate R(t)         -> piecewise-constant, time-varying schedules
* one-way propagation delay d(t)     -> pipelined (packets overlap in flight)
* order-preserving jitter            -> delay variation without reordering
* Bernoulli or Gilbert-Elliott loss  -> real packet drops; the kernel TCP stack
                                        retransmits them (SACK/RACK/RTO), so loss shows
                                        up as retransmissions + delay, never as
                                        corrupted application data.

The application processes therefore run unmodified kernel TCP (CUBIC, SACK, RTO),
and TCP retransmissions can be measured from both TCP_INFO and the emulator's own
sequence-number tracking.

Control: JSON lines over a UNIX socket (default /run/netemu.sock)
    {"cmd": "configure", "fwd": {...}, "rev": {...}, "seed": 1}
    {"cmd": "stats"}            -> counters since last configure
    {"cmd": "ping"}
Link spec keys: rate_kbps (float, 0 = unlimited), delay_ms, jitter_ms, loss_pct,
    queue_bytes, schedule: [[t_s, rate_kbps], ...], delay_schedule: [[t_s, ms], ...],
    loss_schedule: [[t_s, pct], ...], period_s (loop schedules), ge: {p_gb, p_bg, loss_bad_pct, loss_good_pct}
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import random
import select
import socket
import struct
import sys
import time
from collections import deque

TUNSETIFF = 0x400454CA
IFF_TUN = 0x0001
IFF_NO_PI = 0x1000
clock = time.perf_counter  # CLOCK_MONOTONIC on Linux: shared with the endpoint processes


def _schedule_value(schedule, default, t, period):
    if not schedule:
        return default
    if period:
        t = t % period
    value = default
    for start, v in schedule:
        if t < start:
            break
        value = v
    return value


def _seq_lt(a: int, b: int) -> bool:
    return ((a - b) & 0xFFFFFFFF) > 0x7FFFFFFF


class Direction:
    def __init__(self, name: str):
        self.name = name
        self.queue: deque = deque()   # (arrival_time, packet) in FIFO order
        self.configure({}, 0, clock())

    def configure(self, spec: dict, seed: int, epoch: float):
        self.rate = float(spec.get("rate_kbps", 0) or 0)
        self.delay = float(spec.get("delay_ms", 0) or 0) / 1000
        self.jitter = float(spec.get("jitter_ms", 0) or 0) / 1000
        self.loss = float(spec.get("loss_pct", 0) or 0) / 100
        self.schedule = [tuple(p) for p in spec.get("schedule", [])]
        self.delay_schedule = [(t, ms / 1000) for t, ms in spec.get("delay_schedule", [])]
        self.loss_schedule = [(t, pct / 100) for t, pct in spec.get("loss_schedule", [])]
        self.period = float(spec.get("period_s", 0) or 0)
        ge = spec.get("ge") or {}
        self.ge = ({"p_gb": float(ge["p_gb"]), "p_bg": float(ge["p_bg"]),
                    "bad": float(ge.get("loss_bad_pct", 50)) / 100,
                    "good": float(ge.get("loss_good_pct", 0)) / 100} if ge else None)
        self.ge_bad = False
        self.queue_bytes = int(spec.get("queue_bytes", 0) or 0)
        self.rng = random.Random(seed)
        self.epoch = epoch
        self.busy_until = epoch
        self.last_arrival = epoch
        self.flows: dict = {}
        self.c = {k: 0 for k in ("pkts_in", "bytes_in", "pkts_out", "bytes_out", "drop_queue_pkts",
                                 "drop_queue_bytes", "drop_loss_pkts", "drop_loss_bytes", "tcp_data_pkts",
                                 "tcp_payload_bytes", "tcp_retrans_pkts", "tcp_retrans_bytes",
                                 "max_backlog_bytes")}
        self.c["queue_delay_sum_s"] = 0.0

    def rate_at(self, t: float) -> float:
        return _schedule_value(self.schedule, self.rate, t - self.epoch, self.period)

    def loss_at(self, t: float) -> float:
        return _schedule_value(self.loss_schedule, self.loss, t - self.epoch, self.period)

    def delay_at(self, t: float) -> float:
        return _schedule_value(self.delay_schedule, self.delay, t - self.epoch, self.period)

    def _tcp_account(self, pkt: bytes):
        if len(pkt) < 40 or pkt[0] >> 4 != 4 or pkt[9] != 6:
            return
        ihl = (pkt[0] & 0x0F) * 4
        total = struct.unpack_from("!H", pkt, 2)[0]
        sport, dport, seq = struct.unpack_from("!HHI", pkt, ihl)
        doff = (pkt[ihl + 12] >> 4) * 4
        payload = total - ihl - doff
        if payload <= 0:
            return
        self.c["tcp_data_pkts"] += 1
        self.c["tcp_payload_bytes"] += payload
        key = (pkt[12:16], sport, pkt[16:20], dport)
        end = (seq + payload) & 0xFFFFFFFF
        high = self.flows.get(key)
        if high is not None and _seq_lt(seq, high):
            self.c["tcp_retrans_pkts"] += 1
            self.c["tcp_retrans_bytes"] += payload
        if high is None or _seq_lt(high, end):
            self.flows[key] = end

    def enqueue(self, pkt: bytes, now: float):
        size = len(pkt)
        self.c["pkts_in"] += 1
        self.c["bytes_in"] += size
        self._tcp_account(pkt)
        rate = self.rate_at(now)
        if rate > 0:
            backlog = max(0.0, self.busy_until - now) * rate * 125.0
            self.c["max_backlog_bytes"] = max(self.c["max_backlog_bytes"], int(backlog))
            if self.queue_bytes and backlog + size > self.queue_bytes:
                self.c["drop_queue_pkts"] += 1
                self.c["drop_queue_bytes"] += size
                return
            start = max(now, self.busy_until)
            depart = start + size * 8.0 / (self.rate_at(start) * 1000.0)
            self.busy_until = depart
            self.c["queue_delay_sum_s"] += start - now
        else:
            depart = now
        # Channel loss (after serialisation: a corrupted frame still consumed air time).
        if self.ge is not None:
            if self.ge_bad:
                self.ge_bad = self.rng.random() >= self.ge["p_bg"]
            else:
                self.ge_bad = self.rng.random() < self.ge["p_gb"]
            p = self.ge["bad"] if self.ge_bad else self.ge["good"]
        else:
            p = self.loss_at(depart)
        if p > 0 and self.rng.random() < p:
            self.c["drop_loss_pkts"] += 1
            self.c["drop_loss_bytes"] += size
            return
        delay = self.delay_at(depart)
        if self.jitter:
            delay = max(0.0, delay + self.rng.uniform(-self.jitter, self.jitter))
        arrival = max(self.last_arrival, depart + delay)   # in-order delivery, no reordering
        self.last_arrival = arrival
        self.queue.append((arrival, pkt))

    def stats(self) -> dict:
        out = dict(self.c)
        out["name"] = self.name
        return out


def open_tun(netns: str, ifname: str) -> int:
    here = os.open("/proc/thread-self/ns/net", os.O_RDONLY)
    target = os.open(f"/var/run/netns/{netns}", os.O_RDONLY)
    try:
        os.setns(target, os.CLONE_NEWNET)
        fd = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
        fcntl.ioctl(fd, TUNSETIFF, struct.pack("16sH", ifname.encode(), IFF_TUN | IFF_NO_PI))
    finally:
        os.setns(here, os.CLONE_NEWNET)
        os.close(here)
        os.close(target)
    return fd


def serve(args):
    fd_s = open_tun(args.sender_ns, args.sender_tun)
    fd_r = open_tun(args.receiver_ns, args.receiver_tun)
    fwd, rev = Direction("forward(sender->receiver)"), Direction("reverse(receiver->sender)")
    if os.path.exists(args.control):
        os.unlink(args.control)
    ctrl = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    ctrl.bind(args.control)
    ctrl.listen(4)
    ctrl.setblocking(False)
    ep = select.epoll()
    ep.register(fd_s, select.EPOLLIN)
    ep.register(fd_r, select.EPOLLIN)
    ep.register(ctrl.fileno(), select.EPOLLIN)
    clients: dict[int, tuple[socket.socket, bytearray]] = {}
    configured_at = clock()
    print(f"netemu ready: {args.sender_ns}/{args.sender_tun} <-> {args.receiver_ns}/{args.receiver_tun}", flush=True)

    def handle(conn: socket.socket, line: bytes):
        nonlocal configured_at
        try:
            msg = json.loads(line)
            if msg.get("cmd") == "configure":
                configured_at = clock()
                seed = int(msg.get("seed", 1))
                fwd.configure(msg.get("fwd", {}), seed, configured_at)
                rev.configure(msg.get("rev", msg.get("fwd", {})), seed + 7919, configured_at)
                reply = {"ok": True, "epoch": configured_at}
            elif msg.get("cmd") == "stats":
                reply = {"ok": True, "since": configured_at, "now": clock(),
                         "forward": fwd.stats(), "reverse": rev.stats()}
            elif msg.get("cmd") == "ping":
                reply = {"ok": True}
            else:
                reply = {"ok": False, "error": "unknown command"}
        except Exception as exc:  # keep forwarding even if a control message is malformed
            reply = {"ok": False, "error": str(exc)}
        conn.sendall(json.dumps(reply).encode() + b"\n")

    while True:
        heads = [d.queue[0][0] for d in (fwd, rev) if d.queue]
        timeout = max(0.0, min(heads) - clock()) if heads else 0.5
        for fd, _ in ep.poll(timeout):
            now = clock()
            if fd in (fd_s, fd_r):
                direction = fwd if fd == fd_s else rev
                while True:
                    try:
                        pkt = os.read(fd, 65535)
                    except BlockingIOError:
                        break
                    direction.enqueue(pkt, now)
            elif fd == ctrl.fileno():
                try:
                    conn, _ = ctrl.accept()
                except BlockingIOError:
                    continue
                conn.setblocking(False)
                clients[conn.fileno()] = (conn, bytearray())
                ep.register(conn.fileno(), select.EPOLLIN)
            elif fd in clients:
                conn, buf = clients[fd]
                try:
                    data = conn.recv(65536)
                except BlockingIOError:
                    continue
                if not data:
                    ep.unregister(fd)
                    conn.close()
                    del clients[fd]
                    continue
                buf.extend(data)
                while b"\n" in buf:
                    line, _, rest = bytes(buf).partition(b"\n")
                    buf[:] = rest
                    handle(conn, line)
        now = clock()
        for direction, out_fd in ((fwd, fd_r), (rev, fd_s)):
            q = direction.queue
            while q and q[0][0] <= now:
                _, pkt = q.popleft()
                try:
                    os.write(out_fd, pkt)
                    direction.c["pkts_out"] += 1
                    direction.c["bytes_out"] += len(pkt)
                except OSError:
                    pass


def control(path: str, message: dict, timeout: float = 5.0) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        s.sendall(json.dumps(message).encode() + b"\n")
        data = b""
        while not data.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
    return json.loads(data)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sender-ns", default="aps")
    p.add_argument("--receiver-ns", default="apr")
    p.add_argument("--sender-tun", default="tuns")
    p.add_argument("--receiver-tun", default="tunr")
    p.add_argument("--control", default="/run/netemu.sock")
    p.add_argument("--cpu", type=int, default=None, help="pin the emulator to one CPU")
    args = p.parse_args()
    if args.cpu is not None:
        os.sched_setaffinity(0, {args.cpu})
    try:
        os.nice(-10)
    except OSError:
        pass
    serve(args)


if __name__ == "__main__":
    sys.exit(main())
