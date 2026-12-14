# Code Audit — AeroPriority (`AeroPriorty_CNProject-main`)

Scope: every Python module (`aeropriority/*.py`, `app.py`), tests, docs and the bundled result files.
Line numbers refer to the **original upload** (preserved unchanged in `source_code/legacy_v1/` and in the
patch `source_code/CHANGES.patch`). "Measured" figures come from `experiments/network_traces/v1_diagnosis.json`
(unmodified code, web `/api/compare` configuration, 3 bundled frames) unless stated otherwise; large-sample
before/after numbers are in `reports/Experimental_Results.md`, Table G.

## 1. Pipeline as implemented (v1)

```
sender (drone)                                         receiver (ground station)
Prepared.__post_init__  : encode full JPEG (source_bytes, all strategies)
                          grid -> YOLOv8n on full frame (ROI strategies) -> preview JPEG
serve_once/transmit     : accept -> wait HELLO -> INIT(JSON config+hints) -> wait READY   [clock starts]
  ROI: PREVIEW -> wait FEEDBACK(round 0) ------------------------>  decode, enlarge, YOLO, FEEDBACK
       repeat per window of <=8 tiles:
         TILE x8 (JSON meta + JPEG, quality by capacity rule) --->  decode, paste, ACK per tile
         POLL ----------------------------------------------------> every 8 tiles: YOLO (+<=3 crop YOLOs)
         block until 8 ACKs + FEEDBACK  <-------------------------  FEEDBACK (requests, detections)
  Full: FULL -> POLL -> wait ACK+FEEDBACK                          decode, YOLO, FEEDBACK
       DONE -> wait DONE_ACK  [clock stops]
```
`Network(mode="application")` (used by the web app and the CLI default) shapes the link inside
`Wire.send` by sleeping before **each** frame.

## 2. Findings

Severity: **H** = changes conclusions, **M** = biases a metric or wastes resources, **L** = minor.

### A. Link emulation and measurement

| ID | Location | Issue | Impact (measured where possible) | Correction |
|---|---|---|---|---|
| A1 **H** | `protocol.py:98-116` `Wire.send` | The application shaper sleeps `delay + L·8/R` **before every frame** and only then writes. Propagation delay is therefore paid once per frame, in series, on both endpoints — no pipelining. Each per-tile ACK also sleeps a full one-way delay inside the receiver's read loop. | ROI transfers are 48 sender + 49 receiver frames vs 4 + 5 for Full Image. Moderate (1500 kbps, 25 ms), Fixed ROI: sender blocked 2.09 s in `Wire.send` (48 × 25 ms = 1.20 s of it is propagation sleep, the rest serialisation), receiver blocked 1.20 s (49 × 25 ms). This alone makes many-small-frame transfers look slow. | Fixed in place: `_PipelinedLink` (`protocol.py`) — FIFO serialisation at the scheduled rate + pipelined delay applied by a delivery thread. All reported experiments instead use real kernel TCP over a packet-level emulator (`tools/netemu.py`). |
| A2 **H** | `transport.py:174-180` `measurements` | `mean_tx_kbps = wire.tx / elapsed`, where `elapsed` (READY→DONE_ACK) includes receiver inference and stop-and-wait idle time, and `wire.tx` also counts the INIT frame sent before the clock starts. | This is session goodput, not link throughput. v1 "utilisation" for ROI: 10.9 % (good), 24.2 % (moderate), 51.8 % (poor) vs 53–94 % for Full. | v2 reports (i) effective throughput over the transfer interval (first byte written → last data byte received), (ii) IP-level link utilisation from the emulator, (iii) session goodput. |
| A3 **M** | `protocol.py:104-112` | Loss is modelled only as extra sleep (`retry_rounds × max(20 ms, 2·delay)`) plus counted "simulated bytes". Payload bytes are never altered — correct for TCP — but the penalty is applied per frame in series, so it again penalises many small frames. | Explains why 10 % configured loss left Full-Image PSNR unchanged: no byte can be lost by construction (and none would be lost over real TCP either). | Real packet drops in `tools/netemu.py`; retransmissions measured from `TCP_INFO` and from the emulator's sequence tracking; delivered application bytes checked (always 100 %). |
| A4 **M** | `transport.py:332-366` | In `netem` mode `network.rate()` is 0, so `initial_rate = 0`; once `measured_rate > 0` (after window 1) Fixed ROI's capacity ratio becomes 0 and every remaining non-ROI tile drops to the lowest quality. `sufficient_bandwidth` (334-338) is computed and never used. | Fixed ROI behaves differently in window 1 vs later windows under netem. | v2 takes the nominal link rate as an explicit input in every mode; dead code noted. |
| A5 **M** | `evaluation.py:210-215` | Sender and receiver run as threads of one process sharing one ONNX session and the GIL. | "Drone" and "ground station" compete for the same CPU; inference on one side slows the other. | Runner executes each endpoint as a separate process in its own network namespace, pinned to its own core with one ONNX thread. |

### B. Protocol latency (design)

| ID | Location | Issue | Impact | Correction (protocol v2, `transport_v2.py`) |
|---|---|---|---|---|
| B1 **H** | `transport.py:419-469` `burst`, `:792` | Per-window stop-and-wait: ≤8 tiles + POLL, then block until every tile ACK and a FEEDBACK arrive. TCP already guarantees in-order delivery, so application ACKs cannot recover anything; they only add round trips. | ≥1 RTT per 8 tiles plus the receiver's inference time on the critical path (5 windows for a 40-tile frame). Over real TCP (Table G) v1 ROI is still several times slower than Full even without the shaper artefact. | Frames are streamed; no per-tile ACK/POLL; the receiver sends one completion message. |
| B2 **H** | `transport.py:794-802`, `682-701` | The receiver runs YOLO (and up to 3 extra crop passes) at every POLL before replying; the sender waits for that reply. | ~0.1–0.4 s per window of inference on the critical path. | Receiver inference runs in a background thread on canvas snapshots; only the final pass is on the critical path. |
| B3 **M** | `transport.py:419-559` | Adaptive priorities only change per window (≤8 tiles committed at once). | Feedback is coarse-grained. | Late binding: `TCP_NOTSENT_LOWAT` = 16 KiB; the next tile is chosen right before it is written, using the latest feedback. |
| B4 **L** | `transport.py:284-312` | HELLO → INIT → READY handshake before data. | 1 RTT (outside v1's clock, inside a real frame's latency). | Single INIT, no READY wait (v2 counts INIT inside the measured latency). |

### C. Bytes and overhead

| ID | Location | Issue | Impact | Correction |
|---|---|---|---|---|
| C1 **H** | `core.py:137` | Every tile is a full JPEG with its own optimised Huffman tables. | ~350 B header per 128×128 tile = 14 KB per 40-tile frame (≈6 % of the Full-Image JPEG). | Tiles use standard tables; each distinct header (623 B) is sent once and referenced by id. Verified lossless and pixel-identical to the v1 mosaic (and to the full-frame decode). Tile scans sum to 234.1 KB vs 234.2 KB for the same image as one JPEG. |
| C2 **M** | `transport.py:404-406` | ~230 B JSON metadata per tile, plus ACK/POLL/FEEDBACK frames. | ≈9 KB per frame. | 5-byte binary tile header + 9-byte frame tag. |
| C3 **H** | design (`transport.py:350-353`, `:375-376`) | ROI strategies always send the preview (15–19 KB) and, when the capacity rule says bandwidth is sufficient, also every tile at full quality. | Good network: ROI sent 17.5–22.7 % more bytes than Full in v1 (header + JSON + preview). v2 reduces this to +15 % on average over 531 frames (+18 % on the smaller timed frames), almost entirely the preview; tile headers and metadata now cost ≈2 %. It cannot reach 0 % without dropping the preview. | Documented. Recommendation: hybrid policy — send the Full Image when the capacity rule says it fits. |
| C4 **H** | `transport.py:389-393` | Non-ROI tiles are sent at 1/4 (q≈32) or 1/6 (q≈22) scale. For a 1024-px frame the preview already covers the background at 3/8 scale and q49, so these tiles **overwrite better pixels with worse ones**, and ~78 % of each ~450 B background tile is JPEG header. | Wasted bytes and lower PSNR (Table F, block C: ×4 and ×8 backgrounds score below "preview only"). | v2 skips a background tile when its effective scale ≤ preview scale (`skip_redundant_background`, default on). |
| C5 **M** | `transport.py:491-496` | Adaptive "upgrades" re-send tiles first sent at low quality. | Duplicate bytes: in v1 Adaptive sent up to 3.9 % more bytes than Full at Moderate (mean of 3 frames). | Late binding lets most requests arrive before the tile is sent; upgrades are still supported. |
| C6 **M** | `transport.py:142-147` | Capacity rule uses a 0.25 bpp size guess, while actual q84 tiles here are 0.35–0.45 bpp. | Mis-judges "sufficient bandwidth" near the threshold. | v2 uses the actual encoded tile sizes. |

### D. Correctness and efficiency

| ID | Location | Issue | Correction |
|---|---|---|---|
| D1 **M** | `transport.py:78` | Encodes the full frame for `source_bytes` for every strategy (Full encodes twice): 7–16 ms of sender CPU per frame. | Not done on the timed path in v2. |
| D2 **M** | `dashboard.py:183`, `:249` | Unknown job name → `KeyError` → HTTP 400; the bundled test expects 404 and **fails** (34 passed, 1 failed, 1 skipped on the original code). | Fixed; full suite passes. |
| D3 **L** | `transport.py:413-416` | Per-tile `emit` builds sorted lists and dict copies (O(N²) per frame). | v2 logs raw tuples. |
| D4 **L** | `web/` vs `aeropriority/web/` | Two diverging copies of the front end. | Documented. |

### E. Metrics and evaluation

| ID | Location | Issue | Correction |
|---|---|---|---|
| E1 **H** | `evaluation.py:218-221`, `transport.py:705-721` | Recognition time is measured on the receiver clock from READY, so ROI strategies' sender detection/encoding (0.1–0.2 s) is excluded, while `end_to_end_s` includes it. | v2: TTR = t(first GT-matched recognition) − t0 (frame capture, before sender detection). Both endpoints use `time.perf_counter` = CLOCK_MONOTONIC, a shared clock on one host. |
| E2 **H** | `transport.py:682-701` | Crop refinement (≤3 extra YOLO passes on zoomed crops) runs only at "progressive" checkpoints, which only ROI strategies have. ROI methods therefore get extra detector capacity. In the bundled NOMAD results Full Image never "recognised" (8/8 trials) while ROI always did. | Identical single-pass receiver detection for every method and stage (`refine_crops` off). |
| E3 **M** | `evaluation.py:83-92` | P/R/F1 only at the recognition threshold (0.5), mAP at 0.15. For small aerial persons recall at 0.5 is ≈2 % (measured on 60 VisDrone frames), so it is uninformative. | P/R/F1 at 0.25; raw TP/FP/FN at 0.15/0.25/0.5 stored per trial. |
| E4 **M** | `transport.py:174` | Bytes = application frames only; TCP/IP headers and retransmissions are not visible. | App bytes, TCP bytes incl. retransmissions (`tcpi_bytes_sent`, `tcpi_bytes_retrans`), IP wire bytes (emulator). |
| E5 **H** | results | 3 frames × 1 run. | 548-frame content pass + 20 frames × 5 runs timed (+ sweep, ablation, time-varying). |

### F. Documentation and configuration inconsistencies

| ID | Item | Finding |
|---|---|---|
| F1 | `docs/TEST_REPORT.md` | Claims 27 passed / 0 failed; the original code gives 34 passed / 1 failed / 1 skipped here (D2). |
| F2 | `docs/BENCHMARK_REPORT.md` | Cites `uploads/ab6fa376…png` and `cdfbb0ab…png`, which are not in the repository; its "10.9× faster recognition" rests on 1 image with a person and on finding E2. |
| F3 | `docs/datasets.md` | States that 8 NOMAD frames are included; `data/` is git-ignored and absent from the upload. |
| F4 | `app.py:38, 104, 116` | The web path that produced the reported tables uses `detail_budget_s = 0.35`, classes person/boat/car/truck and a 1024-px cap; the CLI defaults are 2.0 s, person, native resolution. The capacity threshold differs 5.7×, so web and CLI numbers for "the same" experiment differ. |

## 3. Root cause of the reported latency anomaly

Reported: Moderate Full 1.96 s vs ROI 5.45 s; Poor 6.95 s vs 10.01 s. Reproduced with the unmodified
code on the bundled frames (Moderate: Full 1.35 s, Fixed 3.74 s, Adaptive 4.02 s; Poor: 5.00 / 7.43 / 10.32 s).
Of the candidate causes in the brief:

| Candidate cause | Verdict |
|---|---|
| Per-tile ACK overhead | **Yes** (B1, A1) — 40 ACKs, each blocking the receiver for a one-way delay under the v1 shaper, and the sender waits for all of them. |
| Excessive feedback round trips | **Yes** (B1) — one blocking round trip per 8 tiles. |
| Too many small TCP transmissions | **Only under the v1 shaper** (A1). Over real TCP, small frames pipeline. |
| Encoding overhead | Minor on time (tiles ≈10 ms total); **major on bytes** (C1, C2, C4). |
| Repeated object detection / inference in the loop | **Yes** (B2, E2) — YOLO at every window on the critical path. |
| Sequential tile processing | **Yes**, through stop-and-wait (B1). |
| Inefficient buffer management | v1 commits windows blindly (B3). v2 uses `TCP_NOTSENT_LOWAT` late binding. |
| TCP congestion/window limitations | Real but secondary: slow start costs a few RTTs at 8 Mbps. Measured, not the cause. |
| Incorrect bandwidth/throughput calculation | **Yes** (A2) — session goodput reported as throughput. |
| Waiting for acknowledgements unnecessarily | **Yes** (B1). |
| Unnecessary serialisation/deserialisation | Minor: JSON per tile (C2). |

The ROI methods were slower despite sending 16–30 % fewer bytes because their latency was dominated by
per-frame and per-window waiting (shaper sleeps, ACKs, POLL/FEEDBACK round trips, inference in the loop),
not by bytes on the wire.

## 4. Changed files (see `source_code/CHANGES.patch`)

* `aeropriority/transport_v2.py` (new) — protocol v2 sender/receiver, instrumentation, deadline replay.
* `aeropriority/linkproxy.py` (new) — portable in-process link model for the web app.
* `aeropriority/protocol.py` — pipelined application shaper (A1).
* `aeropriority/transport.py` — v1 kept for comparison; link flush/cancel safety for A1.
* `aeropriority/dashboard.py` — D2.
* `aeropriority/detection.py` — `AEROPRIORITY_ORT_THREADS` for per-endpoint CPU budgets.
* `app.py` — web API uses v2 by default (`protocol=v1` still available).
* `tools/` (new) — link emulator, namespace setup, runner, workers, content pass, analysis.

### Post-experiment portability fixes (no behaviour change on Linux)

Applied after all measurements, while preparing the code for the GitHub repository. They do not change
any result, because on Linux each patched path behaves exactly as before.
* `transport_v2.FrameReader` used `socket.MSG_DONTWAIT`, which does not exist on Windows. Adaptive ROI
  (the web app's default) would have crashed there. It now polls with `select` and restores the socket's
  blocking mode afterwards.
* `TCP_NOTSENT_LOWAT` falls back to its Linux value (25) only on Linux. On other platforms the option is
  skipped, because 25 can mean a different option there.
* PIL's process-wide `LOAD_TRUNCATED_IMAGES` is now enabled only while a partial (progressive) prefix is
  decoded. Before, it stayed on for the whole process, including uploads in the web app.
* The web overlay labels every tile. Preview-covered tiles were previously unlabelled and painted as
  full quality.
* `.gitattributes` keeps `*.sh` with LF line endings on Windows checkouts.
* `requirements-experiments.txt` lists the extra packages the tools need.

Verified: test suite 42 passed / 1 skipped. Adaptive, Fixed and progressive v2 transfers succeed with
`MSG_DONTWAIT` and `TCP_NOTSENT_LOWAT` removed, simulating Windows. `/api/simulate` and `/api/compare`
return 200.
