from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from itertools import islice
from math import isfinite
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from .core import AFO_CLASSES, Annotation, canonical, open_image

SOURCES = {
    "nomad": "https://github.com/ArtRuss/NOMAD",
    "wisard": "https://sites.google.com/uw.edu/wisard/",
    "afo": "https://www.kaggle.com/datasets/jangsienicajzkowy/afo-aerial-dataset-of-floating-objects",
    "vtsar": "https://github.com/zxq309/VTSaR",
}
NAMES = {"nomad": "NOMAD", "wisard": "WiSARD", "afo": "AFO", "vtsar": "VTSaR", "local": "Local images"}
MODALITIES = {"nomad": ("visual",), "wisard": ("visual", "thermal"),
              "afo": ("visual",), "vtsar": ("visible", "infrared"), "local": ("visual",)}
IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"}


@dataclass(frozen=True)
class Sample:
    path: Path
    dataset: str
    modality: str
    annotations: tuple[Annotation, ...] | None
    pair_id: str | None = None


@dataclass(frozen=True)
class RejectedRecord:
    source: str
    reason: str
    detail: str


def _image_dimensions(path: Path) -> tuple[int, int]:
    """Open and verify image header/data integrity, returning (width, height)."""
    with Image.open(path) as image:
        width, height = image.size
        if width <= 0 or height <= 0:
            raise ValueError(f"Invalid image dimensions {width}x{height}")
        image.verify()
    return width, height


def imgs(root: Path):
    return (p for p in sorted(root.rglob("*")) if p.is_file() and p.suffix.lower() in IMAGE_TYPES)


def contained(root: Path, relative: str) -> Path:
    relative = relative.replace("\\", "/")
    p = (root / relative).resolve()
    if not p.is_relative_to(root.resolve()):
        raise ValueError(f"Dataset path escapes its root: {relative}")
    return p


def clipped(box, width: float, height: float):
    x1, y1, x2, y2 = map(float, box)
    if not all(isfinite(v) for v in (x1, y1, x2, y2)):
        raise ValueError("Bounding box must contain finite coordinates")
    result = max(0., x1), max(0., y1), min(width, x2), min(height, y2)
    return result if result[2] > result[0] and result[3] > result[1] else None


def _record_error(errors: list[str], rejected: list[RejectedRecord] | None,
                  source: str, reason: str, detail: str, *, strict: bool = False) -> None:
    msg = f"{reason} ({source}): {detail}"
    if strict:
        raise ValueError(msg)
    errors.append(msg)
    if rejected is not None:
        rejected.append(RejectedRecord(source=source, reason=reason, detail=detail))


def nomad(root: Path, errors: list[str], *, strict: bool = False,
          rejected: list[RejectedRecord] | None = None):
    labels = root / "annotations" / "annotations.json"
    image_root = root / "images"
    if not labels.is_file() or not image_root.is_dir():
        raise FileNotFoundError("NOMAD expects annotations/annotations.json and images/Actor###/Actor###_a##/")
    records = json.loads(labels.read_text(encoding="utf-8"))
    if not isinstance(records, list):
        raise ValueError("NOMAD annotations.json must be the Detectron2 list of image records")
    unmatched = 0
    extras = {}
    for idx, record in enumerate(records):
        try:
            if not isinstance(record, dict) or not isinstance(record.get("file_name"), str):
                raise ValueError("Missing or invalid 'file_name'")
            name = record["file_name"]
            path = contained(image_root, name)
            if not path.is_file():
                match = re.fullmatch(r"(Actor\d+)_([a-zA-Z0-9]+)(?:_TN)?_f\d+\.[a-zA-Z]+", Path(name).name)
                if match:
                    actor, distance = match.groups()
                    fname = Path(name).name
                    folder = f"{actor}_{distance}" + ("_TN" if "_TN_" in fname else "")
                    path = image_root / actor / folder / fname
            if not path.is_file():
                if not extras:
                    extras = {p.name: p for p in imgs(image_root)}
                    extras[""] = image_root
                path = extras.get(Path(name).name)
            if path is None or not path.is_file():
                unmatched += 1
                if rejected is not None:
                    rejected.append(RejectedRecord(source=name, reason="missing_image", detail="Image file not found"))
                continue
            width, height = _image_dimensions(path)
            rec_w, rec_h = float(record["width"]), float(record["height"])
            if not (isfinite(rec_w) and isfinite(rec_h) and rec_w > 0 and rec_h > 0):
                raise ValueError(f"Invalid record dimensions {rec_w}x{rec_h}")
            xscale, yscale = width / rec_w, height / rec_h
            raw_anns = record.get("annotations")
            if not isinstance(raw_anns, list):
                raise ValueError("Missing or invalid 'annotations' list")
            bounds = []
            for item in raw_anns:
                if not isinstance(item, dict) or "bbox" not in item or len(item["bbox"]) != 4:
                    raise ValueError("Malformed NOMAD annotation item")
                x, y, a, b = map(float, item["bbox"])
                box_mode = item.get("bbox_mode", 1)
                if box_mode in (1, "XYWH_ABS"):
                    a, b = x + a, y + b
                elif box_mode not in (0, "XYXY_ABS"):
                    raise ValueError(f"Unsupported NOMAD bbox_mode {box_mode!r}")
                box = clipped((x * xscale, y * yscale, a * xscale, b * yscale), width, height)
                if box:
                    bounds.append(Annotation(box, "person", item.get("visibility")))
            yield Sample(path, "nomad", "visual", tuple(bounds))
        except (OSError, UnidentifiedImageError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
            src = record.get("file_name", f"record[{idx}]") if isinstance(record, dict) else f"record[{idx}]"
            _record_error(errors, rejected, str(src), "invalid_nomad_record", str(exc), strict=strict)
    if unmatched:
        errors.append(f"{unmatched} NOMAD annotation records have no local image (expected for an intentional subset).")


def afo(root: Path, errors: list[str], split: str, *, strict: bool = False,
        rejected: list[RejectedRecord] | None = None):
    parts = []
    for i in range(1, 4):
        folder = root / f"PART_{i}"
        parts.append(folder / folder.name if (folder / folder.name).is_dir() else folder)
    labels = parts[0] / "6categories"
    if not labels.is_dir():
        if (root / "labels").is_dir() and (root / "images").is_dir():
            parts = [root]
            labels = root / "labels"
        else:
            raise FileNotFoundError("AFO expects PART_1/PART_1/6categories and the PART_n image folders")
    names_file = parts[0] / "6categories.names"
    names = tuple(canonical(s) for s in names_file.read_text(encoding="utf-8-sig").splitlines() if s.strip()) if names_file.is_file() else AFO_CLASSES
    image_map = {}
    for part in parts:
        directory = part / "images"
        if not directory.is_dir():
            errors.append(f"AFO images missing: {directory}")
            continue
        for path in imgs(directory):
            if path.name in image_map:
                _record_error(errors, rejected, path.name, "duplicate_image",
                              f"Duplicate AFO image basename across parts: {path.name}", strict=strict)
                continue
            image_map[path.name] = path
    if split == "all":
        image_names = image_map
    else:
        filename = parts[0] / ({"train": "train.txt", "validation": "validation.txt", "test": "test.txt"}[split])
        if not filename.is_file():
            raise FileNotFoundError(f"AFO split file missing: {filename}")
        image_names = dict.fromkeys(Path(s.strip().replace("\\", "/")).name for s in
                                    filename.read_text(encoding="utf-8-sig").splitlines() if s.strip())
    for name in image_names:
        if name not in image_map:
            _record_error(errors, rejected, name, "missing_image", f"AFO split image missing: {name}", strict=strict)
            continue
        path = image_map[name]
        try:
            width, height = _image_dimensions(path)
        except (OSError, UnidentifiedImageError, ValueError) as exc:
            _record_error(errors, rejected, name, "corrupted_image", str(exc), strict=strict)
            continue
        annotation = labels / (path.stem + ".txt")
        if not annotation.is_file():
            errors.append(f"AFO label missing: {annotation.name}")
            if strict:
                raise FileNotFoundError(f"AFO label missing: {annotation.name}")
            yield Sample(path, "afo", "visual", None)
            continue
        boxes = []
        valid_file = True
        for number, row in enumerate(annotation.read_text(encoding="utf-8-sig").splitlines(), 1):
            if not row.strip():
                continue
            try:
                index, cx, cy, w, h = row.split()
                class_id = int(index)
                if not 0 <= class_id < len(names):
                    raise ValueError("AFO class index out of bounds")
                cx, cy, w, h = map(float, (cx, cy, w, h))
                if not (0 <= cx <= 1 and 0 <= cy <= 1 and 0 < w <= 1 and 0 < h <= 1):
                    raise ValueError("Normalized YOLO box out of [0, 1] range")
                box = clipped(((cx - w / 2) * width, (cy - h / 2) * height,
                               (cx + w / 2) * width, (cy + h / 2) * height), width, height)
                if box:
                    boxes.append(Annotation(box, names[class_id]))
            except (IndexError, ValueError) as exc:
                _record_error(errors, rejected, f"{annotation.name}:{number}", "invalid_annotation",
                              f"Invalid YOLO label: {row} ({exc})", strict=strict)
                valid_file = False
                break
        if valid_file:
            yield Sample(path, "afo", "visual", tuple(boxes))


def wisard(root: Path, modality: str, errors: list[str], *, strict: bool = False,
           rejected: list[RejectedRecord] | None = None):
    if (root / "manifest.csv").is_file():
        yield from manifest(root, "wisard", modality, errors, strict=strict, rejected=rejected)
        return
    marker = "_VIS_" if modality == "visual" else "_IR_"
    for path in imgs(root):
        if not any(marker in part.upper() for part in path.relative_to(root).parts[:-1]) and marker not in root.name.upper():
            continue
        try:
            width, height = _image_dimensions(path)
        except (OSError, UnidentifiedImageError, ValueError) as exc:
            _record_error(errors, rejected, path.name, "corrupted_image", str(exc), strict=strict)
            continue
        sidecar = path.with_suffix(".txt")
        if not sidecar.is_file():
            errors.append(f"WiSARD label missing: {sidecar.relative_to(root)}")
            if strict:
                raise FileNotFoundError(f"WiSARD label missing: {sidecar.relative_to(root)}")
            yield Sample(path, "wisard", modality, None)
            continue
        bounds = []
        valid_file = True
        for number, row in enumerate(sidecar.read_text(encoding="utf-8-sig").splitlines(), 1):
            if not row.strip():
                continue
            try:
                index, cx, cy, w, h = row.split()
                if index != "0":
                    raise ValueError("Expected WiSARD human class ID 0")
                cx, cy, w, h = map(float, (cx, cy, w, h))
                if not (0 <= cx <= 1 and 0 <= cy <= 1 and 0 < w <= 1 and 0 < h <= 1):
                    raise ValueError("Normalized WiSARD box out of [0, 1] range")
                box = clipped(((cx - w / 2) * width, (cy - h / 2) * height,
                               (cx + w / 2) * width, (cy + h / 2) * height), width, height)
                if box:
                    bounds.append(Annotation(box, "person"))
            except (IndexError, ValueError) as exc:
                _record_error(errors, rejected, f"{sidecar.name}:{number}", "invalid_annotation",
                              f"Invalid WiSARD label: {row} ({exc})", strict=strict)
                valid_file = False
                break
        if valid_file:
            yield Sample(path, "wisard", modality, tuple(bounds))


def manifest(root: Path, dataset: str, modality: str, errors: list[str], *, strict: bool = False,
             rejected: list[RejectedRecord] | None = None):
    file = root / "manifest.csv"
    if not file.is_file():
        raise FileNotFoundError(f"{NAMES[dataset]} requires a local manifest.csv. See docs/datasets.md.")
    with file.open(newline="", encoding="utf-8-sig") as stream:
        rows = csv.DictReader(stream)
        if not {"image", "modality", "boxes"}.issubset(rows.fieldnames or []):
            raise ValueError("Manifest columns required: image, modality, boxes")
        for row_idx, row in enumerate(rows, 2):
            try:
                if row["modality"] not in MODALITIES[dataset]:
                    raise ValueError(f"Unknown {dataset} modality: {row['modality']}")
                if row["modality"] != modality:
                    continue
                path = contained(root, row["image"])
                if not path.is_file():
                    _record_error(errors, rejected, row["image"], "missing_image",
                                  f"Manifest image missing: {row['image']}", strict=strict)
                    continue
                width, height = _image_dimensions(path)
                boxes = None
                if row["boxes"].strip():
                    parsed = json.loads(row["boxes"])
                    if not isinstance(parsed, list):
                        raise ValueError("Manifest 'boxes' must be a JSON list")
                    boxes = []
                    for item in parsed:
                        if not isinstance(item, dict) or "box" not in item or not item.get("label"):
                            raise ValueError("Malformed manifest box item")
                        label = canonical(str(item["label"]))
                        if not label:
                            raise ValueError("Empty class label in manifest")
                        box = clipped(item["box"], width, height)
                        if box:
                            boxes.append(Annotation(box, label, item.get("visibility")))
                    boxes = tuple(boxes)
                yield Sample(path, dataset, modality, boxes, row.get("pair_id") or None)
            except (OSError, UnidentifiedImageError, ValueError, TypeError, KeyError) as exc:
                _record_error(errors, rejected, f"manifest.csv:{row_idx}", "invalid_manifest_row", str(exc), strict=strict)


def scan(dataset: str, root: Path, *, limit: int | None = 24, modality: str | None = None,
         split: str = "all", strict: bool = False,
         rejected: list[RejectedRecord] | None = None) -> tuple[list[Sample], list[str]]:
    if dataset not in NAMES:
        raise ValueError(f"Unknown dataset: {dataset}")
    root = root.resolve()
    modality = modality or MODALITIES[dataset][0]
    if modality not in MODALITIES[dataset]:
        raise ValueError(f"{NAMES[dataset]} modalities: {', '.join(MODALITIES[dataset])}")
    if not root.is_dir():
        return [], [f"Directory missing: {root}. Source: {SOURCES.get(dataset, 'select a local directory')}"]
    errors: list[str] = []
    if dataset == "local":
        def _local():
            for p in imgs(root):
                try:
                    _image_dimensions(p)
                    yield Sample(p, dataset, modality, None)
                except (OSError, UnidentifiedImageError, ValueError) as exc:
                    _record_error(errors, rejected, p.name, "corrupted_image", str(exc), strict=strict)
        entries = _local()
    elif dataset == "nomad":
        entries = nomad(root, errors, strict=strict, rejected=rejected)
    elif dataset == "afo":
        entries = afo(root, errors, split, strict=strict, rejected=rejected)
    elif dataset == "wisard":
        entries = wisard(root, modality, errors, strict=strict, rejected=rejected)
    else:
        entries = manifest(root, dataset, modality, errors, strict=strict, rejected=rejected)
    samples = []
    try:
        for sample in islice(entries, limit):
            samples.append(sample)
    except (OSError, UnidentifiedImageError, ValueError, TypeError, KeyError, IndexError) as exc:
        if strict:
            raise
        errors.append(str(exc))
    if not samples:
        errors.append(f"No usable {modality} images found in {root}")
    return samples, errors


def pairs(samples: list[Sample], complementary: list[Sample]) -> list[tuple[Sample, Sample]]:
    def indexed(values):
        index = {}
        for sample in values:
            if sample.pair_id:
                if sample.pair_id in index:
                    raise ValueError(f"Duplicate pair ID in modality {sample.modality}: {sample.pair_id}")
                index[sample.pair_id] = sample
        return index
    first, second = indexed(samples), indexed(complementary)
    return [(first[key], second[key]) for key in sorted(first.keys() & second.keys())
            if first[key].dataset == second[key].dataset and first[key].modality != second[key].modality]


def load(sample: Sample):
    return open_image(sample.path, orient=sample.annotations is None)
