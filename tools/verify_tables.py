#!/usr/bin/env python3
"""Independent check: recompute selected table cells directly from the raw JSONL rows (plain Python,
no pandas, no code shared with analysis.py) and compare them with the published CSV tables.
Usage: python verify_tables.py <results_dir> <final_submission_dir>"""
import csv
import json
import statistics as st
import sys
from pathlib import Path

R, F = Path(sys.argv[1]), Path(sys.argv[2])
LABEL = {"full": "Full Image", "fixed": "Fixed ROI", "adaptive": "Adaptive ROI", "jpeg_lowq": "Low-quality JPEG",
         "downscaled": "Downscaled JPEG", "progressive": "Progressive JPEG"}
checks, fails = 0, []


def rows(name):
    p = R / "rt" / f"{name}.jsonl"
    return [r for r in (json.loads(l) for l in open(p)) if r.get("status") == "ok"] if p.exists() else []


def table(name):
    with open(F / "tables" / f"{name}.csv") as fh:
        return list(csv.DictReader(fh))


def lead(cell):
    return float(str(cell).split("±")[0].replace("×", "").strip())


def check(desc, mine, published, tol):
    global checks
    checks += 1
    if abs(mine - published) > tol:
        fails.append(f"{desc}: recomputed {mine:.4f} vs table {published:.4f}")


main = rows("main")
A = table("table_A_overall")
for row in A:
    m = {v: k for k, v in LABEL.items()}[row["Method"]]
    sub = [r for r in main if r["condition"] == row["Network"] and r["method"] == m]
    check(f"A {row['Network']}/{m} E2E", st.mean(r["e2e_s"] for r in sub), lead(row["E2E latency (s)"]), 6e-4)
    check(f"A {row['Network']}/{m} bytes", st.mean(r["app_bytes_tx"] for r in sub) / 1000, lead(row["Transmitted bytes (KB)"]), 0.06)
    check(f"A {row['Network']}/{m} PSNR", st.mean(r["psnr"] for r in sub), lead(row["PSNR (dB)"]), 6e-3)
    check(f"A {row['Network']}/{m} n", len(sub), float(row["n (frames×runs)"]), 0)
    per_run = []
    for run in sorted({r["run"] for r in sub}):
        rr = [r for r in sub if r["run"] == run]
        tp, fn = sum(r["tp@0.25"] for r in rr), sum(r["fn@0.25"] for r in rr)
        per_run.append(tp / (tp + fn))
    check(f"A {row['Network']}/{m} recall", st.mean(per_run), lead(row["Recall@0.25"]), 6e-4)
    ttr = [r["ttr_s"] for r in sub if r["ttr_s"] is not None]
    if ttr:
        check(f"A {row['Network']}/{m} TTR", st.mean(ttr), lead(row["TTR (s)"]), 6e-4)

cp = [json.loads(l) for l in open(R / "content_pass.jsonl")]
P = [r for r in cp if r["n_gt"] >= 1]
C = {r["Method"]: r for r in table("table_C_visual_quality")}
for key, lab in (("fixed@constrained", "Fixed ROI"), ("jpeg_lowq@constrained", "Low-quality JPEG"),
                 ("full", "Full Image")):
    v = [r["methods"][key] for r in P]
    tp, fn = sum(x["tp@0.25"] for x in v), sum(x["fn@0.25"] for x in v)
    check(f"C {key} recall", tp / (tp + fn), float(C[lab]["Recall@0.25"]), 6e-4)
    check(f"C {key} bytes", st.mean(x["bytes"] for x in v) / 1000, lead(C[lab]["Transmitted bytes (KB)"]), 0.06)
    check(f"C {key} PSNR", st.mean(x["psnr"] for x in v), lead(C[lab]["PSNR (dB)"]), 6e-3)

sweep = rows("sweep")
if sweep and (F / "tables" / "table_E_bandwidth_sweep.csv").exists():
    for row in table("table_E_bandwidth_sweep"):
        m = {v: k for k, v in LABEL.items()}[row["Method"]]
        sub = [r for r in sweep if r["rate_kbps"] == float(row["Bandwidth (kbps)"]) and r["method"] == m]
        check(f"E {row['Bandwidth (kbps)']}/{m} E2E", st.mean(r["e2e_s"] for r in sub), lead(row["E2E latency (s)"]), 6e-4)

abl = rows("ablation")
if abl and (F / "tables" / "table_F_ablation.csv").exists():
    names = {"enabled": "feedback_on", "disabled": "feedback_off", "64 px": "tile64", "128 px (default)": "tile128",
             "256 px": "tile256", "v2 default (preview only)": "bgdiv_v2default", "×1 (full-res background)": "bgdiv1",
             "×2, q32": "bgdiv2", "×4, q32": "bgdiv4", "×8, q32": "bgdiv8"}
    for row in table("table_F_ablation"):
        cfgname = names.get(row["Configuration"]) or "roiconf" + str(float(row["Configuration"].split()[0]))
        m = {v: k for k, v in LABEL.items()}[row["Method"]]
        sub = [r for r in abl if r["config"] == cfgname and r["method"] == m]
        check(f"F {cfgname}/{m} latency", st.mean(r["e2e_s"] for r in sub), float(row["Mean latency (s)"]), 6e-4)

v1 = rows("v1")
if v1 and (F / "tables" / "table_G_before_after.csv").exists():
    for row in table("table_G_before_after"):
        m = {v: k for k, v in LABEL.items()}[row["Method"]]
        sub = [r for r in v1 if r["condition"] == row["Network"] and r["method"] == m]
        check(f"G {row['Network']}/{m} v1 E2E", st.mean(r["e2e_s"] for r in sub), lead(row["v1 real TCP: E2E s"]), 6e-3)

print(f"{checks} cells recomputed independently, {len(fails)} mismatches")
for f in fails:
    print("  MISMATCH", f)
sys.exit(1 if fails else 0)
