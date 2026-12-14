#!/usr/bin/env python3
"""Real-time experiments: real kernel TCP between two network namespaces over tools/netemu.py.

Phases (each resumable; rows are appended to <out>/<phase>.jsonl, traces to <out>/traces/<phase>.jsonl.gz):
  main       presets good/moderate/poor x 6 methods x frames x runs  (+ deadline replay)
  sweep      7 bandwidths x {full, fixed, adaptive}
  timevar    time-varying / lossy profiles x {full, fixed, adaptive}
  ablation   feedback, tile size, downsampling factor, ROI confidence threshold
  v1         unmodified protocol v1 over the same emulated link (before optimisation)
Requires root (network namespaces + TUN).  Example:
  python tools/experiment_runner.py --phase main --frames results/frames.json --out results/rt --runs 5
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import select
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from expcommon import (OP_THRESHOLD, REC_THRESHOLD, dumps, load_frame, prf, psnr_ssim, recognised,  # noqa: E402
                       roi_psnr, visdrone_gt)
from netemu import control  # noqa: E402

CTRL = "/run/netemu.sock"
DEADLINES = (0.5, 1.0, 2.0, 5.0)
PRESETS = {  # identical to the web UI presets that produced the reported tables
    "good": {"rate_kbps": 8000, "delay_ms": 10, "loss_pct": 0.0},
    "moderate": {"rate_kbps": 1500, "delay_ms": 25, "loss_pct": 0.0},
    "poor": {"rate_kbps": 350, "delay_ms": 40, "loss_pct": 2.0},
}
SWEEP_RATES = (100, 250, 500, 1000, 2000, 4000, 8000)
TIMEVAR = {
    "step_down": {"rate_kbps": 4000, "delay_ms": 25, "loss_pct": 0.0,
                  "schedule": [[0, 4000], [1.0, 500], [4.0, 2000]]},
    "fluctuating": {"rate_kbps": 2000, "delay_ms": 30, "jitter_ms": 10, "loss_pct": 1.0,
                    "schedule": [[0, 2000], [0.5, 300]], "period_s": 1.0},
    "bursty_loss": {"rate_kbps": 1000, "delay_ms": 40, "jitter_ms": 15,
                    "ge": {"p_gb": 0.02, "p_bg": 0.25, "loss_bad_pct": 30, "loss_good_pct": 0}},
    "loss10": {"rate_kbps": 1500, "delay_ms": 25, "loss_pct": 10.0},
    # added after the first time-varying run: the 1 s step above lands after most transfers have finished,
    # so this profile drops the rate *during* the transfer (sender still believes 4 Mbps)
    "step_down_early": {"rate_kbps": 4000, "delay_ms": 25, "loss_pct": 0.0,
                        "schedule": [[0, 4000], [0.25, 300]]},
}
BASE_CFG = dict(strategy="adaptive", completion="all", tile_width=128, tile_height=128, preview_edge=384,
                quality=84, confidence=.15, recognition=REC_THRESHOLD, detail_budget_s=.35, classes=["person"])
ALL_METHODS = ("full", "fixed", "adaptive", "jpeg_lowq", "downscaled", "progressive")


def queue_bytes(rate_kbps: float) -> int:
    return int(max(16_000, rate_kbps * 125 * 0.3))   # droptail: max(16 kB, 300 ms of the link rate)


def link_spec(net: dict) -> dict:
    spec = {k: v for k, v in net.items() if k in ("rate_kbps", "delay_ms", "jitter_ms", "loss_pct", "schedule",
                                                  "period_s", "ge", "delay_schedule", "loss_schedule")}
    peak = max([net["rate_kbps"]] + [r for _, r in net.get("schedule", [])])
    spec["queue_bytes"] = queue_bytes(peak)
    return spec


class TrialError(Exception):
    pass


class Endpoint:
    def __init__(self, role: str, ns: str, cpu: int, impl: str, project: str, logdir: Path):
        cmd = ["ip", "netns", "exec", ns, "taskset", "-c", str(cpu), sys.executable, str(HERE / "worker.py"),
               "--role", role, "--impl", impl, "--project", project]
        self.err = open(logdir / f"worker_{role}_{impl}.log", "a")
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err, text=True,
                                  bufsize=1)
        self.role = role
        self.expect("ready", 180)

    def send(self, obj):
        self.p.stdin.write(json.dumps(obj) + "\n")
        self.p.stdin.flush()

    def recv(self, timeout: float) -> dict:
        r, _, _ = select.select([self.p.stdout], [], [], timeout)
        if not r:
            raise TrialError(f"{self.role} timed out after {timeout}s")
        line = self.p.stdout.readline()
        if not line:
            raise TrialError(f"{self.role} worker exited")
        return json.loads(line)

    def expect(self, event: str, timeout: float) -> dict:
        msg = self.recv(timeout)
        if msg.get("event") == "error":
            raise TrialError(f"{self.role}: {msg['error']}\n{msg.get('trace', '')}")
        if msg.get("event") != event:
            raise TrialError(f"{self.role}: expected {event}, got {msg.get('event')}")
        return msg

    def close(self):
        try:
            self.send({"cmd": "quit"})
            self.p.wait(timeout=10)
        except Exception:
            self.p.kill()


class Lab:
    def __init__(self, impl: str, project: str, out: Path, ssai: int = 1):
        self.out = out
        self.impl = impl
        subprocess.run([str(HERE / "netns_setup.sh"), "up", str(ssai)], check=True)
        self.emu = subprocess.Popen([sys.executable, str(HERE / "netemu.py"), "--cpu", "0"],
                                    stdout=open(out / "netemu.log", "a"), stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                control(CTRL, {"cmd": "ping"})
                break
            except OSError:
                time.sleep(0.05)
        self.sender = Endpoint("sender", "aps", 0, impl, project, out)
        self.receiver = Endpoint("receiver", "apr", 1, impl, project, out)
        self.port = 20000

    def close(self):
        self.sender.close()
        self.receiver.close()
        self.emu.terminate()
        self.emu.wait(timeout=10)

    def next_port(self) -> int:
        self.port += 1
        if self.port > 60000:
            self.port = 20001
        return self.port

    def configure(self, net: dict, seed: int):
        spec = link_spec(net)
        r = control(CTRL, {"cmd": "configure", "fwd": spec, "rev": spec, "seed": seed})
        if not r.get("ok"):
            raise TrialError(f"emulator configure failed: {r}")

    def run(self, spec: dict, frame: dict) -> tuple[dict, dict]:
        net = spec["net"]
        self.configure(net, spec["seed"])
        port = self.next_port()
        common = {"cmd": "trial", "host": "10.77.0.1", "port": port}
        cfg = {**BASE_CFG, **spec.get("cfg", {}), "strategy": "fixed" if spec["method"] == "fixed" else "adaptive"}
        if self.impl == "v1":
            cfg["strategy"] = spec["method"]
            cfg["classes"] = list(cfg["classes"])
            v1net = {"mode": "application", "kbps": net["rate_kbps"], "delay_ms": net["delay_ms"],
                     "loss_pct": net.get("loss_pct", 0.0), "jitter_ms": 0.0, "seed": spec["seed"]}
            self.sender.send({**common, "image": frame["image"], "max_edge": 1024, "cfg": cfg, "name": frame["frame"],
                              "v1_network": v1net, "bypass_v1_shaping": True})
        else:
            self.sender.send({**common, "image": frame["image"], "max_edge": 1024, "method": spec["method"], "cfg": cfg,
                              "link_kbps": net["rate_kbps"], "name": frame["frame"], "baseline": spec.get("baseline"),
                              "options": spec.get("options", {})})
        self.sender.expect("listening", 120)
        self.receiver.send({**common, "progressive_analysis": True, "bypass_v1_shaping": True})
        timeout = 600
        s = self.sender.expect("result", timeout)
        r = self.receiver.expect("result", timeout)
        stats = control(CTRL, {"cmd": "stats"})
        replay = None
        if self.impl == "v2" and spec.get("replay"):
            self.receiver.send({"cmd": "replay", "t0": s["t"]["t0"], "deadlines": list(DEADLINES)})
            replay = self.receiver.expect("replay", 300)["results"]
        canvas_path = f"/dev/shm/aeropriority_canvas_{os.getpid()}.bmp"
        self.receiver.send({"cmd": "save_canvas", "path": canvas_path})
        self.receiver.expect("saved", 60)
        from PIL import Image
        with Image.open(canvas_path) as im:
            canvas = im.convert("RGB").copy()
        return (self._row_v2(spec, frame, s, r, stats, replay, canvas) if self.impl == "v2"
                else self._row_v1(spec, frame, s, r, stats, canvas))

    # ------------------------------------------------------------------ metrics
    def _common(self, spec, frame, canvas, final_dets):
        img = load_frame(frame["image"], 1024)
        gt, ignore = visdrone_gt(frame["annotation"], frame["scale"])
        gt_boxes = [g["box"] for g in gt]
        p, ss = psnr_ssim(img, canvas)
        row = {"phase": spec["phase"], "impl": self.impl, "frame": frame["frame"], "method": spec["method"],
               "condition": spec["condition"], "config": spec.get("config", "default"), "run": spec["run"],
               "seed": spec["seed"], "rate_kbps": spec["net"]["rate_kbps"], "delay_ms": spec["net"]["delay_ms"],
               "loss_pct": spec["net"].get("loss_pct", 0.0), "n_gt": len(gt_boxes), "psnr": p, "ssim": ss,
               "roi_psnr": roi_psnr(img, canvas, gt_boxes), "recognised_final": recognised(final_dets, gt_boxes, ignore)}
        for thr in (0.15, OP_THRESHOLD, REC_THRESHOLD):
            tp, fp, fn = prf(final_dets, gt_boxes, ignore, thr)
            row[f"tp@{thr}"], row[f"fp@{thr}"], row[f"fn@{thr}"] = tp, fp, fn
        return row, gt_boxes, ignore

    def _row_v2(self, spec, frame, s, r, stats, replay, canvas):
        T, R = s["t"], r["t"]
        t0 = T["t0"]
        row, gt_boxes, ignore = self._common(spec, frame, canvas, r["final_dets"])
        st = s["stats"]
        f, b = stats["forward"], stats["reverse"]

        def dur(a, z):
            return (T[z] - T[a]) if a in T and z in T else 0.0
        e2e = R["final_end"] - t0
        transfer = R["last_data_rx"] - T["tx_start"]
        ttr = None
        first_det = None
        for c in sorted(r["checkpoints"], key=lambda c: c["t_end"]):
            if first_det is None and any(d[4] >= REC_THRESHOLD for d in c["dets"]):
                first_det = c["t_end"] - t0
            if ttr is None and recognised(c["dets"], gt_boxes, ignore):
                ttr = c["t_end"] - t0
        prog = [c for c in r["checkpoints"] if c["stage"] != "final"]
        roi_ids = set(r["roi_tiles"])
        roi_frames = [fr for fr in r["frames"] if fr[0] == "TILE" and fr[1] in roi_ids and fr[6] == 1]
        roi_total = sum(fr[3] - fr[2] for fr in roi_frames)
        img_frames = [fr for fr in r["frames"] if fr[0] == "IMAGE"]
        fb_t = [x[0] - t0 for x in s["feedback"]]
        row.update({
            "e2e_s": e2e, "ttr_s": ttr, "first_det_s": first_det,
            "det_s": dur("det_start", "det_end"), "roi_sel_s": dur("roi_start", "roi_end"),
            "tiling_s": dur("tile_start", "tile_end"), "encoding_s": dur("enc_start", "enc_end"),
            "sender_proc_s": T["tx_start"] - t0, "transfer_s": transfer,
            "feedback_wait_s": 0.0,  # v2 never blocks on feedback / ACKs (asynchronous)
            "rx_post_s": R["final_end"] - R["last_data_rx"], "rx_final_det_s": R["final_end"] - R["final_start"],
            "rx_final_wait_s": R["final_start"] - R["final_wait_start"],
            "rx_decode_s": r["decode_s"], "rx_reconstruct_s": r["reconstruct_s"],
            "rx_progressive_inferences": len(prog),
            "rx_progressive_infer_s": sum(c["t_end"] - c["t_start"] for c in prog),
            "first_data_rx_s": (min((fr[4] for fr in r["frames"] if fr[0] in ("PREVIEW", "TILE", "IMAGE")),
                                    default=R["last_data_rx"]) - t0),
            "feedback_msgs": len(s["feedback"]), "feedback_first_s": min(fb_t) if fb_t else None,
            "app_bytes_tx": st["app_bytes_sent"], "app_bytes_rx": r["app_bytes_received"],
            "preview_bytes": st.get("preview_bytes"), "tiles_sent": st.get("tiles_sent"),
            "roi_tiles": st.get("roi_tiles"), "total_tiles": st.get("total_tiles"),
            "tiles_skipped": st.get("tiles_skipped_preview_covered"), "frames_sent": st.get("frames_sent"),
            "capacity_ratio": st.get("capacity_ratio_initial"), "encode_cpu_total_s": st.get("encode_cpu_total_s"),
            "n_hints": len(st.get("hints") or []),
            "tcp_bytes_sent": s["tcp"]["bytes_sent"], "tcp_bytes_retrans": s["tcp"]["bytes_retrans"],
            "tcp_retrans_segs": s["tcp"]["total_retrans"], "tcp_rx_side_retrans_segs": r["tcp"]["total_retrans"],
            "tcp_min_rtt_ms": s["tcp"]["min_rtt_us"] / 1000, "tcp_srtt_ms": s["tcp"]["rtt_us"] / 1000,
            "tcp_snd_cwnd": s["tcp"]["snd_cwnd"],
            "wire_bytes_fwd": f["bytes_in"], "wire_bytes_rev": b["bytes_in"],
            "emu_loss_drops_fwd": f["drop_loss_pkts"], "emu_queue_drops_fwd": f["drop_queue_pkts"],
            "emu_loss_drops_rev": b["drop_loss_pkts"], "emu_retrans_pkts_fwd": f["tcp_retrans_pkts"],
            "emu_retrans_bytes_fwd": f["tcp_retrans_bytes"],
            "eff_tput_kbps": st["app_bytes_sent"] * 8 / 1000 / transfer if transfer > 0 else None,
            "session_tput_kbps": st["app_bytes_sent"] * 8 / 1000 / e2e,
            "wire_tput_kbps": f["bytes_in"] * 8 / 1000 / transfer if transfer > 0 else None,
            "app_delivery_complete": r["app_bytes_received"] == st["app_bytes_sent"],
        })
        if replay is not None:
            for rp in replay:
                d = rp["deadline"]
                cutoff = t0 + d
                tp, fp, fn = prf(rp["dets"], gt_boxes, ignore, OP_THRESHOLD) if rp["has_image"] else (0, 0, len(gt_boxes))
                if roi_frames:
                    delivered = sum(fr[3] - fr[2] for fr in roi_frames if fr[4] <= cutoff)
                    roi_pct = 100.0 * delivered / roi_total if roi_total else None
                    roi_rx = sum(1 for fr in roi_frames if fr[4] <= cutoff)
                elif img_frames:
                    fr = img_frames[0]
                    roi_rx = None
                    roi_pct = 100.0 if fr[4] <= cutoff else 100.0 * min(1.0, max(0, rp["stream_bytes"] - fr[2]) / (fr[3] - fr[2]))
                else:
                    roi_pct, roi_rx = None, 0
                row.update({f"d{d}_has_image": rp["has_image"], f"d{d}_tp": tp, f"d{d}_fp": fp, f"d{d}_fn": fn,
                            f"d{d}_recall": tp / (tp + fn) if (tp + fn) else None,
                            f"d{d}_recognised_data": recognised(rp["dets"], gt_boxes, ignore) if rp["has_image"] else False,
                            f"d{d}_roi_delivery_pct": roi_pct, f"d{d}_roi_tiles_rx": roi_rx,
                            f"d{d}_complete": R["last_data_rx"] <= cutoff,
                            f"d{d}_e2e_met": e2e <= d, f"d{d}_ttr_met": (ttr is not None and ttr <= d),
                            f"d{d}_dets": rp["dets"]})
        detail = {"key": key_of(spec), "t0": t0, "sender_t": {k: v - t0 for k, v in T.items()},
                  "receiver_t": {k: v - t0 for k, v in R.items()},
                  "frames": [[fr[0], fr[1], fr[3] - fr[2], round(fr[4] - t0, 6), fr[5], fr[6]] for fr in r["frames"]],
                  "send_log": [[fr[0], fr[1], fr[2], round(fr[3] - t0, 6), round(fr[4] - t0, 6)] for fr in s["frames"]],
                  "checkpoints": [{"stage": c["stage"], "t_start": c["t_start"] - t0, "t_end": c["t_end"] - t0,
                                   "tiles_hq": c.get("tiles_hq"), "dets": c["dets"]} for c in r["checkpoints"]],
                  "feedback": [[x[0] - t0, x[1], x[2], x[3]] for x in s["feedback"]],
                  "final_dets": r["final_dets"], "emulator": stats, "tcp_sender": s["tcp"], "tcp_receiver": r["tcp"]}
        return row, detail

    def _row_v1(self, spec, frame, s, r, stats, canvas):
        row, gt_boxes, ignore = self._common(spec, frame, canvas, r["final_dets"])
        sm, rep = s["summary"], r["report"]
        prep = sm.get("tile_grid_s", 0) + sm.get("sender_inference_s", 0) + sm.get("pre_encoding_s", 0)
        final_cp = [c for c in r["checkpoints"] if c["stage"] == "final"]
        ttr = None
        for c in sorted(r["checkpoints"], key=lambda c: c["seconds"]):
            if recognised(c["dets"], gt_boxes, ignore):
                ttr = prep + c["seconds"]
                break
        f = stats["forward"]
        row.update({
            "e2e_s": sm["end_to_end_s"],                         # v1 definition (prep + READY..DONE_ACK)
            "e2e_result_s": prep + final_cp[-1]["seconds"] if final_cp else None,   # until final detection
            "elapsed_s": sm["elapsed_s"], "ttr_s": ttr, "v1_prep_s": prep,
            "det_s": sm.get("sender_inference_s", 0), "tiling_s": sm.get("tile_grid_s", 0),
            "encoding_s": sm.get("pre_encoding_s", 0) + sm.get("live_encoding_s", 0),
            "roi_sel_s": sm.get("scheduler_s", 0), "rx_infer_total_s": rep.get("receiver_inference_s"),
            "rx_decode_s": rep.get("receiver_decoding_s"), "rx_reconstruct_s": rep.get("reconstruction_s"),
            "app_bytes_tx": sm["bytes_sent"], "v1_mean_tx_kbps": sm["mean_tx_kbps"],
            "tiles_sent": sm.get("acknowledged_count"), "rx_checkpoints": len(r["checkpoints"]),
            "wire_bytes_fwd": f["bytes_in"], "wire_bytes_rev": stats["reverse"]["bytes_in"],
            "emu_loss_drops_fwd": f["drop_loss_pkts"], "emu_retrans_pkts_fwd": f["tcp_retrans_pkts"],
            "session_tput_kbps": sm["bytes_sent"] * 8 / 1000 / sm["elapsed_s"],
            "feedback_wait_s": s.get("v1_wait_s"), "v1_receives": s.get("v1_receives"),
        })
        detail = {"key": key_of(spec), "summary": {k: v for k, v in sm.items() if k not in ("tile_order",)},
                  "report": rep, "checkpoints": r["checkpoints"], "emulator": stats}
        return row, detail


def key_of(spec) -> str:
    return "|".join(str(spec.get(k)) for k in ("phase", "impl", "condition", "config", "method", "frame", "run"))


# ---------------------------------------------------------------------- phase definitions
def baseline_params(frame: dict, method: str, condition_regime: str, cache: dict):
    key = (frame["frame"], method, condition_regime)
    if key not in cache:
        if condition_regime == "constrained":
            cache[key] = frame["baselines_constrained"][method]
        else:
            from content_pass import match_budget
            img = load_frame(frame["image"], 1024)
            cache[key] = match_budget(img, method, frame["fixed_bytes_sufficient"])
    return cache[key]


def build_specs(phase: str, frames: list[dict], runs: int, methods=None) -> list[dict]:
    specs = []
    seed0 = 1729
    if phase == "main":
        for cond, net in PRESETS.items():
            for fr in frames:
                for run in range(runs):
                    for m in (methods or ALL_METHODS):
                        specs.append({"phase": phase, "condition": cond, "net": net, "method": m, "frame": fr["frame"],
                                      "run": run, "seed": seed0 + run, "replay": True,
                                      "regime": "sufficient" if cond == "good" else "constrained"})
    elif phase == "sweep":
        for rate in SWEEP_RATES:
            net = {"rate_kbps": rate, "delay_ms": 25, "loss_pct": 0.0}
            for fr in frames:
                for run in range(runs):
                    for m in (methods or ("full", "fixed", "adaptive")):
                        specs.append({"phase": phase, "condition": f"{rate}kbps", "net": net, "method": m,
                                      "frame": fr["frame"], "run": run, "seed": seed0 + run})
    elif phase == "timevar":
        for cond, net in TIMEVAR.items():
            for fr in frames:
                for run in range(runs):
                    for m in (methods or ("full", "fixed", "adaptive")):
                        specs.append({"phase": phase, "condition": cond, "net": net, "method": m, "frame": fr["frame"],
                                      "run": run, "seed": seed0 + run})
    elif phase == "ablation":
        net = PRESETS["moderate"]
        configs = [("feedback_on", "adaptive", {}, {}), ("feedback_off", "adaptive", {"feedback": False}, {})]
        for m in ("fixed", "adaptive"):
            for ts in (64, 128, 256):
                configs.append((f"tile{ts}", m, {}, {"tile_width": ts, "tile_height": ts}))
            configs.append(("bgdiv_v2default", m, {}, {}))
            for div in (1, 2, 4, 8):
                configs.append((f"bgdiv{div}", m, {"bg_div": div, "skip_redundant_background": False,
                                                   "bg_quality": 32}, {}))
            for th in (0.05, 0.15, 0.25, 0.40, 0.50):
                configs.append((f"roiconf{th}", m, {"roi_confidence": th}, {}))
        for name, m, opts, cfg in configs:
            for fr in frames:
                for run in range(runs):
                    specs.append({"phase": phase, "condition": "moderate", "net": net, "method": m, "config": name,
                                  "options": opts, "cfg": cfg, "frame": fr["frame"], "run": run, "seed": seed0 + run})
    elif phase == "v1":
        for cond, net in PRESETS.items():
            for fr in frames:
                for run in range(runs):
                    for m in ("full", "fixed", "adaptive"):
                        specs.append({"phase": phase, "condition": cond, "net": net, "method": m, "frame": fr["frame"],
                                      "run": run, "seed": seed0 + run})
    return specs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", required=True, choices=["main", "sweep", "timevar", "ablation", "v1"])
    ap.add_argument("--frames", required=True, help="frames.json produced by select_frames.py")
    ap.add_argument("--nframes", type=int, default=20)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--out", required=True)
    ap.add_argument("--project", default=str(HERE.parent))
    ap.add_argument("--v1-project", default=None)
    ap.add_argument("--methods", default=None)
    args = ap.parse_args()
    out = Path(args.out)
    (out / "traces").mkdir(parents=True, exist_ok=True)
    frames = json.loads(Path(args.frames).read_text())["frames"][:args.nframes]
    by_id = {f["frame"]: f for f in frames}
    impl = "v1" if args.phase == "v1" else "v2"
    project = args.v1_project if impl == "v1" else args.project
    specs = build_specs(args.phase, frames, args.runs, args.methods.split(",") if args.methods else None)
    rows_path = out / f"{args.phase}.jsonl"
    done = set()
    if rows_path.exists():
        for line in open(rows_path):
            rec = json.loads(line)
            done.add(rec["key"])
    todo = [s for s in specs if key_of(s) not in done]
    print(f"{args.phase}: {len(specs)} trials, {len(todo)} to run", flush=True)
    lab = Lab(impl, project, out)
    cache: dict = {}
    t_start = time.time()
    try:
        with open(rows_path, "a") as fh, gzip.open(out / "traces" / f"{args.phase}.jsonl.gz", "at") as tr:
            for i, spec in enumerate(todo):
                frame = by_id[spec["frame"]]
                if spec["method"] in ("jpeg_lowq", "downscaled", "progressive"):
                    spec["baseline"] = baseline_params(frame, spec["method"], spec["regime"], cache)
                try:
                    row, detail = lab.run(spec, frame)
                    row["key"] = key_of(spec)
                    row["status"] = "ok"
                    if spec.get("baseline"):
                        row["baseline_quality"] = spec["baseline"]["quality"]
                        row["baseline_scale"] = spec["baseline"]["scale"]
                    fh.write(dumps(row) + "\n")
                    tr.write(dumps(detail) + "\n")
                except Exception as exc:   # record failures explicitly -- never skip silently
                    fail = {"key": key_of(spec), "status": "failed", "phase": spec["phase"], "impl": impl,
                            "frame": spec["frame"], "method": spec["method"], "condition": spec["condition"],
                            "config": spec.get("config", "default"), "run": spec["run"], "error": str(exc)[:2000]}
                    fh.write(dumps(fail) + "\n")
                    print(f"FAILED {key_of(spec)}: {exc}", flush=True)
                    lab.close()
                    time.sleep(1)
                    lab = Lab(impl, project, out)
                fh.flush()
                if (i + 1) % 25 == 0:
                    el = time.time() - t_start
                    print(f"  {i + 1}/{len(todo)}  {el / 60:.1f} min elapsed, eta {el / (i + 1) * (len(todo) - i - 1) / 60:.1f} min",
                          flush=True)
    finally:
        lab.close()


if __name__ == "__main__":
    main()
