# Experimental Methodology

## 1. Dataset: NOMAD could not be obtained here, so VisDrone substitutes

**NOMAD.** The NOMAD frames are distributed only through Google Drive (github.com/ArtRuss/NOMAD; the
repository itself holds only a README and figures). This environment cannot reach Google Drive or
Hugging Face (the connections were refused with HTTP 403). The upload did not contain any NOMAD image
either: `data/` is git-ignored, and the 8 preview frames that `docs/datasets.md` describes are absent.
The only NOMAD artefacts in the upload are 4 ground-truth boxes embedded in the old result JSON files,
without their images. **The largest reproducible NOMAD subset is therefore zero frames, and no number in
this submission is a NOMAD result.** `README.md` gives the single command to re-run everything on NOMAD.

**Substitute: VisDrone2019-DET-val** (548 frames, drone imagery, official Ultralytics GitHub mirror,
SHA-256 `abeea063…35ef9`). Nine of the ten images bundled in `uploads/` are VisDrone2019-DET-val frames
(`visdrone_01–09` match `0000001_02999_d_0000005` … `0000001_08414_d_0000013`; thumbnail MSE < 0.04).
These are therefore the images that the project's web demo already used.

* Ground truth: categories *pedestrian* (1) and *people* (2) → `person`. Category 0 and boxes with score 0 are
  **ignore regions**: a detection covered ≥50% by an ignore region is discarded before matching.
* Frames are resized so the long edge is ≤ 1024 px (Lanczos), exactly like the web `/api/compare` path that
  produced the reported tables (`AEROPRIORITY_MAX_EDGE=1024`). Ground-truth boxes are scaled by the same factor.
* Differences from NOMAD that matter: VisDrone persons are small (median height 20 px at 1024 px) and
  numerous (up to 100+ per frame), whereas NOMAD typically has one person per frame, often occluded. More
  persons means more ROI tiles and therefore smaller byte savings for ROI methods. Absolute recall of a
  COCO-trained YOLOv8n is low on both datasets.

## 2. Methods compared

| Method | What is transmitted (protocol v2) |
|---|---|
| Full Image | one JPEG, q84, 4:4:4, optimised Huffman (identical to v1) |
| Fixed ROI | preview (384 px long edge, q49) + ROI tiles (128×128, q84) in class-importance order; background per the v1 capacity rule (§5) |
| Adaptive ROI | as Fixed, but tile order and ROI set follow the 5-factor v1 score and asynchronous receiver feedback (requests + receiver detections) |
| Low-quality JPEG | one full-resolution JPEG (4:2:0, optimised) at the quality whose size is closest to Fixed ROI's transmitted bytes for that frame and link regime |
| Downscaled JPEG | the frame downscaled by factor *s* (Lanczos), q84 4:2:0, *s* chosen to match the same byte budget; the receiver upsamples (bicubic) |
| Progressive JPEG | progressive JPEG (4:2:0, optimised) at the matched quality; the receiver can decode the prefix received so far |

Equal-byte matching uses Fixed ROI's **actual transmitted application bytes** (all framing, the preview,
tile headers and metadata included). The baseline payload target is that figure minus its own framing
(~120 B). Bisection chooses the closest quality or scale. The matching error is reported in
`experiments/aggregated_results/equal_byte_budget_matching.csv`. The conventional baselines use 4:2:0
chroma subsampling because that is the standard libjpeg configuration. The ROI methods keep the
project's 4:4:4, which makes the baselines stronger, not weaker.

Common configuration (v1 web defaults unless noted): tile 128×128, quality 84, preview 384 px at q49,
`detail_budget_s` 0.35 s, ROI detection confidence 0.15, recognition threshold 0.50, class `person`.
The web path used person/boat/car/truck; it was reduced to person here because ground truth exists only for persons.

## 3. Network emulation (real kernel TCP)

The evaluation kernel has no `sch_netem` and no `fq`, so `tc qdisc … netem` is impossible (only `tbf`, `htb`,
`pfifo` exist). Following the Mahimahi design, `tools/netemu.py` places the sender (`aps`, 10.77.0.1) and the
receiver (`apr`, 10.77.0.2) in two Linux network namespaces joined by two TUN devices. Every IP packet
crosses a user-space bottleneck, applied independently in each direction:

* droptail queue of max(16 kB, 300 ms × rate) bytes;
* FIFO serialisation at the configured (optionally time-varying) rate, using IP packet length (headers included);
* one-way propagation delay, pipelined, with order-preserving uniform jitter;
* random loss: Bernoulli, or Gilbert–Elliott for bursty loss. **Packets are really dropped**, and the
  kernel TCP stack recovers them (SACK/RACK/RTO).

Endpoints use unmodified Linux TCP: CUBIC, SACK, timestamps, initial window 10, Linux default
`tcp_slow_start_after_idle=1`. `netns_setup.sh` sets CUBIC explicitly because this host defaulted to BBR.

**Validation** (`experiments/network_traces/netemu_validation.json`, bulk TCP transfers under CUBIC):
* goodput reached 92–96% of the configured rate at 100–8000 kbps with 0% loss, against a 96.5% payload
  ceiling for 1448-byte segments in 1500-byte packets;
* at 8000 kbps with 40 ms delay, utilisation was 67% for 400 kB, which is the expected slow-start effect;
* minimum TCP RTT was 2 × the configured delay plus serialisation;
* every queue or random drop reappeared as a TCP retransmission. `TCP_INFO.total_retrans` matched the
  emulator's drop count (±1: an extra tail-loss probe) and its own sequence-number tracking exactly, and
  the receiver obtained every application byte;
* with 1/2/5/10% random loss, CUBIC goodput was 95/92/56/31% of the rate. An earlier validation under the
  host's default BBR (`netemu_validation_bbr_initial.json`) kept 95/93/90/83%. CUBIC's loss sensitivity is
  therefore part of the measured loss results.

**Link conditions.**

| Name | Rate | One-way delay | Loss | Use |
|---|---|---|---|---|
| Good | 8000 kbps | 10 ms | 0% | web preset → main experiment |
| Moderate | 1500 kbps | 25 ms | 0% | web preset → main experiment, ablations |
| Poor | 350 kbps | 40 ms | 2% (both directions) | web preset → main experiment |
| Sweep | 100/250/500/1000/2000/4000/8000 kbps | 25 ms | 0% | Table E |
| step_down | 4000 → 500 (at 1 s) → 2000 kbps (at 4 s) | 25 ms | 0% | Table H |
| fluctuating | square wave 2000/300 kbps, 1 s period | 30 ± 10 ms | 1% | Table H |
| bursty_loss | 1000 kbps | 40 ± 15 ms | Gilbert–Elliott: p(G→B)=0.02, p(B→G)=0.25, 30% loss in B | Table H |
| loss10 | 1500 kbps | 25 ms | 10% | Table H, repeats the earlier "10% loss" experiment |
| step_down_early | 4000 → 300 kbps at 0.25 s | 25 ms | 0% | Table H; added after the first run, because in `step_down` the 1 s drop arrived after most transfers had finished |

Exact definitions are in `experiments/network_traces/network_profiles.json`. The sender's capacity rule
receives the nominal (initial) rate of each profile; it is not told the future schedule.

## 4. Endpoints and timing

* **Two processes.** Sender and receiver are separate processes in separate namespaces, each pinned to
  its own CPU core (Xeon @ 2.3 GHz) with one ONNX Runtime thread (YOLOv8n: ≈108 ms per inference).
  This models two devices. The emulator shares the sender's core at higher priority. The original
  evaluator ran both ends as threads in one process.
* **Fresh connection per trial.** Each trial opens a new TCP connection. **t0** is taken after the
  connection is established, immediately before the sender starts processing the frame (detection for
  ROI methods, encoding for the others). Connection setup is excluded for every method, as in v1.
* **Shared clock.** Both processes use `time.perf_counter()`, which is CLOCK_MONOTONIC on Linux, so
  sender and receiver timestamps lie on one clock.
* **Stage timestamps.** Sender: detection, ROI selection (grid + association + ROI/context set +
  priorities), tiling (crop extraction), encoding (preview + every tile at its planned quality),
  first byte written, every frame write. Receiver: arrival time of every frame (time of the `recv` that
  completed it) and of every received byte chunk, decode and reconstruction durations, start/end of
  every inference, final inference.

**Latency decomposition (no overlap).** End-to-end latency is

`E2E = t(final receiver detection done) − t0 = sender processing + transmission + receiver processing`

where
* sender processing = [t0, first byte written] = detection + ROI selection + tiling + encoding + other (INIT framing);
* transmission = [first byte written, last data byte received];
* receiver processing = [last data byte, final detection done] = decode of the last frame + waiting for an
  in-flight progressive inference + the final detection.

v2 never waits for ACKs or feedback, so "feedback wait" is 0 by construction. Progressive inferences run
in parallel with transmission and are reported separately, not added. For v1, the sender's blocked time
inside `Wire.receive` (HELLO/READY/ACK/FEEDBACK/DONE_ACK) is measured instead.

**Time-to-Recognition (TTR).** TTR = t_end of the first receiver inference whose detections include a
person with confidence ≥ 0.50 that matches an unmatched ground-truth person at IoU ≥ 0.50 (one-to-one,
ignore regions applied), minus t0. The inference duration is included. Inferences run on (a) the preview,
(b) the progressively updated canvas whenever new detail has arrived and the analyser is idle (ROI
methods), (c) decodable prefixes of a progressive JPEG every ≥20% of its bytes, and (d) the final image.
Full, low-quality and downscaled JPEG can only be analysed once the whole image has arrived. If no
inference ever recognises a person, the trial counts as "not recognised", and the TTR mean is over
recognised trials only.

**Deadlines (0.5, 1, 2, 5 s after t0).** After each trial the receiver rebuilds, untimed, exactly what it
held at t0 + D: every frame completed by then and, for single-image methods, the byte prefix delivered by
then, decoded as a truncated (sequential or progressive) JPEG. Late data are excluded. The same detector is
then run on that canvas. Reported per deadline:
* ROI delivery % — bytes of the sender's full-quality ROI tiles completed by the deadline over all ROI tile
  bytes; for single-image methods, image bytes received over total;
* number of ROI tiles received;
* recall and mAP on the data delivered by the deadline;
* recognition by deadline (TTR ≤ D, real-time pipeline with inference included);
* complete delivery by deadline.

## 5. Capacity rule (unchanged v1 methodology, corrected inputs)

Fixed ROI: ratio = rate × 125 × `detail_budget_s` / (full-quality tile bytes). Adaptive ROI: remaining
budget / remaining tile bytes, recomputed after every tile. If ratio ≥ 1, every tile is sent at q84
("sufficient bandwidth: complete original quality"). Otherwise ROI and context tiles (overlap with a
detection, or relevance ≥ 0.2) are sent at q84, and background tiles at 1/4 scale and q≈32 (ratio ≥ 0.35)
or 1/6 scale and q≈22. v2 changes two inputs:
* the actual encoded tile sizes replace the 0.25 bpp guess;
* a background tile whose effective scale is no better than the preview is not sent, because the preview
  already supplies those pixels.

For 1024-px frames the constrained regime therefore transmits the preview plus the ROI/context tiles.
Moderate and Poor give identical content (both have ratio < 0.35); Good (ratio ≈ 1.4) sends everything.

## 6. Metrics

* **Bytes.**
  * application bytes written by the sender (all framing included);
  * TCP payload bytes including retransmissions, and retransmitted segments (`TCP_INFO`);
  * IP-level bytes on the emulated link in each direction (emulator counters).
* **Throughput.**
  * effective throughput = application bytes × 8 / transmission interval;
  * link utilisation = IP bytes that entered the bottleneck × 8 / (transmission interval × configured rate).
    Packets dropped at the queue are excluded; retransmissions are included. The raw column
    `wire_tput_kbps` also counts queue-dropped packets and can exceed 100%; it is not used in the tables;
  * session goodput = bytes / E2E.
* **Visual quality.** PSNR and SSIM (scikit-image, 7×7 window, data range 255, per channel) of the
  receiver's final reconstruction against the 1024-px source frame. ROI-PSNR is computed inside the
  ground-truth person boxes.
* **Detection.** The receiver runs YOLOv8n (COCO, ONNX export bundled with the project, SHA-256
  `162ec5e9…92d4f2`, 640×640 letterbox, class `person`, output threshold 0.15, class-wise NMS IoU 0.45) on
  the actual reconstructed image. Matching is greedy in confidence order, one-to-one, IoU ≥ 0.50, with
  ignore regions applied.
  * Precision, recall and F1 at the operating threshold 0.25. Raw TP/FP/FN at 0.15 and 0.50 are kept per trial.
  * mAP@0.5 is VOC-style 101-point interpolated AP over all detections ≥ 0.15, pooled over frames (single class).
* **Statistics.**
  * per-trial quantities (latency, bytes, PSNR): mean ± SD over all trials (frames × runs);
  * pooled detection metrics (recall, mAP): computed per run, then mean ± SD over runs;
  * the run-level SD of the mean E2E is also reported. Runs differ by emulator seed (loss, jitter) and by
    real timing variation.

## 7. Experimental design

| Phase | Frames | Runs | Conditions × methods | Purpose |
|---|---|---|---|---|
| Content pass | all 548 val frames (those with ≥ 1 person for detection metrics) | 1 (deterministic) | 2 link regimes × {Full, Fixed} + 3 equal-byte baselines (constrained regime) | large-N quality, bytes, detection; baseline budgets |
| Main | 20 | 5 | 3 presets × 6 methods (+ deadline replay) | Tables A–D |
| v1 (before) | first 8 of the 20 | 3 | 3 presets × 3 methods, unmodified v1 over the same emulated link | Table G |
| v1 as reported | first 8 | 1 | 3 presets × 3 methods, unmodified web `/api/compare` path with v1's in-process shaper | Table G |
| Sweep | first 8 | 3 | 7 rates × 3 methods | Table E, crossover |
| Ablation | first 8 | 3 | 28 configuration/method pairs at Moderate (feedback: Adaptive; B–D: Fixed and Adaptive) | Table F |
| Time-varying | first 8 | 3 | 5 profiles × 3 methods | Table H |

The 20 timed frames were drawn with a fixed seed (2026) from the content-pass frames that contain ≥ 1
person **and whose uncompressed 1024-px original yields a ground-truth-matched person detection at
confidence ≥ 0.5**. Without that condition TTR is undefined for most VisDrone frames. The subset is
therefore easier than the full set, which is why Table C reports detection over all frames. Every method
sees identical frames, link seeds and configuration. Each trial reconfigures and resets the emulator.
Failed trials are written to the raw files with `status: "failed"` and the error, never skipped silently.

**Interruption.** The cloud environment restarted once, during the v1 phase. All completed trials had
already been written; the runner resumed and ran only the missing trials (92 of 216 v1 trials were done
before the restart). No trial is duplicated, and none failed.

## 8. Limitations

* No NOMAD frame was available (§1). VisDrone's dense, tiny persons favour Full Image more than NOMAD's
  single person would, because ROI coverage is larger. The absolute numbers are not NOMAD numbers.
* The link is emulated in user space (Python) with ≈1 ms timer granularity. Real radio effects (MAC
  retransmission, rate adaptation, handovers) are not modelled beyond the profiles above.
* The two "devices" are two cores of one VM; a real drone's CPU would change the detection share.
* The sender's capacity rule uses the nominal link rate (as v1's application mode did); v2 does not
  measure the delivery rate during a transfer (see `step_down_early`).
* One frame is sent per connection. Persistent connections, and therefore cwnd warm-up across frames,
  are not studied.
* The detector is COCO-trained YOLOv8n with low absolute recall on small aerial persons. Relative
  comparisons between methods are the meaningful quantity.
