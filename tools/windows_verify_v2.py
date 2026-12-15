"""Local Windows verification benchmark for protocol v2 vs v1 on bundled VisDrone frames."""

from __future__ import annotations

import csv
import json
import statistics
from pathlib import Path

from app import app

ROOT = Path(__file__).resolve().parent.parent
OUT_JSON = ROOT / "docs" / "evaluation" / "local_windows_verification.json"
OUT_CSV = ROOT / "docs" / "evaluation" / "local_windows_verification.csv"

PROFILES = [
    ("good", 8000, 10, 0.0),
    ("moderate", 1500, 25, 0.0),
    ("poor", 350, 40, 2.0),
]
STRATEGIES = ("full", "fixed", "adaptive")
REPEATS = 3


def main() -> None:
    client = app.test_client()
    samples = client.get("/api/samples").get_json()["items"]
    rows: list[dict] = []

    for p_name, kbps, delay_ms, loss_pct in PROFILES:
        for sample in samples:
            for strat in STRATEGIES:
                for rep in range(1, REPEATS + 1):
                    resp = client.post(
                        "/api/simulate",
                        json={
                            "sample_id": sample["id"],
                            "strategy": strat,
                            "protocol": "v2",
                            "kbps": kbps,
                            "delay_ms": delay_ms,
                            "loss_pct": loss_pct,
                            "seed": 1700 + rep,
                        },
                    )
                    assert resp.status_code == 200, resp.get_json()
                    d = resp.get_json()
                    rows.append(
                        {
                            "protocol": "v2",
                            "profile": p_name,
                            "sample_id": sample["id"],
                            "strategy": strat,
                            "repeat": rep,
                            "elapsed_s": d["elapsed_s"],
                            "end_to_end_s": d["end_to_end_s"],
                            "bytes_sent": d["bytes_sent"],
                            "data_reduction_pct": d["data_reduction_pct"],
                            "mean_tx_kbps": d["mean_tx_kbps"],
                            "roi_psnr": d["roi_psnr"],
                            "bg_psnr": d["bg_psnr"],
                            "full_ssim": d["full_ssim"],
                            "recognition_s": d["recognition_s"],
                        }
                    )

    # Also run v1 on Moderate (repeat=1) for direct local before/after comparison
    for sample in samples:
        for strat in STRATEGIES:
            resp = client.post(
                "/api/simulate",
                json={
                    "sample_id": sample["id"],
                    "strategy": strat,
                    "protocol": "v1",
                    "kbps": 1500,
                    "delay_ms": 25,
                    "loss_pct": 0.0,
                    "seed": 1701,
                },
            )
            assert resp.status_code == 200, resp.get_json()
            d = resp.get_json()
            rows.append(
                {
                    "protocol": "v1",
                    "profile": "moderate",
                    "sample_id": sample["id"],
                    "strategy": strat,
                    "repeat": 1,
                    "elapsed_s": d["elapsed_s"],
                    "end_to_end_s": d["end_to_end_s"],
                    "bytes_sent": d["bytes_sent"],
                    "data_reduction_pct": d["data_reduction_pct"],
                    "mean_tx_kbps": d["mean_tx_kbps"],
                    "roi_psnr": d["roi_psnr"],
                    "bg_psnr": d["bg_psnr"],
                    "full_ssim": d["full_ssim"],
                    "recognition_s": d["recognition_s"],
                }
            )

    OUT_JSON.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    print(f"Wrote {len(rows)} rows to {OUT_CSV}")
    for proto in ("v2", "v1"):
        for p_name, _, _, _ in PROFILES:
            for strat in STRATEGIES:
                sub = [r for r in rows if r["protocol"] == proto and r["profile"] == p_name and r["strategy"] == strat]
                if not sub:
                    continue
                e2e = [r["end_to_end_s"] for r in sub]
                byt = [r["bytes_sent"] / 1024 for r in sub]
                rec = [r["recognition_s"] for r in sub if r["recognition_s"] is not None]
                print(
                    f"{proto:2s} | {p_name:8s} | {strat:8s} | n={len(sub):2d} | "
                    f"E2E={statistics.mean(e2e):.3f}+-{statistics.pstdev(e2e):.3f}s | "
                    f"KB={statistics.mean(byt):.1f}+-{statistics.pstdev(byt):.1f} | "
                    f"TTR={(f'{statistics.mean(rec):.3f}s' if rec else 'N/A')}"
                )


if __name__ == "__main__":
    main()
