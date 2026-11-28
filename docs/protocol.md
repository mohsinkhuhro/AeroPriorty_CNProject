# TCP wire protocol and adaptive scheduling

Both endpoints use Python stream sockets. The sender listens, and the ground station connects. Within a transfer each endpoint owns one reader and one writer, arranged sequentially. Each frame begins with two unsigned 32-bit big-endian lengths. They give the size of the UTF-8 JSON object and the following binary payload, respectively. The limits are 1 MiB of JSON and 132 MiB of payload. The decoder retains partially received bytes across read deadlines. Coordinates use zero-based pixels with exclusive right and bottom edges.

## Messages

JSON always includes a `type` string. Frames without an image body have a zero payload length.

| Type | Direction | Fields besides `type` | Body |
|---|---|---|---|
| `HELLO` | R → S | `version` | — |
| `INIT` | S → R | `version`, `session`, `name`, `dataset`, `modality`, `width`, `height`, `mode`, `encoding`, `config`, `network`, `netem`, `hints` | — |
| `READY` | R → S | — | — |
| `PREVIEW` | S → R | `width`, `height`, `encoding` | Encoded preview |
| `FULL` | S → R | `id=-1`, `encoding` | Encoded original frame |
| `TILE` | S → R | `id`, `x`, `y`, `width`, `height`, `encoding`, `priority` | Encoded detail tile |
| `ACK` | R → S | `id` | — |
| `POLL` | S → R | `round` | — |
| `FEEDBACK` | R → S | `round`, `requests`, `detections`, `recognized` | — |
| `DONE` | S → R | `reason`, `acknowledged`, `application_retries`, `application_recovery_bytes`, `simulated_recovery_bytes`, `simulated_segment_retries` | — |
| `DONE_ACK` | R → S | — | — |
| `CANCEL` | Either | — | — |
| `ERROR` | Either | `message` | — |

Protocol version 1 derives tile IDs in row-major order from the original size and configured tile dimensions. Edge tiles preserve partial widths and heights. The encoder uses JPEG for RGB and 8-bit luminance. Two-channel luminance-alpha, RGBA, and unsigned 16-bit luminance use lossless PNG. PNG previews and tiles preserve those modes. Metadata and decoded image dimensions, mode, and encoder are checked against the shared grid and session.

A detection stores `box=[x1,y1,x2,y2]`, `label`, and `confidence`. Requests are pairs of tile ID and urgency from zero to one. The preview receives round-zero feedback. In each later round, the sender writes a window of detail frames plus a poll. The receiver decodes, places, and acknowledges each tile before responding to the poll with current detections and requests. An acknowledgement only counts after the sender reads it. Missing acknowledgements trigger bounded application retries after the feedback arrives. The receiver discards duplicate image bodies after validating their metadata and responds with another ACK. Transfer errors end the session. The stop control attempts to send `CANCEL` at a frame boundary and closes the socket. `DONE_ACK` closes a successful session. The raw TCP stack performs its own delivery recovery beneath the message layer.

## Scheduling

The fixed strategy assigns overlapping tiles the highest class importance among their sender detections, then sorts by descending importance and ascending tile ID. That ordering stays fixed throughout the transfer.

The adaptive receiver identifies candidates below the recognition threshold or with a projected native-detail short side below 24 pixels. It requests intersecting tiles and nearby detail for context. Receiver detections dominate the request path. When the receiver has no outstanding candidate requests it can use the sender's original detections as lower-urgency hints. If all detections are empty, the scheduler proceeds with bandwidth fitness and deterministic tile-ID tie breaking.

The sender combines the receiver's latest detections with non-overlapping sender hints. For an unacknowledged tile, it computes

```text
score = w1 * importance + w2 * uncertainty + w3 * request
      + w4 * spatial_relevance + w5 * bandwidth_fitness
```

Each term is normalized to the interval from zero to one. Importance and uncertainty use the largest relevance-weighted value across nearby detections. Person importance starts at 1.00, boat and kayak at 0.80, sailboat and wind/sup-board at 0.70, and buoy at 0.55. Other selected classes start at 0.65. Uncertainty uses one minus the detector confidence. Spatial relevance begins at 0.65 for overlapping regions and increases with overlap area up to 1. Nearby disjoint regions get up to 0.50, falling to zero one tile width away. The request term uses maximum current urgency for an ID. Replaced feedback can lower priorities and acknowledged IDs never re-enter the candidate set.

Bandwidth fitness is the ratio of the current window byte budget to encoded tile size, capped at one. The sender targets 300 ms of configured application bandwidth per window, capped by the maximum tile count, and always admits at least one tile. With application simulation it recomputes this cap from the active bandwidth schedule at each poll. In external netem mode it estimates delivery from bytes and the previous window's time to acknowledgement. In direct mode it uses the maximum window size. Defaults of 0.28, 0.17, 0.32, 0.13, and 0.10 are tunable heuristics. The five configured values are normalized by their sum.

The ground station analyzes the native-size preview, revisits the mixed-resolution canvas at the configured checkpoint stride, and analyzes the completed canvas. At progressive checkpoints it can re-run YOLO on up to three uncertain or small candidate crops for which most of the region already has native detail. All three strategies use the same global final-pass detector and thresholds. Recognition is observable at inference checkpoints and includes their computation time.

## Blurred background mode

With `completion=roi`, the preview is blurred before encoding. For unsigned 16-bit thermal data the preview uses additional downsampling. The sender schedules only tiles that overlap a sender or receiver detection or appear in the current receiver requests. It reports `reason=roi` when no eligible tiles remain before full coverage. Pixels outside the delivered tiles retain the preview detail.

With `completion=bandwidth`, the sender uses the same preview and sends the critical tiles first. At each scheduling window, the sender estimates capacity as the current link rate multiplied by the configured detail budget (2 seconds by default). After accounting for bytes already sent since the receiver became ready, including simulated retransmissions, it sends background tiles when they fit the remaining allowance. This estimate reserves space for each tile's metadata. Actual elapsed time also includes latency and processing. The image begins sharpest at the detected and requested regions and gains background detail as more tiles arrive. `reason=bandwidth` indicates a completed partial reconstruction. `reason=all` indicates that every tile arrived. Simulated bandwidth of 0 and direct TCP have no byte limit. Use `--completion all` for full coverage under a finite rate. Update both endpoints before using the new completion mode on separate computers.
