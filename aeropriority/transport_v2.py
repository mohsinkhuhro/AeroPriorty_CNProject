"""AeroPriority protocol v2 -- pipelined, instrumented ROI image transmission.

What changed relative to protocol v1 (``transport.transmit``/``transport.receive``) and why
------------------------------------------------------------------------------------------
* No per-tile application ACK and no POLL/FEEDBACK stop-and-wait.  TCP already guarantees
  reliable in-order delivery, so v1's per-tile ACK could never recover anything TCP had not
  already recovered; it only added a full round trip (plus receiver inference) per window.
  v2 streams frames back-to-back.
* Receiver inference runs in a background thread on canvas snapshots.  Only the final
  analysis is on the critical path.  Adaptive feedback is sent asynchronously and consumed by
  the sender just before it commits the next frame (late binding via TCP_NOTSENT_LOWAT, so
  the kernel send buffer never holds more than a small amount of not-yet-sent data and the
  priority decision is taken as late as possible).
* Tiles use standard Huffman tables so that identical JPEG headers (623 B for 128x128 at q84)
  are sent once per (size, quality) and referenced by id; metadata is a 5-byte binary header
  instead of ~230 B of JSON.  The tile mosaic is pixel-identical to v1 tiles.
* Background tiles whose resolution would be no better than the preview already on the
  receiver canvas are not sent (v1 sent 1/4- or 1/6-scale tiles that *overwrote* the
  3/8-scale preview with less detail at a 78 % header overhead).
* Every stage is time-stamped with ``time.perf_counter`` (CLOCK_MONOTONIC on Linux, shared by
  processes on one host) so that the end-to-end latency can be decomposed without overlap.

Methods: full, fixed, adaptive (tiled ROI) and the equal-byte baselines jpeg_lowq,
downscaled, progressive (single full-frame JPEG, parameters chosen offline to match a budget).
"""
from __future__ import annotations

import json
import select
import socket
import struct
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from io import BytesIO

from PIL import Image, ImageFile

from .core import Detection, TransferConfig, grid, intersection, iou, relevance
from .protocol import HEADER, MAX_BODY, MAX_META, ProtocolError
from .scheduling import IMPORTANCE, adaptive_window, associate, make_feedback

clock = time.perf_counter
VERSION2 = 2
TILE_HDR = struct.Struct("!HBBB")  # tile id, header id (255 = self-contained JPEG), quality, scale divisor
SELF_CONTAINED = 255
TILED = ("fixed", "adaptive")
FULLFRAME = ("full", "jpeg_lowq", "downscaled", "progressive")
METHODS = TILED + FULLFRAME
NOTSENT_LOWAT = 16 * 1024
# Linux value is 25; other platforms either expose the constant or do not support the option.
TCP_NOTSENT_LOWAT = getattr(socket, "TCP_NOTSENT_LOWAT", 25 if sys.platform.startswith("linux") else None)


# ----------------------------------------------------------------------------- encoding helpers
def jpeg_bytes(image: Image.Image, quality: int, *, optimize: bool, subsampling: int = 0,
               progressive: bool = False) -> bytes:
    out = BytesIO()
    image.save(out, "JPEG", quality=int(quality), subsampling=subsampling, optimize=optimize,
               progressive=progressive)
    return out.getvalue()


def split_jpeg(data: bytes) -> tuple[bytes, bytes]:
    """Split a baseline JPEG into (header incl. SOS segment, entropy-coded data incl. EOI)."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("Corrupt JPEG marker stream")
        marker = data[i + 1]
        length = int.from_bytes(data[i + 2:i + 4], "big")
        if marker == 0xDA:
            end = i + 2 + length
            return data[:end], data[end:]
        i += 2 + length
    raise ValueError("JPEG without SOS segment")


def preview_size(size: tuple[int, int], edge: int) -> tuple[int, int]:
    scale = min(edge / max(size), 1)
    return tuple(max(1, round(n * scale)) for n in size)


@contextmanager
def _truncated_ok():
    """Allow decoding a JPEG prefix (progressive/partial data) without changing PIL's global default."""
    previous = ImageFile.LOAD_TRUNCATED_IMAGES
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    try:
        yield
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = previous


def make_preview(image: Image.Image, edge: int) -> Image.Image:
    return image.resize(preview_size(image.size, edge), Image.Resampling.LANCZOS)


def enlarge(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    return image.resize(size, Image.Resampling.BICUBIC)


# ----------------------------------------------------------------------------- framing
def pack_frame(kind: str, body: bytes = b"", **fields) -> bytes:
    meta = json.dumps({"t": kind, **fields}, separators=(",", ":"), allow_nan=False).encode()
    if len(meta) > MAX_META or len(body) > MAX_BODY:
        raise ProtocolError("Frame exceeds protocol limits")
    return HEADER.pack(len(meta), len(body)) + meta + body


class FrameReader:
    """Blocking frame reader that records when every byte of the stream arrived."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.buf = bytearray()
        self.base = 0              # stream offset of buf[0]
        self.received = 0          # total stream bytes received
        self.chunks: list[tuple[int, float]] = []   # (stream offset after recv, time)

    def _recv(self, deadline: float, nonblocking: bool = False) -> bool:
        if nonblocking:
            # Portable non-blocking poll (socket.MSG_DONTWAIT does not exist on Windows).
            readable, _, _ = select.select([self.sock], [], [], 0)
            if not readable:
                return False
            previous = self.sock.gettimeout()   # restore afterwards: later sendall() must stay blocking
            self.sock.setblocking(False)
            try:
                chunk = self.sock.recv(262144)
            except (BlockingIOError, InterruptedError):
                return False
            finally:
                self.sock.settimeout(previous)
        else:
            remaining = deadline - clock()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for peer")
            self.sock.settimeout(min(remaining, 5.0))
            try:
                chunk = self.sock.recv(262144)
            except socket.timeout:
                return False
        if not chunk:
            raise ConnectionError("Peer closed the TCP connection")
        now = clock()
        self.buf.extend(chunk)
        self.received += len(chunk)
        self.chunks.append((self.received, now))
        return True

    def time_of(self, offset: int) -> float:
        """Arrival time of the byte that ends at stream offset ``offset``."""
        lo, hi = 0, len(self.chunks) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if self.chunks[mid][0] >= offset:
                hi = mid
            else:
                lo = mid + 1
        return self.chunks[lo][1]

    def read(self, timeout: float = 120.0, progress=None, nonblocking: bool = False):
        """Return (meta, body, start_offset, end_offset, t_complete) or None if nonblocking and incomplete."""
        deadline = clock() + timeout
        while len(self.buf) < HEADER.size:
            if not self._recv(deadline, nonblocking) and nonblocking:
                return None
        meta_size, body_size = HEADER.unpack_from(self.buf)
        if not 0 < meta_size <= MAX_META or body_size > MAX_BODY:
            raise ProtocolError("Invalid frame lengths")
        total = HEADER.size + meta_size + body_size
        while len(self.buf) < HEADER.size + meta_size:
            if not self._recv(deadline, nonblocking) and nonblocking:
                return None
        meta = json.loads(self.buf[HEADER.size:HEADER.size + meta_size])
        while len(self.buf) < total:
            got = self._recv(deadline, nonblocking)
            if nonblocking and not got:
                return None
            if progress is not None and got:
                progress(meta, min(len(self.buf), total) - HEADER.size - meta_size, body_size)
        start = self.base
        end = self.base + total
        body = bytes(self.buf[HEADER.size + meta_size:total])
        del self.buf[:total]
        self.base = end
        return meta, body, start, end, self.time_of(end)


# ----------------------------------------------------------------------------- shared state
@dataclass
class TilePlan:
    id: int
    roi: bool
    quality: int
    div: int
    skip: bool = False          # covered by the preview; not transmitted unless requested


@dataclass
class SenderLog:
    t: dict = field(default_factory=dict)
    frames: list = field(default_factory=list)   # (kind, id, bytes, t_write_start, t_write_end, quality, div)
    feedback: list = field(default_factory=list)  # (t_received, seq, n_requests, n_detections)
    stats: dict = field(default_factory=dict)


def _tcp_opt(sock: socket.socket, option: int | None, value: int) -> None:
    if option is None:   # option not available on this platform (e.g. TCP_NOTSENT_LOWAT on Windows)
        return
    try:
        sock.setsockopt(socket.IPPROTO_TCP, option, value)
    except OSError:   # not a TCP socket (e.g. a socketpair in unit tests)
        pass


def _is_context(tile, boxes, scale) -> bool:
    return any(intersection(tile.box, b) > 0 or relevance(tile.box, b, scale) >= 0.20 for b in boxes)


# ----------------------------------------------------------------------------- sender
class SenderV2:
    """Drone-side sender for one frame.  ``prepare`` performs all sender processing
    (detection, ROI selection, tiling, encoding) and ``transmit`` streams the frames."""

    def __init__(self, image: Image.Image, cfg: TransferConfig, detector, *, method: str,
                 link_kbps: float, name: str = "frame", baseline: dict | None = None,
                 bg_div: int | None = None, skip_redundant_background: bool = True,
                 feedback: bool = True, header_dedup: bool = True, roi_confidence: float | None = None,
                 bg_quality: int | None = None):
        if method not in METHODS:
            raise ValueError(f"Unknown method {method}")
        self.roi_confidence = float(cfg.confidence if roi_confidence is None else roi_confidence)
        self.bg_quality_override = bg_quality
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        self.image, self.cfg, self.detector, self.method = image, cfg, detector, method
        self.link_kbps = float(link_kbps or 0)
        self.name = name
        self.baseline = baseline or {}
        self.bg_div_override = bg_div
        self.skip_redundant_background = skip_redundant_background
        self.feedback_enabled = feedback and method == "adaptive"
        self.header_dedup = header_dedup
        self.log = SenderLog()
        self.hints: list[Detection] = []
        self.tiles = []
        self.plans: dict[int, TilePlan] = {}
        self._adaptive_order_cache = None
        self._adaptive_spatial_cache = {}
        self.adaptive_order_rebuilds = 0
        self.payload_cache: dict[tuple[int, int, int], tuple[bytes, bytes]] = {}
        self.size_cache: dict[int, int] = {}
        self.headers: dict[bytes, int] = {}
        self.preview = b""
        self.image_payload = b""
        self.encode_s = 0.0
        self.tile_encode_s = 0.0

    # -- stage helpers
    
    def _tile_jpeg(self, tid: int, quality: int, div: int) -> tuple[bytes, bytes]:
        key = (tid, quality, div)
        if key not in self.payload_cache:
            t0 = clock()

            tile = self.tiles[tid]

            # Extract only the tile that is about to be transmitted.
            crop = self.image.crop(tile.box)

            # Reduce background resolution when required.
            if div > 1:
                crop = crop.resize(
                    (
                        max(2, tile.width // div),
                        max(2, tile.height // div)
                    ),
                    Image.Resampling.BILINEAR
                )

            data = jpeg_bytes(
                crop,
                quality,
                optimize=not self.header_dedup,
                subsampling=0
            )

            self.payload_cache[key] = (
                split_jpeg(data) if self.header_dedup else (b"", data)
            )

            elapsed = clock() - t0
            self.encode_s += elapsed
            self.tile_encode_s += elapsed
        return self.payload_cache[key]

    def _full_tile_bytes(self, tid: int) -> int:
        if tid not in self.size_cache:
            tile = self.tiles[tid]
            crop = self.image.crop(tile.box)

            sample_w = min(32, tile.width)
            sample_h = min(32, tile.height)

            sample = crop.resize(
                (sample_w, sample_h),
                Image.Resampling.BILINEAR
            )

            sample_data = jpeg_bytes(
                sample,
                self.cfg.quality,
                optimize=False,
                subsampling=0
            )

            sample_pixels = sample_w * sample_h
            tile_pixels = tile.width * tile.height

            estimated = len(sample_data) * tile_pixels / sample_pixels

            self.size_cache[tid] = max(
                256,
                int(estimated * 1.5) + HEADER.size + 9 + TILE_HDR.size
            )
        return self.size_cache[tid]


    def prepare(self) -> None:
        T = self.log.t
        cfg = self.cfg
        T["t0"] = clock()
        if self.method in TILED:
            T["det_start"] = clock()
            self.hints = self.detector.predict(self.image, self.roi_confidence, cfg.classes)
            T["det_end"] = clock()
            # ROI selection: tile geometry, tile/detection association, ROI + context set, priorities
            T["roi_start"] = clock()
            self.tiles = grid(*self.image.size, cfg.tile_width, cfg.tile_height)
            associate(self.tiles, self.hints)
            scale = max(cfg.tile_width, cfg.tile_height)
            boxes = [d.box for d in self.hints]
            self.roi_ids = [t.id for t in self.tiles if _is_context(t, boxes, scale)]
            for t in self.tiles:
                t.priority = max((IMPORTANCE.get(d.label, .65) for d in t.detections), default=0)
            T["roi_end"] = clock()
            # Tile generation: keep tile coordinates only.
            # Actual image crops are created when each tile is transmitted.
            T["tile_start"] = clock()
            T["tile_end"] = clock()
            # Encoding: preview + every tile that will be transmitted at its planned quality
            T["enc_start"] = clock()
            enc0 = clock()
            # The preview is the fallback image for every pixel. On a slow
            # link, shrink it as well as suppressing background refinements.
            self.preview_edge, prev_q = self._preview_settings()
            pw, ph = preview_size(self.image.size, self.preview_edge)
            self.preview_scale = min(pw / self.image.width, ph / self.image.height)
            self.preview = jpeg_bytes(make_preview(self.image, self.preview_edge), prev_q, optimize=True)
            self.encode_s += clock() - enc0
            # Estimate full-resolution sizes without encoding complete tiles.
            self.full_est = sum(
            self._full_tile_bytes(t.id)
            for t in self.tiles
            )

            # Decide quality and resolution for each tile.
            self._plan_all(spent=0)

            # Do not encode all tiles here.
            # Tiles will be encoded individually during transmission.
            T["enc_end"] = clock()
            self.log.stats["encode_cpu_s"] = self.encode_s
        else:
            T["enc_start"] = clock()
            if self.method == "full":
                self.image_payload = jpeg_bytes(self.image, cfg.quality, optimize=True, subsampling=0)
                self.full_scale = 1.0
            else:
                b = self.baseline
                scale = float(b.get("scale", 1.0))
                img = self.image
                if scale < 0.999:
                    img = img.resize((max(8, round(img.width * scale)), max(8, round(img.height * scale))),
                                     Image.Resampling.LANCZOS)
                self.image_payload = jpeg_bytes(img, int(b["quality"]), optimize=True,
                                                subsampling=int(b.get("subsampling", 2)),
                                                progressive=self.method == "progressive")
                self.full_scale = scale
            T["enc_end"] = clock()
            self.log.stats["encode_cpu_s"] = T["enc_end"] - T["enc_start"]

    # -- quality planning (faithful to v1's capacity rule; see docs/Code_Audit.md)
    def _capacity_ratio(self, spent: int) -> float:
        rate = self.link_kbps
        if rate <= 0:
            return 1.0
        budget = rate * 125 * self.cfg.detail_budget_s
        if self.method == "fixed":
            return budget / max(1, self.full_est)
        remaining_full = sum(self._full_tile_bytes(i) for i, p in self.plans.items()
                             if not getattr(p, "_delivered", False)) if self.plans else self.full_est
        return max(0.0, budget - spent) / max(1, remaining_full)

    def _is_roi(self, tid: int) -> bool:
        tile = self.tiles[tid]
        scale = max(self.cfg.tile_width, self.cfg.tile_height)
        if tid in self.roi_set_static:
            return True
        if self.method == "adaptive" and self.feedback_enabled:
            if tid in self.requests:
                return True
            if _is_context(tile, [d.box for d in self.rx_detections], scale):
                return True
        return False

    # def _plan_tile(self, tid: int, ratio: float) -> TilePlan:
    #     cfg = self.cfg
    #     if ratio >= 1.0 or self._is_roi(tid):
    #         return TilePlan(tid, self._is_roi(tid), cfg.quality, 1)
    #     if self.bg_div_override:
    #         div = int(self.bg_div_override)
    #         q = max(22, min(cfg.quality - 45, 32)) if ratio >= 0.35 else max(15, min(cfg.quality - 55, 22))
    #         if self.bg_quality_override:
    #             q = int(self.bg_quality_override)
    #         if div == 1:
    #             q = cfg.quality
    #     elif ratio < 0.35:
    #         q, div = max(15, min(cfg.quality - 55, 22)), 6
    #     else:
    #         q, div = max(22, min(cfg.quality - 45, 32)), 4
    #     skip = (self.skip_redundant_background and div > 1 and (1.0 / div) <= self.preview_scale + 1e-9)
    #     return TilePlan(tid, False, q, div, skip=skip)


    def _preview_settings(self) -> tuple[int, int]:
        """Choose preview dimensions and JPEG quality from link rate (kbps)."""
        rate = self.link_kbps
        cfg = self.cfg
        if rate <= 25:
            return min(cfg.preview_edge, 96), 24
        if rate <= 75:
            return min(cfg.preview_edge, 128), 28
        if rate <= 150:
            return min(cfg.preview_edge, 160), 32
        if rate <= 350:
            return min(cfg.preview_edge, 192), 36
        if rate <= 750:
            return min(cfg.preview_edge, 256), 40
        if rate <= 1500:
            return min(cfg.preview_edge, 320), 44
        return cfg.preview_edge, max(25, cfg.quality - 35)

    def _plan_tile(self, tid: int, ratio: float) -> TilePlan:
        cfg = self.cfg
        is_roi = self._is_roi(tid)

        # Keep detected and context regions at native resolution and quality.
        if ratio >= 1.0 or is_roi:
            return TilePlan(tid, is_roi, cfg.quality, 1)

        # Progressively degrade background tiles as the estimated byte budget
        # shrinks.  The preview itself becomes smaller on slow links too.
        if self.bg_div_override is not None:
            div = max(1, int(self.bg_div_override))
            q = max(15, min(cfg.quality - 55, 22)) if ratio < 0.35 else max(22, min(cfg.quality - 45, 32))
            if self.bg_quality_override is not None:
                q = int(self.bg_quality_override)
            if div == 1:
                q = cfg.quality
        elif ratio < 0.05:
            q, div = 15, 16
        elif ratio < 0.12:
            q, div = 16, 12
        elif ratio < 0.25:
            q, div = 18, 8
        elif ratio < 0.45:
            q, div = 22, 6
        else:
            q, div = 30, 4

        # At <=100 kbps, reserve the link for the preview and ROI tiles.
        # Otherwise, skip refinements that cannot improve on the preview.
        skip = self.skip_redundant_background and (
            (0 < self.link_kbps <= 100)
            or (div > 1 and (1.0 / div) <= self.preview_scale + 1e-9)
        )
        return TilePlan(tid, False, q, div, skip=skip)

    def _plan_all(self, spent: int) -> None:
        if not hasattr(self, "roi_set_static"):
            self.roi_set_static = set(self.roi_ids)
            self.requests: dict[int, float] = {}
            self.rx_detections: list[Detection] = []
        ratio = self._capacity_ratio(spent)
        self.log.stats.setdefault("capacity_ratio_initial", ratio)
        for t in self.tiles:
            old = self.plans.get(t.id)
            if old is not None and getattr(old, "_delivered", False):
                continue
            self.plans[t.id] = self._plan_tile(t.id, ratio)

    # -- transmission
    def _order(self) -> list[int]:
        pending = [
            p for p in self.plans.values()
            if not getattr(p, "_delivered", False) and not p.skip
        ]

        if self.method == "fixed":
            return [
                p.id for p in sorted(
                    pending,
                    key=lambda p: (
                        not p.roi,
                        -self.tiles[p.id].priority,
                        p.id
                    )
                )
            ]

        pending_ids = {p.id for p in pending}

        # Reuse the existing ranking if no feedback has changed it.
        if self._adaptive_order_cache is not None:
            self._adaptive_order_cache = [
                tid for tid in self._adaptive_order_cache
                if tid in pending_ids
            ]

            if self._adaptive_order_cache:
                return self._adaptive_order_cache.copy()

        fused = list(self.hints)

        for det in self.rx_detections:
            fused = [
                d for d in fused
                if d.label != det.label or iou(d.box, det.box) < 0.4
            ]
            fused.append(det)

        candidates = [self.tiles[p.id] for p in pending]

        for tile in candidates:
            tile.acknowledged = False

        sizes = {
            p.id: self._full_tile_bytes(p.id)
            for p in pending
        }

        window_cfg = TransferConfig(
            **{**asdict(self.cfg), "max_batch": 32}
        )

        ranked = []
        remaining = list(candidates)

        while remaining:
            window = adaptive_window(
                remaining,
                fused,
                self.requests if self.feedback_enabled else {},
                sizes,
                self.link_kbps,
                window_cfg,
                spatial_cache=self._adaptive_spatial_cache
            )

            if not window:
                window = remaining[:1]

            ranked.extend(window)

            selected = {tile.id for tile in window}

            remaining = [
                tile for tile in remaining
                if tile.id not in selected
            ]

        # Keep important regions first, preserving adaptive ranking
        # within the ROI and background groups.
        roi_first = sorted(
            ranked,
            key=lambda tile: not self.plans[tile.id].roi
        )

        self._adaptive_order_cache = [
            tile.id for tile in roi_first
        ]

        self.adaptive_order_rebuilds += 1

        return self._adaptive_order_cache.copy()


    def _apply_feedback(self, meta: dict) -> None:
        req = {int(i): float(u) for i, u in meta.get("req", []) if 0 <= int(i) < len(self.tiles)}
        dets = [Detection(tuple(map(float, d[:4])), "person" if len(d) < 6 else str(d[5]), float(d[4]))
                for d in meta.get("det", [])]
        self.requests = req
        self.rx_detections = dets
        self._adaptive_order_cache = None
        # Upgrade: a requested tile that was skipped or sent at low quality is (re)sent at full quality.
        for tid in req:
            plan = self.plans.get(tid)
            if plan is None:
                continue
            if getattr(plan, "_delivered", False) and plan.quality >= self.cfg.quality and plan.div == 1:
                continue
            self.plans[tid] = TilePlan(tid, True, self.cfg.quality, 1)

    def transmit(self, sock: socket.socket) -> SenderLog:
        T = self.log.t
        cfg = self.cfg
        _tcp_opt(sock, TCP_NOTSENT_LOWAT, NOTSENT_LOWAT)
        _tcp_opt(sock, socket.TCP_NODELAY, 1)
        reader = FrameReader(sock)
        sent_bytes = 0
        header_ids: dict[bytes, int] = {}

        def send(frame: bytes, kind: str, ident=-1, quality=0, div=0):
            nonlocal sent_bytes
            ts = clock()
            sock.sendall(frame)
            te = clock()
            sent_bytes += len(frame)
            self.log.frames.append((kind, ident, len(frame), ts, te, quality, div))

        def drain_feedback():
            while True:
                item = reader.read(nonblocking=True)
                if item is None:
                    return
                meta = item[0]
                if meta.get("t") == "F":
                    self.log.feedback.append((item[4], meta.get("seq"), len(meta.get("req", [])), len(meta.get("det", []))))
                    if self.feedback_enabled:
                        self._apply_feedback(meta)
                        self._plan_all(sent_bytes)
                elif meta.get("t") == "D":
                    raise ProtocolError("Receiver finished before END")

        T["tx_start"] = clock()
        init = {"v": VERSION2, "name": self.name, "method": self.method, "w": self.image.width,
                "h": self.image.height, "mode": self.image.mode}
        if self.method in TILED:
            init.update(tw=cfg.tile_width, th=cfg.tile_height, pe=self.preview_edge,
                        hints=[[*map(lambda v: round(v, 1), d.box), round(d.confidence, 3)] for d in self.hints],
                        roi=sorted(self.roi_set_static), fb=self.feedback_enabled,
                        conf=cfg.confidence, rec=cfg.recognition, cls=list(cfg.classes))
        else:
            init.update(scale=self.full_scale, conf=cfg.confidence, rec=cfg.recognition, cls=list(cfg.classes),
                        prog=self.method == "progressive")
        send(pack_frame("INIT", **init), "INIT")
        if self.method in TILED:
            send(pack_frame("P", self.preview), "PREVIEW")
            while True:
                if self.feedback_enabled:
                    drain_feedback()
                order = self._order()
                if not order:
                    break
                tid = order[0]
                plan = self.plans[tid]
                header, scan = self._tile_jpeg(tid, plan.quality, plan.div)
                if self.header_dedup:
                    if header not in header_ids:
                        header_ids[header] = len(header_ids)
                        send(pack_frame("H", header, k=header_ids[header]), "HEADER", header_ids[header])
                    hid = header_ids[header]
                else:
                    hid = SELF_CONTAINED
                body = TILE_HDR.pack(tid, hid, plan.quality, plan.div) + scan
                send(pack_frame("T", body), "TILE", tid, plan.quality, plan.div)
                plan._delivered = True
            skipped = sorted(p.id for p in self.plans.values() if p.skip and not getattr(p, "_delivered", False))
            self.log.stats["tiles_skipped_preview_covered"] = len(skipped)
        else:
            send(pack_frame("I", self.image_payload), "IMAGE")
        send(pack_frame("E"), "END")
        T["tx_end_write"] = clock()
        # Wait for the receiver's completion message; keep consuming feedback.
        while True:
            item = reader.read(timeout=600)
            if item[0].get("t") == "D":
                T["done_rx"] = item[4]
                break
            if item[0].get("t") == "F":
                self.log.feedback.append((item[4], item[0].get("seq"), len(item[0].get("req", [])), len(item[0].get("det", []))))
        
        tile_frames = [
            frame for frame in self.log.frames
            if frame[0] == "TILE"
        ]

        roi_tile_bytes = sum(
            frame[2] for frame in tile_frames if frame[6] == 1
        )

        background_tile_bytes = sum(
            frame[2] for frame in tile_frames if frame[6] > 1
        )

        self.log.stats.update(
            feedback_messages=len(self.log.feedback),

            feedback_requested_tiles=sum(
                item[2] for item in self.log.feedback
            ),

            feedback_detected_objects=sum(
                item[3] for item in self.log.feedback
            ),

            adaptive_order_rebuilds=self.adaptive_order_rebuilds,

            tile_encode_cpu_s=round(self.tile_encode_s, 6),
            encode_cpu_total_s=round(self.encode_s, 6),

            roi_tile_bytes=roi_tile_bytes,

            background_tile_bytes=background_tile_bytes
        )

        self.log.stats.update(app_bytes_sent=sent_bytes, frames_sent=len(self.log.frames),
                              tiles_sent=sum(1 for f in self.log.frames if f[0] == "TILE"),
                              roi_tiles=len(self.roi_set_static) if self.method in TILED else None,
                              total_tiles=len(self.tiles) if self.method in TILED else None,
                              preview_bytes=len(self.preview), image_payload_bytes=len(self.image_payload),
                              hints=[[*d.box, d.confidence] for d in self.hints])
        return self.log


# ----------------------------------------------------------------------------- receiver
class Analyzer:
    """Runs detector passes on canvas snapshots in a background thread."""

    def __init__(self, detector, conf: float, classes: tuple[str, ...], on_result):
        self.detector, self.conf, self.classes, self.on_result = detector, conf, classes, on_result
        self.lock = threading.Lock()
        self.busy = False
        self.thread: threading.Thread | None = None

    def idle(self) -> bool:
        with self.lock:
            return not self.busy

    def submit(self, image: Image.Image, stage: str, info: dict) -> bool:
        with self.lock:
            if self.busy:
                return False
            self.busy = True
        self.thread = threading.Thread(target=self._run, args=(image, stage, info), daemon=True)
        self.thread.start()
        return True

    def _run(self, image, stage, info):
        try:
            t0 = clock()
            dets = self.detector.predict(image, self.conf, self.classes)
            t1 = clock()
            self.on_result(stage, dets, t0, t1, info)
        finally:
            with self.lock:
                self.busy = False

    def wait(self):
        t = self.thread
        if t is not None:
            t.join()


class ReceiverV2:
    def __init__(self, detector, *, progressive_analysis: bool = True):
        self.detector = detector
        self.progressive_analysis = progressive_analysis
        self.t: dict = {}
        self.frames: list = []           # (kind, id, start_off, end_off, t_complete, quality, div, payload_bytes)
        self.checkpoints: list = []      # {stage, t_start, t_end, detections, tiles_hq}
        self.decode_s = 0.0
        self.reconstruct_s = 0.0
        self.send_lock = threading.Lock()
        self.store: list = []            # raw frames for deadline replay (kind, meta, body, t_complete, start, end)

    def run(self, sock: socket.socket) -> dict:
        T = self.t
        _tcp_opt(sock, socket.TCP_NODELAY, 1)
        reader = FrameReader(sock)
        self.reader = reader
        meta, _, s0, e0, tc = reader.read(timeout=120)
        if meta.get("t") != "INIT" or meta.get("v") != VERSION2:
            raise ProtocolError("Expected v2 INIT")
        T["init_rx"] = tc
        self.init = meta
        method = meta["method"]
        size = (int(meta["w"]), int(meta["h"]))
        mode = meta["mode"]
        self.size, self.method, self.mode = size, method, mode
        conf, classes = float(meta["conf"]), tuple(meta["cls"])
        self.canvas = None
        self.version = 0                 # increments whenever the canvas changes
        analysed_version = [-1]
        headers: dict[int, bytes] = {}
        tiles = grid(size[0], size[1], meta["tw"], meta["th"]) if method in TILED else []
        self.tiles = tiles
        hq_ids: set[int] = set()
        quality_of: dict[int, int] = {}
        roi_ids = set(meta.get("roi", []))
        hints = [Detection(tuple(h[:4]), "person", float(h[4])) for h in meta.get("hints", [])]
        feedback_enabled = bool(meta.get("fb"))
        seq = [0]
        preview_scale = [1.0]
        lock = threading.Lock()

        def on_result(stage, dets, t0, t1, info):
            self.checkpoints.append({"stage": stage, "t_start": t0, "t_end": t1, "detections": dets, **info})
            if feedback_enabled:
                with lock:
                    received = set(hq_ids)
                reqs = make_feedback(tiles, dets, hints, received, float(meta["rec"]), preview_scale[0],
                                     min_detail_coverage=.5)
                seq[0] += 1
                frame = pack_frame("F", seq=seq[0], req=[[i, round(u, 3)] for i, u in reqs.items()],
                                   det=[[*map(lambda v: round(v, 1), d.box), round(d.confidence, 3)] for d in dets[:50]])
                try:
                    with self.send_lock:
                        sock.sendall(frame)
                except OSError:
                    pass

        analyzer = Analyzer(self.detector, conf, classes, on_result)

        def maybe_analyse(stage: str):
            if not self.progressive_analysis or self.canvas is None:
                return
            if self.version == analysed_version[0] or not analyzer.idle():
                return
            snapshot = self.canvas.copy()
            info = {"version": self.version, "tiles_hq": len(hq_ids), "rx_bytes": reader.received}
            if analyzer.submit(snapshot, stage, info):
                analysed_version[0] = self.version

        prog_state = {"analysed_at": 0}

        def on_progress(fmeta, have: int, total: int):
            # Progressive JPEG: analyse decodable prefixes while the frame is still arriving.
            if fmeta.get("t") != "I" or not meta.get("prog") or not self.progressive_analysis:
                return
            if have - prog_state["analysed_at"] < 0.2 * total or not analyzer.idle() or have < 2048:
                return
            start = HEADER.size + len(json.dumps(fmeta, separators=(",", ":")).encode())
            raw = bytes(reader.buf[start:start + have])
            img = self._decode_full(raw, size, float(meta["scale"]), partial=True)
            if img is None:
                return
            prog_state["analysed_at"] = have
            self.canvas = img
            self.version += 1
            maybe_analyse("partial")

        while True:
            meta_f, body, start, end, tc = reader.read(timeout=600, progress=on_progress)
            kind = meta_f.get("t")
            if kind == "H":
                headers[int(meta_f["k"])] = body
                self.frames.append(("HEADER", int(meta_f["k"]), start, end, tc, 0, 0, len(body)))
                self.store.append(("H", meta_f, body, tc, start, end))
            elif kind == "P":
                d0 = clock()
                pw, ph = preview_size(size, int(meta["pe"]))
                prev = Image.open(BytesIO(body))
                prev.load()
                d1 = clock()
                preview_scale[0] = min(pw / size[0], ph / size[1])
                canvas = enlarge(prev.convert(mode), size)
                d2 = clock()
                self.decode_s += d1 - d0
                self.reconstruct_s += d2 - d1
                self.canvas = canvas
                self.version += 1
                T["preview_rx"] = tc
                self.frames.append(("PREVIEW", -1, start, end, tc, 0, 0, len(body)))
                self.store.append(("P", meta_f, body, tc, start, end))
                maybe_analyse("preview")
            elif kind == "T":
                tid, hid, q, div = TILE_HDR.unpack_from(body)
                scan = body[TILE_HDR.size:]
                data = scan if hid == SELF_CONTAINED else headers[hid] + scan
                tile = tiles[tid]
                d0 = clock()
                patch = Image.open(BytesIO(data))
                patch.load()
                d1 = clock()
                if div > 1:
                    patch = enlarge(patch, (tile.width, tile.height))
                if patch.mode != mode:
                    patch = patch.convert(mode)
                if q >= quality_of.get(tid, -1):
                    self.canvas.paste(patch, (tile.x, tile.y))
                    quality_of[tid] = q
                    with lock:
                        if div == 1:
                            hq_ids.add(tid)
                d2 = clock()
                self.decode_s += d1 - d0
                self.reconstruct_s += d2 - d1
                self.version += 1
                self.frames.append(("TILE", tid, start, end, tc, q, div, len(scan)))
                self.store.append(("T", meta_f, body, tc, start, end))
                if tid in roi_ids or div == 1:
                    maybe_analyse("progressive")
            elif kind == "I":
                d0 = clock()
                img = self._decode_full(body, size, float(meta["scale"]), partial=False)
                d1 = clock()
                self.decode_s += d1 - d0
                self.canvas = img
                self.version += 1
                self.frames.append(("IMAGE", -1, start, end, tc, 0, 0, len(body)))
                self.store.append(("I", meta_f, body, tc, start, end))
            elif kind == "E":
                T["end_rx"] = tc
                self.frames.append(("END", -1, start, end, tc, 0, 0, 0))
                break
            else:
                raise ProtocolError(f"Unexpected v2 frame {kind}")
        T["last_data_rx"] = max((f[4] for f in self.frames if f[0] in ("TILE", "IMAGE", "PREVIEW")), default=tc)
        T["decode_done"] = clock()
        # Final analysis on the complete reconstruction (critical path).
        T["final_wait_start"] = clock()
        analyzer.wait()
        T["final_start"] = clock()
        final = self.detector.predict(self.canvas, conf, classes)
        T["final_end"] = clock()
        self.checkpoints.append({"stage": "final", "t_start": T["final_start"], "t_end": T["final_end"],
                                 "detections": final, "version": self.version, "tiles_hq": len(hq_ids),
                                 "rx_bytes": reader.received})
        self.final_detections = final
        with self.send_lock:
            sock.sendall(pack_frame("D"))
        T["done_tx"] = clock()
        self.hq_ids = hq_ids
        self.roi_ids = roi_ids
        self.quality_of = quality_of
        return {"t": T, "frames": self.frames, "decode_s": self.decode_s, "reconstruct_s": self.reconstruct_s,
                "app_bytes_received": reader.received, "roi_tiles": sorted(roi_ids), "hq_tiles": sorted(hq_ids)}

    def _decode_full(self, raw: bytes, size, scale: float, partial: bool):
        try:
            if partial:
                with _truncated_ok():
                    img = Image.open(BytesIO(raw))
                    img.load()
            else:
                img = Image.open(BytesIO(raw))
                img.load()
        except Exception:
            if not partial:
                raise
            return None
        if img.mode != self.mode:
            img = img.convert(self.mode)
        if img.size != size:
            img = enlarge(img, size)
        return img

    # ------------------------------------------------------------------ deadline replay (untimed)
    def canvas_at(self, cutoff: float):
        """Reconstruct exactly what the receiver held at time ``cutoff`` (frames complete by then;
        for full-frame images the prefix of bytes delivered by then)."""
        size, mode = self.size, self.mode
        canvas = None
        headers = {}
        tiles = self.tiles
        quality_of = {}
        delivered_roi_bytes = 0
        hq = set()
        state = []
        for kind, meta_f, body, tc, start, end in self.store:
            if tc <= cutoff:
                if kind == "H":
                    headers[int(meta_f["k"])] = body
                elif kind == "P":
                    pw, ph = preview_size(size, int(self.init["pe"]))
                    canvas = enlarge(Image.open(BytesIO(body)).convert(mode), size)
                    state.append(("P",))
                elif kind == "T":
                    tid, hid, q, div = TILE_HDR.unpack_from(body)
                    scan = body[TILE_HDR.size:]
                    data = scan if hid == SELF_CONTAINED else headers[hid] + scan
                    patch = Image.open(BytesIO(data))
                    patch.load()
                    if div > 1:
                        patch = enlarge(patch, (tiles[tid].width, tiles[tid].height))
                    if q >= quality_of.get(tid, -1) and canvas is not None:
                        canvas.paste(patch.convert(mode), (tiles[tid].x, tiles[tid].y))
                        quality_of[tid] = q
                        if div == 1:
                            hq.add(tid)
                    state.append(("T", tid, q))
                elif kind == "I":
                    canvas = self._decode_full(body, size, float(self.init["scale"]), partial=False)
                    state.append(("I", len(body)))
            elif kind == "I":
                # partial delivery of a full-frame image: bytes of the body received by the cutoff
                got = self._offset_at(cutoff) - start
                meta_len = len(json.dumps(meta_f, separators=(",", ":")).encode())
                have = got - HEADER.size - meta_len
                if have > 1024:
                    img = self._decode_full(body[:have], size, float(self.init["scale"]), partial=True)
                    if img is not None:
                        canvas = img
                        state.append(("Ipartial", have))
        return canvas, hq, tuple(state)

    def _offset_at(self, cutoff: float) -> int:
        off = 0
        for end, t in self.reader.chunks:
            if t <= cutoff:
                off = end
            else:
                break
        return off
