from __future__ import annotations

import argparse
import json
import logging
import signal
from pathlib import Path
from threading import Event

from .core import STRATEGIES, TransferConfig, canonical, open_image
from .datasets import MODALITIES, SOURCES, Sample, scan
from .detection import DEFAULT_MODEL, fetch_model, get_detector
from .evaluation import evaluate
from .protocol import Cancelled, Network
from .transport import Prepared, netem_status, receive_from, sender_socket, serve_once


def transfer_options(p):
    p.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    p.add_argument("--tile", type=int, nargs=2, metavar=("WIDTH", "HEIGHT"), default=(128, 128))
    p.add_argument("--preview-edge", type=int, default=384)
    p.add_argument("--quality", type=int, default=84)
    p.add_argument("--confidence", type=float, default=.15)
    p.add_argument("--recognition", type=float, default=.50)
    p.add_argument("--classes", default=None, help="Comma-separated class names")
    p.add_argument("--weights", nargs=5, type=float, default=TransferConfig.weights)
    p.add_argument("--completion", choices=["all", "budget", "recognized", "roi", "bandwidth"], default="all")
    p.add_argument("--detail-budget-s", type=float, default=TransferConfig.detail_budget_s,
                   help="Seconds of link capacity available for preview and detail in bandwidth mode")
    p.add_argument("--tile-budget", type=int, default=24)
    p.add_argument("--max-batch", type=int, default=8)
    p.add_argument("--analysis-every", type=int, default=8)
    p.add_argument("--ack-timeout", type=float, default=2)
    p.add_argument("--ack-retries", type=int, default=2)
    p.add_argument("--network", choices=["application", "direct", "netem"], default="application")
    p.add_argument("--kbps", type=float, default=1500)
    p.add_argument("--delay", type=float, default=25)
    p.add_argument("--jitter", type=float, default=0)
    p.add_argument("--loss", type=float, default=0)
    p.add_argument("--seed", type=int, default=1729)
    p.add_argument("--interface", default="lo")
    p.add_argument("--rate-change", action="append", nargs=2, type=float, default=[], metavar=("SECONDS", "KBPS"))


def transfer_settings(args):
    classes = args.classes or ("person,boat" if getattr(args, "dataset", None) == "afo" else "person")
    config = TransferConfig(strategy=getattr(args, "strategy", "adaptive"), tile_width=args.tile[0],
                            tile_height=args.tile[1], preview_edge=args.preview_edge, quality=args.quality,
                            confidence=args.confidence, recognition=args.recognition,
                            classes=tuple(canonical(s) for s in classes.split(",") if s.strip()),
                            weights=tuple(args.weights), completion=args.completion, tile_budget=args.tile_budget,
                            max_batch=args.max_batch, analysis_every=args.analysis_every,
                            ack_timeout=args.ack_timeout, ack_retries=args.ack_retries,
                            detail_budget_s=args.detail_budget_s)
    network = Network(args.network, args.kbps, args.delay, args.jitter, args.loss,
                      args.seed, args.interface, tuple(tuple(pair) for pair in args.rate_change))
    return config, network


def events(message=None, **_):
    if message:
        logging.info("%s", message)


def main():
    parser = argparse.ArgumentParser(prog="aeropriority")
    sub = parser.add_subparsers(dest="command", required=True)
    model_tool = sub.add_parser("model", help="Download the pinned CPU YOLOv8n export")
    model_tool.add_argument("--output", type=Path, default=DEFAULT_MODEL)
    dashboard = sub.add_parser("dashboard", help="Start the local web application")
    dashboard.add_argument("--data", type=Path, default=Path("data"))
    dashboard.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    dashboard.add_argument("--runs", type=Path, default=Path("runs"))
    dashboard.add_argument("--web-port", type=int, default=8000)
    dashboard.add_argument("--role", choices=["sender", "receiver", "both"], default="both")
    sender = sub.add_parser("send", help="Listen as the drone sender")
    sender.add_argument("image", type=Path)
    sender.add_argument("--host", default="127.0.0.1")
    sender.add_argument("--port", type=int, default=8765)
    sender.add_argument("--strategy", choices=STRATEGIES, default="adaptive")
    transfer_options(sender)
    sender.set_defaults(completion="bandwidth")
    receiver = sub.add_parser("receive", help="Connect to the drone sender")
    receiver.add_argument("--host", default="127.0.0.1")
    receiver.add_argument("--port", type=int, default=8765)
    receiver.add_argument("--connect-timeout", type=float, default=20)
    receiver.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    receiver.add_argument("--output", type=Path, default=Path("runs/reconstruction.png"))
    datasets = sub.add_parser("datasets", help="Check local dataset paths and labels")
    datasets.add_argument("--data", type=Path, default=Path("data"))
    datasets.add_argument("--dataset", choices=SOURCES)
    datasets.add_argument("--root", type=Path)
    datasets.add_argument("--limit", type=int, default=12)
    datasets.add_argument("--all", action="store_true", help="Scan all records and report missing paths")
    experiments = sub.add_parser("experiment", help="Benchmark all three strategies over loopback TCP")
    experiments.add_argument("images", nargs="*", type=Path)
    experiments.add_argument("--dataset", choices=SOURCES, default="nomad")
    experiments.add_argument("--root", type=Path)
    experiments.add_argument("--modality")
    experiments.add_argument("--split", choices=["all", "train", "validation", "test"], default="all")
    experiments.add_argument("--limit", type=int, default=3)
    experiments.add_argument("--repeats", type=int, default=1)
    experiments.add_argument("--runs", type=Path, default=Path("runs"))
    transfer_options(experiments)
    netem = sub.add_parser("netem", help="Inspect an existing Linux qdisc")
    netem.add_argument("--interface", default="lo")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    stop = Event()
    try:
        if args.command == "dashboard":
            from .dashboard import create_app
            create_app(args.data.resolve(), args.model.resolve(), args.runs.resolve(), args.role).run(
                host="127.0.0.1", port=args.web_port, threaded=True)
            return
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        if args.command == "model":
            fetch_model(args.output)
            print(f"Verified model saved to {args.output}")
        elif args.command == "netem":
            print(netem_status(Network(mode="netem", interface=args.interface)))
        elif args.command == "datasets":
            if args.root and not args.dataset:
                raise ValueError("--root requires --dataset")
            for name in (args.dataset,) if args.dataset else SOURCES:
                root = args.root or args.data / name
                for modality in MODALITIES[name]:
                    records, warnings = scan(name, root, limit=None if args.all else args.limit, modality=modality)
                    print(json.dumps({"dataset": name, "modality": modality, "root": str(root),
                                      "sample_count": len(records), "labeled": sum(r.annotations is not None for r in records),
                                      "first_images": [str(r.path) for r in records[:3]], "issues": warnings,
                                      "source": SOURCES[name]}, indent=2))
        elif args.command == "send":
            cfg, network = transfer_settings(args)
            prepared = Prepared(args.image.name, open_image(args.image, orient=True), cfg, get_detector(args.model))
            with sender_socket(args.host, args.port) as listener:
                result = serve_once(listener, prepared, network, stop, events)
            print(json.dumps(result, indent=2))
        elif args.command == "receive":
            output = receive_from(args.host, args.port, get_detector(args.model), stop, events, args.connect_timeout)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            output.image.save(args.output)
            print(json.dumps(output.report, indent=2))
        else:
            cfg, network = transfer_settings(args)
            if args.images:
                samples = [Sample(p, "local", "visual", None) for p in args.images]
            else:
                samples, warnings = scan(args.dataset, args.root or Path("data") / args.dataset,
                                         limit=args.limit, modality=args.modality, split=args.split)
                for warning in warnings:
                    logging.warning("%s", warning)
            result = evaluate(samples, cfg, network, get_detector(args.model), args.repeats, args.runs, stop, events)
            print(json.dumps({"id": result["id"], "summary": result["summary"]}, indent=2))
    except Cancelled as error:
        parser.exit(130, f"{error}\n")
    except Exception as error:
        parser.exit(1, f"AeroPriority: {error}\n")
