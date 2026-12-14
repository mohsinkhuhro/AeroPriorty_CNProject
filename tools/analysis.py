#!/usr/bin/env python3
"""Aggregate raw experiment rows into tables (CSV + Markdown) and publication figures.
Usage: python analysis.py <results_dir> <final_submission_dir>
Every number in the tables is computed here from the raw JSONL rows (no hand-entered values)."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import warnings
import matplotlib
matplotlib.use("Agg")
warnings.filterwarnings("ignore", category=RuntimeWarning)
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from expcommon import OP_THRESHOLD, ap_pooled, visdrone_gt  # noqa: E402

RES = Path(sys.argv[1])
OUT = Path(sys.argv[2])
TAB, FIG, AGG = OUT / "tables", OUT / "figures", OUT / "experiments" / "aggregated_results"
for d in (TAB, FIG, AGG):
    d.mkdir(parents=True, exist_ok=True)

METHODS = ["full", "fixed", "adaptive", "jpeg_lowq", "downscaled", "progressive"]
LABEL = {"full": "Full Image", "fixed": "Fixed ROI", "adaptive": "Adaptive ROI", "jpeg_lowq": "Low-quality JPEG",
         "downscaled": "Downscaled JPEG", "progressive": "Progressive JPEG", "original": "Original (reference)"}
COLOR = {"full": "#257de0", "fixed": "#f47230", "adaptive": "#00b894", "jpeg_lowq": "#f2a600",
         "downscaled": "#ee7fac", "progressive": "#008a17"}
MARKER = {"full": "o", "fixed": "s", "adaptive": "D", "jpeg_lowq": "^", "downscaled": "v", "progressive": "P"}
CONDS = ["good", "moderate", "poor"]
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"
DEADLINES = (0.5, 1.0, 2.0, 5.0)

plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "axes.edgecolor": GRID, "axes.linewidth": 1,
                     "axes.labelcolor": TEXT, "xtick.color": TEXT2, "ytick.color": TEXT2, "axes.titlesize": 10,
                     "axes.titleweight": "semibold", "axes.titlecolor": TEXT, "legend.frameon": False,
                     "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True,
                     "savefig.dpi": 200, "figure.dpi": 100, "lines.linewidth": 2, "lines.solid_capstyle": "round"})


def load(name):
    p = RES / "rt" / f"{name}.jsonl"
    if not p.exists():
        return pd.DataFrame()
    rows = [json.loads(l) for l in open(p)]
    return pd.DataFrame(rows)


def ms(x, d=2):
    x = pd.Series(x).dropna().astype(float)
    if len(x) == 0:
        return "—"
    s = x.std(ddof=1) if len(x) > 1 else 0.0
    return f"{x.mean():.{d}f} ± {s:.{d}f}"


def mean(x):
    x = pd.Series(x).dropna().astype(float)
    return float(x.mean()) if len(x) else float("nan")


def sd(x):
    x = pd.Series(x).dropna().astype(float)
    return float(x.std(ddof=1)) if len(x) > 1 else 0.0


def pooled_recall(df, thr=OP_THRESHOLD, prefix=""):
    """Per-run pooled recall (sum TP / sum GT over frames), then mean and std over runs."""
    tpk, fnk = (f"{prefix}tp@{thr}", f"{prefix}fn@{thr}") if not prefix else (f"{prefix}_tp", f"{prefix}_fn")
    vals = []
    for _, g in df.groupby("run"):
        tp, fn = g[tpk].sum(), g[fnk].sum()
        vals.append(tp / (tp + fn) if (tp + fn) else np.nan)
    return np.nanmean(vals), (np.nanstd(vals, ddof=1) if len(vals) > 1 else 0.0)


def pooled_prec(df, thr=OP_THRESHOLD):
    vals = []
    for _, g in df.groupby("run"):
        tp, fp = g[f"tp@{thr}"].sum(), g[f"fp@{thr}"].sum()
        vals.append(tp / (tp + fp) if (tp + fp) else np.nan)
    return np.nanmean(vals)


GT_CACHE = {}


def gt_of(frames, fid):
    if fid not in GT_CACHE:
        f = frames[fid]
        gt, ignore = visdrone_gt(f["annotation"], f["scale"])
        GT_CACHE[fid] = ([g["box"] for g in gt], ignore)
    return GT_CACHE[fid]


def pooled_map(df, frames, dets_col="final_dets", traces=None):
    vals = []
    for _, g in df.groupby("run"):
        cases = []
        for _, r in g.iterrows():
            gtb, ign = gt_of(frames, r["frame"])
            dets = r[dets_col] if dets_col in r and isinstance(r[dets_col], list) else (traces or {}).get(r["key"], [])
            cases.append((dets, gtb, ign))
        vals.append(ap_pooled(cases))
    vals = [v for v in vals if v is not None]
    return (float(np.mean(vals)), float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0) if vals else (np.nan, 0.0)


def save_table(df: pd.DataFrame, name: str, title: str, note: str = ""):
    df.to_csv(TAB / f"{name}.csv", index=False)
    md = [f"### {title}", ""]
    if note:
        md += [note, ""]
    md.append(df.to_markdown(index=False))
    (TAB / f"{name}.md").write_text("\n".join(md) + "\n")
    return "\n".join(md)


TRACE_SERVED = {}


def final_dets_from_traces(phase):
    """Final detections per trial key; also records the forward IP bytes that actually entered the link
    (offered bytes minus bytes dropped at the droptail queue) for the link-utilisation metric."""
    import gzip
    out = {}
    p = RES / "rt" / "traces" / f"{phase}.jsonl.gz"
    if p.exists():
        with gzip.open(p, "rt") as fh:
            for line in fh:
                d = json.loads(line)
                out[d["key"]] = d.get("final_dets", [])
                fwd = d.get("emulator", {}).get("forward", {})
                if fwd:
                    TRACE_SERVED[d["key"]] = fwd["bytes_in"] - fwd["drop_queue_bytes"]
    return out


def add_link_util(df):
    """Link utilisation (%) = IP bytes that entered the bottleneck x 8 / (transfer interval x configured rate)."""
    if not len(df):
        return df
    served = df["key"].map(TRACE_SERVED)
    df["link_util_pct"] = 100 * served * 8 / 1000 / df["transfer_s"] / df["rate_kbps"]
    return df


def style_axes(ax):
    ax.spines[["top", "right"]].set_visible(False)
    ax.tick_params(length=0)


def log_ticks(ax, ticks, axis="x"):
    """Major ticks only on a log axis (no overlapping minor-tick labels)."""
    from matplotlib.ticker import FixedLocator, NullFormatter, NullLocator
    a = ax.xaxis if axis == "x" else ax.yaxis
    a.set_major_locator(FixedLocator(ticks))
    a.set_minor_locator(NullLocator())
    a.set_minor_formatter(NullFormatter())
    (ax.set_xticklabels if axis == "x" else ax.set_yticklabels)([f"{t:g}" for t in ticks])


# ------------------------------------------------------------------------------------------ data
frames_meta = json.loads((RES / "frames.json").read_text())
frames = {f["frame"]: f for f in frames_meta["frames"]}
summary: dict = {"frames": frames_meta}
main = load("main")
main_ok = main[main.get("status", "ok") == "ok"].copy() if len(main) else main
summary["main_trials"] = {"total": int(len(main)), "ok": int(len(main_ok)),
                          "failed": int((main["status"] != "ok").sum()) if len(main) else 0}
main_dets = final_dets_from_traces("main")
main_ok = add_link_util(main_ok)

# ------------------------------------------------------------------------------------------ Table A
rows = []
for cond in CONDS:
    for m in METHODS:
        g = main_ok[(main_ok.condition == cond) & (main_ok.method == m)]
        if g.empty:
            continue
        rec, rec_sd = pooled_recall(g)
        mp, mp_sd = pooled_map(g, frames, traces=main_dets)
        rate = g.rate_kbps.iloc[0]
        ttr = g.ttr_s.dropna()
        rows.append({"Network": cond, "Method": LABEL[m], "n (frames×runs)": len(g),
                     "Transmitted bytes (KB)": ms(g.app_bytes_tx / 1000, 1),
                     "E2E latency (s)": ms(g.e2e_s, 3), "Run-level SD of mean E2E (s)": f"{g.groupby('run').e2e_s.mean().std(ddof=1):.3f}",
                     "Eff. throughput (kbps)": ms(g.eff_tput_kbps, 0),
                     "Link utilisation (%)": f"{mean(g.link_util_pct):.1f}",
                     "Recall@0.25": f"{rec:.3f} ± {rec_sd:.3f}", "Precision@0.25": f"{pooled_prec(g):.3f}",
                     "mAP@0.5": f"{mp:.3f} ± {mp_sd:.3f}", "PSNR (dB)": ms(g.psnr, 2), "SSIM": ms(g.ssim, 3),
                     "ROI-PSNR (dB)": ms(g.roi_psnr, 2),
                     "TTR (s)": ms(ttr, 3), "Recognised (%)": f"{100 * g.ttr_s.notna().mean():.0f}"})
tabA = pd.DataFrame(rows)
save_table(tabA, "table_A_overall", "Table A — Overall performance (protocol v2, real TCP over emulated link)",
           "Mean ± SD over all trials (frames × runs). Recall/mAP: pooled over frames within a run, then mean ± SD over runs. "
           "Link utilisation = forward IP bytes that entered the bottleneck (queue drops excluded, retransmissions "
           "included) × 8 / (transfer interval × configured rate).")

# ------------------------------------------------------------------------------------------ Table B
comp = [("det_s", "Detection"), ("roi_sel_s", "ROI selection"), ("tiling_s", "Tiling"), ("encoding_s", "Encoding"),
        ("sender_other_s", "Sender other (INIT/framing)"), ("transfer_s", "Transmission (network)"),
        ("feedback_wait_s", "Feedback/ACK wait"), ("rx_post_s", "Receiver processing")]
main_ok["sender_other_s"] = main_ok.sender_proc_s - main_ok[["det_s", "roi_sel_s", "tiling_s", "encoding_s"]].sum(axis=1)
rows, brk = [], []
for cond in CONDS:
    for m in METHODS:
        g = main_ok[(main_ok.condition == cond) & (main_ok.method == m)]
        if g.empty:
            continue
        e2e = mean(g.e2e_s)
        r = {"Network": cond, "Method": LABEL[m]}
        b = {"condition": cond, "method": m}
        for k, name in comp:
            v = mean(g[k])
            r[name] = f"{1000 * v:.0f} ms ({100 * v / e2e:.0f}%)"
            b[k] = v
        r["Total E2E"] = f"{1000 * e2e:.0f} ± {1000 * sd(g.e2e_s):.0f} ms"
        r["  of which receiver final detection"] = f"{1000 * mean(g.rx_final_det_s):.0f} ms"
        r["  off-critical-path progressive inference"] = f"{1000 * mean(g.rx_progressive_infer_s):.0f} ms"
        b["e2e_s"] = e2e
        rows.append(r)
        brk.append(b)
tabB = pd.DataFrame(rows)
save_table(tabB, "table_B_latency_breakdown", "Table B — Latency breakdown along the critical path (protocol v2)",
           "Components are non-overlapping intervals that sum to the end-to-end latency: sender processing "
           "[t0, first byte written] = detection + ROI selection + tiling + encoding + other; transmission "
           "[first byte written, last data byte received]; receiver processing [last data byte, final detection done]. "
           "v2 never blocks on feedback/ACKs (0 ms by construction); progressive inference runs in parallel.")
pd.DataFrame(brk).to_csv(AGG / "latency_breakdown_means.csv", index=False)

# ------------------------------------------------------------------------------------------ Table C
cp = [json.loads(l) for l in open(RES / "content_pass.jsonl")]
crow = []
for key, lab in [("original", "original"), ("full", "full"), ("fixed@constrained", "fixed"),
                 ("jpeg_lowq@constrained", "jpeg_lowq"), ("downscaled@constrained", "downscaled"),
                 ("progressive@constrained", "progressive"), ("fixed@sufficient", "fixed (sufficient bw)")]:
    recs = [r for r in cp if r["n_gt"] >= 1]
    vals = [r["original"] if key == "original" else r["methods"][key] for r in recs]
    tp = sum(v["tp@0.25"] for v in vals)
    fn = sum(v["fn@0.25"] for v in vals)
    cases = []
    for r, v in zip(recs, vals):
        gt, ign = visdrone_gt(str(Path(r["image"]).parent.parent / "annotations" / f"{r['frame']}.txt"), r["scale"])
        cases.append((v["final_dets"], [g["box"] for g in gt], ign))
    crow.append({"Method": LABEL.get(lab, "Fixed ROI (sufficient bandwidth)"), "Frames": len(recs),
                 "PSNR (dB)": "—" if key == "original" else ms([v["psnr"] for v in vals], 2),
                 "SSIM": "—" if key == "original" else ms([v["ssim"] for v in vals], 3),
                 "ROI-PSNR (dB)": "—" if key == "original" else ms([v["roi_psnr"] for v in vals], 2),
                 "Transmitted bytes (KB)": "—" if key == "original" else ms([v["bytes"] / 1000 for v in vals], 1),
                 "Recall@0.25": f"{tp / (tp + fn):.3f}", "mAP@0.5": f"{ap_pooled(cases):.3f}",
                 "Frames recognised (%)": f"{100 * np.mean([bool(v['recognised']) for v in vals]):.1f}"})
tabC = pd.DataFrame(crow)
save_table(tabC, "table_C_visual_quality", "Table C — Visual quality and detection at equal transmitted bytes "
           "(content pass: every VisDrone2019-DET-val frame with ≥1 person)",
           "Constrained link regime (Moderate and Poor presets produce identical content). Low-quality, downscaled "
           "and progressive JPEG were each encoded to the transmitted byte count of Fixed ROI for the same frame. "
           "Detections are those of the receiver on the actual reconstructed image.")
summary["content_pass_frames"] = len(cp)
summary["content_pass_frames_with_person"] = sum(r["n_gt"] >= 1 for r in cp)
bud = []
for r in cp:
    if r["n_gt"] < 1:
        continue
    for m in ("jpeg_lowq", "downscaled", "progressive"):
        v = r["methods"][f"{m}@constrained"]
        bud.append({"frame": r["frame"], "method": m, "budget": v["budget"], "actual": v["bytes"],
                    "rel_diff_pct": 100 * (v["bytes"] - v["budget"]) / v["budget"]})
bud = pd.DataFrame(bud)
bud.groupby("method").rel_diff_pct.describe().to_csv(AGG / "equal_byte_budget_matching.csv")
summary["budget_match"] = bud.groupby("method").rel_diff_pct.agg(["mean", "std", "min", "max",
                                                                  lambda x: (x.abs() <= 5).mean()]).to_dict()

# ------------------------------------------------------------------------------------------ Table D
rows = []
for cond in CONDS:
    for m in METHODS:
        g = main_ok[(main_ok.condition == cond) & (main_ok.method == m)]
        if g.empty or "d0.5_tp" not in g:
            continue
        for d in DEADLINES:
            sub = g.copy()
            vals, maps = [], []
            for run, gg in sub.groupby("run"):
                tp, fn = gg[f"d{d}_tp"].sum(), gg[f"d{d}_fn"].sum()
                vals.append(tp / (tp + fn) if tp + fn else np.nan)
                cases = []
                for _, r in gg.iterrows():
                    gtb, ign = gt_of(frames, r["frame"])
                    cases.append((r[f"d{d}_dets"] if isinstance(r[f"d{d}_dets"], list) else [], gtb, ign))
                maps.append(ap_pooled(cases))
            roi = g[f"d{d}_roi_delivery_pct"].dropna()
            tiles = g[f"d{d}_roi_tiles_rx"].dropna()
            rows.append({"Deadline (s)": d, "Network": cond, "Method": LABEL[m],
                         "ROI delivery (%)": f"{roi.mean():.1f}" if len(roi) else "—",
                         "ROI tiles received": f"{tiles.mean():.1f}" if len(tiles) and m in ("fixed", "adaptive") else "—",
                         "Recall@0.25 (data by deadline)": f"{np.nanmean(vals):.3f} ± {np.nanstd(vals, ddof=1):.3f}",
                         "mAP@0.5 (data by deadline)": f"{np.nanmean(maps):.3f}",
                         "Recognition by deadline (%)": f"{100 * g[f'd{d}_ttr_met'].mean():.0f}",
                         "Complete image by deadline (%)": f"{100 * g[f'd{d}_complete'].mean():.0f}",
                         "TTR of recognised (s)": ms(g.ttr_s[g.ttr_s <= d], 3)})
tabD = pd.DataFrame(rows)
save_table(tabD, "table_D_deadlines", "Table D — Deadline evaluation (main experiment, deadline measured from t0)",
           "Data by deadline: the receiver canvas is rebuilt from exactly the frames (or, for single-image methods, the "
           "byte prefix) that had arrived by t0 + deadline; late data are excluded. Recognition by deadline uses the "
           "real-time pipeline (inference included): a GT-matched person at conf ≥ 0.5 reported by t0 + deadline.")

# ------------------------------------------------------------------------------------------ Table E (sweep)
sweep = load("sweep")
sweep_ok = sweep[sweep.status == "ok"].copy() if len(sweep) else sweep
rows, cross = [], []
if len(sweep_ok):
    sweep_dets = final_dets_from_traces("sweep")
    sweep_ok = add_link_util(sweep_ok)
    for rate in sorted(sweep_ok.rate_kbps.unique()):
        for m in ("full", "fixed", "adaptive"):
            g = sweep_ok[(sweep_ok.rate_kbps == rate) & (sweep_ok.method == m)]
            if g.empty:
                continue
            rec, _ = pooled_recall(g)
            ref = sweep_ok[(sweep_ok.rate_kbps == rate) & (sweep_ok.method == "full")]
            rows.append({"Bandwidth (kbps)": int(rate), "Method": LABEL[m], "n": len(g),
                         "Actual throughput (kbps)": ms(g.eff_tput_kbps, 0),
                         "Utilisation (%)": f"{mean(g.link_util_pct):.1f}",
                         "E2E latency (s)": ms(g.e2e_s, 3), "TTR (s)": ms(g.ttr_s, 3),
                         "Bytes (KB)": ms(g.app_bytes_tx / 1000, 1), "Recall@0.25": f"{rec:.3f}",
                         "E2E vs Full": f"{mean(g.e2e_s) / mean(ref.e2e_s):.2f}×" if len(ref) else "—"})
    tabE = pd.DataFrame(rows)
    # crossover: where E2E(ROI) = E2E(Full), log-linear interpolation between sweep points
    agg = sweep_ok.groupby(["method", "rate_kbps"]).agg(e2e=("e2e_s", "mean"), ttr=("ttr_s", "mean")).reset_index()
    for m in ("fixed", "adaptive"):
        for metric in ("e2e", "ttr"):
            a = agg[agg.method == m].set_index("rate_kbps")[metric]
            f = agg[agg.method == "full"].set_index("rate_kbps")[metric]
            ratio = (a / f).dropna()
            xs = list(ratio.index)
            found = None
            for x0, x1 in zip(xs[:-1], xs[1:]):
                r0, r1 = ratio[x0] - 1, ratio[x1] - 1
                if r0 == 0:
                    found = x0
                    break
                if r0 * r1 < 0:
                    lx = math.log(x0) + (math.log(x1) - math.log(x0)) * (-r0) / (r1 - r0)
                    found = math.exp(lx)
                    break
            cross.append({"ROI method": LABEL[m], "Metric": "End-to-end latency" if metric == "e2e" else "Time-to-Recognition",
                          "Crossover bandwidth (kbps)": f"{found:.0f}" if found else "none in 100–8000",
                          **{f"{int(x)} kbps": f"{ratio[x]:.2f}" for x in xs}})
    save_table(tabE, "table_E_bandwidth_sweep", "Table E — Bandwidth sweep (one-way delay 25 ms, 0% loss)",
               "E2E vs Full = mean E2E of the method / mean E2E of Full Image at the same bandwidth (<1: faster than Full).")
    save_table(pd.DataFrame(cross), "table_E2_crossover", "Table E2 — Crossover analysis (ratio ROI/Full per bandwidth)",
               "Crossover = bandwidth where the ratio crosses 1 (log-linear interpolation between measured points).")
    summary["crossover"] = cross

# ------------------------------------------------------------------------------------------ Table F (ablation)
abl = load("ablation")
abl_ok = abl[abl.status == "ok"].copy() if len(abl) else abl
if len(abl_ok):
    abl_dets = final_dets_from_traces("ablation")
    rows = []
    order = (["feedback_on", "feedback_off", "tile64", "tile128", "tile256", "bgdiv_v2default", "bgdiv1", "bgdiv2",
              "bgdiv4", "bgdiv8"] + [f"roiconf{t}" for t in (0.05, 0.15, 0.25, 0.4, 0.5)])
    names = {"feedback_on": ("A Feedback", "enabled"), "feedback_off": ("A Feedback", "disabled"),
             "tile64": ("B Tile size", "64 px"), "tile128": ("B Tile size", "128 px (default)"),
             "tile256": ("B Tile size", "256 px"), "bgdiv_v2default": ("C Downsampling", "v2 default (preview only)"),
             "bgdiv1": ("C Downsampling", "×1 (full-res background)"), "bgdiv2": ("C Downsampling", "×2, q32"),
             "bgdiv4": ("C Downsampling", "×4, q32"), "bgdiv8": ("C Downsampling", "×8, q32"),
             **{f"roiconf{t}": ("D ROI confidence", f"{t:.2f}" + (" (default)" if t == 0.15 else "")) for t in (0.05, 0.15, 0.25, 0.4, 0.5)}}
    for cfgname in order:
        for m in ("fixed", "adaptive"):
            g = abl_ok[(abl_ok.config == cfgname) & (abl_ok.method == m)]
            if g.empty:
                continue
            rec, rec_sd = pooled_recall(g)
            mp, _ = pooled_map(g, frames, traces=abl_dets)
            grp, val = names[cfgname]
            rows.append({"Ablation": grp, "Configuration": val, "Method": LABEL[m], "n": len(g),
                         "Mean latency (s)": f"{mean(g.e2e_s):.3f}", "SD (s)": f"{sd(g.e2e_s):.3f}",
                         "TTR (s)": ms(g.ttr_s, 3), "Transmitted bytes (KB)": ms(g.app_bytes_tx / 1000, 1),
                         "Tiles sent": f"{mean(g.tiles_sent):.1f}/{mean(g.total_tiles):.0f}",
                         "ROI tiles": f"{mean(g.roi_tiles):.1f}",
                         "Recall@0.25": f"{rec:.3f} ± {rec_sd:.3f}", "mAP@0.5": f"{mp:.3f}",
                         "PSNR (dB)": f"{mean(g.psnr):.2f}", "ROI-PSNR (dB)": f"{mean(g.roi_psnr):.2f}"})
    tabF = pd.DataFrame(rows)
    save_table(tabF, "table_F_ablation", "Table F — Ablation study (Moderate preset: 1500 kbps, 25 ms, 0% loss)",
               "One parameter varied per block; everything else at the v2 defaults. Downsampling rows ×1–×8 disable the "
               "preview-redundancy rule so that the background is actually sent at that factor (quality 32).")

# ------------------------------------------------------------------------------------------ Table G (before/after)
v1 = load("v1")
v1_ok = v1[v1.status == "ok"].copy() if len(v1) else v1
asrep_p = RES / "rt" / "v1_as_reported.jsonl"
asrep = pd.DataFrame([json.loads(l) for l in open(asrep_p)]) if asrep_p.exists() else pd.DataFrame()
rows = []
if len(v1_ok):
    v1_frames = sorted(v1_ok.frame.unique())
    for cond in CONDS:
        for m in ("full", "fixed", "adaptive"):
            a = asrep[(asrep.condition == cond) & (asrep.method == m)] if len(asrep) else pd.DataFrame()
            b = v1_ok[(v1_ok.condition == cond) & (v1_ok.method == m)]
            c = main_ok[(main_ok.condition == cond) & (main_ok.method == m) & main_ok.frame.isin(v1_frames)]
            rows.append({"Network": cond, "Method": LABEL[m],
                         "v1 as reported (app shaper): E2E s": ms(a.end_to_end_s, 2) if len(a) else "—",
                         "v1 as reported: bytes KB": ms(a.bytes_sent / 1000, 1) if len(a) else "—",
                         "v1 as reported: utilisation %": f"{mean(a.utilisation_pct):.0f}" if len(a) else "—",
                         "v1 real TCP: E2E s": ms(b.e2e_s, 2), "v1 real TCP: sender blocked waiting s": ms(b["feedback_wait_s"] if "feedback_wait_s" in b else [], 2),
                         "v1 real TCP: TTR s": ms(b.ttr_s, 2), "v1 real TCP: bytes KB": ms(b.app_bytes_tx / 1000, 1),
                         "v1 real TCP: PSNR": f"{mean(b.psnr):.2f}",
                         "v2 real TCP: E2E s": ms(c.e2e_s, 2), "v2: TTR s": ms(c.ttr_s, 2),
                         "v2: bytes KB": ms(c.app_bytes_tx / 1000, 1), "v2: PSNR": f"{mean(c.psnr):.2f}",
                         "E2E speed-up v1→v2": f"{mean(b.e2e_s) / mean(c.e2e_s):.2f}×"})
    tabG = pd.DataFrame(rows)
    save_table(tabG, "table_G_before_after", "Table G — Before vs after optimisation (same frames, same emulated links)",
               "‘v1 as reported’: unmodified web /api/compare path with v1’s in-process application shaper (the setup that "
               "produced the original tables; classes person/boat/car/truck). ‘v1 real TCP’: unmodified v1 protocol over "
               "the emulated link with real kernel TCP (shaper bypassed). ‘v2’: optimised protocol, identical link.")

# ------------------------------------------------------------------------------------------ Table B2 (v1 decomposition)
if len(v1_ok):
    rows = []
    for cond in CONDS:
        for m in ("full", "fixed", "adaptive"):
            g = v1_ok[(v1_ok.condition == cond) & (v1_ok.method == m)]
            if g.empty:
                continue
            rows.append({"Network": cond, "Method": LABEL[m], "n": len(g),
                         "Sender prep: detection (ms)": f"{1000 * mean(g.det_s):.0f}",
                         "Sender prep: tiling+encoding (ms)": f"{1000 * mean(g.tiling_s + g.encoding_s):.0f}",
                         "Session READY→DONE_ACK (ms)": f"{1000 * mean(g.elapsed_s):.0f}",
                         "Sender blocked waiting for ACK/FEEDBACK (ms)": f"{1000 * mean(g.feedback_wait_s):.0f}",
                         "Receiver inference, all passes (ms)": f"{1000 * mean(g.rx_infer_total_s):.0f}",
                         "Receiver inference passes": f"{mean(g.rx_checkpoints):.1f}",
                         "E2E, v1 definition (ms)": f"{1000 * mean(g.e2e_s):.0f}",
                         "Bytes (KB)": f"{mean(g.app_bytes_tx) / 1000:.1f}"})
    save_table(pd.DataFrame(rows), "table_B2_v1_breakdown",
               "Table B2 — Where the unmodified v1 protocol spends its time (real TCP, same emulated links)",
               "Blocked waiting = total time the v1 sender spent inside Wire.receive (HELLO/READY handshake, every per-tile "
               "ACK and every per-window FEEDBACK). In v1 the transfer itself overlaps this wait, so it is the sender's idle "
               "time, not a pure overhead; the protocol overhead is the E2E difference to v2 in Table G. Receiver inference "
               "passes all lie on v1's critical path (the sender waits for the FEEDBACK that follows each pass).")

# ------------------------------------------------------------------------------------------ Table H (time-varying)
tv = load("timevar")
tv_ok = tv[tv.status == "ok"].copy() if len(tv) else tv
if len(tv_ok):
    rows = []
    for cond in ["step_down", "step_down_early", "fluctuating", "bursty_loss", "loss10"]:
        for m in ("full", "fixed", "adaptive"):
            g = tv_ok[(tv_ok.condition == cond) & (tv_ok.method == m)]
            if g.empty:
                continue
            rec, _ = pooled_recall(g)
            rows.append({"Profile": cond, "Method": LABEL[m], "n": len(g), "E2E (s)": ms(g.e2e_s, 3), "TTR (s)": ms(g.ttr_s, 3),
                         "Bytes (KB)": ms(g.app_bytes_tx / 1000, 1),
                         "TCP retransmitted segments": ms(g.tcp_retrans_segs, 1),
                         "Emulator drops (fwd)": ms(g.emu_loss_drops_fwd + g.emu_queue_drops_fwd, 1),
                         "App bytes delivered (%)": f"{100 * (g.app_bytes_rx / g.app_bytes_tx).mean():.1f}",
                         "PSNR (dB)": ms(g.psnr, 2), "Recall@0.25": f"{rec:.3f}"})
    save_table(pd.DataFrame(rows), "table_H_time_varying", "Table H — Time-varying and lossy links (real TCP)",
               "Profiles are defined in experiments/network_traces/network_profiles.json. Packet loss is real (the emulator "
               "drops IP packets); TCP retransmits, so the application always receives 100% of its bytes.")

# ------------------------------------------------------------------------------------------ aggregated CSVs
for name, df in [("main", main_ok), ("sweep", sweep_ok), ("ablation", abl_ok), ("v1", v1_ok), ("timevar", tv_ok)]:
    if len(df):
        num = df.select_dtypes(include=[np.number, bool]).columns.difference(["run", "seed"])
        keys = [k for k in ("condition", "config", "method") if k in df]
        df.groupby(keys)[list(num)].agg(["mean", "std", "count"]).to_csv(AGG / f"{name}_mean_std.csv")

# ------------------------------------------------------------------------------------------ figures
def errbar_lines(ax, x, ys, m, label=None):
    ax.errorbar(x, [v[0] for v in ys], yerr=[v[1] for v in ys], color=COLOR[m], marker=MARKER[m], markersize=6,
                markeredgecolor="white", markeredgewidth=1.5, capsize=3, elinewidth=1, label=label or LABEL[m])


if len(sweep_ok):
    fig, axes = plt.subplots(1, 2, figsize=(9.2, 3.6))
    for ax, metric, title in ((axes[0], "e2e_s", "End-to-end latency"), (axes[1], "ttr_s", "Time-to-Recognition")):
        for m in ("full", "fixed", "adaptive"):
            g = sweep_ok[sweep_ok.method == m].groupby("rate_kbps")[metric].agg(["mean", "std"])
            errbar_lines(ax, g.index, list(zip(g["mean"], g["std"].fillna(0))), m)
        ax.set_xscale("log")
        ax.set_yscale("log")
        log_ticks(ax, [100, 250, 500, 1000, 2000, 4000, 8000])
        log_ticks(ax, [0.1, 0.2, 0.5, 1, 2, 5, 10, 20], axis="y")
        ax.set_xlabel("Configured bandwidth (kbps)")
        ax.set_ylabel("Seconds (log scale)")
        ax.set_title(title, loc="left")
        style_axes(ax)
    axes[0].legend(loc="upper right")
    fig.text(0.01, 0.01, "Mean ± SD over frames × runs; one-way delay 25 ms, 0% loss, real TCP.", color=TEXT2, fontsize=7.5)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(FIG / "fig1_latency_vs_bandwidth.png")
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(5.2, 3.8))
    ax.plot([80, 10000], [80, 10000], color=TEXT2, linestyle=(0, (6, 4)), linewidth=1.5)
    ax.text(5600, 6900, "link capacity", color=TEXT2, fontsize=8, ha="right")
    for m in ("full", "fixed", "adaptive"):
        g = sweep_ok[sweep_ok.method == m].groupby("rate_kbps").eff_tput_kbps.agg(["mean", "std"])
        errbar_lines(ax, g.index, list(zip(g["mean"], g["std"].fillna(0))), m)
    if len(v1_ok):
        for m in ("full", "fixed", "adaptive"):
            g = v1_ok[v1_ok.method == m].groupby("rate_kbps").session_tput_kbps.mean()
            ax.scatter(g.index, g.values, marker=MARKER[m], s=40, facecolor="white", edgecolor=COLOR[m], linewidth=1.5,
                       zorder=5, label=f"v1 {LABEL[m]} (session)")
    ax.set_xscale("log")
    ax.set_yscale("log")
    log_ticks(ax, [100, 250, 500, 1000, 2000, 4000, 8000])
    log_ticks(ax, [50, 100, 250, 500, 1000, 2000, 4000, 8000], axis="y")
    ax.set_xlabel("Configured bandwidth (kbps)")
    ax.set_ylabel("Throughput (kbps)")
    ax.set_title("Measured throughput vs configured bandwidth", loc="left")
    ax.legend(fontsize=7, loc="upper left")
    style_axes(ax)
    fig.tight_layout()
    fig.savefig(FIG / "fig2_throughput_vs_bandwidth.png")
    plt.close(fig)

if len(main_ok) and "d0.5_tp" in main_ok:
    fig, axes = plt.subplots(1, 3, figsize=(11, 3.5), sharey=True)
    for ax, cond in zip(axes, CONDS):
        for m in METHODS:
            g = main_ok[(main_ok.condition == cond) & (main_ok.method == m)]
            ys = []
            for d in DEADLINES:
                vals = [gg[f"d{d}_tp"].sum() / max(1, gg[f"d{d}_tp"].sum() + gg[f"d{d}_fn"].sum()) for _, gg in g.groupby("run")]
                ys.append((np.mean(vals), np.std(vals, ddof=1) if len(vals) > 1 else 0))
            errbar_lines(ax, DEADLINES, ys, m)
        ax.set_xscale("log")
        log_ticks(ax, list(DEADLINES))
        ax.set_xlabel("Deadline after capture (s)")
        ax.set_title(f"{cond.capitalize()} network", loc="left")
        style_axes(ax)
    axes[0].set_ylabel("Recall@0.25 on data delivered by deadline")
    axes[2].legend(fontsize=7, loc="lower right")
    fig.tight_layout()
    fig.savefig(FIG / "fig3_recall_vs_deadline.png")
    plt.close(fig)

# recall vs transmitted bytes (content pass, constrained regime + full + sufficient fixed)
fig, ax = plt.subplots(figsize=(5.6, 4.0))
pts = []
for key, m in [("full", "full"), ("fixed@constrained", "fixed"), ("jpeg_lowq@constrained", "jpeg_lowq"),
               ("downscaled@constrained", "downscaled"), ("progressive@constrained", "progressive")]:
    recs = [r for r in cp if r["n_gt"] >= 1]
    vals = [r["methods"][key] for r in recs]
    tp = sum(v["tp@0.25"] for v in vals)
    fn = sum(v["fn@0.25"] for v in vals)
    xb = np.array([v["bytes"] / 1000 for v in vals])
    ax.errorbar(xb.mean(), tp / (tp + fn), xerr=xb.std(ddof=1), color=COLOR[m], marker=MARKER[m], markersize=8,
                markeredgecolor="white", markeredgewidth=1.5, capsize=3, elinewidth=1, linestyle="none", label=LABEL[m])
    pts.append((xb.mean(), tp / (tp + fn), LABEL[m]))
otp = sum(r["original"]["tp@0.25"] for r in cp if r["n_gt"] >= 1)
ofn = sum(r["original"]["fn@0.25"] for r in cp if r["n_gt"] >= 1)
ax.axhline(otp / (otp + ofn), color=TEXT2, linestyle=(0, (6, 4)), linewidth=1.5)
ax.annotate(f"uncompressed original: {otp / (otp + ofn):.4f}", xy=(0.98, otp / (otp + ofn)), xycoords=("axes fraction", "data"),
            xytext=(0, -11), textcoords="offset points", ha="right", color=TEXT2, fontsize=8)
ax.text(0.0, -0.17, "y axis does not start at zero", transform=ax.transAxes, color=TEXT2, fontsize=7.5)
ax.set_xlabel("Transmitted bytes per frame (KB, mean ± SD)")
ax.set_ylabel("Receiver recall@0.25 (pooled)")
ax.set_title(f"Recall vs transmitted bytes ({len([r for r in cp if r['n_gt'] >= 1])} frames)", loc="left")
ax.legend(fontsize=7.5, loc="lower right")
style_axes(ax)
fig.tight_layout()
fig.savefig(FIG / "fig4_recall_vs_bytes.png")
plt.close(fig)

if len(main_ok):
    fig, axes = plt.subplots(1, 3, figsize=(12, 3.9), sharex=False)
    parts = [("det_s", "Detection", "#257de0"), ("roi_sel_s", "ROI selection", "#f47230"), ("tiling_s", "Tiling", "#00b894"),
             ("encoding_s", "Encoding", "#f2a600"), ("sender_other_s", "Sender other", "#ee7fac"),
             ("transfer_s", "Transmission", "#008a17"), ("rx_post_s", "Receiver processing", "#6a4ce2")]
    bd = pd.DataFrame(brk)
    for ax, cond in zip(axes, CONDS):
        g = bd[bd.condition == cond].set_index("method").reindex(METHODS)
        left = np.zeros(len(g))
        y = np.arange(len(g))
        for k, name, col in parts:
            v = g[k].values * 1000
            ax.barh(y, v, left=left, height=0.55, color=col, edgecolor="white", linewidth=1.5, label=name)
            left += v
        for yi, tot in zip(y, left):
            ax.text(tot, yi, f" {tot:.0f}", va="center", fontsize=7.5, color=TEXT)
        ax.set_yticks(y)
        ax.set_yticklabels([LABEL[m] for m in METHODS] if cond == "good" else [""] * len(y))
        ax.invert_yaxis()
        ax.set_xlabel("Mean latency (ms)")
        ax.set_title(f"{cond.capitalize()} network", loc="left")
        ax.set_xlim(0, left.max() * 1.18)
        style_axes(ax)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=7, fontsize=7.5)
    fig.tight_layout(rect=(0, 0.08, 1, 1))
    fig.savefig(FIG / "fig5_latency_breakdown.png")
    plt.close(fig)

    # Fixed vs Adaptive vs Full: E2E and TTR per condition (grouped bars, error bars)
    fig, axes = plt.subplots(1, 2, figsize=(9.6, 3.6))
    for ax, metric, title in ((axes[0], "e2e_s", "End-to-end latency (s)"), (axes[1], "ttr_s", "Time-to-Recognition (s)")):
        x = np.arange(len(CONDS))
        w = 0.24
        for i, m in enumerate(("full", "fixed", "adaptive")):
            vals = [main_ok[(main_ok.condition == c) & (main_ok.method == m)][metric] for c in CONDS]
            mu, sg = np.array([mean(v) for v in vals]), np.array([sd(v) for v in vals])
            ax.bar(x + (i - 1) * w, mu, width=w - 0.02, color=COLOR[m], label=LABEL[m],
                   yerr=[np.minimum(sg, mu), sg], capsize=3, error_kw={"elinewidth": 1, "ecolor": TEXT2})
        ax.set_xticks(x)
        ax.set_xticklabels([f"{c.capitalize()}\n{PRESET_TXT}" for c, PRESET_TXT in
                            zip(CONDS, ["8000 kbps / 10 ms", "1500 kbps / 25 ms", "350 kbps / 40 ms / 2%"])], fontsize=8)
        ax.set_title(title, loc="left")
        style_axes(ax)
        ax.grid(axis="x", visible=False)
    axes[0].legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(FIG / "fig6_full_vs_fixed_vs_adaptive.png")
    plt.close(fig)

if len(abl_ok):
    fig, axes = plt.subplots(2, 4, figsize=(13, 6.2))
    blocks = [("A Feedback", ["feedback_on", "feedback_off"], ["on", "off"]),
              ("B Tile size", ["tile64", "tile128", "tile256"], ["64", "128", "256"]),
              ("C Downsampling", ["bgdiv_v2default", "bgdiv1", "bgdiv2", "bgdiv4", "bgdiv8"], ["v2", "×1", "×2", "×4", "×8"]),
              ("D ROI conf.", [f"roiconf{t}" for t in (0.05, 0.15, 0.25, 0.4, 0.5)], ["0.05", "0.15", "0.25", "0.40", "0.50"])]
    for col, (title, cfgs, ticks) in enumerate(blocks):
        for row, (metric, ylabel, scale) in enumerate((("app_bytes_tx", "Transmitted KB", 1e-3), ("e2e_s", "E2E latency (s)", 1))):
            ax = axes[row, col]
            meths = ["adaptive"] if title.startswith("A") else ["fixed", "adaptive"]
            x = np.arange(len(cfgs))
            w = 0.8 / len(meths)
            for i, m in enumerate(meths):
                vals = [abl_ok[(abl_ok.config == c) & (abl_ok.method == m)][metric] * scale for c in cfgs]
                ax.bar(x + (i - (len(meths) - 1) / 2) * w, [mean(v) for v in vals], width=w - 0.04, color=COLOR[m],
                       yerr=[sd(v) for v in vals], capsize=2, error_kw={"elinewidth": 1, "ecolor": TEXT2}, label=LABEL[m])
            ax.set_xticks(x)
            ax.set_xticklabels(ticks, fontsize=8)
            if row == 0:
                ax.set_title(title, loc="left")
            if col == 0:
                ax.set_ylabel(ylabel)
            style_axes(ax)
            ax.grid(axis="x", visible=False)
    axes[0, 1].legend(fontsize=7.5)
    fig.tight_layout()
    fig.savefig(FIG / "fig7_ablation.png")
    plt.close(fig)

if len(v1_ok):
    fig, ax = plt.subplots(figsize=(11, 4.0))
    labels, b_vals, c_vals, a_vals = [], [], [], []
    v1_frames = sorted(v1_ok.frame.unique())
    for cond in CONDS:
        for m in ("full", "fixed", "adaptive"):
            labels.append(f"{cond.capitalize()}\n{LABEL[m]}")
            b_vals.append(mean(v1_ok[(v1_ok.condition == cond) & (v1_ok.method == m)].e2e_s))
            c_vals.append(mean(main_ok[(main_ok.condition == cond) & (main_ok.method == m) & main_ok.frame.isin(v1_frames)].e2e_s))
            a_vals.append(mean(asrep[(asrep.condition == cond) & (asrep.method == m)].end_to_end_s) if len(asrep) else np.nan)
    x = np.arange(len(labels))
    ax.bar(x - 0.27, a_vals, width=0.25, color="#ee7fac", label="v1 as reported (in-process shaper)")
    ax.bar(x, b_vals, width=0.25, color="#f47230", label="v1, real TCP over emulated link")
    ax.bar(x + 0.27, c_vals, width=0.25, color="#257de0", label="v2 (optimised), same link")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=7.5)
    ax.set_ylabel("Mean end-to-end latency (s)")
    ax.set_title("Before vs after optimisation (same frames)", loc="left")
    ax.legend(fontsize=7.5)
    style_axes(ax)
    ax.grid(axis="x", visible=False)
    fig.tight_layout()
    fig.savefig(FIG / "fig8_before_after.png")
    plt.close(fig)

if len(tv_ok):
    fig, axes = plt.subplots(1, 2, figsize=(11.5, 3.8))
    profs = [p for p in ["step_down", "step_down_early", "fluctuating", "bursty_loss", "loss10"]
             if p in set(tv_ok.condition)]
    for ax, metric, title in ((axes[0], "e2e_s", "End-to-end latency (s)"), (axes[1], "ttr_s", "Time-to-Recognition (s)")):
        x = np.arange(len(profs))
        for i, m in enumerate(("full", "fixed", "adaptive")):
            vals = [tv_ok[(tv_ok.condition == p) & (tv_ok.method == m)][metric] for p in profs]
            mu, sg = np.array([mean(v) for v in vals]), np.array([sd(v) for v in vals])
            ax.bar(x + (i - 1) * 0.25, mu, width=0.23, color=COLOR[m], label=LABEL[m],
                   yerr=[np.minimum(sg, mu), sg], capsize=3, error_kw={"elinewidth": 1, "ecolor": TEXT2})
        ax.set_xticks(x)
        names = {"step_down": "step 4M→0.5M\n(at 1 s)", "step_down_early": "step 4M→0.3M\n(at 0.25 s)",
                 "fluctuating": "square\n2M/0.3M, 1% loss", "bursty_loss": "Gilbert-Elliott\nbursty loss", "loss10": "10% loss"}
        ax.set_xticklabels([names[p] for p in profs], fontsize=7.5)
        ax.set_title(title, loc="left")
        style_axes(ax)
        ax.grid(axis="x", visible=False)
    axes[0].legend(fontsize=8)
    fig.text(0.01, 0.01, "Mean ± 1 SD over 8 frames × 3 runs (lower bar clipped at zero; distributions are right-skewed).",
             color=TEXT2, fontsize=7.5)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(FIG / "fig9_time_varying.png")
    plt.close(fig)

# ------------------------------------------------------------------------------------------ paired tests
from scipy.stats import wilcoxon  # noqa: E402
prow = []
if len(main_ok):
    idx = {(r.condition, r.method, r.frame, r.run): r for r in main_ok.itertuples()}
    comps = [(m, "full") for m in METHODS if m != "full"] + [("fixed", "jpeg_lowq"), ("fixed", "progressive"),
                                                               ("fixed", "adaptive")]
    for cond in CONDS:
        for a_m, b_m in comps:
            for metric in ("e2e_s", "ttr_s"):
                pairs = []
                for (c, m, f, run), r in idx.items():
                    if c == cond and m == a_m and (cond, b_m, f, run) in idx:
                        va, vb = getattr(r, metric), getattr(idx[(cond, b_m, f, run)], metric)
                        if va == va and vb == vb and va is not None and vb is not None:
                            pairs.append((va, vb))
                if len(pairs) < 5:
                    continue
                a = np.array([p[0] for p in pairs])
                b = np.array([p[1] for p in pairs])
                p_val = wilcoxon(a, b).pvalue if np.any(a != b) else 1.0
                prow.append({"Network": cond, "Method A": LABEL[a_m], "vs Method B": LABEL[b_m],
                             "Metric": "E2E" if metric == "e2e_s" else "TTR", "Pairs": len(pairs),
                             "Mean A / mean B": f"{a.mean() / b.mean():.3f}",
                             "Median A−B (s)": f"{np.median(a - b):+.3f}",
                             "A faster in (% of pairs)": f"{100 * np.mean(a < b):.0f}",
                             "Wilcoxon p": f"{p_val:.1e}"})
    ptab = pd.DataFrame(prow)
    ptab.to_csv(AGG / "paired_tests.csv", index=False)
    (TAB / "paired_tests.md").write_text(ptab.to_markdown(index=False) + "\n")

# ------------------------------------------------------------------------------------------ inventory
inv = []
for name, plan in (("main", "20 frames × 5 runs × 3 presets × 6 methods"), ("v1", "8 frames × 3 runs × 3 presets × 3 methods"),
                   ("sweep", "8 frames × 3 runs × 7 rates × 3 methods"), ("timevar", "8 frames × 3 runs × 5 profiles × 3 methods"),
                   ("ablation", "8 frames × 3 runs × 28 configuration/method pairs")):
    df = load(name)
    if len(df):
        inv.append({"Phase": name, "Design": plan, "Trials recorded": len(df), "Succeeded": int((df.status == "ok").sum()),
                    "Failed": int((df.status != "ok").sum()), "Distinct frames": df.frame.nunique(),
                    "Runs": df.run.nunique()})
if asrep_p.exists():
    inv.append({"Phase": "v1_as_reported", "Design": "8 frames × 1 run × 3 presets × 3 methods (in-process v1 shaper)",
                "Trials recorded": len(asrep), "Succeeded": len(asrep), "Failed": 0, "Distinct frames": asrep.frame.nunique(),
                "Runs": 1})
inv.append({"Phase": "content_pass", "Design": "every VisDrone2019-DET-val frame, deterministic methods, 1 run",
            "Trials recorded": len(cp), "Succeeded": len(cp), "Failed": 0, "Distinct frames": len(cp), "Runs": 1})
invt = pd.DataFrame(inv)
invt.to_csv(AGG / "run_inventory.csv", index=False)
(TAB / "run_inventory.md").write_text(invt.to_markdown(index=False) + "\n")
bm = bud.groupby("method").rel_diff_pct.agg(lambda x: x.abs().mean())
(TAB / "budget_match.txt").write_text(", ".join(f"{LABEL[m]} {v:.2f}%" for m, v in bm.items()))

(AGG / "summary.json").write_text(json.dumps(summary, indent=1, default=str))
print("analysis complete")
