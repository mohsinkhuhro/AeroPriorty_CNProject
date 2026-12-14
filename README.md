# AeroPriority CNProject

> **Audit update (Dec 2026).**
> * Protocol v2 (`aeropriority/transport_v2.py`) is now the default in the web API.
> * The v1 application shaper pipelines propagation delay.
> * `tools/` holds the real-TCP link emulator, the experiment runner and the analysis.
> * The original v1 protocol is kept for comparison: send `"protocol": "v1"` to the API.
>
> See `final_submission/README.md` and `final_submission/reports/` for the audit and the corrected results.


**Feedback-Driven, Bandwidth-Aware ROI Image Transmission for Drone Networks**

AeroPriority transmits aerial RGB, grayscale, and 16-bit thermal images over TCP using YOLOv8 ONNX object detection, region-level quality allocation, and adaptive scheduling.

- **Sufficient bandwidth:** Transmits the complete original-quality image.
- **Limited bandwidth:** Preserves important objects (and surrounding context) at native resolution and high quality while downsampling background regions to save bandwidth, then reconstructs the complete scene at the receiver.

---

## Architecture

- `app.py` — Vercel-compatible stateless Flask entrypoint (`GET /`, `GET /api/health`, `GET /api/samples`, `POST /api/simulate`, `POST /api/compare`).
- `web/` — Responsive HTML/CSS/JS frontend (`index.html`, `style.css`, `app.js`).
- `aeropriority/` — Core modules:
  - `core.py` — Image loading, 16-bit thermal TIFF preservation, tile grid math, `TransferConfig` validation.
  - `protocol.py` — Framed TCP wire protocol (`HELLO`, `INIT`, `READY`, `PREVIEW`, `FULL`, `TILE`, `ACK`, `POLL`, `FEEDBACK`, `DONE`) and `Network` link shaping.
  - `detection.py` — CPU ONNX Runtime YOLOv8n inference (`models/yolov8n.onnx`).
  - `scheduling.py` — Fixed ROI ordering, receiver feedback generation, hint fusion, and 5-factor adaptive priority scoring.
  - `transport.py` — Independent sender/receiver TCP engines, background downsampling, progressive reconstruction, and verified recognition stopping.
  - `evaluation.py` — PSNR, pure-NumPy SSIM, ROI quality, background quality, precision/recall/F1/mAP.
  - `datasets.py` — NOMAD, AFO, and WiSARD dataset loaders.
  - `dashboard.py` & `cli.py` — Local stateful dashboard and standalone `send`/`receive` CLI tools.

---

## Local Installation & Execution

### Windows PowerShell
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

### Linux / macOS
```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:8000` in your browser.

For standalone two-terminal TCP sender/receiver execution:
```powershell
# Terminal 1 (Sender)
python -m aeropriority send uploads/ab6fa376e86f4525a0f8dc0bbfdca7e9.png --host 127.0.0.1 --port 8765 --kbps 1500 --delay 25

# Terminal 2 (Receiver)
python -m aeropriority receive --host 127.0.0.1 --port 8765 --output runs/reconstructed.png
```

---

## API Documentation

- `GET /api/health` — Returns runtime status and `model_ready`.
- `GET /api/samples` — Lists bundled sample aerial images.
- `GET /api/samples/<sample_id>/image` — Returns JPEG preview of a sample image.
- `POST /api/simulate` — Runs a genuine loopback TCP transmission (`multipart/form-data` or JSON with `image` or `sample_id`, `strategy`, `kbps`, `delay_ms`, `loss_pct`). Returns real metrics, detections, and base64 reconstructed image + downloadable PNG.
- `POST /api/compare` — Runs `full`, `fixed`, and `adaptive` strategies under identical settings and returns side-by-side metrics.

---

## Vercel Deployment (Free Hobby Plan)

1. Import `https://github.com/mohsinkhuhro/AeroPriorty_CNProject` in Vercel.
2. **Framework Preset:** Other / Python (zero-config `app.py`).
3. **Root Directory:** `.` (repository root).
4. **Build & Install Command:** Default (`pip install -r requirements.txt`).
5. **Environment Variables (optional):** `AEROPRIORITY_MAX_EDGE=1024` (see `.env.example`).

### Known Serverless Limitations
- Vercel's Python runtime is stateless and time-bounded per HTTP request; therefore `/api/simulate` and `/api/compare` execute the loopback TCP transfer synchronously within the request and cap simulation long-edge dimensions at `AEROPRIORITY_MAX_EDGE` (default `1024 px`) to stay within Hobby execution limits.
- Linux `tc/netem` kernel shaping is unavailable in serverless containers; link conditions use `Network(mode="application")`.

---

## Testing

```powershell
python -m pytest -v
```
