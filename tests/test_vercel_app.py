"""Deployment, API, and serverless compatibility tests for AeroPriority CNProject."""

from __future__ import annotations

import base64
import io
import unittest
from pathlib import Path

from PIL import Image

from app import app


class VercelAppTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_frontend_and_health_endpoints(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/static/app.js").status_code, 200)
        self.assertEqual(self.client.get("/static/style.css").status_code, 200)

        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        body = health.get_json()
        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["model_ready"])
        self.assertEqual(body["runtime"], "serverless")

    def test_samples_and_404_handling(self):
        resp = self.client.get("/api/samples")
        self.assertEqual(resp.status_code, 200)
        items = resp.get_json()["items"]
        self.assertGreater(len(items), 0)
        self.assertEqual(self.client.get(items[0]["preview_url"]).status_code, 200)
        self.assertEqual(self.client.get("/api/samples/nonexistent/image").status_code, 404)
        self.assertEqual(self.client.get("/api/does-not-exist").status_code, 404)

    def test_simulate_high_vs_low_bandwidth_and_png_download(self):
        items = self.client.get("/api/samples").get_json()["items"]
        sample_id = next((i["id"] for i in items if i["name"].startswith("ab6fa")), items[0]["id"])

        hi = self.client.post("/api/simulate", json={
            "sample_id": sample_id,
            "strategy": "adaptive",
            "kbps": 50000,
            "delay_ms": 5,
            "loss_pct": 0,
            "detail_budget_s": 2.0,
        })
        self.assertEqual(hi.status_code, 200, hi.get_json())
        hi_data = hi.get_json()

        lo = self.client.post("/api/simulate", json={
            "sample_id": sample_id,
            "strategy": "adaptive",
            "kbps": 350,
            "delay_ms": 5,
            "loss_pct": 0,
            "detail_budget_s": 0.35,
        })
        self.assertEqual(lo.status_code, 200, lo.get_json())
        lo_data = lo.get_json()

        self.assertLess(lo_data["bytes_sent"], hi_data["bytes_sent"])
        self.assertGreater(lo_data["data_reduction_pct"], 0)
        self.assertEqual([lo_data["width"], lo_data["height"]], [hi_data["width"], hi_data["height"]])
        png_bytes = base64.b64decode(lo_data["reconstructed_png_b64"])
        rec_img = Image.open(io.BytesIO(png_bytes))
        self.assertEqual(rec_img.format, "PNG")
        self.assertEqual(rec_img.size, (lo_data["width"], lo_data["height"]))

    def test_simulate_multipart_upload(self):
        buf = io.BytesIO()
        Image.new("RGB", (320, 240), (40, 90, 140)).save(buf, "PNG")
        buf.seek(0)
        resp = self.client.post("/api/simulate", data={
            "image": (buf, "synthetic.png"),
            "strategy": "fixed",
            "kbps": "2000",
            "delay_ms": "5",
            "loss_pct": "0",
        }, content_type="multipart/form-data")
        self.assertEqual(resp.status_code, 200, resp.get_json())
        data = resp.get_json()
        self.assertEqual((data["width"], data["height"]), (320, 240))

    def test_compare_three_strategies(self):
        items = self.client.get("/api/samples").get_json()["items"]
        resp = self.client.post("/api/compare", json={
            "sample_id": items[0]["id"],
            "kbps": 4000,
            "delay_ms": 5,
            "loss_pct": 0,
        })
        self.assertEqual(resp.status_code, 200, resp.get_json())
        results = resp.get_json()["results"]
        self.assertEqual([r["strategy"] for r in results], ["full", "fixed", "adaptive"])

    def test_invalid_inputs_return_400(self):
        items = self.client.get("/api/samples").get_json()["items"]
        sid = items[0]["id"]
        self.assertEqual(self.client.post("/api/simulate", json={"sample_id": "bad"}).status_code, 400)
        self.assertEqual(self.client.post("/api/simulate", json={"sample_id": sid, "strategy": "unknown"}).status_code, 400)
        self.assertEqual(self.client.post("/api/simulate", json={"sample_id": sid, "kbps": -10}).status_code, 400)
        self.assertEqual(self.client.post("/api/simulate", json={"sample_id": sid, "loss_pct": 100}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
