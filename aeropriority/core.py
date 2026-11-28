from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO
from math import hypot, isfinite
from pathlib import Path

from PIL import Image, ImageOps

MAX_PIXELS = 32_000_000
MAX_TILES = 20_000
STRATEGIES = ("full", "fixed", "adaptive")
COMPLETION_POLICIES = ("all", "budget", "recognized", "roi", "bandwidth")
RECOGNITION_POLICIES = ("verified", "confidence_only")
ROI_FALLBACKS = ("strict", "uniform", "limited", "coverage", "progressive")
AFO_CLASSES = ("person", "wind/sup-board", "boat", "buoy", "sailboat", "kayak")
Box = tuple[float, float, float, float]


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def canonical(label: str) -> str:
    label = label.strip().lower()
    return {"human": "person", "people": "person", "bouy": "buoy",
            "wind/sup_board": "wind/sup-board"}.get(label, label)


@dataclass(frozen=True)
class Detection:
    box: Box
    label: str
    confidence: float


@dataclass(frozen=True)
class Annotation:
    box: Box
    label: str
    visibility: str | int | float | None = None


@dataclass
class Tile:
    id: int
    x: int
    y: int
    width: int
    height: int
    priority: float = 0
    sent: bool = False
    acknowledged: bool = False
    detections: list[Detection] = field(default_factory=list)

    @property
    def box(self) -> Box:
        return self.x, self.y, self.x + self.width, self.y + self.height

    def geometry(self) -> dict:
        return {k: getattr(self, k) for k in ("id", "x", "y", "width", "height")}


def intersection(a: Box, b: Box) -> float:
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def area(a: Box) -> float:
    return max(0, a[2] - a[0]) * max(0, a[3] - a[1])


def iou(a: Box, b: Box) -> float:
    overlap = intersection(a, b)
    return overlap / max(1e-9, area(a) + area(b) - overlap)


def relevance(a: Box, b: Box, scale: float) -> float:
    overlap = intersection(a, b)
    if overlap:
        return .65 + .35 * overlap / max(1, min(area(a), area(b)))
    dx = max(0, a[0] - b[2], b[0] - a[2])
    dy = max(0, a[1] - b[3], b[1] - a[3])
    return .5 * max(0, 1 - hypot(dx, dy) / scale)


def validate_image_size(width: int, height: int) -> None:
    if not (_is_strict_int(width) and _is_strict_int(height)
            and width > 0 and height > 0 and 0 < width * height <= MAX_PIXELS):
        raise ValueError(f"Invalid image dimensions ({width}x{height}); must be positive and <= {MAX_PIXELS} pixels")


def grid(width: int, height: int, tw: int, th: int) -> list[Tile]:
    validate_image_size(width, height)
    if not (_is_strict_int(tw) and _is_strict_int(th) and 16 <= tw <= 2048 and 16 <= th <= 2048):
        raise ValueError("Invalid tile dimensions")
    if ((width + tw - 1) // tw) * ((height + th - 1) // th) > MAX_TILES:
        raise ValueError("Too many tiles. Choose larger tile dimensions.")
    return [Tile(i, x, y, min(tw, width - x), min(th, height - y))
            for i, (x, y) in enumerate((x, y) for y in range(0, height, th)
                                      for x in range(0, width, tw))]


def open_image(source: Path | BytesIO, *, orient: bool = False) -> Image.Image:
    import numpy as np

    with Image.open(source) as image:
        validate_image_size(image.width, image.height)
        if orient:
            image = ImageOps.exif_transpose(image)
        if image.mode in ("L", "LA", "RGB", "RGBA"):
            return image.copy()
        if image.mode in ("I;16", "I;16L", "I;16B", "I;16N"):
            arr = np.ascontiguousarray(np.asarray(image), dtype="<u2")
            return Image.frombytes("I;16", image.size, arr.tobytes())
        if image.mode == "I":
            arr = np.asarray(image)
            low, high = int(arr.min()), int(arr.max())
            if 0 <= low and high <= 65535:
                u16 = np.ascontiguousarray(arr, dtype="<u2")
                return Image.frombytes("I;16", image.size, u16.tobytes())
            raise ValueError(f"Unsupported 32-bit integer image range [{low}, {high}]; expected [0, 65535]")
        if image.mode in ("F", "I;16S", "I;32", "I;32L", "I;32B"):
            raise ValueError(f"Unsupported floating-point or signed image mode: {image.mode!r}")
        if image.mode in ("P", "1", "CMYK", "YCbCr", "HSV", "LAB", "RGBX"):
            return image.convert("RGBA" if "transparency" in image.info else "RGB")
        raise ValueError(f"Unsupported image mode: {image.mode!r}")


def encode(image: Image.Image, quality: int, encoding: str) -> bytes:
    result = BytesIO()
    if encoding == "jpeg":
        try:
            image.save(result, "JPEG", quality=quality, subsampling=0, optimize=True)
        except OSError:
            result = BytesIO()
            image.save(result, "JPEG", quality=quality, subsampling=0)
    else:
        image.save(result, "PNG", compress_level=3)
    return result.getvalue()


def decode(raw: bytes, size: tuple[int, int], mode: str, encoding: str) -> Image.Image:
    with Image.open(BytesIO(raw)) as image:
        if image.size != size or image.mode != mode or image.format.lower() != encoding:
            raise ValueError("Image payload contradicts session metadata")
        return image.copy()


def display_rgb(image: Image.Image) -> Image.Image:
    if image.mode != "I;16":
        return image.convert("RGB")
    import numpy as np

    pixels = np.asarray(image, dtype=np.float32)
    low, high = np.percentile(pixels, [1, 99])
    scaled = np.clip((pixels - low) * 255 / max(high - low, 1), 0, 255).astype(np.uint8)
    return Image.fromarray(scaled).convert("RGB")


@dataclass(frozen=True)
class TransferConfig:
    strategy: str = "adaptive"
    tile_width: int = 128
    tile_height: int = 128
    preview_edge: int = 384
    quality: int = 84
    confidence: float = .15
    recognition: float = .50
    classes: tuple[str, ...] = ("person",)
    weights: tuple[float, ...] = (.28, .17, .32, .13, .10)
    completion: str = "all"
    tile_budget: int = 24
    max_batch: int = 8
    ack_timeout: float = 2
    ack_retries: int = 2
    analysis_every: int = 8
    detail_budget_s: float = 2.
    recognition_policy: str = "verified"
    min_detail_coverage: float = .50
    min_box_side: int = 16
    stability_checkpoints: int = 2
    stability_iou: float = .50
    roi_fallback: str = "strict"
    roi_explore_budget: int = 6

    def __post_init__(self):
        if self.strategy not in STRATEGIES or self.completion not in COMPLETION_POLICIES:
            raise ValueError("Unknown strategy or stopping condition")
        if self.recognition_policy not in RECOGNITION_POLICIES:
            raise ValueError(f"Unknown recognition_policy: {self.recognition_policy!r}")
        if self.roi_fallback not in ROI_FALLBACKS:
            raise ValueError(f"Unknown roi_fallback: {self.roi_fallback!r}")
        int_fields = {
            "tile_width": (self.tile_width, 16, 2048),
            "tile_height": (self.tile_height, 16, 2048),
            "preview_edge": (self.preview_edge, 64, 2048),
            "quality": (self.quality, 10, 100),
            "tile_budget": (self.tile_budget, 1, MAX_TILES),
            "max_batch": (self.max_batch, 1, 32),
            "ack_retries": (self.ack_retries, 0, 8),
            "analysis_every": (self.analysis_every, 1, 128),
            "min_box_side": (self.min_box_side, 1, 2048),
            "stability_checkpoints": (self.stability_checkpoints, 1, 16),
            "roi_explore_budget": (self.roi_explore_budget, 0, MAX_TILES),
        }
        for name, (val, lo, hi) in int_fields.items():
            if not _is_strict_int(val) or not (lo <= val <= hi):
                raise ValueError(f"Invalid {name}={val!r}; expected integer in [{lo}, {hi}]")
        float_fields = {
            "confidence": (self.confidence, 0.0, 1.0, False),
            "recognition": (self.recognition, 0.0, 1.0, False),
            "ack_timeout": (self.ack_timeout, 0.05, 300.0, True),
            "detail_budget_s": (self.detail_budget_s, 0.1, 120.0, True),
            "min_detail_coverage": (self.min_detail_coverage, 0.0, 1.0, True),
            "stability_iou": (self.stability_iou, 0.0, 1.0, True),
        }
        for name, (val, lo, hi, allow_lo) in float_fields.items():
            if not _is_finite_number(val) or not ((lo <= val <= hi) if allow_lo else (lo < val <= hi)):
                raise ValueError(f"Invalid {name}={val!r}; expected finite number in [{lo}, {hi}]")
        if self.confidence > self.recognition:
            raise ValueError("confidence threshold cannot exceed recognition threshold")
        if isinstance(self.classes, str):
            raw_classes = (self.classes,)
        elif isinstance(self.classes, (bytes, bytearray)):
            raise ValueError("classes must be a sequence of class names")
        else:
            raw_classes = tuple(self.classes)
        if not raw_classes or any(not isinstance(c, str) or not canonical(c) for c in raw_classes):
            raise ValueError("classes must contain one or more non-empty class names")
        if (not isinstance(self.weights, (tuple, list)) or len(self.weights) != 5
                or not all(_is_finite_number(w) and w >= 0 for w in self.weights)
                or sum(self.weights) <= 0):
            raise ValueError("Provide five nonnegative finite priority weights with a positive sum")
        object.__setattr__(self, "classes", tuple(dict.fromkeys(canonical(c) for c in raw_classes)))
        object.__setattr__(self, "weights", tuple(float(w) for w in self.weights))
