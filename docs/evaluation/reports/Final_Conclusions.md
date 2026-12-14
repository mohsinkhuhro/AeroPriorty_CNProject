# Final Conclusions

**Scope.** No NOMAD frame was available (Google Drive unreachable; none in the upload). Every claim below
rests on VisDrone2019-DET-val, the drone dataset whose frames the project already bundled.
* content pass: all 548 frames, 531 with persons;
* timed experiments: 20 frames × 5 runs (main), plus 8 frames × 3 runs for the secondary phases;
* links: real kernel TCP over a packet-level emulator.

Confirm the numbers on NOMAD with the provided converter before quoting them as NOMAD results.

## 1. Do Fixed ROI and Adaptive ROI outperform Full Image?

**Yes on constrained links, no on fast links, and not clearly against conventional compression at the
same byte budget.**

| Link | Bytes vs Full | End-to-end vs Full | Time-to-Recognition vs Full | Verdict |
|---|---|---|---|---|
| Good (8 Mbps / 10 ms) | +18% | +71% (slower in 100% of pairs) | +31% | Full Image is better |
| Moderate (1.5 Mbps / 25 ms) | −37% | −9% (p = 2.5×10⁻³; Adaptive n.s.) | **−45%** | ROI better for recognition, about equal end to end |
| Poor (350 kbps / 40 ms / 2% loss) | −37% | **−28%** | **−64%** | ROI clearly better |
| Bandwidth sweep | — | ROI faster below ≈1.8 Mbps, slower above (1.5× at 4–8 Mbps) | ROI earlier below ≈7 Mbps | crossover in §3 |

These are means over 100 paired trials per cell (Table A and the paired tests in
`Experimental_Results.md`). Over the whole 531-frame set, constrained Fixed ROI transmits 38.8% of the
Full-Image bytes and keeps 99% of its recall and the same mAP@0.5.

**Against equal-byte conventional baselines,** ROI's latency advantage largely disappears:
* low-quality and downscaled JPEG at the same byte count finish 0.16–0.20 s sooner than Fixed ROI;
* they reach much higher PSNR/SSIM;
* progressive JPEG matches ROI's Time-to-Recognition (earlier at Moderate, tied at Poor).

What ROI keeps is **detection accuracy per byte**: about 7% more recall and 8–9% more mAP@0.5 than
any baseline at the same bytes (531 frames), and more frames in which the person is recognised (29.4% vs
25.0–25.4%). Whole-frame quality is not where ROI wins. Adaptive ROI did not beat Fixed ROI here: its
feedback pulls in extra tiles, so it is slower at Poor (2.44 vs 2.15 s) with no recall gain.

## 2. Why the original results showed ROI losing, and what fixed it

The reported pattern (Moderate 1.96 vs 5.45 s; Poor 6.95 vs 10.01 s) came from the implementation, not
from the ROI idea. It is reproduced with the unmodified code, and root causes are in `Code_Audit.md`:
1. the in-process link shaper paid the one-way delay once per frame, in series, including for 40 per-tile
   ACKs (A1);
2. the per-window stop-and-wait protocol put a round trip and a receiver YOLO pass on the critical path
   every 8 tiles (B1, B2);
3. "throughput" was session goodput, which is why ROI showed 11–52% "utilisation" (A2);
4. per-tile JPEG headers and JSON metadata, plus background tiles that were *lower* resolution than the
   preview already shown, added bytes and *reduced* quality (C1, C2, C4).

On the same frames and the same real-TCP links, the unmodified v1 protocol takes 3.13 s
(Fixed ROI, Moderate) against 0.71 s for v2. Across conditions v2 is 2.6–6.1× faster
for the ROI methods, sends fewer bytes, and gives higher PSNR (Table G). Link utilisation during transfer
is now 84–98%.

## 3. When ROI helps — the crossover

The bandwidth sweep (Table E2) places the crossover precisely:
* **End-to-end latency:** ROI is faster than Full Image below **≈1.8 Mbps** (Fixed 1840 kbps, Adaptive 1670 kbps) and slower above it. At 4–8 Mbps it is 1.5× slower.
* **Time-to-Recognition:** ROI is earlier below **≈7 Mbps** (Fixed 7100 kbps, Adaptive 7700 kbps). At 100 kbps it recognises 3× sooner (2.96 vs 9.00 s).

ROI pays fixed per-frame costs:
* ≈105 ms of sender detection;
* ≈50–70 ms of receiver-side waiting.

It saves about 35 KB per frame, i.e. 35 KB × 8 / R seconds, which exceeds those costs only below ~1.7 Mbps. Above ~2–4 Mbps the capacity rule switches to "sufficient bandwidth" and ROI sends every tile *plus* the preview, about 19% more bytes than Full Image. Recognition crosses later because ROI can recognise from the preview and the first ROI tiles, while Full Image must wait for the whole frame. **ROI is the right choice for fast recognition on links below several Mbps, and for complete delivery only below ~2 Mbps.**

## 4. Packet loss and time-varying links

On lossy links, ROI keeps its advantage because it sends fewer packets: −20% end to end at 10% loss and −14% under bursty Gilbert–Elliott loss, with recognition about 2× sooner.

On a square-wave link (2 Mbps / 0.3 Mbps), Fixed ROI was slightly *slower* than Full end to end (0.92 vs 0.85 s). Its ≈0.1 s of sender-side detection pushed the transfer into the slow phase.

The most important weakness is that v2 sizes the ROI decision on the **nominal** link rate. When the rate collapsed mid-transfer from 4 Mbps to 300 kbps, both ROI methods had already committed to "send everything plus preview" and needed 3.3 s against 1.5 s for Full Image. They still recognised the person sooner (0.60–0.73 s vs 1.52 s). Adaptive ROI should measure the delivery rate (e.g. `TCP_INFO.delivery_rate`) and re-plan.

The earlier finding that 10% loss left Full-Image PSNR unchanged is **correct but expected**. TCP
retransmits every lost segment, so loss costs time, never pixels:
* in the v1 simulator, loss was modelled only as extra sleep;
* in the real-TCP runs every lost packet appears as a TCP retransmission (counted by `TCP_INFO` and by
  the emulator), and the receiver obtained 100% of the application bytes in every trial.

Packet loss must not be reported as image corruption for a TCP transport. It would become a delivery
failure only with an unreliable transport (UDP/RTP) or with application deadlines that discard late data,
which is what the deadline evaluation measures.

## 5. Ablations

* **Feedback** (Adaptive ROI) adds 5.7% bytes for +0.6 dB PSNR, with no recall, mAP or TTR gain on this data.
* **Smaller tiles help:** 64-px tiles cut bytes by 35% and latency by 21% for −2.6% recall.
* **The downsampled background is the defect:** ×4 and ×8 backgrounds cost bytes *and* lower PSNR by 2.2 and 4.0 dB versus sending no background over the preview.
* **ROI confidence:** 0.25 instead of 0.15 saves 8% bytes and ~10% latency at no recall cost. 0.40 and above loses 7–14% recall.

## 6. Corrections to the earlier report

* Remove the conclusions about **Actor001_a10_f0001**. The frame appears only in two old smoke tests run
  under different link settings, and its image is not in the upload.
* Remove the uncited figures **38.7%**, **SSIM 0.7431** and **SSIM 0.5493**: they cannot be traced to any
  record. Use Tables A and C instead.
* Replace the 3-frame/1-run tables with Tables A–H. Every value there is generated from the raw trial
  records, with n and failures shown.
* Recognition-time claims from the old evaluator are biased toward ROI in two ways: the recognition clock
  started after the sender's detection, and only ROI strategies received extra crop-refinement inference.
  The new TTR is measured from frame capture, with identical receiver inference for every method.
* "Throughput" must be computed over the transfer interval, not the whole session.

## 7. Recommendations

1. **Hybrid policy.** Send the Full Image when the capacity estimate says it fits (Good link), and use
   ROI only when constrained. This removes the 18% byte and 71% latency penalty on fast links.
2. **Cut ROI's fixed costs,** which decide the crossover: sender detection ≈105 ms and the receiver's
   wait for an in-flight progressive inference. Options are a lighter or asynchronous sender detector, and
   skipping a progressive inference when the transfer is nearly done.
3. **Raise ROI recall.** The sender misses most small persons (20.9% of frames get no ROI tile). A small-object
   detector, or sliced inference on the sender, matters more than any transport change.
4. **Treat progressive JPEG as the baseline to beat.** At the same bytes it gives early recognition at
   lower latency and higher visual quality. ROI must win on detection accuracy per byte, and that margin
   is ~7% recall here.
5. **Evaluate on NOMAD:** `tools/nomad_to_visdrone.py` followed by `tools/run_all.sh`. NOMAD's single,
   occluded person per frame should favour ROI more than VisDrone's dense crowds do.
