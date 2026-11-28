# Evaluation and network modes

## Interpreting measurements

- **Completion time** runs from the sender's receipt of `READY` through receipt of `DONE_ACK`. This includes transfer, feedback, receiver inference, and application acknowledgement time. Sender encoding and sender inference finish before the measurement starts.
- **Time to recognition** uses the receiver clock from `READY` through the first completed inference with a selected class above the recognition threshold. For a labeled image, the detection must also overlap an annotation of the same class at IoU ≥ 0.50. Unlabeled images use detector confidence alone. Missing recognition remains empty, and the comparison shows the number of successful trials alongside the mean.
- **Bytes before recognition** are framed forward bytes consumed when the qualifying inference began. Framing and setup bytes are included. TCP/IP headers and kernel retransmissions are outside these counters.
- **Precision and recall** use greedy one-to-one class-matched IoU ≥ 0.50 on the final detections above the recognition threshold. Undefined values remain empty. AP uses confidence-ranked final detections above the lower detector threshold, 101 recall points, and either IoU 0.50 or the 0.50–0.95 range in 0.05 increments. AP averages over classes with positive annotations in the labeled trial set. It is a project metric with no COCO area ranges, ignore regions, or evaluation-specific max detections.
- **Final and ROI quality** use PSNR and SSIM against the source pixels. ROI uses each relevant ground-truth box and averages crops. Exact PSNR is infinite and is recorded with an exactness flag and a blank finite PSNR. Crops smaller than three pixels on either side have no SSIM.
- **Application retries** are deliberately resent frames after missed acknowledgements. **Simulated recovery bytes** quantify modeled segment retransmissions in the simulator. Actual TCP kernel retransmissions under external netem require separate capture or operating-system counters.

Keep source resolution, JPEG quality, detector, detection settings, delay, loss, and bandwidth the same across strategies. The runner rotates strategy order, reuses the same network seed within a repeat, and uses a fresh TCP connection for each trial. Frame boundaries differ by strategy, so the seeded loss simulation can produce different retry events across strategies even under the same configured conditions. Wall times vary with host load. Small samples and repeated frames of the same actor are appropriate for smoke testing.

A partial completion policy can improve time and bytes while leaving preview-quality regions on the canvas. Compare coverage and ROI quality alongside timing if that policy is selected.

## Cross-platform application simulation

This mode sleeps before each frame to model per-direction serialization delay, a per-frame one-way delay, uniform jitter, and the delay and bytes due to independently modeled 1,460-byte segment recovery. The actual TCP byte stream remains intact. A configured bandwidth schedule updates the sender's pacing and adaptive byte budget at frame boundaries. The network panel reports configured impairments separately from application throughput sampled from actual socket counters. The same mode runs on Linux, macOS, and Windows.

Direct mode uses the same real TCP protocol without application shaping. An already configured OS qdisc can still affect direct mode.

## Linux tc/netem

Use a test machine or isolated network namespace. Loopback commands affect other loopback traffic too. First check the interface and its existing root qdisc. Apply the following only where changing the qdisc is authorized.

```bash
tc qdisc show dev lo
sudo tc qdisc replace dev lo root handle 81: netem delay 25ms 5ms loss 1% rate 2mbit
tc -s qdisc show dev lo
aeropriority netem --interface lo
aeropriority experiment --network netem --interface lo --limit 2
sudo tc qdisc del dev lo root handle 81:
```

The example configures a one-way egress delay with jitter, random packet loss, and a 2 Mbit/s rate. Loopback traverses the same qdisc in both directions. On a LAN use the egress interface or isolated traffic class appropriate to each endpoint. A combined one-way constraint may require separate device configuration on each host. Applying and removing a qdisc normally requires administrator privileges or `CAP_NET_ADMIN`.

The dashboard's **Check qdisc** button and the CLI inspection command report what they observe, including missing `tc` or missing qdiscs. The application never changes system qdiscs. External netem was inspected during development, and the cloud environment did not grant the capability needed to apply an impairment. The bundled performance results use application simulation.
