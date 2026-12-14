from __future__ import annotations

import json
import logging
import time
from collections import deque
from io import BytesIO
from pathlib import Path
from threading import Event, Lock, Thread
from uuid import uuid4

from flask import Flask, Response, jsonify, request, send_from_directory

from .core import TransferConfig, display_rgb, encode, open_image
from .datasets import MODALITIES, NAMES, SOURCES, Sample, load, scan
from .detection import get_detector
from .evaluation import csv_report, evaluate, markdown_report
from .protocol import Cancelled, Network
from .transport import (Prepared, emit_source, netem_status, preview_of, receive_from,
                        sender_socket, serve_once)

log = logging.getLogger(__name__)
WEB = Path(__file__).parent / "web"
IMAGES = ("source", "preview", "reconstruction")


class Job:
    def __init__(self):
        self.lock = Lock()
        self.stop = Event()
        self.state = {}
        self.images = {}
        self.entries = deque(maxlen=100)
        self.thread = None
        self.revision = 0
        self.sample_at = 0.
        self.sample_bytes = 0

    def emit(self, message=None, **fields):
        pictures = {}
        for label in IMAGES:
            if (image := fields.pop(label, None)) is not None:
                pictures[label] = encode(preview_of(display_rgb(image), 1300), 88, "jpeg")
        with self.lock:
            self.state.update(fields)
            if message:
                self.entries.append({"time": time.time(), "text": message})
            for label, picture in pictures.items():
                self.revision += 1
                self.images[label] = (self.revision, picture)
            if "bytes_received" in fields or "bytes_sent" in fields:
                now = time.monotonic()
                count = self.state.get("bytes_sent", 0) + self.state.get("bytes_received", 0)
                if not self.sample_at:
                    self.sample_at = now
                    self.sample_bytes = count
                elif now - self.sample_at >= .45:
                    self.state["current_kbps"] = (count - self.sample_bytes) * .008 / (now - self.sample_at)
                    self.sample_at, self.sample_bytes = now, count
            if fields.get("status") in {"Complete", "Stopped", "Error"}:
                self.state["current_kbps"] = 0

    def start(self, work):
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                raise ValueError("This operation is already running")
            self.stop = Event()
            self.state = {"status": "Starting"}
            self.entries.clear()
            self.images.clear()
            self.sample_at = 0.
            self.sample_bytes = 0

            def run():
                try:
                    work(self.stop, self.emit)
                except Cancelled as error:
                    self.emit(status="Stopped", message=str(error))
                except Exception as error:
                    if self.stop.is_set():
                        self.emit(status="Stopped", message="Operation stopped")
                    else:
                        log.exception("Operation failed")
                        self.emit(status="Error", message=str(error), error=str(error))

            self.thread = Thread(target=run, daemon=True)
            self.thread.start()

    def snapshot(self):
        with self.lock:
            return {"status": "Idle", **self.state, "logs": list(self.entries),
                    "images": {key: rev for key, (rev, _) in self.images.items()},
                    "active": self.thread is not None and self.thread.is_alive()}


def create_app(data: Path, model: Path, runs: Path, role: str = "both"):
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 48 << 20
    jobs = {name: Job() for name in ("sender", "receiver", "experiment")}
    transaction = Lock()
    index_lock = Lock()
    catalog = {}
    uploads = runs.parent / "uploads"

    def settings(info):
        return TransferConfig(**info.get("config", {})), Network(**info.get("network", {}))

    def endpoint(info):
        host = str(info.get("host", "127.0.0.1")).strip()
        port = int(info.get("port", 8765))
        if not host or not 1 <= port <= 65535:
            raise ValueError("Provide a sender hostname or IPv4 address and TCP port 1–65535")
        return host, port

    def select(keys):
        with index_lock:
            return [catalog[key] for key in keys]

    @app.errorhandler(ValueError)
    @app.errorhandler(KeyError)
    @app.errorhandler(OSError)
    @app.errorhandler(TypeError)
    def bad_request(error):
        return jsonify(error=str(error)), 400

    @app.get("/")
    def home():
        return send_from_directory(WEB, "index.html")

    @app.get("/static/<path:name>")
    def static_file(name):
        return send_from_directory(WEB, name)

    @app.get("/api/config")
    def defaults():
        return jsonify(role=role, data=str(data), model=str(model), model_ready=model.is_file(),
                       datasets=NAMES, modalities=MODALITIES, sources=SOURCES)

    @app.get("/api/catalog")
    def list_images():
        dataset = request.args.get("dataset", "nomad")
        root = Path(request.args.get("root") or data / dataset)
        items, warnings = scan(dataset, root, limit=min(250, max(1, request.args.get("limit", 24, type=int))),
                               modality=request.args.get("modality"), split=request.args.get("split", "all"))
        listed = []
        with index_lock:
            for item in items:
                key = uuid4().hex
                catalog[key] = item
                listed.append({"id": key, "name": item.path.name, "modality": item.modality,
                               "annotation": item.annotations is not None})
        return jsonify(items=listed, warnings=warnings, root=str(root))

    @app.post("/api/upload")
    def upload():
        if role == "receiver":
            return jsonify(error="This dashboard is in receiver mode"), 403
        incoming = request.files["image"]
        image = open_image(BytesIO(incoming.read()), orient=True)
        uploads.mkdir(parents=True, exist_ok=True)
        key = uuid4().hex
        name = Path(incoming.filename.replace("\\", "/")).name or "image"
        target = uploads / f"{key}.png"
        image.save(target, "PNG")
        with index_lock:
            catalog[key] = Sample(target, "local", "visual", None)
        return jsonify(id=key, name=name, modality="visual", annotation=False)

    @app.get("/api/catalog/<key>/image")
    def sample_image(key):
        image = load(select([key])[0])
        response = Response(encode(preview_of(display_rgb(image), 1300), 88, "jpeg"), mimetype="image/jpeg")
        response.headers["X-Image-Width"] = str(image.width)
        response.headers["X-Image-Height"] = str(image.height)
        return response

    @app.get("/api/state")
    def state():
        return jsonify({name: job.snapshot() for name, job in jobs.items()})

    @app.get("/api/image/<name>/<label>")
    def operator_image(name, label):
        job = jobs.get(name)
        if job is None:  # unknown job name: 404 (previously KeyError -> 400)
            return "", 404
        with job.lock:
            if label not in job.images:
                return "", 404
            revision, image = job.images[label]
        return Response(image, mimetype="image/jpeg", headers={"ETag": f'"{revision}"', "Cache-Control": "no-store"})

    @app.post("/api/start/<name>")
    def start(name):
        info = request.get_json()
        with transaction:
            if (role == "sender" and name in ("receiver", "local")) or (role == "receiver" and name != "receiver"):
                return jsonify(error=f"Action unavailable in {role} mode"), 403
            if name == "receiver":
                host, port = endpoint(info)
                jobs["receiver"].start(lambda stop, emit: receive_from(host, port, get_detector(model), stop, emit))
                return jsonify(started=name)
            cfg, network = settings(info)
            if name == "experiment":
                samples = select(info["images"])
                repeats = int(info.get("repeats", 1))
                if not samples or len(samples) > 250 or not 1 <= repeats <= 30:
                    raise ValueError("Select 1–250 images and 1–30 repeats")
                jobs[name].start(lambda stop, emit: evaluate(samples, cfg, network, get_detector(model),
                                                             repeats, runs, stop, emit))
                return jsonify(started=name)
            if name not in ("sender", "local"):
                return "", 404
            sample = select([info["image"]])[0]
            label = str(info.get("image_name") or sample.path.name)[:256]
            host, port = endpoint(info)
            listener_host = "127.0.0.1" if name == "local" else host
            if jobs["sender"].snapshot()["active"] or name == "local" and jobs["receiver"].snapshot()["active"]:
                raise ValueError("Stop the active transfer before starting a new one")
            ready = Event()

            def run_sender(stop, emit):
                emit(status="Preparing", message=f"Encoding {label} and loading detector")
                detector = get_detector(model)
                source = load(sample)
                prepared = Prepared(label, source, cfg, detector, NAMES[sample.dataset], sample.modality)
                if cfg.strategy == "full":
                    prepared.detections = detector.predict(source, cfg.confidence, cfg.classes)
                emit_source(prepared, emit)
                emit(network=network.__dict__)
                with sender_socket(listener_host, port) as listener:
                    ready.set()
                    serve_once(listener, prepared, network, stop, emit)

            def run_local_receiver(stop, emit):
                emit(status="Connecting", message="Waiting for the local sender to prepare the image")
                while not ready.wait(.2):
                    if stop.is_set():
                        raise Cancelled("Receiver stopped")
                    if not jobs["sender"].snapshot()["active"]:
                        raise ConnectionError("Local sender exited before opening the socket")
                receive_from("127.0.0.1", port, get_detector(model), stop, emit)

            jobs["sender"].start(run_sender)
            if name == "local":
                jobs["receiver"].start(run_local_receiver)
        return jsonify(started=name)

    @app.post("/api/stop/<name>")
    def stop_job(name):
        keys = ("sender", "receiver") if name == "local" else (name,)
        if any(key not in jobs for key in keys):  # unknown job name: 404 (previously KeyError -> 400)
            return jsonify(error=f"Unknown job {name!r}"), 404
        for key in keys:
            jobs[key].stop.set()
        return jsonify(stopping=name)

    @app.get("/api/network")
    def check_network():
        return jsonify(status=netem_status(Network(mode="netem", interface=request.args.get("interface", "lo"))))

    @app.get("/api/history")
    def history():
        records = []
        for file in sorted(runs.glob("*.json"), reverse=True):
            try:
                value = json.loads(file.read_text(encoding="utf-8"))
                records.append({"id": value["id"], "created": value["created"], "summary": value["summary"],
                                "count": len(value["runs"]), "images": len({r["image_path"] for r in value["runs"]})})
            except (OSError, ValueError, KeyError):
                log.warning("Unable to read experiment %s", file.name)
        return jsonify(records)

    @app.get("/api/history/<run_id>/<kind>")
    def export(run_id, kind):
        if not run_id or any(c not in "0123456789TZabcdef-" for c in run_id):
            return "", 404
        result = json.loads((runs / f"{run_id}.json").read_text(encoding="utf-8"))
        if kind == "details":
            return jsonify(result)
        if kind == "csv":
            content, mime, ext = csv_report(result), "text/csv", "csv"
        elif kind == "report":
            content, mime, ext = markdown_report(result), "text/markdown", "md"
        else:
            return "", 404
        return Response(content, mimetype=mime,
                        headers={"Content-Disposition": f'attachment; filename="aeropriority-{run_id}.{ext}"'})

    return app
