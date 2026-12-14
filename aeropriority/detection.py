from __future__ import annotations

import ast
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.request import urlopen

import numpy as np
from PIL import Image

from .core import Detection, canonical, display_rgb, iou

MODEL_URL = ("https://huggingface.co/salim4n/yolov8n-detect-onnx/resolve/"
             "98100409491fa67f62a2e780a4efe485b86dfd0b/yolov8n-onnx-web/yolov8n.onnx")
MODEL_SHA = "162ec5e9d2886fc411e4b81811c731e81a72c8f85571de1e0ab040833d92d4f2"
DEFAULT_MODEL = Path(__file__).resolve().parent.parent / "models" / "yolov8n.onnx"
_CACHE_LOCK = Lock()
_MODELS: dict[Path, YoloDetector] = {}


def fetch_model(destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with urlopen(MODEL_URL, timeout=60) as response, NamedTemporaryFile(
                dir=destination.parent, delete=False) as output:
            temporary = Path(output.name)
            digest = hashlib.sha256()
            while block := response.read(1 << 20):
                output.write(block)
                digest.update(block)
        if digest.hexdigest() != MODEL_SHA:
            raise ValueError("Downloaded model failed SHA-256 verification")
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def get_detector(path: Path, providers: list[str] | None = None) -> YoloDetector:
    path = path.resolve()
    key = (path, tuple(providers) if providers else ("CPUExecutionProvider",))
    with _CACHE_LOCK:
        if key not in _MODELS:
            _MODELS[key] = YoloDetector(path, providers=providers)
        return _MODELS[key]


class YoloDetector:
    """Runs a raw-output YOLOv8/YOLO11 detection export on ONNX Runtime."""

    def __init__(self, path: Path, providers: list[str] | None = None):
        if not path.is_file():
            raise FileNotFoundError(f"Model missing at {path}. Run: aeropriority model")
        import onnxruntime as ort

        options = ort.SessionOptions()
        # AEROPRIORITY_ORT_THREADS lets experiments give each endpoint a fixed CPU budget.
        options.intra_op_num_threads = int(os.environ.get("AEROPRIORITY_ORT_THREADS", 0)) or min(4, os.cpu_count() or 1)
        options.inter_op_num_threads = 1
        available = set(ort.get_available_providers())
        requested = providers or ["CPUExecutionProvider"]
        selected_providers = [p for p in requested if p in available] or ["CPUExecutionProvider"]
        self.session = ort.InferenceSession(str(path), sess_options=options,
                                            providers=selected_providers)
        self.providers = self.session.get_providers()
        tensor = self.session.get_inputs()[0]
        if len(tensor.shape) != 4 or tensor.type != "tensor(float)":
            raise ValueError("Expected a float32 NCHW YOLO detector")
        self.input = tensor.name
        self.height, self.width = (dim if isinstance(dim, int) else 640 for dim in tensor.shape[2:])
        metadata = self.session.get_modelmeta().custom_metadata_map
        if "names" not in metadata:
            raise ValueError("The YOLO export must include class names in ONNX metadata")
        names = ast.literal_eval(metadata["names"])
        self.names = {int(i): canonical(name) for i, name in
                      (names.items() if isinstance(names, dict) else enumerate(names))}
        self.name = path.name
        with path.open("rb") as stream:
            self.sha256 = hashlib.file_digest(stream, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else hashlib.sha256(stream.read()).hexdigest()

    def predict(self, image: Image.Image, confidence: float, classes: tuple[str, ...]) -> list[Detection]:
        selected = [i for i, name in self.names.items() if name in classes]
        if not selected:
            return []
        scale = min(self.width / image.width, self.height / image.height)
        size = max(1, round(image.width * scale)), max(1, round(image.height * scale))
        left, top = (self.width - size[0]) // 2, (self.height - size[1]) // 2
        padded = Image.new("RGB", (self.width, self.height), (114, 114, 114))
        padded.paste(display_rgb(image).resize(size, Image.Resampling.BILINEAR), (left, top))
        tensor = np.asarray(padded, dtype=np.float32).transpose(2, 0, 1)[None] / 255
        output = self.session.run(None, {self.input: tensor})[0]
        columns = 4 + len(self.names)
        if output.ndim != 3 or columns not in output.shape[1:]:
            raise ValueError("Unsupported ONNX output. Export a YOLOv8/YOLO11 detect model with nms=False.")
        rows = output[0].T if output.shape[1] == columns else output[0]
        scores = rows[:, np.asarray(selected) + 4]
        classes_at = scores.argmax(axis=1)
        best_scores = scores[np.arange(len(rows)), classes_at]
        candidates = np.flatnonzero(best_scores >= confidence)
        candidates = candidates[np.argsort(best_scores[candidates])[::-1]][:400]
        results: list[Detection] = []
        for i in candidates:
            x, y, w, h = map(float, rows[i, :4])
            label = self.names[selected[classes_at[i]]]
            box = (max(0, (x - w / 2 - left) / scale), max(0, (y - h / 2 - top) / scale),
                   min(image.width, (x + w / 2 - left) / scale),
                   min(image.height, (y + h / 2 - top) / scale))
            if box[2] > box[0] and box[3] > box[1] and not any(
                    d.label == label and iou(d.box, box) > .45 for d in results):
                results.append(Detection(box, label, float(best_scores[i])))
        return results[:100]
