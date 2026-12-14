from __future__ import annotations

import json
import random
import re
import socket
import struct
import time
from dataclasses import dataclass
from math import isfinite, log, log1p
from threading import Event

HEADER = struct.Struct("!II")
VERSION = 1
MAX_META = 1 << 20
MAX_BODY = 132 << 20


class ProtocolError(Exception):
    pass


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class Network:
    mode: str = "application"
    kbps: float = 1500
    delay_ms: float = 25
    jitter_ms: float = 0
    loss_pct: float = 0
    seed: int = 1729
    interface: str = "lo"
    schedule: tuple[tuple[float, float], ...] = ()

    def __post_init__(self):
        if self.mode not in ("direct", "application", "netem"):
            raise ValueError("Unknown network mode")
        for name, val, lo, hi in (
            ("kbps", self.kbps, 0, 10_000_000),
            ("delay_ms", self.delay_ms, 0, 5000),
            ("jitter_ms", self.jitter_ms, 0, 5000),
        ):
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not isfinite(val) or not (lo <= val <= hi):
                raise ValueError(f"Invalid network parameter {name}={val!r}")
        if (isinstance(self.loss_pct, bool) or not isinstance(self.loss_pct, (int, float))
                or not isfinite(self.loss_pct) or not (0 <= self.loss_pct < 100)):
            raise ValueError(f"Invalid network loss_pct={self.loss_pct!r}")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ValueError("Network seed must be an integer")
        if not isinstance(self.interface, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,32}", self.interface):
            raise ValueError(f"Invalid network interface name: {self.interface!r}")
        previous = -1.0
        for pair in self.schedule:
            if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                raise ValueError("Network schedule entries must be [seconds, kbps] pairs")
            seconds, rate = pair
            if (isinstance(seconds, bool) or isinstance(rate, bool)
                    or not (isinstance(seconds, (int, float)) and isinstance(rate, (int, float)))
                    or not (isfinite(seconds) and isfinite(rate))
                    or not (previous < seconds <= 86400 and seconds >= 0 and 0 < rate <= 10_000_000)):
                raise ValueError("Network schedule must contain ordered [seconds, positive kbps] entries")
            previous = float(seconds)

    def rate(self, elapsed: float) -> float:
        rate = self.kbps if self.mode == "application" else 0
        if self.mode == "application":
            for seconds, replacement in self.schedule:
                if elapsed < seconds:
                    break
                rate = replacement
        return rate


class Wire:
    """Framed TCP connection. Per-direction counters exclude simulated bytes."""

    def __init__(self, sock: socket.socket, stop: Event, network: Network, seed_offset: int = 0):
        self.socket = sock
        self.stop = stop
        self.network = network
        self.rng = random.Random(network.seed + seed_offset)
        self.started = time.monotonic()
        self.rx = self.tx = 0
        self.simulated_bytes = self.simulated_segments = 0
        self.buffer = bytearray()
        self.partial_write = False
        self.socket.settimeout(.25)

    def send(self, kind: str, body: bytes = b"", **fields) -> int:
        meta = json.dumps({"type": kind, **fields}, separators=(",", ":"), allow_nan=False).encode()
        if len(meta) > MAX_META or len(body) > MAX_BODY:
            raise ProtocolError("Frame exceeds protocol limits")
        parts = (HEADER.pack(len(meta), len(body)), meta, body)
        length = sum(map(len, parts))
        if self.network.mode == "application":
            # FIX (audit item P1): v1 slept `delay + serialisation` before EVERY frame, so N frames
            # paid the one-way propagation delay N times in series (no pipelining) and each per-tile
            # ACK blocked the receiver for a full one-way delay.  The link is now modelled as a FIFO
            # bottleneck (serialisation) followed by a pipelined propagation delay (delivery thread).
            link = getattr(self, "_link", None)
            if link is None:
                link = self._link = _PipelinedLink(self)
            link.submit(b"".join(parts), self.network, self.rng, time.monotonic() - self.started)
            self.tx += length
            return length
        self._close_link()
        self._write(parts)
        return length

    def _close_link(self) -> None:
        link = getattr(self, "_link", None)
        if link is not None:
            link.close()
            self._link = None

    def flush(self, timeout: float = 30.0) -> None:
        link = getattr(self, "_link", None)
        if link is not None:
            link.flush(timeout)

    def _write(self, parts) -> None:
        self.socket.settimeout(.25)
        for part in parts:
            view = memoryview(part)
            deadline = time.monotonic() + 300
            while view:
                if self.stop.is_set():
                    raise Cancelled("Stopped by operator")
                if time.monotonic() > deadline:
                    raise TimeoutError("Socket write timed out")
                try:
                    written = self.socket.send(view)
                except socket.timeout:
                    continue
                if not written:
                    raise ConnectionError("Peer disconnected during write")
                if not getattr(self, "_link_writer", False):
                    self.tx += written
                self.partial_write = True
                view = view[written:]
        self.partial_write = False

    def receive(self, timeout: float = 30) -> tuple[dict, bytes]:
        deadline = time.monotonic() + timeout
        self._fill(HEADER.size, deadline)
        meta_size, body_size = HEADER.unpack_from(self.buffer)
        if not 0 < meta_size <= MAX_META or body_size > MAX_BODY:
            raise ProtocolError("Invalid frame lengths")
        offset = HEADER.size + meta_size
        self._fill(offset + body_size, deadline)
        try:
            meta = json.loads(self.buffer[HEADER.size:offset])
        except (UnicodeError, ValueError) as exc:
            raise ProtocolError("Invalid JSON metadata") from exc
        body = bytes(self.buffer[offset:offset + body_size])
        del self.buffer[:offset + body_size]
        self.rx += offset + body_size
        if not isinstance(meta, dict) or not isinstance(meta.get("type"), str):
            raise ProtocolError("Missing message type")
        if meta["type"] == "CANCEL":
            raise Cancelled("Peer stopped the session")
        if meta["type"] == "ERROR":
            raise ConnectionError(str(meta.get("message", "Peer reported an error")))
        return meta, body

    def expect(self, kind: str, timeout: float = 30) -> tuple[dict, bytes]:
        meta, body = self.receive(timeout)
        if meta["type"] != kind:
            raise ProtocolError(f"Expected {kind}, received {meta['type']}")
        return meta, body

    def _fill(self, size: int, deadline: float) -> None:
        while len(self.buffer) < size:
            if self.stop.is_set():
                raise Cancelled("Stopped by operator")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for peer")
            self.socket.settimeout(min(.25, remaining))
            try:
                chunk = self.socket.recv(min(65536, size - len(self.buffer)))
            except socket.timeout:
                continue
            if not chunk:
                raise ConnectionError("Peer closed the TCP connection")
            self.buffer.extend(chunk)


class _PipelinedLink:
    """Application-level model of ONE direction of a link (used when Network.mode == "application").

    A frame occupies the bottleneck for its serialisation time (FIFO, at the scheduled rate) and is
    handed to the peer one propagation delay later by a delivery thread, so consecutive frames
    overlap in flight as on a real link.  Simulated segment losses add retransmitted bytes to the
    serialisation time and delay delivery (TCP head-of-line blocking); the byte stream itself is
    never corrupted because TCP is reliable.  The writer is blocked until its frame reaches the head
    of the bottleneck queue (back-pressure of a full socket buffer).
    """

    def __init__(self, wire: "Wire"):
        import threading
        from collections import deque
        self.wire = wire
        self.queue = deque()
        self.cv = threading.Condition()
        self.busy_until = time.monotonic()
        self.last_arrival = self.busy_until
        self.closed = False
        self.error: Exception | None = None
        self.thread = threading.Thread(target=self._deliver, daemon=True)
        self.thread.start()

    def submit(self, data: bytes, network: Network, rng: random.Random, elapsed: float) -> None:
        if self.error is not None:
            raise self.error
        now = time.monotonic()
        rate = network.rate(elapsed)
        length = len(data)
        retry_bytes = retry_rounds = 0
        if network.loss_pct:
            log_loss = log(network.loss_pct / 100)
            for start in range(0, length, 1460):
                failures = int(log1p(-rng.random()) / log_loss)
                self.wire.simulated_segments += failures
                retry_bytes += failures * min(1460, length - start)
                retry_rounds = max(retry_rounds, failures)
        self.wire.simulated_bytes += retry_bytes
        serialisation = (length + retry_bytes) * 8 / (rate * 1000) if rate else 0.0
        start = max(now, self.busy_until)
        depart = start + serialisation
        self.busy_until = depart
        delay = max(0.0, network.delay_ms + rng.uniform(-network.jitter_ms, network.jitter_ms)) / 1000
        delay += retry_rounds * max(.02, 2 * network.delay_ms / 1000)   # loss recovery (~1 RTT per round)
        arrival = max(self.last_arrival, depart + delay)                  # in-order delivery
        self.last_arrival = arrival
        with self.cv:
            self.queue.append((arrival, data))
            self.cv.notify_all()
        if self.wire.stop.wait(max(0.0, start - time.monotonic())):
            raise Cancelled("Stopped by operator")

    def _deliver(self) -> None:
        self.wire._link_writer_thread = True
        while True:
            with self.cv:
                while not self.queue and not self.closed:
                    self.cv.wait(.25)
                if not self.queue:
                    return
                arrival, data = self.queue[0]
            wait = arrival - time.monotonic()
            if wait > 0:
                if self.wire.stop.wait(min(wait, .25)):
                    return
                continue
            try:
                self.wire._link_writer = True
                self.wire._write((data,))
            except Exception as exc:  # surfaced to the writer on its next submit
                self.error = exc
                return
            finally:
                self.wire._link_writer = False
            with self.cv:
                self.queue.popleft()
                self.cv.notify_all()

    def flush(self, timeout: float) -> None:
        end = time.monotonic() + timeout
        with self.cv:
            while self.queue and self.error is None and self.thread.is_alive() and time.monotonic() < end:
                self.cv.wait(.05)

    def close(self) -> None:
        self.flush(5.0)
        with self.cv:
            self.closed = True
            self.cv.notify_all()
        self.thread.join(timeout=5.0)
