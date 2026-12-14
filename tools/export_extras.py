#!/usr/bin/env python3
"""Export convenience CSVs (per-trial latency breakdown, deadline metrics) and the network profile
definitions.  Usage: python export_extras.py <results_dir> <final_submission_dir>"""
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from experiment_runner import DEADLINES, PRESETS, SWEEP_RATES, TIMEVAR, queue_bytes  # noqa: E402

R, F = Path(sys.argv[1]), Path(sys.argv[2])
E = F / "experiments"
profiles = {"presets": PRESETS, "sweep": {"rates_kbps": list(SWEEP_RATES), "delay_ms": 25, "loss_pct": 0},
            "time_varying": TIMEVAR,
            "queue_rule": "droptail queue_bytes = max(16000, rate_kbps*125*0.3) (peak rate for schedules)",
            "examples_queue_bytes": {r: queue_bytes(r) for r in SWEEP_RATES},
            "loss": "applied independently in both directions; Bernoulli unless 'ge' (Gilbert-Elliott) is given",
            "tcp": "Linux CUBIC, SACK, timestamps, initcwnd 10, tcp_slow_start_after_idle=1"}
(E / "network_traces" / "network_profiles.json").write_text(json.dumps(profiles, indent=1))


def load(name):
    p = R / "rt" / f"{name}.jsonl"
    return pd.DataFrame([json.loads(l) for l in open(p)]) if p.exists() else pd.DataFrame()


main = load("main")
if len(main):
    ok = main[main.status == "ok"].copy()
    ok["sender_other_s"] = ok.sender_proc_s - ok[["det_s", "roi_sel_s", "tiling_s", "encoding_s"]].sum(axis=1)
    cols = ["phase", "condition", "method", "frame", "run", "e2e_s", "det_s", "roi_sel_s", "tiling_s", "encoding_s",
            "sender_other_s", "sender_proc_s", "transfer_s", "feedback_wait_s", "rx_post_s", "rx_final_wait_s",
            "rx_final_det_s", "rx_decode_s", "rx_reconstruct_s", "rx_progressive_inferences", "rx_progressive_infer_s",
            "first_data_rx_s", "ttr_s", "first_det_s", "feedback_msgs", "feedback_first_s"]
    ok[cols].to_csv(E / "latency_breakdown" / "per_trial_latency_breakdown_v2.csv", index=False)
    dcols = ["condition", "method", "frame", "run", "e2e_s", "ttr_s", "n_gt"]
    for d in DEADLINES:
        dcols += [c for c in ok.columns if c.startswith(f"d{d}_") and not c.endswith("_dets")]
    ok[dcols].to_csv(E / "deadline_tests" / "per_trial_deadline_metrics.csv", index=False)
    flat = ok[[c for c in ok.columns if not c.endswith("_dets")]]
    flat.to_csv(E / "raw_results" / "main_trials.csv", index=False)
v1 = load("v1")
if len(v1):
    v1.to_csv(E / "latency_breakdown" / "per_trial_v1_over_emulator.csv", index=False)
for name, sub in (("sweep", "bandwidth_sweep"), ("ablation", "ablation_studies"), ("timevar", "raw_results")):
    df = load(name)
    if len(df):
        df.to_csv(E / sub / f"{name}_trials.csv", index=False)
print("extras exported")
