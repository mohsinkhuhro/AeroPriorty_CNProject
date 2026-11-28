from __future__ import annotations

from math import isfinite

from .core import Detection, Tile, TransferConfig, area, intersection, relevance

IMPORTANCE = {"person": 1., "boat": .8, "kayak": .8, "sailboat": .7,
              "wind/sup-board": .7, "buoy": .55}
TILE_FRAME_ALLOWANCE = 256  # Conservative allowance for frame length and JSON metadata.


def associate(tiles: list[Tile], detections: list[Detection]) -> None:
    for tile in tiles:
        tile.detections = [d for d in detections if intersection(tile.box, d.box)]


def fixed_order(tiles: list[Tile]) -> list[Tile]:
    for tile in tiles:
        tile.priority = max((IMPORTANCE.get(d.label, .65) for d in tile.detections), default=0)
    return sorted(tiles, key=lambda tile: (-tile.priority, tile.id))


def make_feedback(tiles: list[Tile], detections: list[Detection], hints: list[Detection],
                  received: set[int], threshold: float, preview_scale: float,
                  limit: int = 48, *, min_detail_coverage: float = .5) -> dict[int, float]:
    """Fuse receiver detection requests and non-redundant sender hints into tile urgencies."""
    requests: dict[int, float] = {}
    missing = [t for t in tiles if t.id not in received]
    detailed = [tiles[tile_id] for tile_id in received if 0 <= tile_id < len(tiles)]
    for item in detections:
        item_area = max(1e-9, area(item.box))
        covered = sum(intersection(tile.box, item.box) for tile in detailed)
        coverage_ratio = covered / item_area
        pixel_scale = 1. if coverage_ratio >= .8 else preview_scale
        projected_side = min(item.box[2] - item.box[0], item.box[3] - item.box[1]) * pixel_scale
        if item.confidence >= threshold and projected_side >= 24 and coverage_ratio >= min_detail_coverage:
            continue
        for tile in missing:
            weight = relevance(tile.box, item.box, min(tile.width, tile.height))
            if weight:
                value = min(1., .35 + (1 - item.confidence) * .35 + .25 * weight)
                requests[tile.id] = max(requests.get(tile.id, 0.), value)

    # Always fuse independent sender hints for regions not yet resolved by receiver detections.
    for hint in hints:
        if any(d.label == hint.label and intersection(d.box, hint.box)
               and d.confidence >= threshold for d in detections):
            continue
        for tile in missing:
            if intersection(tile.box, hint.box):
                value = min(1., .22 + .18 * hint.confidence)
                requests[tile.id] = max(requests.get(tile.id, 0.), value)
    return dict(sorted(requests.items(), key=lambda pair: (-pair[1], pair[0]))[:limit])


def parse_requests(raw: list, count: int) -> dict[int, float]:
    if not isinstance(raw, list) or len(raw) > 256:
        raise ValueError("Invalid feedback request list")
    results = {}
    for request in raw:
        if not isinstance(request, list) or len(request) != 2:
            raise ValueError("Malformed feedback request")
        tile_id, urgency = request
        if (type(tile_id) is not int or not 0 <= tile_id < count or type(urgency) not in (int, float)
                or not isfinite(urgency) or not 0 <= urgency <= 1):
            raise ValueError("Invalid feedback tile ID or urgency")
        results[tile_id] = max(results.get(tile_id, 0), urgency)
    return results


def exploration_order(tiles: list[Tile], mode: str = "uniform") -> list[Tile]:
    """Order unacknowledged background tiles for spatial exploration when no ROI exists."""
    if not tiles or mode == "strict":
        return []
    if mode in ("uniform", "coverage", "progressive"):
        # Strided 2D checkerboard/interleaved order so limited budgets sample the whole frame.
        cols = max(1, len({t.x for t in tiles}))
        return sorted(tiles, key=lambda t: ((t.id // cols) % 2, t.id % 2, (t.id % cols) % 3, t.id))
    return sorted(tiles, key=lambda t: t.id)


def adaptive_window(tiles: list[Tile], detections: list[Detection], requests: dict[int, float],
                    sizes: dict[int, int], kbps: float, config: TransferConfig,
                    *, remaining_bytes: int | None = None,
                    class_importance: dict[str, float] | None = None,
                    ages: dict[int, int] | None = None,
                    spatial_cache: dict[tuple[int, tuple], tuple[float, float, float]] | None = None) -> list[Tile]:
    candidates = [tile for tile in tiles if not tile.acknowledged]
    if not candidates:
        return []
    imp_map = class_importance or IMPORTANCE
    scale = min(config.tile_width, config.tile_height)
    budget = kbps * 1000 / 8 * .30 if kbps else float("inf")
    total_w = sum(config.weights)
    w1, w2, w3, w4, w5 = (w / total_w for w in config.weights)
    det_sig = tuple((d.box, d.label, round(d.confidence, 4)) for d in detections) if spatial_cache is not None else None

    for tile in candidates:
        if not detections:
            importance = uncertainty = spatial = 0.0
        else:
            cache_key = (tile.id, det_sig) if det_sig is not None else None
            if cache_key is not None and cache_key in spatial_cache:
                importance, uncertainty, spatial = spatial_cache[cache_key]
            else:
                importance = uncertainty = spatial = 0.0
                for d in detections:
                    space = relevance(tile.box, d.box, scale)
                    if space <= 0.0:
                        continue
                    importance = max(importance, imp_map.get(d.label, .65) * space)
                    uncertainty = max(uncertainty, (1.0 - d.confidence) * space)
                    spatial = max(spatial, space)
                if cache_key is not None:
                    spatial_cache[cache_key] = (importance, uncertainty, spatial)
        request = min(1.0, max(0.0, requests.get(tile.id, 0.0)))
        fitness = min(1.0, budget / max(1, sizes[tile.id]))
        aging = min(0.10, 0.01 * ages.get(tile.id, 0)) if ages else 0.0
        score = w1 * importance + w2 * uncertainty + w3 * request + w4 * spatial + w5 * fitness + aging
        tile.priority = score if isfinite(score) else 0.0

    # When no detections or requests exist, break ties with spatial diversity instead of pure row-major.
    if not detections and not requests and not ages:
        cols = max(1, len({t.x for t in tiles}))
        ordered = sorted(candidates, key=lambda t: (-round(t.priority, 6), (t.id // cols) % 2, t.id % 2, t.id))
    else:
        ordered = sorted(candidates, key=lambda t: (-t.priority, t.id))

    result, window_bytes = [], 0
    for tile in ordered:
        if len(result) == config.max_batch:
            break
        size = sizes[tile.id] + (TILE_FRAME_ALLOWANCE if remaining_bytes is not None else 128)
        if remaining_bytes is not None and window_bytes + size > remaining_bytes:
            continue
        if result and window_bytes + size > budget:
            break
        result.append(tile)
        window_bytes += size
    return result
