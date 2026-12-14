from __future__ import annotations

import shutil
import socket
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass, field
from threading import Event
from typing import Callable

from PIL import Image

from .core import (Detection, TransferConfig, _is_strict_int, area, decode, encode, grid,
                   intersection, iou, relevance, validate_image_size)
from .protocol import VERSION, Cancelled, Network, ProtocolError, Wire
from .scheduling import (adaptive_window, associate, exploration_order, fixed_order,
                         make_feedback, parse_requests)

VALID_COMPLETION_REASONS = (
    "all", "recognized", "budget", "roi", "no_roi_detected", "search_budget_exhausted", "bandwidth"
)

Observer = Callable[..., None]
DIRECT = Network(mode="direct", kbps=0, delay_ms=0)


def quiet(**_):
    pass


def netem_status(network: Network) -> str:
    executable = shutil.which("tc")
    if not executable:
        return "tc unavailable. Application simulation is available on this computer."
    try:
        checked = subprocess.run([executable, "qdisc", "show", "dev", network.interface],
                                 capture_output=True, text=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"Unable to read qdisc on {network.interface}: {exc}"
    lines = [line.strip() for line in checked.stdout.splitlines()
             if line.startswith("qdisc") and line.split()[1] in ("netem", "tbf", "htb")]
    if not lines:
        return f"No netem/rate qdisc visible on {network.interface}. Applying one requires CAP_NET_ADMIN."
    return f"Observed on {network.interface}: " + " | ".join(lines)


def preview_of(source: Image.Image, edge: int) -> Image.Image:
    scale = min(edge / max(source.size), 1)
    size = tuple(max(1, round(n * scale)) for n in source.size)
    return source.resize(size, Image.Resampling.NEAREST if source.mode == "I;16" else Image.Resampling.LANCZOS)


def enlarge(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    return image.resize(size, Image.Resampling.NEAREST if image.mode == "I;16" else Image.Resampling.BICUBIC)


@dataclass
class Prepared:
    name: str
    image: Image.Image
    config: TransferConfig
    detector: object
    dataset: str = "Local image"
    modality: str = "visual"
    detections: list[Detection] = field(init=False)
    encoding: str = field(init=False)
    preview: bytes = field(init=False, default=b"")
    payloads: dict[int, bytes] = field(init=False, default_factory=dict)
    tiles: list = field(init=False, default_factory=list)
    timings: dict[str, float] = field(init=False, default_factory=dict)
    source_bytes: int = field(init=False, default=0)

    def __post_init__(self):
        cfg = self.config
        validate_image_size(*self.image.size)
        self.encoding = "jpeg" if self.image.mode in ("L", "RGB") else "png"
        self.source_bytes = len(encode(self.image, cfg.quality, self.encoding))

        t0 = time.perf_counter()
        self.tiles = grid(*self.image.size, cfg.tile_width, cfg.tile_height) if cfg.strategy != "full" else []
        tile_grid_s = time.perf_counter() - t0

        t1 = time.perf_counter()
        self.detections = self.detector.predict(self.image, cfg.confidence, cfg.classes) if cfg.strategy != "full" else []
        sender_inference_s = time.perf_counter() - t1

        preview_generation_s = 0.0
        pre_encoding_s = 0.0
        if cfg.strategy == "full":
            t_enc = time.perf_counter()
            self.payloads[-1] = encode(self.image, cfg.quality, self.encoding)
            pre_encoding_s = time.perf_counter() - t_enc
        else:
            t_prev = time.perf_counter()
            preview = preview_of(self.image, cfg.preview_edge)
            if self.encoding == "png" and cfg.strategy == "adaptive" and cfg.completion in ("roi", "bandwidth") and preview.size == self.image.size:
                coarse = tuple(max(1, n // 2) for n in preview.size)
                preview = enlarge(preview.resize(coarse, Image.Resampling.NEAREST if preview.mode == "I;16" else Image.Resampling.BILINEAR), preview.size)
            prev_q = max(25, cfg.quality - 35) if (self.encoding == "jpeg" and cfg.strategy in ("fixed", "adaptive")) else cfg.quality
            self.preview = encode(preview, prev_q, self.encoding)
            preview_generation_s = time.perf_counter() - t_prev
            pre_encoding_s = preview_generation_s

        self.timings = {
            "tile_grid_s": tile_grid_s,
            "sender_inference_s": sender_inference_s,
            "preview_generation_s": preview_generation_s,
            "pre_encoding_s": pre_encoding_s,
            "prepared_at": time.perf_counter(),
        }

    def tile_payload(self, tile_id: int, quality: int | None = None, scale_div: int = 1) -> tuple[bytes, float]:
        """Lazily encode and cache a tile payload at the requested quality and scale, returning (bytes, encoding_s)."""
        eff_quality = self.config.quality if quality is None else max(10, min(100, int(quality)))
        eff_div = max(1, int(scale_div))
        cache_key = (tile_id, eff_quality, eff_div)
        if cache_key in self.payloads:
            return self.payloads[cache_key], 0.0
        if quality is None and eff_div == 1 and tile_id in self.payloads:
            return self.payloads[tile_id], 0.0
        tile = self.tiles[tile_id]
        t0 = time.perf_counter()
        crop = self.image.crop(tile.box)
        if eff_div > 1 and tile.width >= 8 and tile.height >= 8:
            # Downsample background tiles before encoding so fewer pixels are transmitted over TCP.
            ew, eh = max(2, tile.width // eff_div), max(2, tile.height // eff_div)
            crop = crop.resize((ew, eh), Image.Resampling.NEAREST if crop.mode == "I;16" else Image.Resampling.BILINEAR)
        data = encode(crop, eff_quality, self.encoding)
        dt = time.perf_counter() - t0
        self.payloads[cache_key] = data
        if eff_quality == self.config.quality and eff_div == 1:
            self.payloads[tile_id] = data
        return data, dt

    def encoded_tile_dimensions(self, tile_id: int, quality: int, scale_div: int = 1) -> tuple[int, int]:
        tile = self.tiles[tile_id]
        if scale_div > 1 and tile.width >= 8 and tile.height >= 8:
            return max(2, tile.width // scale_div), max(2, tile.height // scale_div)
        return tile.width, tile.height

    def estimated_tile_size(self, tile_id: int) -> int:
        if tile_id in self.payloads:
            return len(self.payloads[tile_id])
        tile = self.tiles[tile_id]
        bpp = 0.25 if self.encoding == "jpeg" else 1.5
        return max(512, int(tile.width * tile.height * bpp))


@dataclass
class Received:
    session: str
    image: Image.Image
    detections: list[Detection]
    checkpoints: list[dict]
    report: dict


def deserialize_detections(data, width: int, height: int) -> list[Detection]:
    if not isinstance(data, list) or len(data) > 100:
        raise ProtocolError("Invalid detection list")
    values = []
    for record in data:
        box = tuple(float(n) for n in record["box"])
        confidence = float(record["confidence"])
        label = record["label"]
        if not (len(box) == 4 and 0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height
                and 0 <= confidence <= 1 and isinstance(label, str) and len(label) <= 100):
            raise ProtocolError("Invalid detection coordinates or score")
        values.append(Detection(box, label, confidence))
    return values


def measurements(wire: Wire, start: float) -> dict:
    elapsed = max(0.0, time.perf_counter() - start)
    return {"bytes_sent": wire.tx, "bytes_received": wire.rx, "elapsed_s": elapsed,
            "mean_tx_kbps": wire.tx * .008 / max(.001, elapsed),
            "mean_rx_kbps": wire.rx * .008 / max(.001, elapsed),
            "simulated_recovery_bytes": wire.simulated_bytes,
            "simulated_segment_retries": wire.simulated_segments}


def sender_socket(host: str, port: int) -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((host, port))
        listener.listen(1)
        listener.settimeout(.25)
        return listener
    except BaseException:
        listener.close()
        raise


def serve_once(listener: socket.socket, prepared: Prepared, network: Network,
               stop: Event, emit: Observer = quiet, wait_seconds: float = 300) -> dict:
    end = time.monotonic() + wait_seconds
    emit(status="Listening", message=f"Waiting for ground station on {listener.getsockname()[0]}:{listener.getsockname()[1]}")
    while not stop.is_set():
        if time.monotonic() > end:
            raise TimeoutError("No receiver connected before the sender's listen timeout")
        try:
            connection, address = listener.accept()
        except socket.timeout:
            continue
        with connection:
            emit(status="Connected", message=f"Receiver connected from {address[0]}:{address[1]}")
            wire = Wire(connection, stop, DIRECT)
            try:
                return transmit(wire, prepared, network, emit)
            except Cancelled:
                send_cancel(wire)
                raise
            except (OSError, ValueError, KeyError, TypeError, ProtocolError, RuntimeError) as exc:
                send_error(wire, exc)
                raise
    raise Cancelled("Sender stopped")


def send_cancel(wire: Wire) -> None:
    if not wire.stop.is_set():
        return
    wire._close_link()   # never interleave a direct write with frames held by the pipelined link
    if wire.partial_write:
        return
    from .protocol import HEADER

    meta = b'{"type":"CANCEL"}'
    try:
        wire.socket.send(HEADER.pack(len(meta), 0) + meta)
    except OSError:
        pass


def send_error(wire: Wire, error: Exception) -> None:
    if wire.partial_write:
        return
    try:
        wire.network = DIRECT
        wire.send("ERROR", message=str(error)[:500])
    except (OSError, Cancelled, ProtocolError):
        pass


def connect(host: str, port: int, stop: Event, emit: Observer, seconds: float) -> socket.socket:
    end = time.monotonic() + seconds
    emit(status="Connecting", message=f"Connecting to {host}:{port}. Retrying if the sender starts later.")
    while not stop.is_set():
        try:
            return socket.create_connection((host, port), timeout=min(1, max(.1, end - time.monotonic())))
        except OSError as error:
            if time.monotonic() >= end:
                raise ConnectionError(f"Cannot reach sender at {host}:{port}: {error}") from error
            stop.wait(.35)
    raise Cancelled("Receiver stopped")


def receive_from(host: str, port: int, detector, stop: Event, emit: Observer = quiet,
                 connect_seconds: float = 20) -> Received:
    with connect(host, port, stop, emit, connect_seconds) as sock:
        wire = Wire(sock, stop, DIRECT, seed_offset=1)
        try:
            return receive(wire, detector, emit)
        except Cancelled:
            send_cancel(wire)
            raise
        except (OSError, ValueError, KeyError, TypeError, ProtocolError, RuntimeError) as exc:
            send_error(wire, exc)
            raise


def emit_source(prepared: Prepared, emit: Observer) -> None:
    cfg = prepared.config
    tiles = prepared.tiles
    details = []
    for detection in prepared.detections:
        details.append({**asdict(detection), "tiles": [t.id for t in tiles if intersection(t.box, detection.box)]})
    emit(name=prepared.name, dataset=prepared.dataset, modality=prepared.modality, strategy=cfg.strategy,
         source=prepared.image, source_detections=details, width=prepared.image.width,
         height=prepared.image.height, tile_width=cfg.tile_width, tile_height=cfg.tile_height,
         recognition_threshold=cfg.recognition, model=getattr(prepared.detector, "name", "test-double"),
         source_bytes=prepared.source_bytes,
         total_tiles=len(tiles) if cfg.strategy != "full" else 0)


def transmit(wire: Wire, prepared: Prepared, network: Network, emit: Observer) -> dict:
    hello, _ = wire.expect("HELLO")
    if hello.get("version") != VERSION:
        raise ProtocolError("Incompatible protocol version")
    cfg = prepared.config
    width, height = prepared.image.size
    validate_image_size(width, height)
    tiles = prepared.tiles
    for t in tiles:
        t.sent = False
        t.acknowledged = False
        t.priority = 0.0
    hints = prepared.detections
    if cfg.strategy != "full":
        associate(tiles, hints)
    ordered = fixed_order(tiles) if cfg.strategy == "fixed" else tiles
    session = uuid.uuid4().hex
    network_observation = netem_status(network) if network.mode == "netem" else None
    if network_observation:
        emit(message=network_observation)
    wire_config = asdict(cfg)
    wire.send("INIT", version=VERSION, session=session, name=prepared.name, dataset=prepared.dataset,
              modality=prepared.modality, width=width, height=height, mode=prepared.image.mode,
              encoding=prepared.encoding, config=wire_config, network=asdict(network), netem=network_observation,
              hints=[asdict(d) for d in hints] if cfg.strategy == "adaptive" else [])
    wire.expect("READY")
    wire.network = network
    wire.rng.seed(network.seed)
    wire.started = start = time.perf_counter()
    initial_tx = wire.tx
    emit(status="Transmitting", session=session, network=asdict(network), netem=network_observation,
         message=f"{cfg.strategy.capitalize()} session {session[:8]} started")
    recovery_bytes = retries = 0
    sent: set[int] = set()
    acked: set[int] = set()
    order = []
    batches = []
    measured_rate = 0.
    round_id = 0
    feedback: dict = {}
    control_timeout = max(60, 3 * (network.delay_ms + network.jitter_ms) / 1000)
    scheduler_s = 0.0
    live_encoding_s = 0.0
    ages: dict[int, int] = {}
    spatial_cache: dict[tuple[int, tuple], tuple[float, float, float]] = {}
    explored_tiles = 0
    saw_roi = bool(hints)
    bg_quality = max(20, min(cfg.quality - 45, 35))
    initial_rate = network.rate(0)
    full_est = sum(prepared.estimated_tile_size(t.id) + 256 for t in tiles) if tiles else len(prepared.payloads.get(-1, b""))
    sufficient_bandwidth = (
        network.mode == "direct"
        or initial_rate == 0
        or full_est <= initial_rate * 125 * cfg.detail_budget_s
    )
    lossless_all = prepared.encoding == "png" and cfg.completion == "all"
    sent_quality: dict[int, int] = {}
    tile_quality_labels: dict[int, str] = {}

    def apply_feedback(meta: dict):
        if meta.get("round") != round_id:
            raise ProtocolError("Unexpected feedback round")
        meta["requests"] = parse_requests(meta.get("requests", []), len(tiles)) if cfg.strategy == "adaptive" else {}
        meta["detections"] = deserialize_detections(meta.get("detections", []), width, height)
        return meta

    if prepared.preview:
        size = preview_of(prepared.image, cfg.preview_edge).size
        wire.send("PREVIEW", prepared.preview, width=size[0], height=size[1], encoding=prepared.encoding)
        emit(**measurements(wire, start), message="Preview transmitted. Waiting for receiver analysis.")
        feedback = apply_feedback(wire.expect("FEEDBACK", control_timeout)[0])

    def capacity_ratio() -> float:
        if network.mode == "direct":
            return 1.0
        sched_rate = network.rate(time.perf_counter() - start)
        if sched_rate == 0:
            if network.mode == "netem" and measured_rate > 0:
                sched_rate = measured_rate
            else:
                return 1.0
        if cfg.strategy == "fixed":
            return (initial_rate * 125 * cfg.detail_budget_s) / max(1, full_est)
        eff_rate = sched_rate * max(0.1, 1.0 - network.loss_pct / 100.0)
        rem_full = sum(prepared.estimated_tile_size(t.id) + 256 for t in tiles if not t.acknowledged)
        spent = (wire.tx - initial_tx) + wire.simulated_bytes
        rem_budget = max(0.0, eff_rate * 125 * cfg.detail_budget_s - spent)
        return rem_budget / max(1, rem_full)

    def tile_target_quality(tile_id: int) -> tuple[int, str, int]:
        ratio = capacity_ratio()
        if lossless_all or ratio >= 1.0:
            return cfg.quality, "high", 1
        tile = tiles[tile_id]
        context_scale = max(cfg.tile_width, cfg.tile_height)
        if cfg.strategy == "fixed":
            is_roi = any(intersection(tile.box, d.box) > 0 or relevance(tile.box, d.box, context_scale) >= 0.20 for d in hints)
        else:
            reqs = feedback.get("requests", {})
            dets = feedback.get("detections", [])
            is_roi = (
                tile_id in reqs
                or any(intersection(tile.box, d.box) > 0 or relevance(tile.box, d.box, context_scale) >= 0.20 for d in hints)
                or any(intersection(tile.box, d.box) > 0 or relevance(tile.box, d.box, context_scale) >= 0.20 for d in dets)
            )
        if is_roi:
            return cfg.quality, "high", 1
        if ratio < 0.35:
            return max(15, min(cfg.quality - 55, 22)), "low", 6
        return max(22, min(cfg.quality - 45, 32)), "low", 4

    def send_item(tile_id: int) -> int:
        nonlocal live_encoding_s
        if tile_id < 0:
            return wire.send("FULL", prepared.payloads[tile_id], id=tile_id, encoding=prepared.encoding)
        tile = tiles[tile_id]
        q_val, q_label, s_div = tile_target_quality(tile_id)
        payload, enc_dt = prepared.tile_payload(tile_id, quality=q_val, scale_div=s_div)
        ew, eh = prepared.encoded_tile_dimensions(tile_id, q_val, scale_div=s_div)
        live_encoding_s += enc_dt
        length = wire.send("TILE", payload, **tile.geometry(), encoding=prepared.encoding,
                           encoded_width=ew, encoded_height=eh,
                           priority=round(tile.priority, 6), tile_quality=q_label, quality_level=q_val)
        tile.sent = True
        sent_quality[tile_id] = q_val
        tile_quality_labels[tile_id] = q_label
        if tile_id not in sent:
            order.append(tile_id)
            sent.add(tile_id)
        emit(**measurements(wire, start), sent_ids=sorted(sent), sent_count=len(sent),
             in_flight_ids=[tile_id], tile_qualities=tile_quality_labels.copy(),
             acknowledged_count=len(acked - {-1}), order=order.copy(),
             application_retries=retries, application_recovery_bytes=recovery_bytes)
        return length

    def burst(ids: list[int]) -> dict:
        nonlocal retries, recovery_bytes, measured_rate, round_id
        round_id += 1
        begin = time.monotonic()
        size = sum(send_item(i) for i in ids)
        wire.send("POLL", round=round_id)
        current = None
        first_ack = None
        for attempt in range(cfg.ack_retries + 1):
            deadline = time.monotonic() + control_timeout
            while current is None or any(i not in acked for i in ids):
                remaining = deadline - time.monotonic()
                if current is not None:
                    remaining = min(remaining, cfg.ack_timeout + max(0, network.delay_ms + network.jitter_ms) / 500)
                try:
                    reply, _ = wire.receive(remaining)
                except TimeoutError:
                    break
                if reply["type"] == "ACK" and type(reply.get("id")) is int and reply["id"] in ids:
                    acked.add(reply["id"])
                    if reply["id"] >= 0:
                        tiles[reply["id"]].acknowledged = True
                    if all(i in acked for i in ids) and first_ack is None:
                        first_ack = time.monotonic()
                elif reply["type"] == "ACK" and type(reply.get("id")) is int and reply["id"] in acked:
                    continue
                elif reply["type"] == "FEEDBACK" and current is None:
                    current = apply_feedback(reply)
                    deadline = time.monotonic() + cfg.ack_timeout + max(0, network.delay_ms + network.jitter_ms) / 500
                else:
                    raise ProtocolError(f"Unexpected {reply['type']} during window")
            missing = [i for i in ids if i not in acked]
            if not missing and current is not None:
                break
            if current is None:
                raise TimeoutError("Ground station did not return window feedback")
            if attempt == cfg.ack_retries:
                raise TimeoutError(f"ACK retry limit exceeded for IDs {missing}")
            for tile_id in missing:
                recovery_bytes += send_item(tile_id)
                retries += 1
                emit(message=f"Retrying tile {tile_id} after missing ACK")
        if first_ack is not None:
            sample = size * .008 / max(.001, first_ack - begin)
            measured_rate = sample if not measured_rate else .5 * sample + .5 * measured_rate
        emit(**measurements(wire, start), acknowledged_count=len(acked - {-1}), measured_link_kbps=measured_rate,
             in_flight_ids=[], application_retries=retries, application_recovery_bytes=recovery_bytes,
             feedback_round=round_id,
             feedback_requests=[{"id": k, "urgency": round(v, 3)} for k, v in (current or {}).get("requests", {}).items()],
             message=f"Window {round_id}: {len(ids)} acknowledged")
        return current

    reason = "all"
    if cfg.strategy == "full":
        feedback = burst([-1])
    else:
        limit = min(cfg.tile_budget, len(tiles)) if cfg.strategy == "adaptive" and cfg.completion == "budget" else len(tiles)
        while len(acked) < limit:
            if cfg.strategy == "adaptive" and cfg.completion == "recognized" and feedback.get("recognized"):
                reason = "recognized"
                break
            rate = network.rate(time.perf_counter() - start)
            if cfg.strategy == "adaptive":
                if not rate and network.mode == "netem":
                    rate = measured_rate or network.kbps
                fused = list(hints)
                for detection in feedback.get("detections", []):
                    fused = [d for d in fused if d.label != detection.label or iou(d.box, detection.box) < .4]
                    fused.append(detection)
                if fused:
                    saw_roi = True
                requests = feedback.get("requests", {})
                # Upgrade previously low-quality background tiles if receiver feedback now requests them.
                if not lossless_all:
                    for req_id in requests:
                        if 0 <= req_id < len(tiles) and tiles[req_id].acknowledged and sent_quality.get(req_id, cfg.quality) < cfg.quality:
                            tiles[req_id].acknowledged = False
                            acked.discard(req_id)
                candidates = tiles
                remaining_bytes = None
                if cfg.completion in ("roi", "bandwidth"):
                    critical = [tile for tile in tiles if not tile.acknowledged
                                and (tile.id in requests or any(intersection(tile.box, d.box) for d in fused))]
                    if critical:
                        candidates = critical
                    elif cfg.completion == "roi":
                        if cfg.roi_fallback == "strict" or explored_tiles >= cfg.roi_explore_budget:
                            if saw_roi:
                                reason = "roi"
                            elif cfg.roi_fallback == "strict":
                                reason = "no_roi_detected"
                            else:
                                reason = "search_budget_exhausted"
                            break
                        unacked = [t for t in tiles if not t.acknowledged]
                        explore = exploration_order(unacked, cfg.roi_fallback)
                        remaining_explore = max(0, cfg.roi_explore_budget - explored_tiles)
                        candidates = explore[:min(cfg.max_batch, remaining_explore)]
                        if not candidates:
                            reason = "roi" if saw_roi else "search_budget_exhausted"
                            break
                        explored_tiles += len(candidates)
                    elif rate:
                        capacity = int(rate * 125 * cfg.detail_budget_s)
                        remaining_bytes = capacity - (wire.tx - initial_tx) - wire.simulated_bytes
                sizes = {t.id: prepared.estimated_tile_size(t.id) for t in candidates if not t.acknowledged}
                t_sched = time.perf_counter()
                window = adaptive_window(candidates, fused, requests, sizes, rate, cfg,
                                         remaining_bytes=remaining_bytes, ages=ages,
                                         spatial_cache=spatial_cache)
                scheduler_s += time.perf_counter() - t_sched
                if not window:
                    reason = "bandwidth"
                    break
                # Encode selected window tiles and re-verify exact byte budget if constrained.
                if remaining_bytes is not None:
                    exact_window = []
                    used = 0
                    for t in window:
                        payload, enc_dt = prepared.tile_payload(t.id)
                        live_encoding_s += enc_dt
                        if used + len(payload) + 256 <= remaining_bytes:
                            exact_window.append(t)
                            used += len(payload) + 256
                    window = exact_window
                    if not window:
                        reason = "bandwidth"
                        break
                selected_ids = {t.id for t in window}
                for t in candidates:
                    if not t.acknowledged and t.id not in selected_ids:
                        ages[t.id] = ages.get(t.id, 0) + 1
            else:
                window = [t for t in ordered if not t.acknowledged][:cfg.max_batch]
            ids = [t.id for t in window[:limit - len(acked)]]
            batch_info = {"round": round_id + 1, "tile_ids": ids, "effective_kbps": rate,
                          "requested_ids": list(feedback.get("requests", {})), "priorities": {
                              t.id: round(t.priority, 6) for t in window if t.id in ids}}
            batches.append(batch_info)
            emit(last_batch=batch_info, in_flight_ids=[i for i in ids if i >= 0])
            feedback = burst(ids)
        if limit < len(tiles) and reason == "all":
            reason = "budget"
    wire.send("DONE", reason=reason, acknowledged=len(acked - {-1}), application_retries=retries,
              application_recovery_bytes=recovery_bytes, simulated_recovery_bytes=wire.simulated_bytes,
              simulated_segment_retries=wire.simulated_segments)
    while True:
        final, _ = wire.receive(control_timeout)
        if final["type"] == "DONE_ACK":
            break
        if final["type"] != "ACK" or final.get("id") not in acked:
            raise ProtocolError("Expected completion acknowledgement")
    comm = measurements(wire, start)
    end_to_end_s = (
        prepared.timings.get("tile_grid_s", 0.0)
        + prepared.timings.get("sender_inference_s", 0.0)
        + prepared.timings.get("pre_encoding_s", 0.0)
        + comm["elapsed_s"]
    )
    summary = {**comm, "session": session, "name": prepared.name, "strategy": cfg.strategy,
               "source_bytes": prepared.source_bytes,
               "application_retries": retries, "application_recovery_bytes": recovery_bytes,
               "acknowledged_count": len(acked - {-1}), "tile_order": order, "batches": batches,
               "completion_reason": reason, "netem": network_observation,
               "scheduler_s": scheduler_s, "live_encoding_s": live_encoding_s,
               "end_to_end_s": end_to_end_s, **prepared.timings}
    emit(**summary, status="Complete", message=f"Session complete · {reason}")
    return summary


def receive(wire: Wire, detector, emit: Observer) -> Received:
    wire.send("HELLO", version=VERSION)
    meta, _ = wire.expect("INIT", 120)
    if meta["version"] != VERSION:
        raise ProtocolError("Incompatible protocol version")
    cfg = TransferConfig(**meta["config"])
    network = Network(**meta["network"])
    width, height = int(meta["width"]), int(meta["height"])
    validate_image_size(width, height)
    size = width, height
    tiles = grid(width, height, cfg.tile_width, cfg.tile_height) if cfg.strategy != "full" else []
    session, encoding, mode = meta["session"], meta["encoding"], meta["mode"]
    if (encoding, mode) not in (("jpeg", "RGB"), ("jpeg", "L"), ("png", "RGBA"), ("png", "LA"), ("png", "I;16")):
        raise ProtocolError("Unsupported image encoding or channel layout")
    hints = deserialize_detections(meta.get("hints", []), width, height)
    total = 0 if cfg.strategy == "full" else len(tiles)
    emit(status="Receiving", message=f"Session {session[:8]} initialized", session=session,
         name=meta["name"], dataset=meta["dataset"], modality=meta["modality"], strategy=cfg.strategy,
         width=width, height=height, tile_width=cfg.tile_width, tile_height=cfg.tile_height,
         total_tiles=total, network=asdict(network), netem=meta.get("netem"),
         recognition_threshold=cfg.recognition, model=getattr(detector, "name", "test-double"))
    wire.send("READY")
    wire.network = network
    wire.rng.seed(network.seed + 1)
    wire.started = start = time.perf_counter()
    received_ids: set[int] = set()
    tile_qualities: dict[int, int] = {}
    tile_quality_labels: dict[int, str] = {}
    requests: dict[int, float] = {}
    detections: list[Detection] = []
    checkpoints = []
    canvas = None
    preview_scale = 1.
    first = None
    first_detection = None
    recognition_status = "none"
    last_analysis_count = 0
    last_visual = 0.
    round_number = 0
    receiver_decoding_s = 0.0
    reconstruction_s = 0.0
    receiver_inference_s = 0.0

    def visualize(force: bool = False):
        nonlocal last_visual
        now = time.perf_counter()
        fields = {}
        if canvas is not None and (force or now - last_visual > .16):
            fields["reconstruction"] = canvas
            last_visual = now
        emit(**measurements(wire, start), received_ids=sorted(received_ids - {-1}),
             received_count=len(received_ids - {-1}), requested_ids=[i for i in requests if i not in received_ids],
             requested_details=[{"id": i, "urgency": round(u, 3)} for i, u in requests.items() if i not in received_ids],
             tile_qualities=tile_quality_labels.copy(),
             detections=[asdict(d) for d in detections], recognition=first,
             first_detection=first_detection, recognition_status=recognition_status, **fields)

    def _is_verified_recognition(det: Detection) -> bool:
        if det.confidence < cfg.recognition:
            return False
        if cfg.recognition_policy == "confidence_only" or cfg.strategy == "full":
            return True
        det_area = max(1e-9, area(det.box))
        covered = sum(intersection(tiles[i].box, det.box) for i in received_ids if 0 <= i < len(tiles))
        coverage = covered / det_area
        min_side = min(det.box[2] - det.box[0], det.box[3] - det.box[1])
        # Preview is already native resolution if preview_scale >= 0.999.
        if preview_scale < 0.999:
            if coverage < cfg.min_detail_coverage:
                return False
            if min_side < cfg.min_box_side and coverage < 0.8:
                return False
        # Require temporal consistency across successive inference checkpoints.
        if cfg.stability_checkpoints > 1:
            matches = 1
            for point in reversed(checkpoints):
                if any(prev.label == det.label and prev.confidence >= cfg.confidence
                       and iou(prev.box, det.box) >= cfg.stability_iou for prev in point["detections"]):
                    matches += 1
                    if matches >= cfg.stability_checkpoints:
                        break
            if matches < cfg.stability_checkpoints:
                return False
        return True

    def analyze(image: Image.Image, stage: str, scale_x: float = 1, scale_y: float = 1):
        nonlocal detections, first, first_detection, recognition_status, last_analysis_count, receiver_inference_s
        nbytes = wire.rx
        t_inf = time.perf_counter()
        found = detector.predict(image, cfg.confidence, cfg.classes)
        detections = [Detection((d.box[0] * scale_x, d.box[1] * scale_y,
                                 d.box[2] * scale_x, d.box[3] * scale_y), d.label, d.confidence)
                      for d in found]
        if stage == "progressive":
            focus = [d for d in detections if d.confidence < cfg.recognition
                     or min(d.box[2] - d.box[0], d.box[3] - d.box[1]) < 24][:3]
            for d in focus:
                overlap = sum(intersection(tiles[i].box, d.box) for i in received_ids if 0 <= i < len(tiles))
                if overlap < .8 * area(d.box):
                    continue
                margin = max(24, int(max(d.box[2] - d.box[0], d.box[3] - d.box[1])))
                x = max(0, int(d.box[0]) - margin)
                y = max(0, int(d.box[1]) - margin)
                crop = image.crop((x, y, min(width, int(d.box[2]) + margin),
                                   min(height, int(d.box[3]) + margin)))
                for local in detector.predict(crop, cfg.confidence, cfg.classes):
                    refined = Detection((local.box[0] + x, local.box[1] + y,
                                         local.box[2] + x, local.box[3] + y), local.label, local.confidence)
                    if not any(k.label == refined.label and iou(k.box, refined.box) > .45
                               and k.confidence >= refined.confidence for k in detections):
                        detections = [k for k in detections if k.label != refined.label
                                      or iou(k.box, refined.box) <= .45]
                        detections.append(refined)
            detections = sorted(detections, key=lambda d: -d.confidence)[:100]
        receiver_inference_s += time.perf_counter() - t_inf
        last_analysis_count = len(received_ids)
        elapsed = time.perf_counter() - start
        if first_detection is None and detections:
            first_detection = {"seconds": elapsed, "bytes": nbytes, "stage": stage}
        verified = any(_is_verified_recognition(d) for d in detections)
        preliminary = any(d.confidence >= cfg.recognition for d in detections)
        if verified:
            recognition_status = "stable_recognition"
        elif preliminary:
            recognition_status = "needs_detail"
        elif detections:
            recognition_status = "initial_detection"
        else:
            recognition_status = "none"
        checkpoints.append({"stage": stage, "seconds": elapsed, "bytes": nbytes,
                            "detections": detections, "recognition_status": recognition_status})
        if first is None and verified:
            first = {"seconds": elapsed, "bytes": nbytes, "stage": stage, "policy": cfg.recognition_policy}
            emit(message=f"Verified recognition · {elapsed:.2f} s ({cfg.recognition_policy})")

    def give_feedback(round_id: int):
        nonlocal requests
        if cfg.strategy == "adaptive":
            requests = make_feedback(tiles, detections, hints, received_ids, cfg.recognition,
                                     preview_scale, min_detail_coverage=cfg.min_detail_coverage)
        wire.send("FEEDBACK", round=round_id, requests=list(requests.items()),
                  detections=[asdict(d) for d in detections] if cfg.strategy == "adaptive" else [],
                  recognized=first is not None, recognition_status=recognition_status)
        if cfg.strategy == "adaptive" and requests:
            emit(message=f"Feedback round {round_id}: {len(requests)} tile(s) requested")
        visualize(True)

    if cfg.strategy != "full":
        info, body = wire.expect("PREVIEW", 1200)
        pw, ph = info["width"], info["height"]
        expected = min(cfg.preview_edge / max(size), 1)
        if (pw, ph) != tuple(max(1, round(n * expected)) for n in size) or info.get("encoding") != encoding:
            raise ProtocolError("Invalid preview metadata")
        t_dec = time.perf_counter()
        preview = decode(body, (pw, ph), mode, encoding)
        receiver_decoding_s += time.perf_counter() - t_dec
        preview_scale = min(pw / width, ph / height)
        t_rec = time.perf_counter()
        canvas = enlarge(preview, size)
        reconstruction_s += time.perf_counter() - t_rec
        emit(status="Receiving", preview=preview, reconstruction=canvas, **measurements(wire, start),
             message=f"Preview received · {pw} × {ph}")
        analyze(preview, "preview", width / pw, height / ph)
        give_feedback(0)

    while True:
        info, body = wire.receive(1200)
        kind = info["type"]
        if kind in ("TILE", "FULL"):
            tile_id = info.get("id")
            if info.get("encoding") != encoding or type(tile_id) is not int:
                raise ProtocolError("Invalid image frame")
            if kind == "FULL":
                if cfg.strategy != "full" or tile_id != -1:
                    raise ProtocolError("Unexpected full image")
                if tile_id not in received_ids:
                    t_dec = time.perf_counter()
                    canvas = decode(body, size, mode, encoding)
                    receiver_decoding_s += time.perf_counter() - t_dec
            else:
                if cfg.strategy == "full" or not 0 <= tile_id < len(tiles):
                    raise ProtocolError("Unknown tile ID")
                tile = tiles[tile_id]
                if any(info.get(k) != v for k, v in tile.geometry().items()):
                    raise ProtocolError("Tile coordinates contradict the grid")
                q_level = info.get("quality_level", cfg.quality)
                q_label = info.get("tile_quality", "high")
                ew = info.get("encoded_width", tile.width)
                eh = info.get("encoded_height", tile.height)
                if not (_is_strict_int(ew) and _is_strict_int(eh) and 1 <= ew <= tile.width and 1 <= eh <= tile.height):
                    raise ProtocolError("Invalid encoded tile dimensions")
                if tile_id not in received_ids or q_level > tile_qualities.get(tile_id, -1):
                    t_dec = time.perf_counter()
                    patch = decode(body, (ew, eh), mode, encoding)
                    receiver_decoding_s += time.perf_counter() - t_dec
                    t_rec = time.perf_counter()
                    if (ew, eh) != (tile.width, tile.height):
                        patch = enlarge(patch, (tile.width, tile.height))
                    canvas.paste(patch, (tile.x, tile.y))
                    reconstruction_s += time.perf_counter() - t_rec
                    tile_qualities[tile_id] = q_level
                    tile_quality_labels[tile_id] = q_label
            received_ids.add(tile_id)
            wire.send("ACK", id=tile_id)
            visualize()
        elif kind == "POLL":
            round_number += 1
            if info.get("round") != round_number or canvas is None:
                raise ProtocolError("Unexpected window poll")
            complete = len(received_ids) == (total or 1)
            stride = min(cfg.analysis_every, cfg.max_batch) if cfg.strategy == "adaptive" and requests else cfg.analysis_every
            if complete or len(received_ids) - last_analysis_count >= stride:
                analyze(canvas, "final" if complete else "progressive")
            give_feedback(round_number)
        elif kind == "DONE":
            reason = info.get("reason")
            if (canvas is None or reason not in VALID_COMPLETION_REASONS
                    or info.get("acknowledged") != len(received_ids - {-1})
                    or (reason == "all" and len(received_ids) != (total or 1))):
                raise ProtocolError("Completion disagrees with reconstructed coverage")
            if last_analysis_count != len(received_ids):
                analyze(canvas, "final")
            wire.send("DONE_ACK")
            wire.flush()   # deliver frames still held by the pipelined application link before closing
            report = {**measurements(wire, start), "session": session, "name": meta["name"], "dataset": meta["dataset"],
                      "strategy": cfg.strategy, "completion_reason": reason, "received_count": len(received_ids - {-1}),
                      "total_tiles": total, "recognition": first, "first_detection": first_detection,
                      "recognition_status": recognition_status, "netem": meta.get("netem"),
                      "receiver_decoding_s": receiver_decoding_s, "reconstruction_s": reconstruction_s,
                      "receiver_inference_s": receiver_inference_s,
                      "application_retries": info["application_retries"],
                      "application_recovery_bytes": info["application_recovery_bytes"],
                      "sender_simulated_recovery_bytes": info["simulated_recovery_bytes"],
                      "sender_simulated_segment_retries": info["simulated_segment_retries"]}
            visualize(True)
            emit(**report, status="Complete", message=f"Reconstruction complete · {reason}")
            return Received(session, canvas, detections, checkpoints, report)
        else:
            raise ProtocolError(f"Unexpected receiver message {kind}")
