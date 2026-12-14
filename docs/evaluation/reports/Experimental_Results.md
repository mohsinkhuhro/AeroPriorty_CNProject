# Experimental Results

All numbers below are computed by `source_code/tools/analysis.py` from the raw trial records in
`experiments/` and checked independently by `source_code/tools/verify_tables.py` (175 table cells recomputed from the raw rows, 0 mismatches).
Dataset: VisDrone2019-DET-val, used as a substitute for NOMAD (see the Methodology). **No NOMAD frame was
available, so none of these are NOMAD results.** All timed runs use real kernel TCP (CUBIC) between two
processes in separate network namespaces, over the packet-level link emulator (`tools/netemu.py`).

## 0. Run inventory

| Phase          | Design                                                          |   Trials recorded |   Succeeded |   Failed |   Distinct frames |   Runs |
|:---------------|:----------------------------------------------------------------|------------------:|------------:|---------:|------------------:|-------:|
| main           | 20 frames × 5 runs × 3 presets × 6 methods                      |              1800 |        1800 |        0 |                20 |      5 |
| v1             | 8 frames × 3 runs × 3 presets × 3 methods                       |               216 |         216 |        0 |                 8 |      3 |
| sweep          | 8 frames × 3 runs × 7 rates × 3 methods                         |               504 |         504 |        0 |                 8 |      3 |
| timevar        | 8 frames × 3 runs × 5 profiles × 3 methods                      |               360 |         360 |        0 |                 8 |      3 |
| ablation       | 8 frames × 3 runs × 28 configuration/method pairs               |               672 |         672 |        0 |                 8 |      3 |
| v1_as_reported | 8 frames × 1 run × 3 presets × 3 methods (in-process v1 shaper) |                72 |          72 |        0 |                 8 |      1 |
| content_pass   | every VisDrone2019-DET-val frame, deterministic methods, 1 run  |               548 |         548 |        0 |               548 |      1 |

## 1. The reported anomaly reproduces only with the unmodified code

With the unmodified v1 code on the web `/api/compare` path (in-process shaper, web presets), the original
pattern reappears on the 8 timed frames: ROI is slower than Full Image although it sends fewer bytes, and
its link utilisation is far below capacity (Table G, "v1 as reported"). The same unmodified protocol over
a real TCP link, with the shaper artefact removed, is still slower than Full Image for ROI (Table G,
"v1 real TCP"). The stop-and-wait windows and the receiver inference inside the loop are therefore genuine
protocol costs. Root causes are listed in `Code_Audit.md` §3. **Everything from §2 on uses the corrected
protocol v2.**

## 2. Overall performance (Table A)

### Table A — Overall performance (protocol v2, real TCP over emulated link)

Mean ± SD over all trials (frames × runs). Recall/mAP: pooled over frames within a run, then mean ± SD over runs. Link utilisation = forward IP bytes that entered the bottleneck (queue drops excluded, retransmissions included) × 8 / (transfer interval × configured rate).

| Network   | Method           |   n (frames×runs) | Transmitted bytes (KB)   | E2E latency (s)   |   Run-level SD of mean E2E (s) | Eff. throughput (kbps)   |   Link utilisation (%) | Recall@0.25   |   Precision@0.25 | mAP@0.5       | PSNR (dB)    | SSIM          | ROI-PSNR (dB)   | TTR (s)       |   Recognised (%) |
|:----------|:-----------------|------------------:|:-------------------------|:------------------|-------------------------------:|:-------------------------|-----------------------:|:--------------|-----------------:|:--------------|:-------------|:--------------|:----------------|:--------------|-----------------:|
| good      | Full Image       |               100 | 116.9 ± 28.2             | 0.253 ± 0.033     |                          0.004 | 6638 ± 209               |                   86.1 | 0.184 ± 0.000 |            0.9   | 0.203 ± 0.000 | 40.88 ± 2.63 | 0.979 ± 0.011 | 36.28 ± 2.42    | 0.251 ± 0.033 |               95 |
| good      | Fixed ROI        |               100 | 137.9 ± 30.6             | 0.433 ± 0.062     |                          0.006 | 6735 ± 216               |                   87.4 | 0.184 ± 0.000 |            0.9   | 0.203 ± 0.000 | 40.88 ± 2.63 | 0.979 ± 0.011 | 36.28 ± 2.42    | 0.330 ± 0.071 |               95 |
| good      | Adaptive ROI     |               100 | 137.9 ± 30.6             | 0.432 ± 0.063     |                          0.008 | 6742 ± 200               |                   87.6 | 0.184 ± 0.000 |            0.9   | 0.203 ± 0.000 | 40.88 ± 2.63 | 0.979 ± 0.011 | 36.28 ± 2.42    | 0.325 ± 0.067 |               95 |
| good      | Low-quality JPEG |               100 | 133.5 ± 31.4             | 0.269 ± 0.040     |                          0.004 | 6754 ± 180               |                   87.6 | 0.178 ± 0.000 |            0.891 | 0.203 ± 0.000 | 44.12 ± 4.81 | 0.985 ± 0.010 | 40.45 ± 5.22    | 0.265 ± 0.036 |               90 |
| good      | Downscaled JPEG  |               100 | 102.9 ± 25.3             | 0.235 ± 0.031     |                          0.004 | 6511 ± 236               |                   84.5 | 0.178 ± 0.000 |            0.897 | 0.212 ± 0.000 | 40.26 ± 2.83 | 0.977 ± 0.012 | 35.73 ± 2.59    | 0.234 ± 0.030 |               90 |
| good      | Progressive JPEG |               100 | 132.5 ± 31.3             | 0.326 ± 0.059     |                          0.007 | 6732 ± 194               |                   87.3 | 0.180 ± 0.000 |            0.892 | 0.203 ± 0.000 | 44.33 ± 4.64 | 0.986 ± 0.009 | 40.72 ± 5.03    | 0.252 ± 0.063 |               95 |
| moderate  | Full Image       |               100 | 116.9 ± 28.2             | 0.789 ± 0.159     |                          0.005 | 1389 ± 12                |                   96.1 | 0.184 ± 0.000 |            0.9   | 0.203 ± 0.000 | 40.88 ± 2.63 | 0.979 ± 0.011 | 36.28 ± 2.42    | 0.780 ± 0.157 |               95 |
| moderate  | Fixed ROI        |               100 | 73.5 ± 22.3              | 0.717 ± 0.123     |                          0.008 | 1349 ± 33                |                   93.5 | 0.182 ± 0.000 |            0.899 | 0.203 ± 0.000 | 31.30 ± 4.35 | 0.877 ± 0.057 | 32.94 ± 4.77    | 0.432 ± 0.154 |              100 |
| moderate  | Adaptive ROI     |               100 | 81.9 ± 29.6              | 0.757 ± 0.173     |                          0.006 | 1354 ± 38                |                   94.1 | 0.182 ± 0.000 |            0.899 | 0.203 ± 0.000 | 32.01 ± 4.49 | 0.891 ± 0.057 | 33.46 ± 4.70    | 0.430 ± 0.136 |              100 |
| moderate  | Low-quality JPEG |               100 | 73.7 ± 22.3              | 0.547 ± 0.126     |                          0.003 | 1352 ± 33                |                   93.7 | 0.174 ± 0.000 |            0.871 | 0.201 ± 0.000 | 37.96 ± 5.48 | 0.956 ± 0.033 | 33.38 ± 5.36    | 0.550 ± 0.126 |               90 |
| moderate  | Downscaled JPEG  |               100 | 72.3 ± 21.1              | 0.541 ± 0.119     |                          0.006 | 1350 ± 33                |                   93.6 | 0.177 ± 0.000 |            0.89  | 0.212 ± 0.000 | 35.15 ± 4.02 | 0.942 ± 0.033 | 29.97 ± 3.27    | 0.538 ± 0.121 |               85 |
| moderate  | Progressive JPEG |               100 | 73.9 ± 22.6              | 0.606 ± 0.131     |                          0.008 | 1350 ± 34                |                   93.5 | 0.176 ± 0.000 |            0.878 | 0.201 ± 0.000 | 37.98 ± 5.19 | 0.957 ± 0.033 | 33.35 ± 4.85    | 0.353 ± 0.145 |               90 |
| poor      | Full Image       |               100 | 116.9 ± 28.2             | 2.994 ± 0.699     |                          0.055 | 324 ± 12                 |                   97.9 | 0.184 ± 0.000 |            0.9   | 0.203 ± 0.000 | 40.88 ± 2.63 | 0.979 ± 0.011 | 36.28 ± 2.42    | 2.957 ± 0.698 |               95 |
| poor      | Fixed ROI        |               100 | 73.5 ± 22.3              | 2.145 ± 0.581     |                          0.044 | 317 ± 21                 |                   96.4 | 0.182 ± 0.000 |            0.899 | 0.203 ± 0.000 | 31.30 ± 4.35 | 0.877 ± 0.057 | 32.94 ± 4.77    | 1.067 ± 0.679 |              100 |
| poor      | Adaptive ROI     |               100 | 84.6 ± 29.3              | 2.443 ± 0.753     |                          0.032 | 315 ± 26                 |                   96   | 0.183 ± 0.001 |            0.899 | 0.203 ± 0.000 | 32.32 ± 4.59 | 0.896 ± 0.058 | 33.56 ± 4.64    | 1.132 ± 0.655 |              100 |
| poor      | Low-quality JPEG |               100 | 73.7 ± 22.3              | 1.962 ± 0.545     |                          0.025 | 318 ± 20                 |                   96.4 | 0.174 ± 0.000 |            0.871 | 0.201 ± 0.000 | 37.96 ± 5.48 | 0.956 ± 0.033 | 33.38 ± 5.36    | 1.975 ± 0.547 |               90 |
| poor      | Downscaled JPEG  |               100 | 72.3 ± 21.1              | 1.942 ± 0.556     |                          0.044 | 317 ± 22                 |                   96.2 | 0.177 ± 0.000 |            0.89  | 0.212 ± 0.000 | 35.15 ± 4.02 | 0.942 ± 0.033 | 29.97 ± 3.27    | 1.932 ± 0.571 |               85 |
| poor      | Progressive JPEG |               100 | 73.9 ± 22.6              | 2.011 ± 0.554     |                          0.043 | 317 ± 22                 |                   96.2 | 0.176 ± 0.000 |            0.878 | 0.201 ± 0.000 | 37.98 ± 5.19 | 0.957 ± 0.033 | 33.35 ± 4.85    | 1.132 ± 0.604 |               92 |

Paired comparison against Full Image on the same frame and run (100 pairs per cell; Wilcoxon
signed-rank test; source: `experiments/aggregated_results/paired_tests.csv`):

| Network   | Method A         | vs Method B      | Metric   |   Pairs |   Mean A / mean B |   Median A−B (s) |   A faster in (% of pairs) |   Wilcoxon p |
|:----------|:-----------------|:-----------------|:---------|--------:|------------------:|-----------------:|---------------------------:|-------------:|
| good      | Fixed ROI        | Full Image       | E2E      |     100 |             1.711 |            0.181 |                          0 |      3.9e-18 |
| good      | Fixed ROI        | Full Image       | TTR      |      95 |             1.31  |            0.069 |                          6 |      1.6e-16 |
| good      | Adaptive ROI     | Full Image       | E2E      |     100 |             1.708 |            0.179 |                          0 |      3.9e-18 |
| good      | Adaptive ROI     | Full Image       | TTR      |      95 |             1.293 |            0.074 |                          8 |      1.5e-15 |
| good      | Low-quality JPEG | Full Image       | E2E      |     100 |             1.063 |            0.015 |                         20 |      1.7e-09 |
| good      | Low-quality JPEG | Full Image       | TTR      |      85 |             1.06  |            0.014 |                         20 |      6.5e-08 |
| good      | Downscaled JPEG  | Full Image       | E2E      |     100 |             0.929 |           -0.015 |                         79 |      4.1e-11 |
| good      | Downscaled JPEG  | Full Image       | TTR      |      90 |             0.93  |           -0.015 |                         78 |      4.9e-10 |
| good      | Progressive JPEG | Full Image       | E2E      |     100 |             1.288 |            0.071 |                          6 |      1.1e-17 |
| good      | Progressive JPEG | Full Image       | TTR      |      90 |             0.991 |           -0.002 |                         54 |      0.48    |
| good      | Fixed ROI        | Low-quality JPEG | E2E      |     100 |             1.61  |            0.17  |                          0 |      3.9e-18 |
| good      | Fixed ROI        | Low-quality JPEG | TTR      |      85 |             1.227 |            0.05  |                         11 |      4.9e-12 |
| good      | Fixed ROI        | Progressive JPEG | E2E      |     100 |             1.329 |            0.099 |                          2 |      7.8e-18 |
| good      | Fixed ROI        | Progressive JPEG | TTR      |      90 |             1.314 |            0.076 |                         12 |      5.7e-13 |
| good      | Fixed ROI        | Adaptive ROI     | E2E      |     100 |             1.002 |           -0.001 |                         51 |      0.93    |
| good      | Fixed ROI        | Adaptive ROI     | TTR      |      95 |             1.013 |            0.004 |                         40 |      0.29    |
| moderate  | Fixed ROI        | Full Image       | E2E      |     100 |             0.908 |           -0.048 |                         53 |      0.0025  |
| moderate  | Fixed ROI        | Full Image       | TTR      |      95 |             0.544 |           -0.34  |                         95 |      4.6e-17 |
| moderate  | Adaptive ROI     | Full Image       | E2E      |     100 |             0.96  |           -0.012 |                         51 |      0.23    |
| moderate  | Adaptive ROI     | Full Image       | TTR      |      95 |             0.548 |           -0.336 |                         99 |      2.8e-17 |
| moderate  | Low-quality JPEG | Full Image       | E2E      |     100 |             0.693 |           -0.255 |                         95 |      1.4e-17 |
| moderate  | Low-quality JPEG | Full Image       | TTR      |      85 |             0.716 |           -0.145 |                         94 |      5.1e-15 |
| moderate  | Downscaled JPEG  | Full Image       | E2E      |     100 |             0.686 |           -0.239 |                        100 |      3.9e-18 |
| moderate  | Downscaled JPEG  | Full Image       | TTR      |      85 |             0.706 |           -0.144 |                        100 |      1.2e-15 |
| moderate  | Progressive JPEG | Full Image       | E2E      |     100 |             0.768 |           -0.146 |                         83 |      1.5e-12 |
| moderate  | Progressive JPEG | Full Image       | TTR      |      85 |             0.453 |           -0.406 |                         99 |      1.2e-15 |
| moderate  | Fixed ROI        | Low-quality JPEG | E2E      |     100 |             1.31  |            0.161 |                          0 |      3.9e-18 |
| moderate  | Fixed ROI        | Low-quality JPEG | TTR      |      90 |             0.78  |           -0.128 |                         74 |      1e-08   |
| moderate  | Fixed ROI        | Progressive JPEG | E2E      |     100 |             1.182 |            0.119 |                          6 |      2.4e-17 |
| moderate  | Fixed ROI        | Progressive JPEG | TTR      |      90 |             1.214 |            0.073 |                         12 |      2.5e-13 |
| moderate  | Fixed ROI        | Adaptive ROI     | E2E      |     100 |             0.946 |           -0.041 |                         69 |      1.1e-05 |
| moderate  | Fixed ROI        | Adaptive ROI     | TTR      |     100 |             1.005 |           -0.002 |                         54 |      0.87    |
| poor      | Fixed ROI        | Full Image       | E2E      |     100 |             0.716 |           -0.777 |                         90 |      8.2e-15 |
| poor      | Fixed ROI        | Full Image       | TTR      |      95 |             0.351 |           -1.852 |                         99 |      3.2e-17 |
| poor      | Adaptive ROI     | Full Image       | E2E      |     100 |             0.816 |           -0.585 |                         63 |      8.8e-07 |
| poor      | Adaptive ROI     | Full Image       | TTR      |      95 |             0.377 |           -1.817 |                        100 |      2.6e-17 |
| poor      | Low-quality JPEG | Full Image       | E2E      |     100 |             0.655 |           -0.944 |                         94 |      2.3e-17 |
| poor      | Low-quality JPEG | Full Image       | TTR      |      85 |             0.68  |           -0.619 |                         93 |      9.6e-15 |
| poor      | Downscaled JPEG  | Full Image       | E2E      |     100 |             0.648 |           -1.133 |                         97 |      9.3e-17 |
| poor      | Downscaled JPEG  | Full Image       | TTR      |      85 |             0.671 |           -0.616 |                         96 |      4.7e-14 |
| poor      | Progressive JPEG | Full Image       | E2E      |     100 |             0.672 |           -0.889 |                         91 |      1.2e-16 |
| poor      | Progressive JPEG | Full Image       | TTR      |      87 |             0.384 |           -1.759 |                        100 |      5.5e-16 |
| poor      | Fixed ROI        | Low-quality JPEG | E2E      |     100 |             1.093 |            0.171 |                          1 |      5.8e-18 |
| poor      | Fixed ROI        | Low-quality JPEG | TTR      |      90 |             0.542 |           -0.818 |                         93 |      3.1e-15 |
| poor      | Fixed ROI        | Progressive JPEG | E2E      |     100 |             1.066 |            0.128 |                         10 |      1.5e-14 |
| poor      | Fixed ROI        | Progressive JPEG | TTR      |      92 |             0.938 |            0.013 |                         46 |      0.17    |
| poor      | Fixed ROI        | Adaptive ROI     | E2E      |     100 |             0.878 |           -0.27  |                         82 |      1.5e-12 |
| poor      | Fixed ROI        | Adaptive ROI     | TTR      |     100 |             0.942 |           -0.005 |                         56 |      0.26    |

Findings:

* **Good link (8 Mbps, 10 ms).** Full Image is best. Both ROI methods are about 70% slower end to end
  (0.43 s vs 0.25 s, slower in 100/100 pairs). They send 18% *more* bytes (137.9 vs 116.9 KB), because the
  capacity rule sends every tile at full quality *plus* the preview, and they spend ~105 ms on sender-side
  detection that Full Image does not need.
* **Moderate link (1.5 Mbps, 25 ms).**
  * Fixed ROI sends 37% fewer bytes than Full Image (73.5 vs 116.9 KB).
  * It recognises the person 45% sooner (TTR 0.43 vs 0.78 s; earlier in 95% of pairs).
  * End-to-end time is only slightly lower (0.72 vs 0.79 s, median −48 ms, p = 2.5×10⁻³). The ~105 ms
    of sender detection and the receiver's extra ~60 ms (waiting for an in-flight progressive inference
    before the final pass) cancel most of the 239 ms saved on the wire.
  * Adaptive ROI is not significantly faster than Full end to end (p = 0.23).
* **Poor link (350 kbps, 40 ms, 2% loss).**
  * Fixed ROI cuts end-to-end latency by 28% (2.15 vs 2.99 s; faster in 90% of pairs).
  * It cuts Time-to-Recognition by 64% (1.07 vs 2.96 s).
  * Adaptive ROI gains less (−18% end to end) because receiver feedback pulls in extra tiles (84.6 vs 73.5 KB).
* **Against conventional baselines at the same byte budget** (the decisive comparison):
  * Low-quality and downscaled JPEG finish **0.16–0.20 s sooner than Fixed ROI** on average (Moderate and
    Poor; against low-quality JPEG, Fixed ROI is faster in ≤1% of pairs). They need no sender-side detection
    and send a single frame.
  * Their PSNR/SSIM is far higher: 38.0/0.956 vs 31.3/0.877 at Moderate.
  * Progressive JPEG matches Fixed ROI's Time-to-Recognition. It is earlier at Moderate (0.35 vs 0.43 s,
    Fixed earlier in only 12% of pairs) and statistically tied at Poor (p = 0.17), because the receiver can
    already detect on the first scans.
  * ROI's remaining advantage is detection accuracy: recall@0.25 0.182 vs 0.174–0.177 on this subset, and
    more recognised frames (100% vs 85–92% at Moderate/Poor).
* Link utilisation during the transfer interval is now 84–98% for every method (v1: 11–52% for ROI), and
  the receiver obtained 100% of the application bytes in every trial.

## 3. Latency breakdown (Table B, Figure 5)

### Table B — Latency breakdown along the critical path (protocol v2)

Components are non-overlapping intervals that sum to the end-to-end latency: sender processing [t0, first byte written] = detection + ROI selection + tiling + encoding + other; transmission [first byte written, last data byte received]; receiver processing [last data byte, final detection done]. v2 never blocks on feedback/ACKs (0 ms by construction); progressive inference runs in parallel.

| Network   | Method           | Detection    | ROI selection   | Tiling    | Encoding   | Sender other (INIT/framing)   | Transmission (network)   | Feedback/ACK wait   | Receiver processing   | Total E2E     |   of which receiver final detection   |   off-critical-path progressive inference   |
|:----------|:-----------------|:-------------|:----------------|:----------|:-----------|:------------------------------|:-------------------------|:--------------------|:----------------------|:--------------|:--------------------------------------|:--------------------------------------------|
| good      | Full Image       | 0 ms (0%)    | 0 ms (0%)       | 0 ms (0%) | 6 ms (3%)  | 0 ms (0%)                     | 140 ms (55%)             | 0 ms (0%)           | 107 ms (42%)          | 253 ± 33 ms   | 102 ms                                | 0 ms                                        |
| good      | Fixed ROI        | 105 ms (24%) | 1 ms (0%)       | 1 ms (0%) | 9 ms (2%)  | 0 ms (0%)                     | 163 ms (38%)             | 0 ms (0%)           | 155 ms (36%)          | 433 ± 62 ms   | 103 ms                                | 183 ms                                      |
| good      | Adaptive ROI     | 104 ms (24%) | 1 ms (0%)       | 1 ms (0%) | 9 ms (2%)  | 0 ms (0%)                     | 163 ms (38%)             | 0 ms (0%)           | 155 ms (36%)          | 432 ± 63 ms   | 101 ms                                | 184 ms                                      |
| good      | Low-quality JPEG | 0 ms (0%)    | 0 ms (0%)       | 0 ms (0%) | 5 ms (2%)  | 0 ms (0%)                     | 157 ms (58%)             | 0 ms (0%)           | 107 ms (40%)          | 269 ± 40 ms   | 103 ms                                | 0 ms                                        |
| good      | Downscaled JPEG  | 0 ms (0%)    | 0 ms (0%)       | 0 ms (0%) | 5 ms (2%)  | 0 ms (0%)                     | 125 ms (53%)             | 0 ms (0%)           | 105 ms (45%)          | 235 ± 31 ms   | 101 ms                                | 0 ms                                        |
| good      | Progressive JPEG | 0 ms (0%)    | 0 ms (0%)       | 0 ms (0%) | 11 ms (3%) | 0 ms (0%)                     | 157 ms (48%)             | 0 ms (0%)           | 158 ms (49%)          | 326 ± 59 ms   | 102 ms                                | 157 ms                                      |
| moderate  | Full Image       | 0 ms (0%)    | 0 ms (0%)       | 0 ms (0%) | 7 ms (1%)  | 0 ms (0%)                     | 672 ms (85%)             | 0 ms (0%)           | 111 ms (14%)          | 789 ± 159 ms  | 107 ms                                | 0 ms                                        |
| moderate  | Fixed ROI        | 105 ms (15%) | 1 ms (0%)       | 1 ms (0%) | 9 ms (1%)  | 0 ms (0%)                     | 433 ms (60%)             | 0 ms (0%)           | 168 ms (23%)          | 717 ± 123 ms  | 104 ms                                | 369 ms                                      |
| moderate  | Adaptive ROI     | 103 ms (14%) | 1 ms (0%)       | 1 ms (0%) | 9 ms (1%)  | 0 ms (0%)                     | 480 ms (63%)             | 0 ms (0%)           | 164 ms (22%)          | 757 ± 173 ms  | 105 ms                                | 404 ms                                      |
| moderate  | Low-quality JPEG | 0 ms (0%)    | 0 ms (0%)       | 0 ms (0%) | 4 ms (1%)  | 0 ms (0%)                     | 434 ms (79%)             | 0 ms (0%)           | 109 ms (20%)          | 547 ± 126 ms  | 106 ms                                | 0 ms                                        |
| moderate  | Downscaled JPEG  | 0 ms (0%)    | 0 ms (0%)       | 0 ms (0%) | 6 ms (1%)  | 0 ms (0%)                     | 426 ms (79%)             | 0 ms (0%)           | 109 ms (20%)          | 541 ± 119 ms  | 105 ms                                | 0 ms                                        |
| moderate  | Progressive JPEG | 0 ms (0%)    | 0 ms (0%)       | 0 ms (0%) | 9 ms (2%)  | 0 ms (0%)                     | 435 ms (72%)             | 0 ms (0%)           | 162 ms (27%)          | 606 ± 131 ms  | 106 ms                                | 344 ms                                      |
| poor      | Full Image       | 0 ms (0%)    | 0 ms (0%)       | 0 ms (0%) | 7 ms (0%)  | 0 ms (0%)                     | 2884 ms (96%)            | 0 ms (0%)           | 103 ms (3%)           | 2994 ± 699 ms | 99 ms                                 | 0 ms                                        |
| poor      | Fixed ROI        | 104 ms (5%)  | 1 ms (0%)       | 1 ms (0%) | 9 ms (0%)  | 0 ms (0%)                     | 1856 ms (87%)            | 0 ms (0%)           | 175 ms (8%)           | 2145 ± 581 ms | 106 ms                                | 747 ms                                      |
| poor      | Adaptive ROI     | 100 ms (4%)  | 1 ms (0%)       | 1 ms (0%) | 9 ms (0%)  | 0 ms (0%)                     | 2155 ms (88%)            | 0 ms (0%)           | 178 ms (7%)           | 2443 ± 753 ms | 101 ms                                | 842 ms                                      |
| poor      | Low-quality JPEG | 0 ms (0%)    | 0 ms (0%)       | 0 ms (0%) | 4 ms (0%)  | 0 ms (0%)                     | 1854 ms (95%)            | 0 ms (0%)           | 103 ms (5%)           | 1962 ± 545 ms | 100 ms                                | 0 ms                                        |
| poor      | Downscaled JPEG  | 0 ms (0%)    | 0 ms (0%)       | 0 ms (0%) | 6 ms (0%)  | 0 ms (0%)                     | 1831 ms (94%)            | 0 ms (0%)           | 105 ms (5%)           | 1942 ± 556 ms | 100 ms                                | 0 ms                                        |
| poor      | Progressive JPEG | 0 ms (0%)    | 0 ms (0%)       | 0 ms (0%) | 9 ms (0%)  | 0 ms (0%)                     | 1865 ms (93%)            | 0 ms (0%)           | 138 ms (7%)           | 2011 ± 554 ms | 100 ms                                | 366 ms                                      |

![Latency breakdown](../figures/fig5_latency_breakdown.png)

* The non-overlapping components sum exactly to the end-to-end latency. v2 never waits for ACKs or
  feedback.
* For ROI methods the fixed costs are:
  * sender detection, ≈105 ms;
  * the final receiver detection, ≈100–107 ms (paid by every method);
  * ≈50–70 ms waiting for a progressive inference that is still running when the last tile arrives.
* These fixed costs explain why ROI loses on a fast link and wins only once transmission dominates
  (60% of E2E at Moderate, 87% at Poor).
* Sender-side ROI selection, tiling and encoding together cost about 11 ms.
* Progressive inferences run in parallel with transmission. They are off the critical path, but they make
  early recognition possible.

## 4. Visual quality and detection at equal bytes (Table C, Figure 4)

### Table C — Visual quality and detection at equal transmitted bytes (content pass: every VisDrone2019-DET-val frame with ≥1 person)

Constrained link regime (Moderate and Poor presets produce identical content). Low-quality, downscaled and progressive JPEG were each encoded to the transmitted byte count of Fixed ROI for the same frame. Detections are those of the receiver on the actual reconstructed image.

| Method                           |   Frames | PSNR (dB)    | SSIM          | ROI-PSNR (dB)   | Transmitted bytes (KB)   |   Recall@0.25 |   mAP@0.5 |   Frames recognised (%) |
|:---------------------------------|---------:|:-------------|:--------------|:----------------|:-------------------------|--------------:|----------:|------------------------:|
| Original (reference)             |      531 | —            | —             | —               | —                        |         0.075 |     0.094 |                    28.8 |
| Full Image                       |      531 | 39.09 ± 2.49 | 0.975 ± 0.010 | 35.41 ± 2.16    | 136.2 ± 30.8             |         0.074 |     0.093 |                    29   |
| Fixed ROI                        |      531 | 27.95 ± 3.48 | 0.798 ± 0.083 | 27.84 ± 5.90    | 50.1 ± 30.7              |         0.074 |     0.093 |                    29.4 |
| Low-quality JPEG                 |      531 | 31.45 ± 5.44 | 0.870 ± 0.094 | 27.50 ± 5.23    | 50.1 ± 30.6              |         0.069 |     0.085 |                    25.4 |
| Downscaled JPEG                  |      531 | 30.27 ± 4.75 | 0.854 ± 0.103 | 25.79 ± 4.67    | 49.5 ± 29.4              |         0.069 |     0.086 |                    25   |
| Progressive JPEG                 |      531 | 31.52 ± 5.78 | 0.868 ± 0.099 | 27.57 ± 5.53    | 50.1 ± 30.6              |         0.069 |     0.085 |                    25.4 |
| Fixed ROI (sufficient bandwidth) |      531 | 39.09 ± 2.49 | 0.975 ± 0.010 | 35.41 ± 2.16    | 156.7 ± 32.1             |         0.074 |     0.093 |                    29   |

![Recall vs transmitted bytes](../figures/fig4_recall_vs_bytes.png)

**Detection.** Over all 531 frames with persons (13,969 labelled persons), constrained Fixed ROI transmits
on average **38.8% of the Full-Image bytes of the same frame** (mean per-frame ratio; ratio of means 36.8%). It keeps **99% of Full-Image recall** (0.0735 vs 0.0740), the same
mAP@0.5 (0.093) and the same share of recognised frames (29.4% vs 29.0%). Recall is close to Full Image
because the sender runs the same detector: the persons it can detect are exactly the regions sent at full
quality. On the 20 timed frames, 68.7% of ground-truth persons lie ≥50% inside full-quality ROI tiles.
At the same byte budget, all three conventional baselines lose about 7% of recall (0.0687–0.0688) and
about 9% of mAP (0.085–0.086).

**Visual quality.** The same baselines reach clearly higher whole-frame quality: PSNR 30.3–31.5 dB vs
27.95 dB and SSIM 0.85–0.87 vs 0.80. Inside ground-truth person boxes (ROI-PSNR), Fixed ROI (27.84 dB) is
only marginally above low-quality and progressive JPEG (27.50/27.57 dB). Many persons fall outside the
sender's ROI: **20.9% of frames get no ROI tile at all**, because YOLOv8n finds no person at confidence 0.15.

**Equal-byte matching.** Mean absolute deviation from the budget: Downscaled JPEG 0.94%, Low-quality JPEG 1.44%, Progressive JPEG 1.47%.

**Sufficient bandwidth.** Fixed ROI reproduces Full-Image pixels exactly (identical PSNR/SSIM) but costs
15% more bytes (156.7 vs 136.2 KB), the cost of the preview.

## 5. Deadline evaluation (Table D, Figure 3)

### Table D — Deadline evaluation (main experiment, deadline measured from t0)

Data by deadline: the receiver canvas is rebuilt from exactly the frames (or, for single-image methods, the byte prefix) that had arrived by t0 + deadline; late data are excluded. Recognition by deadline uses the real-time pipeline (inference included): a GT-matched person at conf ≥ 0.5 reported by t0 + deadline.

|   Deadline (s) | Network   | Method           |   ROI delivery (%) | ROI tiles received   | Recall@0.25 (data by deadline)   |   mAP@0.5 (data by deadline) |   Recognition by deadline (%) |   Complete image by deadline (%) | TTR of recognised (s)   |
|---------------:|:----------|:-----------------|-------------------:|:---------------------|:---------------------------------|-----------------------------:|------------------------------:|---------------------------------:|:------------------------|
|            0.5 | good      | Full Image       |              100   | —                    | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.251 ± 0.033           |
|            1   | good      | Full Image       |              100   | —                    | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.251 ± 0.033           |
|            2   | good      | Full Image       |              100   | —                    | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.251 ± 0.033           |
|            5   | good      | Full Image       |              100   | —                    | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.251 ± 0.033           |
|            0.5 | good      | Fixed ROI        |              100   | 19.3                 | 0.184 ± 0.000                    |                        0.203 |                            94 |                              100 | 0.328 ± 0.069           |
|            1   | good      | Fixed ROI        |              100   | 19.3                 | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.330 ± 0.071           |
|            2   | good      | Fixed ROI        |              100   | 19.3                 | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.330 ± 0.071           |
|            5   | good      | Fixed ROI        |              100   | 19.3                 | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.330 ± 0.071           |
|            0.5 | good      | Adaptive ROI     |              100   | 19.3                 | 0.184 ± 0.000                    |                        0.203 |                            94 |                              100 | 0.323 ± 0.064           |
|            1   | good      | Adaptive ROI     |              100   | 19.3                 | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.325 ± 0.067           |
|            2   | good      | Adaptive ROI     |              100   | 19.3                 | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.325 ± 0.067           |
|            5   | good      | Adaptive ROI     |              100   | 19.3                 | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.325 ± 0.067           |
|            0.5 | good      | Low-quality JPEG |              100   | —                    | 0.178 ± 0.000                    |                        0.203 |                            90 |                              100 | 0.265 ± 0.036           |
|            1   | good      | Low-quality JPEG |              100   | —                    | 0.178 ± 0.000                    |                        0.203 |                            90 |                              100 | 0.265 ± 0.036           |
|            2   | good      | Low-quality JPEG |              100   | —                    | 0.178 ± 0.000                    |                        0.203 |                            90 |                              100 | 0.265 ± 0.036           |
|            5   | good      | Low-quality JPEG |              100   | —                    | 0.178 ± 0.000                    |                        0.203 |                            90 |                              100 | 0.265 ± 0.036           |
|            0.5 | good      | Downscaled JPEG  |              100   | —                    | 0.178 ± 0.000                    |                        0.212 |                            90 |                              100 | 0.234 ± 0.030           |
|            1   | good      | Downscaled JPEG  |              100   | —                    | 0.178 ± 0.000                    |                        0.212 |                            90 |                              100 | 0.234 ± 0.030           |
|            2   | good      | Downscaled JPEG  |              100   | —                    | 0.178 ± 0.000                    |                        0.212 |                            90 |                              100 | 0.234 ± 0.030           |
|            5   | good      | Downscaled JPEG  |              100   | —                    | 0.178 ± 0.000                    |                        0.212 |                            90 |                              100 | 0.234 ± 0.030           |
|            0.5 | good      | Progressive JPEG |              100   | —                    | 0.180 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.252 ± 0.063           |
|            1   | good      | Progressive JPEG |              100   | —                    | 0.180 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.252 ± 0.063           |
|            2   | good      | Progressive JPEG |              100   | —                    | 0.180 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.252 ± 0.063           |
|            5   | good      | Progressive JPEG |              100   | —                    | 0.180 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.252 ± 0.063           |
|            0.5 | moderate  | Full Image       |               75.6 | —                    | 0.124 ± 0.000                    |                        0.142 |                             0 |                                0 | —                       |
|            1   | moderate  | Full Image       |               99.6 | —                    | 0.184 ± 0.000                    |                        0.203 |                            85 |                               95 | 0.738 ± 0.104           |
|            2   | moderate  | Full Image       |              100   | —                    | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.780 ± 0.157           |
|            5   | moderate  | Full Image       |              100   | —                    | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 0.780 ± 0.157           |
|            0.5 | moderate  | Fixed ROI        |               78.5 | 13.4                 | 0.180 ± 0.001                    |                        0.202 |                            79 |                               34 | 0.373 ± 0.074           |
|            1   | moderate  | Fixed ROI        |              100   | 19.3                 | 0.182 ± 0.000                    |                        0.203 |                           100 |                              100 | 0.432 ± 0.154           |
|            2   | moderate  | Fixed ROI        |              100   | 19.3                 | 0.182 ± 0.000                    |                        0.203 |                           100 |                              100 | 0.432 ± 0.154           |
|            5   | moderate  | Fixed ROI        |              100   | 19.3                 | 0.182 ± 0.000                    |                        0.203 |                           100 |                              100 | 0.432 ± 0.154           |
|            0.5 | moderate  | Adaptive ROI     |               79   | 14.3                 | 0.180 ± 0.001                    |                        0.203 |                            76 |                               35 | 0.371 ± 0.069           |
|            1   | moderate  | Adaptive ROI     |              100   | 19.3                 | 0.182 ± 0.000                    |                        0.203 |                           100 |                              100 | 0.430 ± 0.136           |
|            2   | moderate  | Adaptive ROI     |              100   | 19.3                 | 0.182 ± 0.000                    |                        0.203 |                           100 |                              100 | 0.430 ± 0.136           |
|            5   | moderate  | Adaptive ROI     |              100   | 19.3                 | 0.182 ± 0.000                    |                        0.203 |                           100 |                              100 | 0.430 ± 0.136           |
|            0.5 | moderate  | Low-quality JPEG |               96.1 | —                    | 0.161 ± 0.000                    |                        0.176 |                            30 |                               65 | 0.400 ± 0.059           |
|            1   | moderate  | Low-quality JPEG |              100   | —                    | 0.174 ± 0.000                    |                        0.201 |                            90 |                              100 | 0.550 ± 0.126           |
|            2   | moderate  | Low-quality JPEG |              100   | —                    | 0.174 ± 0.000                    |                        0.201 |                            90 |                              100 | 0.550 ± 0.126           |
|            5   | moderate  | Low-quality JPEG |              100   | —                    | 0.174 ± 0.000                    |                        0.201 |                            90 |                              100 | 0.550 ± 0.126           |
|            0.5 | moderate  | Downscaled JPEG  |               97   | —                    | 0.166 ± 0.000                    |                        0.193 |                            30 |                               75 | 0.400 ± 0.058           |
|            1   | moderate  | Downscaled JPEG  |              100   | —                    | 0.177 ± 0.000                    |                        0.212 |                            85 |                              100 | 0.538 ± 0.121           |
|            2   | moderate  | Downscaled JPEG  |              100   | —                    | 0.177 ± 0.000                    |                        0.212 |                            85 |                              100 | 0.538 ± 0.121           |
|            5   | moderate  | Downscaled JPEG  |              100   | —                    | 0.177 ± 0.000                    |                        0.212 |                            85 |                              100 | 0.538 ± 0.121           |
|            0.5 | moderate  | Progressive JPEG |               95.5 | —                    | 0.176 ± 0.000                    |                        0.2   |                            75 |                               64 | 0.301 ± 0.074           |
|            1   | moderate  | Progressive JPEG |              100   | —                    | 0.176 ± 0.000                    |                        0.201 |                            90 |                              100 | 0.353 ± 0.145           |
|            2   | moderate  | Progressive JPEG |              100   | —                    | 0.176 ± 0.000                    |                        0.201 |                            90 |                              100 | 0.353 ± 0.145           |
|            5   | moderate  | Progressive JPEG |              100   | —                    | 0.176 ± 0.000                    |                        0.201 |                            90 |                              100 | 0.353 ± 0.145           |
|            0.5 | poor      | Full Image       |               14.9 | —                    | 0.024 ± 0.006                    |                        0.023 |                             0 |                                0 | —                       |
|            1   | poor      | Full Image       |               23.5 | —                    | 0.041 ± 0.006                    |                        0.047 |                             0 |                                0 | —                       |
|            2   | poor      | Full Image       |               65.6 | —                    | 0.109 ± 0.010                    |                        0.125 |                             0 |                                0 | —                       |
|            5   | poor      | Full Image       |              100   | —                    | 0.184 ± 0.000                    |                        0.203 |                            95 |                              100 | 2.957 ± 0.698           |
|            0.5 | poor      | Fixed ROI        |                1.6 | 0.2                  | 0.076 ± 0.043                    |                        0.092 |                            15 |                                0 | 0.447 ± 0.029           |
|            1   | poor      | Fixed ROI        |               23.6 | 3.2                  | 0.140 ± 0.014                    |                        0.168 |                            54 |                                5 | 0.614 ± 0.142           |
|            2   | poor      | Fixed ROI        |               85.1 | 14.9                 | 0.178 ± 0.001                    |                        0.202 |                            95 |                               48 | 0.948 ± 0.435           |
|            5   | poor      | Fixed ROI        |              100   | 19.3                 | 0.182 ± 0.000                    |                        0.203 |                           100 |                              100 | 1.067 ± 0.679           |
|            0.5 | poor      | Adaptive ROI     |                1.4 | 0.2                  | 0.077 ± 0.044                    |                        0.094 |                            13 |                                0 | 0.437 ± 0.025           |
|            1   | poor      | Adaptive ROI     |               23.2 | 3.3                  | 0.137 ± 0.016                    |                        0.165 |                            49 |                                5 | 0.593 ± 0.131           |
|            2   | poor      | Adaptive ROI     |               83.3 | 15.3                 | 0.180 ± 0.001                    |                        0.203 |                            90 |                               31 | 0.972 ± 0.455           |
|            5   | poor      | Adaptive ROI     |              100   | 19.3                 | 0.183 ± 0.001                    |                        0.203 |                           100 |                              100 | 1.132 ± 0.655           |
|            0.5 | poor      | Low-quality JPEG |               26   | —                    | 0.027 ± 0.006                    |                        0.024 |                             0 |                                0 | —                       |
|            1   | poor      | Low-quality JPEG |               44.1 | —                    | 0.051 ± 0.012                    |                        0.054 |                             4 |                                6 | 0.980 ± 0.006           |
|            2   | poor      | Low-quality JPEG |               90.9 | —                    | 0.147 ± 0.012                    |                        0.167 |                            41 |                               54 | 1.499 ± 0.353           |
|            5   | poor      | Low-quality JPEG |              100   | —                    | 0.174 ± 0.000                    |                        0.201 |                            90 |                              100 | 1.975 ± 0.547           |
|            0.5 | poor      | Downscaled JPEG  |               25.9 | —                    | 0.033 ± 0.007                    |                        0.036 |                             0 |                                0 | —                       |
|            1   | poor      | Downscaled JPEG  |               44.6 | —                    | 0.059 ± 0.012                    |                        0.062 |                             4 |                                6 | 0.979 ± 0.012           |
|            2   | poor      | Downscaled JPEG  |               92.7 | —                    | 0.152 ± 0.010                    |                        0.177 |                            43 |                               61 | 1.526 ± 0.354           |
|            5   | poor      | Downscaled JPEG  |              100   | —                    | 0.177 ± 0.000                    |                        0.212 |                            85 |                              100 | 1.932 ± 0.571           |
|            0.5 | poor      | Progressive JPEG |               21.8 | —                    | 0.080 ± 0.038                    |                        0.1   |                             4 |                                0 | 0.316 ± 0.008           |
|            1   | poor      | Progressive JPEG |               43.9 | —                    | 0.135 ± 0.010                    |                        0.158 |                            42 |                                9 | 0.657 ± 0.197           |
|            2   | poor      | Progressive JPEG |               90.9 | —                    | 0.174 ± 0.002                    |                        0.2   |                            85 |                               55 | 1.002 ± 0.399           |
|            5   | poor      | Progressive JPEG |              100   | —                    | 0.176 ± 0.000                    |                        0.201 |                            92 |                              100 | 1.132 ± 0.604           |

![Recall vs deadline](../figures/fig3_recall_vs_deadline.png)

* **Moderate, 0.5 s deadline.**
  * ROI methods already deliver 78–79% of their ROI bytes, reach recall 0.180 on the data received, and
    recognise the person in 76–79% of trials.
  * Full Image has received 75.6% of its bytes. A partially decoded sequential JPEG still gives recall 0.124,
    but the real-time pipeline cannot analyse a partial sequential JPEG, so it recognises in 0% of trials.
  * Progressive JPEG reaches recall 0.176 and recognises in 75% of trials.
* **Poor, 1 s deadline.**
  * Fixed ROI recall 0.140 and recognition in 54% of trials; Full Image 0.041 and 0%; progressive JPEG
    0.135 and 42%.
* **Poor, 2 s deadline.**
  * ROI methods recognise in 90–95% of trials and progressive JPEG in 85%, against 41–43% for the
    single-shot baselines and 0% for Full Image.
* **5 s deadline.** Every method is complete.
* Late data never count: canvases are rebuilt from exactly the frames, or byte prefixes, delivered by
  t0 + deadline.

## 6. Bandwidth sweep and crossover (Tables E, E2; Figures 1, 2)

### Table E — Bandwidth sweep (one-way delay 25 ms, 0% loss)

E2E vs Full = mean E2E of the method / mean E2E of Full Image at the same bandwidth (<1: faster than Full).

|   Bandwidth (kbps) | Method       |   n | Actual throughput (kbps)   |   Utilisation (%) | E2E latency (s)   | TTR (s)       | Bytes (KB)   |   Recall@0.25 | E2E vs Full   |
|-------------------:|:-------------|----:|:---------------------------|------------------:|:------------------|:--------------|:-------------|--------------:|:--------------|
|                100 | Full Image   |  24 | 96 ± 0                     |              99.8 | 9.003 ± 1.767     | 9.003 ± 1.767 | 107.0 ± 21.3 |         0.312 | 1.00×         |
|                100 | Fixed ROI    |  24 | 91 ± 13                    |              94.8 | 6.673 ± 2.129     | 2.959 ± 2.870 | 72.3 ± 26.8  |         0.307 | 0.74×         |
|                100 | Adaptive ROI |  24 | 95 ± 1                     |             100.1 | 6.927 ± 2.649     | 2.701 ± 2.046 | 79.5 ± 31.9  |         0.31  | 0.77×         |
|                250 | Full Image   |  24 | 239 ± 0                    |              99.4 | 3.684 ± 0.708     | 3.684 ± 0.708 | 107.0 ± 21.3 |         0.312 | 1.00×         |
|                250 | Fixed ROI    |  24 | 238 ± 1                    |              99   | 2.692 ± 0.885     | 1.349 ± 1.173 | 72.3 ± 26.8  |         0.307 | 0.73×         |
|                250 | Adaptive ROI |  24 | 237 ± 2                    |              99.3 | 2.948 ± 1.068     | 1.310 ± 0.967 | 79.9 ± 32.1  |         0.31  | 0.80×         |
|                500 | Full Image   |  24 | 475 ± 1                    |              98.7 | 1.905 ± 0.348     | 1.905 ± 0.348 | 107.0 ± 21.3 |         0.312 | 1.00×         |
|                500 | Fixed ROI    |  24 | 465 ± 14                   |              96.7 | 1.497 ± 0.416     | 0.774 ± 0.591 | 72.3 ± 26.8  |         0.307 | 0.79×         |
|                500 | Adaptive ROI |  24 | 465 ± 14                   |              97.2 | 1.623 ± 0.550     | 0.824 ± 0.561 | 78.7 ± 32.7  |         0.307 | 0.85×         |
|               1000 | Full Image   |  24 | 887 ± 132                  |              92   | 1.113 ± 0.359     | 1.113 ± 0.359 | 107.0 ± 21.3 |         0.312 | 1.00×         |
|               1000 | Fixed ROI    |  24 | 918 ± 19                   |              95.4 | 0.883 ± 0.217     | 0.497 ± 0.303 | 72.3 ± 26.8  |         0.307 | 0.79×         |
|               1000 | Adaptive ROI |  24 | 900 ± 70                   |              94   | 0.977 ± 0.376     | 0.471 ± 0.204 | 77.9 ± 32.6  |         0.307 | 0.88×         |
|               2000 | Full Image   |  24 | 1819 ± 20                  |              94.4 | 0.576 ± 0.088     | 0.576 ± 0.088 | 107.0 ± 21.3 |         0.312 | 1.00×         |
|               2000 | Fixed ROI    |  24 | 1741 ± 70                  |              90.5 | 0.592 ± 0.113     | 0.378 ± 0.162 | 72.3 ± 26.8  |         0.307 | 1.03×         |
|               2000 | Adaptive ROI |  24 | 1741 ± 74                  |              90.8 | 0.601 ± 0.126     | 0.355 ± 0.112 | 75.0 ± 29.6  |         0.307 | 1.04×         |
|               4000 | Full Image   |  24 | 3128 ± 113                 |              81.2 | 0.379 ± 0.043     | 0.379 ± 0.043 | 107.0 ± 21.3 |         0.312 | 1.00×         |
|               4000 | Fixed ROI    |  24 | 3206 ± 119                 |              83.2 | 0.571 ± 0.061     | 0.338 ± 0.091 | 127.8 ± 24.7 |         0.312 | 1.51×         |
|               4000 | Adaptive ROI |  24 | 3200 ± 119                 |              83.2 | 0.566 ± 0.051     | 0.318 ± 0.074 | 127.8 ± 24.7 |         0.312 | 1.49×         |
|               8000 | Full Image   |  24 | 4288 ± 370                 |              55.6 | 0.304 ± 0.024     | 0.304 ± 0.024 | 107.0 ± 21.3 |         0.312 | 1.00×         |
|               8000 | Fixed ROI    |  24 | 4601 ± 370                 |              59.7 | 0.469 ± 0.043     | 0.311 ± 0.079 | 127.8 ± 24.7 |         0.312 | 1.54×         |
|               8000 | Adaptive ROI |  24 | 4574 ± 367                 |              59.4 | 0.472 ± 0.041     | 0.307 ± 0.063 | 127.8 ± 24.7 |         0.312 | 1.55×         |

### Table E2 — Crossover analysis (ratio ROI/Full per bandwidth)

Crossover = bandwidth where the ratio crosses 1 (log-linear interpolation between measured points).

| ROI method   | Metric              |   Crossover bandwidth (kbps) |   100 kbps |   250 kbps |   500 kbps |   1000 kbps |   2000 kbps |   4000 kbps |   8000 kbps |
|:-------------|:--------------------|-----------------------------:|-----------:|-----------:|-----------:|------------:|------------:|------------:|------------:|
| Fixed ROI    | End-to-end latency  |                         1840 |       0.74 |       0.73 |       0.79 |        0.79 |        1.03 |        1.51 |        1.54 |
| Fixed ROI    | Time-to-Recognition |                         7095 |       0.33 |       0.37 |       0.41 |        0.45 |        0.66 |        0.89 |        1.02 |
| Adaptive ROI | End-to-end latency  |                         1666 |       0.77 |       0.8  |       0.85 |        0.88 |        1.04 |        1.49 |        1.55 |
| Adaptive ROI | Time-to-Recognition |                         7695 |       0.3  |       0.36 |       0.43 |        0.42 |        0.62 |        0.84 |        1.01 |

![Latency vs bandwidth](../figures/fig1_latency_vs_bandwidth.png)

![Throughput vs bandwidth](../figures/fig2_throughput_vs_bandwidth.png)

**Why the crossover happens.** ROI pays two fixed costs per frame, and Full Image pays neither:
* ≈105 ms of sender-side detection;
* ≈50–70 ms at the receiver waiting for an in-flight progressive inference.

ROI's gain is the bytes it does not send, about 35 KB per frame on these frames. That saves 35 KB × 8 / R
seconds, which exceeds the fixed costs only below about 2 Mbps. The capacity rule adds a step change:
once rate × `detail_budget_s` (0.35 s) exceeds the full-quality tile bytes (capacity ratio ≥ 1, reached
here between 2 and 4 Mbps), ROI sends **every** tile at full quality **plus** the preview. ROI then
carries ~19% more bytes than Full Image, and its latency jumps to ~1.5× Full's.

Time-to-Recognition crosses much later than end-to-end latency. ROI can recognise from the 15 KB preview
and the first ROI tiles, while Full Image must wait for the whole frame. **ROI is therefore the better
choice for recognition up to ≈7 Mbps (Table E2: 7.1 Mbps Fixed, 7.7 Mbps Adaptive), but only up to ≈1.7–1.8 Mbps
for complete delivery (1.84 Mbps Fixed, 1.67 Mbps Adaptive).**

**Throughput.** Effective throughput during the transfer interval is 87–96% of the link up to 2 Mbps for
all methods. At 4–8 Mbps it falls to 54–80% for every method, Full Image included. The cause is real
TCP: CUBIC starts with a 10-segment window, and a 100–130 KB frame finishes within a few RTTs of slow
start. It is not a protocol defect. v1's "throughput" (Figure 2, open markers) was session goodput and
sat far below the link for ROI.

## 7. Time-varying and lossy links (Table H, Figure 9)

### Table H — Time-varying and lossy links (real TCP)

Profiles are defined in experiments/network_traces/network_profiles.json. Packet loss is real (the emulator drops IP packets); TCP retransmits, so the application always receives 100% of its bytes.

| Profile         | Method       |   n | E2E (s)       | TTR (s)       | Bytes (KB)   | TCP retransmitted segments   | Emulator drops (fwd)   |   App bytes delivered (%) | PSNR (dB)    |   Recall@0.25 |
|:----------------|:-------------|----:|:--------------|:--------------|:-------------|:-----------------------------|:-----------------------|--------------------------:|:-------------|--------------:|
| step_down       | Full Image   |  24 | 0.380 ± 0.047 | 0.380 ± 0.047 | 107.0 ± 21.3 | 0.0 ± 0.0                    | 0.0 ± 0.0              |                       100 | 41.54 ± 2.28 |         0.312 |
| step_down       | Fixed ROI    |  24 | 0.583 ± 0.061 | 0.357 ± 0.093 | 127.8 ± 24.7 | 0.0 ± 0.0                    | 0.0 ± 0.0              |                       100 | 41.54 ± 2.28 |         0.312 |
| step_down       | Adaptive ROI |  24 | 0.594 ± 0.064 | 0.335 ± 0.080 | 127.8 ± 24.7 | 0.0 ± 0.0                    | 0.0 ± 0.0              |                       100 | 41.54 ± 2.28 |         0.312 |
| step_down_early | Full Image   |  24 | 1.523 ± 0.507 | 1.523 ± 0.507 | 107.0 ± 21.3 | 9.4 ± 3.2                    | 9.4 ± 3.2              |                       100 | 41.54 ± 2.28 |         0.312 |
| step_down_early | Fixed ROI    |  24 | 3.327 ± 0.699 | 0.727 ± 0.981 | 127.8 ± 24.7 | 0.7 ± 1.0                    | 0.7 ± 1.0              |                       100 | 41.54 ± 2.28 |         0.312 |
| step_down_early | Adaptive ROI |  24 | 3.321 ± 0.707 | 0.596 ± 0.569 | 127.8 ± 24.7 | 0.4 ± 0.9                    | 0.4 ± 0.9              |                       100 | 41.54 ± 2.28 |         0.312 |
| fluctuating     | Full Image   |  24 | 0.845 ± 0.331 | 0.845 ± 0.331 | 107.0 ± 21.3 | 4.7 ± 7.2                    | 4.7 ± 7.2              |                       100 | 41.54 ± 2.28 |         0.312 |
| fluctuating     | Fixed ROI    |  24 | 0.921 ± 0.473 | 0.476 ± 0.312 | 72.3 ± 26.8  | 3.1 ± 5.2                    | 3.1 ± 5.2              |                       100 | 32.67 ± 4.68 |         0.307 |
| fluctuating     | Adaptive ROI |  24 | 0.827 ± 0.345 | 0.399 ± 0.157 | 76.6 ± 31.5  | 3.8 ± 6.8                    | 3.9 ± 7.0              |                       100 | 33.29 ± 5.02 |         0.307 |
| bursty_loss     | Full Image   |  24 | 1.035 ± 0.180 | 1.035 ± 0.180 | 107.0 ± 21.3 | 0.4 ± 0.5                    | 0.4 ± 0.5              |                       100 | 41.54 ± 2.28 |         0.312 |
| bursty_loss     | Fixed ROI    |  24 | 0.890 ± 0.229 | 0.538 ± 0.311 | 72.3 ± 26.8  | 0.6 ± 1.4                    | 0.6 ± 1.4              |                       100 | 32.67 ± 4.68 |         0.307 |
| bursty_loss     | Adaptive ROI |  24 | 0.953 ± 0.294 | 0.508 ± 0.216 | 78.5 ± 32.6  | 1.0 ± 2.0                    | 1.0 ± 2.0              |                       100 | 33.59 ± 5.18 |         0.307 |
| loss10          | Full Image   |  24 | 1.092 ± 0.530 | 1.092 ± 0.530 | 107.0 ± 21.3 | 7.8 ± 3.2                    | 7.7 ± 3.5              |                       100 | 41.54 ± 2.28 |         0.312 |
| loss10          | Fixed ROI    |  24 | 0.874 ± 0.322 | 0.507 ± 0.313 | 72.3 ± 26.8  | 5.2 ± 2.3                    | 5.1 ± 2.2              |                       100 | 32.67 ± 4.68 |         0.307 |
| loss10          | Adaptive ROI |  24 | 0.901 ± 0.440 | 0.471 ± 0.221 | 78.1 ± 32.2  | 5.7 ± 3.2                    | 6.0 ± 3.2              |                       100 | 33.47 ± 5.02 |         0.309 |

![Time-varying links](../figures/fig9_time_varying.png)

* **Packet loss is real here.** The emulator drops IP packets, and every drop shows up as a TCP
  retransmission. With 10% loss on the 8-frame subset, Full Image averaged 7.8 retransmitted segments
  against 7.7 emulator drops.
* **Application data are never lost.** The receiver obtained 100.0% of the application bytes in every
  trial, and PSNR under 10% loss is *identical* to the lossless runs (41.54 dB for Full Image on these
  frames). This is exactly why the earlier "10% loss" experiment saw no PSNR change. Over TCP, loss costs
  time — retransmission plus head-of-line blocking — and never pixels.
* **Under 10% loss and bursty loss, ROI keeps its advantage:** −20% / −14% end to end, and recognition
  about 2× sooner. It sends fewer packets, so fewer are lost.
* **Fluctuating link (2 Mbps / 0.3 Mbps square wave).** Fixed ROI is *slower* than Full end to end
  (0.92 vs 0.85 s), although it still recognises sooner. Its ≈0.1 s of sender-side detection delays the
  start of transmission into the slow half-period. Adaptive ROI is about equal to Full (0.83 vs 0.85 s).
* **Rate drops (step profiles).** The sender's capacity rule uses the nominal link rate; v2 does not
  measure the delivery rate during the transfer. In `step_down` the drop arrives after most transfers
  have finished, and ROI, having judged 4 Mbps sufficient, sends everything plus the preview: 0.58 vs
  0.38 s. When the rate instead falls to 300 kbps 0.25 s after configuration (`step_down_early`, i.e. mid-transfer), the stale decision is costly. Fixed and Adaptive ROI need 3.33 / 3.32 s against 1.52 s for Full Image, because they committed 127.8 KB instead of 107.0 KB. Both still recognise the person about 2× sooner (0.73 / 0.60 s vs 1.52 s). A measured rate estimate (e.g. `TCP_INFO.delivery_rate`) is the natural
  next step for Adaptive ROI.

## 8. Ablation study (Table F, Figure 7)

### Table F — Ablation study (Moderate preset: 1500 kbps, 25 ms, 0% loss)

One parameter varied per block; everything else at the v2 defaults. Downsampling rows ×1–×8 disable the preview-redundancy rule so that the background is actually sent at that factor (quality 32).

| Ablation         | Configuration             | Method       |   n |   Mean latency (s) |   SD (s) | TTR (s)       | Transmitted bytes (KB)   | Tiles sent   |   ROI tiles | Recall@0.25   |   mAP@0.5 |   PSNR (dB) |   ROI-PSNR (dB) |
|:-----------------|:--------------------------|:-------------|----:|-------------------:|---------:|:--------------|:-------------------------|:-------------|------------:|:--------------|----------:|------------:|----------------:|
| A Feedback       | enabled                   | Adaptive ROI |  24 |              0.715 |    0.195 | 0.398 ± 0.157 | 76.4 ± 32.3              | 22.1/40      |        20.8 | 0.307 ± 0.000 |     0.347 |       33.26 |           33.84 |
| A Feedback       | disabled                  | Adaptive ROI |  24 |              0.663 |    0.155 | 0.388 ± 0.150 | 72.3 ± 26.8              | 20.8/40      |        20.8 | 0.307 ± 0.000 |     0.346 |       32.67 |           33.23 |
| B Tile size      | 64 px                     | Fixed ROI    |  24 |              0.545 |    0.121 | 0.341 ± 0.062 | 47.0 ± 20.6              | 43.2/141     |        43.2 | 0.299 ± 0.000 |     0.344 |       30.61 |           31.89 |
| B Tile size      | 64 px                     | Adaptive ROI |  24 |              0.566 |    0.098 | 0.361 ± 0.088 | 47.4 ± 21.2              | 43.9/141     |        43.2 | 0.299 ± 0.000 |     0.344 |       30.66 |           31.89 |
| B Tile size      | 128 px (default)          | Fixed ROI    |  24 |              0.689 |    0.154 | 0.433 ± 0.207 | 72.3 ± 26.8              | 20.8/40      |        20.8 | 0.307 ± 0.000 |     0.346 |       32.67 |           33.23 |
| B Tile size      | 128 px (default)          | Adaptive ROI |  24 |              0.677 |    0.172 | 0.384 ± 0.148 | 77.2 ± 32.4              | 22.4/40      |        20.8 | 0.307 ± 0.000 |     0.347 |       33.38 |           33.84 |
| B Tile size      | 256 px                    | Fixed ROI    |  24 |              0.855 |    0.187 | 0.455 ± 0.253 | 104.4 ± 30.3             | 9.0/12       |         9   | 0.312 ± 0.000 |     0.347 |       37.59 |           35.31 |
| B Tile size      | 256 px                    | Adaptive ROI |  24 |              0.898 |    0.161 | 0.482 ± 0.238 | 109.1 ± 29.4             | 9.3/12       |         9   | 0.312 ± 0.000 |     0.347 |       37.89 |           35.87 |
| C Downsampling   | v2 default (preview only) | Fixed ROI    |  24 |              0.678 |    0.152 | 0.415 ± 0.206 | 72.3 ± 26.8              | 20.8/40      |        20.8 | 0.307 ± 0.000 |     0.346 |       32.67 |           33.23 |
| C Downsampling   | v2 default (preview only) | Adaptive ROI |  24 |              0.702 |    0.179 | 0.411 ± 0.162 | 76.4 ± 32.3              | 22.1/40      |        20.8 | 0.307 ± 0.000 |     0.347 |       33.26 |           33.84 |
| C Downsampling   | ×1 (full-res background)  | Fixed ROI    |  24 |              0.993 |    0.138 | 0.427 ± 0.218 | 127.8 ± 24.7             | 40.0/40      |        20.8 | 0.312 ± 0.000 |     0.347 |       41.54 |           36.67 |
| C Downsampling   | ×1 (full-res background)  | Adaptive ROI |  24 |              1     |    0.134 | 0.408 ± 0.144 | 127.8 ± 24.7             | 40.0/40      |        20.8 | 0.312 ± 0.000 |     0.347 |       41.54 |           36.67 |
| C Downsampling   | ×2, q32                   | Fixed ROI    |  24 |              0.691 |    0.137 | 0.429 ± 0.206 | 80.5 ± 23.9              | 40.0/40      |        20.8 | 0.307 ± 0.000 |     0.347 |       32.73 |           33.3  |
| C Downsampling   | ×2, q32                   | Adaptive ROI |  24 |              0.795 |    0.135 | 0.427 ± 0.154 | 89.1 ± 24.9              | 40.4/40      |        20.8 | 0.307 ± 0.000 |     0.347 |       33.71 |           33.9  |
| C Downsampling   | ×4, q32                   | Fixed ROI    |  24 |              0.664 |    0.16  | 0.419 ± 0.222 | 76.1 ± 25.9              | 40.0/40      |        20.8 | 0.307 ± 0.000 |     0.345 |       30.45 |           32.73 |
| C Downsampling   | ×4, q32                   | Adaptive ROI |  24 |              0.772 |    0.122 | 0.416 ± 0.148 | 87.8 ± 24.4              | 40.2/40      |        20.8 | 0.303 ± 0.000 |     0.346 |       31.75 |           33.39 |
| C Downsampling   | ×8, q32                   | Fixed ROI    |  24 |              0.701 |    0.157 | 0.427 ± 0.206 | 74.9 ± 26.5              | 40.0/40      |        20.8 | 0.312 ± 0.000 |     0.354 |       28.65 |           32.44 |
| C Downsampling   | ×8, q32                   | Adaptive ROI |  24 |              0.792 |    0.151 | 0.430 ± 0.175 | 88.5 ± 24.0              | 40.5/40      |        20.8 | 0.312 ± 0.000 |     0.353 |       30.29 |           33.15 |
| D ROI confidence | 0.05                      | Fixed ROI    |  24 |              0.726 |    0.156 | 0.446 ± 0.235 | 81.6 ± 25.4              | 23.0/40      |        23   | 0.307 ± 0.000 |     0.346 |       33.21 |           35.23 |
| D ROI confidence | 0.05                      | Adaptive ROI |  24 |              0.759 |    0.176 | 0.421 ± 0.174 | 85.5 ± 29.3              | 24.4/40      |        23   | 0.307 ± 0.000 |     0.347 |       33.89 |           35.62 |
| D ROI confidence | 0.15 (default)            | Fixed ROI    |  24 |              0.691 |    0.155 | 0.421 ± 0.188 | 72.3 ± 26.8              | 20.8/40      |        20.8 | 0.307 ± 0.000 |     0.346 |       32.67 |           33.23 |
| D ROI confidence | 0.15 (default)            | Adaptive ROI |  24 |              0.729 |    0.199 | 0.397 ± 0.143 | 77.2 ± 32.4              | 22.4/40      |        20.8 | 0.307 ± 0.000 |     0.347 |       33.38 |           33.84 |
| D ROI confidence | 0.25                      | Fixed ROI    |  24 |              0.624 |    0.136 | 0.372 ± 0.161 | 66.3 ± 22.7              | 19.4/40      |        19.4 | 0.307 ± 0.000 |     0.347 |       32.2  |           33.04 |
| D ROI confidence | 0.25                      | Adaptive ROI |  24 |              0.684 |    0.188 | 0.384 ± 0.128 | 74.6 ± 33.5              | 21.6/40      |        19.4 | 0.307 ± 0.000 |     0.347 |       33.18 |           33.78 |
| D ROI confidence | 0.40                      | Fixed ROI    |  24 |              0.599 |    0.129 | 0.369 ± 0.116 | 57.9 ± 22.1              | 16.9/40      |        16.9 | 0.286 ± 0.000 |     0.319 |       31.61 |           30.92 |
| D ROI confidence | 0.40                      | Adaptive ROI |  24 |              0.603 |    0.144 | 0.364 ± 0.100 | 59.9 ± 25.0              | 17.9/40      |        16.9 | 0.286 ± 0.000 |     0.319 |       31.98 |           31.05 |
| D ROI confidence | 0.50                      | Fixed ROI    |  24 |              0.592 |    0.145 | 0.388 ± 0.101 | 50.1 ± 22.1              | 13.9/40      |        13.9 | 0.264 ± 0.000 |     0.3   |       31.12 |           30.09 |
| D ROI confidence | 0.50                      | Adaptive ROI |  24 |              0.57  |    0.161 | 0.344 ± 0.072 | 53.3 ± 26.6              | 15.2/40      |        13.9 | 0.264 ± 0.000 |     0.299 |       31.74 |           30.35 |

![Ablations](../figures/fig7_ablation.png)

**Noise floor.** The default configuration appears three times in this table (tile 128, "v2 default", confidence 0.15). Its mean latency spans 0.678–0.691 s for Fixed ROI and 0.677–0.729 s for Adaptive ROI across these repeated batches, so latency differences below ~5% are within run-to-run noise. Byte and detection differences are deterministic.

* **A. Feedback.**
  * Enabled: 0.715 s, 76.4 KB. Disabled: 0.663 s, 72.3 KB.
  * Receiver feedback pulls in 5.7% more bytes, for +0.6 dB PSNR.
  * Detection is unchanged (recall 0.307 in both, mAP 0.347 vs 0.346), and TTR is unchanged within noise (0.398 vs 0.388 s).
  * On this data, feedback does not pay for itself.
* **B. Tile size.**
  * 64-px tiles hug the ROI more tightly: −35% bytes (47.0 vs 72.3 KB) and −21% latency (0.545 vs 0.689 s), for −2.6% recall (0.299 vs 0.307).
  * 256-px tiles approach the Full Image (104.4 KB, 0.855 s, PSNR 37.6 dB).
  * Header sharing keeps 141 small tiles cheap, which v1 could not afford.
* **C. Downsampling factor** (background actually sent at the factor, quality 32):
  * Sending no background (v2 default: the preview covers it) gives 72.3 KB and 32.67 dB.
  * ×2 costs +11% bytes for +0.06 dB.
  * ×4 and ×8 cost +3.8 / +2.6 KB yet **lower** PSNR by 2.2 / 4.0 dB, because they overwrite the better preview (audit finding C4).
  * ×1 (full-resolution background) is the "sufficient bandwidth" case: 127.8 KB, 0.993 s, 41.54 dB.
  * Recall is insensitive (0.307–0.312), because the background is not where the detector finds persons.
* **D. ROI confidence threshold** (Fixed ROI):
  * Raising it from 0.15 to 0.25 cuts bytes by 8% (66.3 vs 72.3 KB) and latency by about 10% (0.624 vs 0.691 s) with **no recall loss** (0.307).
  * At 0.40 and 0.50, recall drops by 7% and 14% (0.286 / 0.264).
  * Lowering it to 0.05 adds 13% bytes for no recall gain but a higher ROI-PSNR (35.2 dB).
  * 0.25 is a better operating point than the default 0.15 on this data.

## 9. Before vs after optimisation (Tables G, B2; Figure 8)

### Table G — Before vs after optimisation (same frames, same emulated links)

‘v1 as reported’: unmodified web /api/compare path with v1’s in-process application shaper (the setup that produced the original tables; classes person/boat/car/truck). ‘v1 real TCP’: unmodified v1 protocol over the emulated link with real kernel TCP (shaper bypassed). ‘v2’: optimised protocol, identical link.

| Network   | Method       | v1 as reported (app shaper): E2E s   | v1 as reported: bytes KB   |   v1 as reported: utilisation % | v1 real TCP: E2E s   | v1 real TCP: sender blocked waiting s   | v1 real TCP: TTR s   | v1 real TCP: bytes KB   |   v1 real TCP: PSNR | v2 real TCP: E2E s   | v2: TTR s   | v2: bytes KB   |   v2: PSNR | E2E speed-up v1→v2   |
|:----------|:-------------|:-------------------------------------|:---------------------------|--------------------------------:|:---------------------|:----------------------------------------|:---------------------|:------------------------|--------------------:|:---------------------|:------------|:---------------|-----------:|:---------------------|
| good      | Full Image   | 0.28 ± 0.02                          | 107.9 ± 22.3               |                              39 | 0.36 ± 0.03          | 0.42 ± 0.02                             | 0.31 ± 0.03          | 107.9 ± 21.3            |               41.54 | 0.24 ± 0.03          | 0.24 ± 0.03 | 107.0 ± 21.1   |      41.54 | 1.48×                |
| good      | Fixed ROI    | 2.11 ± 0.11                          | 138.4 ± 25.0               |                               7 | 2.45 ± 0.27          | 2.43 ± 0.26                             | 0.58 ± 0.29          | 138.4 ± 23.9            |               41.54 | 0.40 ± 0.06          | 0.30 ± 0.06 | 127.8 ± 24.4   |      41.54 | 6.07×                |
| good      | Adaptive ROI | 2.15 ± 0.18                          | 141.6 ± 25.8               |                               7 | 2.45 ± 0.29          | 2.42 ± 0.29                             | 0.61 ± 0.30          | 140.1 ± 23.3            |               41.54 | 0.41 ± 0.07          | 0.31 ± 0.07 | 127.8 ± 24.4   |      41.54 | 5.95×                |
| moderate  | Full Image   | 0.82 ± 0.11                          | 107.9 ± 22.3               |                              70 | 0.92 ± 0.11          | 0.95 ± 0.06                             | 0.85 ± 0.12          | 107.9 ± 21.3            |               41.54 | 0.74 ± 0.12          | 0.74 ± 0.12 | 107.0 ± 21.1   |      41.54 | 1.25×                |
| moderate  | Fixed ROI    | 3.35 ± 0.22                          | 112.5 ± 30.4               |                              18 | 3.13 ± 0.18          | 3.23 ± 0.18                             | 0.77 ± 0.36          | 88.0 ± 22.5             |               30.45 | 0.71 ± 0.14          | 0.44 ± 0.21 | 72.3 ± 26.5    |      32.67 | 4.43×                |
| moderate  | Adaptive ROI | 3.50 ± 0.29                          | 122.8 ± 34.2               |                              19 | 3.27 ± 0.24          | 3.34 ± 0.24                             | 0.79 ± 0.38          | 95.8 ± 26.6             |               30.07 | 0.75 ± 0.18          | 0.43 ± 0.16 | 76.4 ± 32.0    |      33.26 | 4.37×                |
| poor      | Full Image   | 2.77 ± 0.51                          | 107.9 ± 22.3               |                              89 | 3.27 ± 0.65          | 2.11 ± 0.56                             | 3.05 ± 0.61          | 107.9 ± 21.3            |               41.54 | 2.76 ± 0.54          | 2.76 ± 0.54 | 107.0 ± 21.1   |      41.54 | 1.19×                |
| poor      | Fixed ROI    | 6.09 ± 0.68                          | 112.0 ± 30.6               |                              42 | 5.61 ± 0.65          | 5.76 ± 0.56                             | 1.31 ± 0.69          | 87.0 ± 23.0             |               28.95 | 2.11 ± 0.70          | 1.12 ± 0.93 | 72.3 ± 26.5    |      32.67 | 2.65×                |
| poor      | Adaptive ROI | 8.08 ± 1.29                          | 123.3 ± 34.2               |                              35 | 7.45 ± 0.68          | 7.73 ± 0.67                             | 1.63 ± 0.94          | 96.3 ± 26.7             |               30.19 | 2.27 ± 0.79          | 1.04 ± 0.69 | 79.4 ± 31.6    |      33.6  | 3.28×                |

### Table B2 — Where the unmodified v1 protocol spends its time (real TCP, same emulated links)

Blocked waiting = total time the v1 sender spent inside Wire.receive (HELLO/READY handshake, every per-tile ACK and every per-window FEEDBACK). In v1 the transfer itself overlaps this wait, so it is the sender's idle time, not a pure overhead; the protocol overhead is the E2E difference to v2 in Table G. Receiver inference passes all lie on v1's critical path (the sender waits for the FEEDBACK that follows each pass).

| Network   | Method       |   n |   Sender prep: detection (ms) |   Sender prep: tiling+encoding (ms) |   Session READY→DONE_ACK (ms) |   Sender blocked waiting for ACK/FEEDBACK (ms) |   Receiver inference, all passes (ms) |   Receiver inference passes |   E2E, v1 definition (ms) |   Bytes (KB) |
|:----------|:-------------|----:|------------------------------:|------------------------------------:|------------------------------:|-----------------------------------------------:|--------------------------------------:|----------------------------:|--------------------------:|-------------:|
| good      | Full Image   |  24 |                             0 |                                   6 |                           350 |                                            417 |                                    98 |                         1   |                       356 |        107.9 |
| good      | Fixed ROI    |  24 |                           105 |                                  15 |                          2343 |                                           2429 |                                  1756 |                         6   |                      2451 |        138.4 |
| good      | Adaptive ROI |  24 |                           102 |                                  15 |                          2340 |                                           2424 |                                  1750 |                         6   |                      2446 |        140.1 |
| moderate  | Full Image   |  24 |                             0 |                                   6 |                           917 |                                            954 |                                    99 |                         1   |                       923 |        107.9 |
| moderate  | Fixed ROI    |  24 |                            99 |                                  13 |                          3032 |                                           3227 |                                  1675 |                         6   |                      3135 |         88   |
| moderate  | Adaptive ROI |  24 |                            99 |                                  13 |                          3168 |                                           3340 |                                  1696 |                         6   |                      3270 |         95.8 |
| poor      | Full Image   |  24 |                             0 |                                   6 |                          3265 |                                           2106 |                                    99 |                         1   |                      3271 |        107.9 |
| poor      | Fixed ROI    |  24 |                           100 |                                  12 |                          5505 |                                           5758 |                                  1707 |                         6   |                      5608 |         87   |
| poor      | Adaptive ROI |  24 |                            97 |                                  14 |                          7349 |                                           7726 |                                  1604 |                         5.8 |                      7450 |         96.3 |

![Before vs after](../figures/fig8_before_after.png)

**Same 8 frames, same emulated links.**
* **v2 vs unmodified v1 over real TCP.** v2 is 6.1× / 4.4× / 2.65× faster for Fixed ROI (Good / Moderate / Poor) and 6.0× / 4.4× / 3.3× for Adaptive ROI. Full Image gains 1.2–1.5×: v1's Full also paid the POLL/ACK/FEEDBACK/DONE exchange and the double JPEG encode.
* **Where v1's time went (Table B2).**
  * Every v1 ROI transfer ran about six receiver inference passes (~1.7 s in total) on the critical path, because the sender waits for the FEEDBACK that follows each pass.
  * The v1 sender spent nearly the whole session blocked waiting (2.43 s of 2.45 s at Good).
* **Bytes and quality.** v2 also sends fewer bytes for Fixed ROI at Moderate/Poor (72.3 vs 87–88 KB, −17–18%) at higher PSNR (32.67 vs 28.95–30.45 dB). v1 spent bytes on background tiles that degraded the preview, and on per-tile JPEG headers and JSON.
* **"v1 as reported".** The web path's in-process shaper with the web class set (person/boat/car/truck) shows the originally reported pattern:
  * ROI 2.1–8.1 s against 0.28–2.77 s for Full;
  * ROI link "utilisation" 7–42% against 39–89% for Full;
  * ROI sending *more* bytes than Full even at Moderate/Poor (112–123 KB vs 108 KB). Vehicles add ROI tiles, and adaptive upgrades resend tiles.

## Investigation of the earlier report's inconsistencies

**What was searched.** The report document itself (the one with Tables A–C and the conclusions) was not
in the upload. The search covered every file that was uploaded:
* all source files and documents (`*.py`, `*.md`, `*.js`, `*.html`);
* every numeric value in `examples/results/*.json` and `*.csv`, compared numerically with a rounding
  tolerance and also as a percentage.

None of the cited figures (1.96 s, 5.45 s, 6.95 s, 10.01 s, 38.7%, 0.7431, 0.5493) occurs anywhere in the
upload. These numbers therefore cannot be traced to any experimental record available here. The
per-item findings follow.

| # | Item in the earlier report | Where it actually comes from | Resolution |
|---|---|---|---|
| 1 | Conclusions cite **Actor001_a10_f0001**, but no table contains it | The frame appears only in two old smoke-test runs, under *different* link settings (5000 kbps/8 ms/0% and 6500 kbps/6 ms/1% with a rate schedule; `examples/results/20261120T051627Z-cdddbfd4.json`, `…052911Z-83da3282.json`). It never appears under the Good/Moderate/Poor presets used by the tables. In those runs Full Image never "recognised" the person (recognition `None` in 2/2 runs at threshold 0.5) while ROI did at 0.69–0.79 s. That asymmetry comes from the ROI-only crop refinement (audit E2) and from the recognition clock starting after the sender's processing (E1), not from transmission. The image file is not in the upload. | **Unsupported.** Statements about this frame should be removed from the conclusions. The frame cannot be re-run here. |
| 2 | **38.7%** in the conclusions, absent from the tables | No record. A value of this size matches one quantity measured here: over 531 VisDrone frames, constrained-regime Fixed ROI transmits **38.8%** of Full-Image bytes (Table C). This may be coincidence. | **Unverifiable as cited.** Replace with the measured, sourced figure (Table C) or remove. |
| 3 | SSIM **0.7431** and **0.5493** missing from Table C | No record. They are plausible for v1 ROI strategies at Moderate/Poor: v1 overwrites the preview with 1/4- and 1/6-scale background tiles (audit C4), and the unmodified code gives SSIM 0.64–0.89 on the bundled frames (`v1_diagnosis.json`). | **Unverifiable.** Superseded by Table C (548-frame content pass) and Table A (20 frames × 5 runs). |
| 4 | Missing experimental rows | Cannot be checked without the report. | Every new table is generated by `tools/analysis.py` from the raw rows. Each row shows its trial count n. Failed trials are recorded explicitly (main phase: see the run inventory). `tools/verify_tables.py` recomputes table cells independently. |
| 5 | Results based on 3 frames × 1 run | Confirmed: `docs/BENCHMARK_REPORT.md` and the smoke tests use 1–4 images and 1–2 runs. | Replaced by the 548-frame content pass and 20 frames × 5 runs timed (plus sweep, ablation, time-varying and before/after phases). |
| 6 | Reported latencies (Moderate 1.96 vs 5.45 s; Poor 6.95 vs 10.01 s) | Not in any file, but the **pattern** is reproduced by the unmodified web path. On the bundled frames: Moderate Full 1.35 s vs Fixed 3.74 s / Adaptive 4.02 s; Poor 5.00 vs 7.43 / 10.32 s. On the 8 timed frames (Table G): Moderate 0.82 vs 3.35 / 3.50 s; Poor 2.77 vs 6.09 / 8.08 s. The pattern comes from measurement and protocol defects (audit A1, A2, B1, B2), not from the ROI idea. | Superseded by Tables A and G. |
