"""In-process link emulator for the cross-platform demo path (web app / CLI without root).

A two-way TCP relay that applies the same link model as tools/netemu.py at the byte-stream level:
FIFO serialisation at the (scheduled) rate, pipelined one-way delay with order-preserving jitter, and
segment loss modelled as retransmitted bytes plus head-of-line recovery delay (TCP never delivers
corrupted data).  Real kernel-level packet emulation with real TCP congestion control is provided by
tools/netemu.py (Linux, root); this relay is the portable approximation used by the web app.
"""
from __future__ import annotations

import random
import socket
import threading
import time
from collections import deque
from math import log, log1p

from .protocol import Network

SEGMENT = 1448


class _Direction:
    def __init__(self, src: socket.socket, dst: socket.socket, network: Network, seed: int, stop: threading.Event):
        self.src, self.dst, self.net, self.stop = src, dst, network, stop
        self.rng = random.Random(seed)
        self.queue: deque = deque()
        self.cv = threading.Condition()
        self.started = time.monotonic()
        self.busy_until = self.started
        self.last_arrival = self.started
        self.eof = False
        self.retrans_segments = 0
        self.retrans_bytes = 0
        self.bytes = 0

    def _queue_limit_s(self) -> float:
        return 0.3   # droptail-equivalent back-pressure: at most 300 ms of data waiting at the bottleneck

    def pump(self):
        try:
            while not self.stop.is_set():
                backlog = self.busy_until - time.monotonic()
                if backlog > self._queue_limit_s():
                    self.stop.wait(min(.05, backlog - self._queue_limit_s()))
                    continue
                try:
                    data = self.src.recv(SEGMENT)
                except socket.timeout:
                    continue
                except OSError:
                    data = b""
                if not data:
                    break
                self._schedule(data)
        finally:
            with self.cv:
                self.eof = True
                self.cv.notify_all()

    def _schedule(self, data: bytes):
        now = time.monotonic()
        net = self.net
        rate = net.rate(now - self.started) if net.mode == "application" else 0
        extra, rounds = 0, 0
        if net.loss_pct:
            failures = int(log1p(-self.rng.random()) / log(net.loss_pct / 100))
            extra, rounds = failures * len(data), failures
            self.retrans_segments += failures
            self.retrans_bytes += extra
        ser = (len(data) + extra) * 8 / (rate * 1000) if rate else 0.0
        start = max(now, self.busy_until)
        self.busy_until = start + ser
        delay = max(0.0, net.delay_ms + self.rng.uniform(-net.jitter_ms, net.jitter_ms)) / 1000
        delay += rounds * max(.02, 2 * net.delay_ms / 1000)
        arrival = max(self.last_arrival, self.busy_until + delay)
        self.last_arrival = arrival
        self.bytes += len(data)
        with self.cv:
            self.queue.append((arrival, data))
            self.cv.notify_all()

    def deliver(self):
        try:
            while not self.stop.is_set():
                with self.cv:
                    while not self.queue and not self.eof:
                        self.cv.wait(.1)
                    if not self.queue:
                        break
                    arrival, data = self.queue[0]
                wait = arrival - time.monotonic()
                if wait > 0:
                    self.stop.wait(min(wait, .1))
                    continue
                self.dst.sendall(data)
                with self.cv:
                    self.queue.popleft()
        except OSError:
            pass
        finally:
            try:
                self.dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass


class LinkProxy:
    """Accepts one client on ``address`` and relays it to ``upstream`` through the emulated link."""

    def __init__(self, upstream: tuple[str, int], network: Network, stop: threading.Event | None = None):
        self.upstream, self.network = upstream, network
        self.stop = stop or threading.Event()
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(30)
        self.address = self.listener.getsockname()
        self.directions: list[_Direction] = []
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            client, _ = self.listener.accept()
        except OSError:
            return
        finally:
            self.listener.close()
        server = socket.create_connection(self.upstream, timeout=30)
        for s in (client, server):
            s.settimeout(.25)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32 * 1024)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        fwd = _Direction(server, client, self.network, self.network.seed, self.stop)      # sender -> receiver
        rev = _Direction(client, server, self.network, self.network.seed + 1, self.stop)  # receiver -> sender
        self.directions = [fwd, rev]
        threads = [threading.Thread(target=f, daemon=True) for d in (fwd, rev) for f in (d.pump, d.deliver)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for s in (client, server):
            s.close()

    def stats(self) -> dict:
        if not self.directions:
            return {}
        fwd, rev = self.directions
        return {"forward_bytes": fwd.bytes, "reverse_bytes": rev.bytes,
                "simulated_retransmitted_segments": fwd.retrans_segments + rev.retrans_segments,
                "simulated_retransmitted_bytes": fwd.retrans_bytes + rev.retrans_bytes}

    def close(self):
        self.stop.set()
        self.thread.join(timeout=5)
