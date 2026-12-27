import base64
import http.client
import io
import json
import threading
import unittest
from contextlib import closing
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from pour_over import web
from pour_over.coffeegrindsize import (
    analyze_clusters_with_params,
    build_default_analysis_params,
    threshold_source_image,
)

CUSTOM = {"temperature": 88, "pours": [[0, 60, 10], [45, 240, 35]]}


def _make_synthetic_image(width=240, height=200, spots=None) -> Image.Image:
    """產生純程式繪製的合成咖啡粉照片，不依賴任何外部圖檔。"""
    img = Image.new("RGB", (width, height), (236, 236, 236))
    draw = ImageDraw.Draw(img)
    if spots is None:
        spots = [
            (45, 45, 65, 63),
            (110, 55, 134, 73),
            (175, 60, 193, 82),
            (75, 130, 101, 154),
            (165, 135, 189, 159),
        ]
    for x0, y0, x1, y1 in spots:
        draw.ellipse((x0, y0, x1, y1), fill=(48, 36, 28))
    return img


def _encode_image(img: Image.Image, fmt: str = "PNG", **save_kwargs) -> str:
    buf = io.BytesIO()
    img.save(buf, format=fmt, **save_kwargs)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class WebPhotoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = web.make_server(0)
        cls.thread = threading.Thread(target=cls.server.serve_forever)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def request(self, path, body=None, status=200, **headers):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=15)
        self.addCleanup(conn.close)
        if body is not None:
            headers.setdefault("Content-Type", "application/json")
        conn.request("GET" if body is None else "POST", path, body, headers)
        response = conn.getresponse()
        self.assertEqual(response.status, status)
        data = response.read()
        return json.loads(data) if response.getheader("Content-Type", "").startswith("application/json") else data

    def test_synthetic_threshold_detect_and_roundtrip_to_psd_and_brew(self):
        baseline_before = self.request("/baseline")
        img = _make_synthetic_image()
        b64 = _encode_image(img, "PNG")

        thr = self.request("/photo/threshold", json.dumps({"image_base64": b64, "threshold": 58.8}))
        self.assertEqual((thr["width"], thr["height"]), (240, 200))
        self.assertGreater(thr["thresholded_pixels"], 0)
        self.assertFalse(thr["roi_required"])
        self.assertFalse(thr["exceeds_detect_workload"])
        preview_img = Image.open(io.BytesIO(base64.b64decode(thr["preview_png_base64"])))
        self.assertEqual(preview_img.format, "PNG")

        det = self.request(
            "/photo/detect",
            json.dumps({"image_base64": b64, "pixel_scale": 20.0, "threshold": 58.8}),
        )
        self.assertEqual((det["width"], det["height"]), (240, 200))
        self.assertEqual(det["particle_count"], 5)
        self.assertEqual(len(det["clusters"]), 5)
        self.assertGreater(det["surface_sum_px2"], 0.0)
        outlines_img = Image.open(io.BytesIO(base64.b64decode(det["outlines_png_base64"])))
        self.assertEqual(outlines_img.format, "PNG")
        for item in det["clusters"]:
            for key in ("id", "x", "y", "bbox", "surface", "roundness", "short_axis", "long_axis", "volume"):
                self.assertIn(key, item)
            self.assertEqual(len(item["bbox"]), 4)

        # 輸出 CSV 必須直接相容第一階段 POST /psd 與 POST /simulate-psd。
        psd = self.request("/psd", json.dumps({"csv": det["csv"], "filename": "photo_sample.csv"}))
        self.assertEqual(psd["particle_count"], 5)
        self.assertAlmostEqual(psd["pixel_scale_px_per_mm"], 20.0, places=9)

        sim = self.request("/simulate-psd", json.dumps({**CUSTOM, "csv": det["csv"]}))
        self.assertEqual(sim["volume_time"], 180)
        self.assertTrue(sim["valid_cup"])
        self.assertEqual(self.request("/baseline"), baseline_before)

    def test_roi_filters_particles_and_matches_full_image_polygon_exact(self):
        spots = [
            (30, 40, 48, 58),     # 左側（ROI 外）
            (35, 130, 55, 150),   # 左側（ROI 外）
            (150, 40, 170, 60),   # 右側（ROI 內）
            (185, 95, 207, 117),  # 右側（ROI 內）
            (155, 145, 179, 169), # 右側（ROI 內）
        ]
        img = _make_synthetic_image(width=260, height=220, spots=spots)
        roi = [[125, 15], [245, 15], [245, 205], [125, 205]]
        b64 = _encode_image(img, "PNG")

        det = self.request(
            "/photo/detect",
            json.dumps({"image_base64": b64, "pixel_scale": 25.0, "threshold": 58.8, "roi": roi}),
        )
        self.assertEqual(det["particle_count"], 3)
        for item in det["clusters"]:
            # 座標必須維持原始全圖像素座標系。
            self.assertGreater(item["x"], 125.0)
            self.assertLess(item["x"], 245.0)

        # 與直接對完整原圖執行 upstream threshold + analyze_clusters 逐項比對。
        closed = roi + [roi[0]]
        poly_a = np.array([p[0] for p in closed], dtype=float)
        poly_b = np.array([p[1] for p in closed], dtype=float)
        params = build_default_analysis_params()
        thr_ref = threshold_source_image(img, params.threshold, polygon_alpha=poly_a, polygon_beta=poly_b)
        res_ref = analyze_clusters_with_params(
            thr_ref.blue_channel, thr_ref.background_median, thr_ref.mask_threshold,
            img.size, params, thr_ref.mask_threshold_edge,
        )
        self.assertEqual(det["particle_count"], res_ref.nclusters)
        self.assertAlmostEqual(det["surface_sum_px2"], float(res_ref.surfaces.sum()), places=9)
        self.assertEqual([c["surface"] for c in det["clusters"]], res_ref.surfaces.tolist())
        self.assertEqual([c["x"] for c in det["clusters"]], res_ref.ymeans.tolist())
        self.assertEqual([c["y"] for c in det["clusters"]], res_ref.xmeans.tolist())

    def test_jpeg_exif_orientation_and_scale_proportionality(self):
        # 製作 160x100 JPEG 並標記 EXIF Orientation=6（順時針轉 90° 後應為 100x160）。
        raw_img = _make_synthetic_image(width=160, height=100, spots=[(60, 35, 84, 59)])
        exif = raw_img.getexif()
        exif[274] = 6
        b64 = _encode_image(raw_img, "JPEG", quality=95, exif=exif.tobytes())

        det_a = self.request(
            "/photo/detect",
            json.dumps({"image_base64": b64, "pixel_scale": 20.0, "threshold": 58.8}),
        )
        self.assertEqual((det_a["width"], det_a["height"]), (100, 160))
        self.assertEqual(det_a["particle_count"], 1)

        det_b = self.request(
            "/photo/detect",
            json.dumps({"image_base64": b64, "pixel_scale": 40.0, "threshold": 58.8}),
        )
        # 改變 pixel_scale 不得改變像素面積，僅使物理直徑減半。
        self.assertEqual(det_a["surface_sum_px2"], det_b["surface_sum_px2"])
        psd_a = self.request("/psd", json.dumps({"csv": det_a["csv"]}))
        psd_b = self.request("/psd", json.dumps({"csv": det_b["csv"]}))
        self.assertAlmostEqual(psd_a["d32_mm"] / psd_b["d32_mm"], 2.0, places=9)

    def test_invalid_images_params_and_workload_limits(self):
        img = _make_synthetic_image(width=120, height=100)
        b64 = _encode_image(img, "PNG")

        # 不支援格式（GIF、BMP）與損毀／非影像位元組應拒絕。
        gif_b64 = _encode_image(img, "GIF")
        bmp_b64 = _encode_image(img, "BMP")
        bad_payloads = [
            {"image_base64": "!!!not-base64!!!"},
            {"image_base64": base64.b64encode(b"").decode("ascii")},
            {"image_base64": base64.b64encode(b"<svg></svg>").decode("ascii")},
            {"image_base64": gif_b64},
            {"image_base64": bmp_b64},
            {"image_base64": b64, "threshold": 0},
            {"image_base64": b64, "threshold": 100},
            {"image_base64": b64, "roi": [[10, 10], [50, 10]]},
            {"image_base64": b64, "roi": [[10, 10], [50, 10], [90, 10]]},  # 零面積退化多邊形
            {"image_base64": b64, "roi": [[-5, 10], [50, 10], [50, 50]]},
            {"image_base64": b64, "path": "/etc/passwd"},
            # Reviewer #6：非字串／不可雜湊的模式值（list / dict / int）須轉為 400 JSON，不可拋 TypeError。
            {"image_base64": b64, "params": {"preprocess_mode": []}},
            {"image_base64": b64, "params": {"threshold_mode": {}}},
            {"image_base64": b64, "params": {"split_mode": 123}},
            {"image_base64": b64, "params": {"component_engine": []}},
        ]
        for idx, payload in enumerate(bad_payloads):
            with self.subTest(threshold_case=idx):
                err = self.request("/photo/threshold", json.dumps(payload), status=400)
                self.assertIn("error", err)

        for mode_params in (
            {"preprocess_mode": []},
            {"threshold_mode": {}},
            {"split_mode": None},
            {"component_engine": {}},
        ):
            with self.subTest(detect_bad_mode=mode_params):
                err = self.request(
                    "/photo/detect",
                    json.dumps({"image_base64": b64, "pixel_scale": 20.0, "params": mode_params}),
                    status=400,
                )
                self.assertIn("error", err)

        for bad_scale in (None, 0, -10, "20", True):
            with self.subTest(scale=bad_scale):
                body = {"image_base64": b64, "threshold": 58.8}
                if bad_scale is not None:
                    body["pixel_scale"] = bad_scale
                self.request("/photo/detect", json.dumps(body), status=400)

        # 超出分析像素上限時：threshold 應標示 roi_required、detect 拒絕全圖，但框選小 ROI 可通過。
        from pour_over import web_photo
        with patch.object(web_photo, "MAX_ANALYSIS_PIXELS", 8000):
            thr_big = self.request("/photo/threshold", json.dumps({"image_base64": b64, "threshold": 58.8}))
            self.assertTrue(thr_big["roi_required"])
            err_big = self.request(
                "/photo/detect",
                json.dumps({"image_base64": b64, "pixel_scale": 20.0, "threshold": 58.8}),
                status=400,
            )
            self.assertIn("ROI", err_big["error"])
            roi_small = [[20, 20], [95, 20], [95, 90], [20, 90]]
            det_small = self.request(
                "/photo/detect",
                json.dumps({"image_base64": b64, "pixel_scale": 20.0, "threshold": 58.8, "roi": roi_small}),
            )
            self.assertGreaterEqual(det_small["particle_count"], 1)

        # 解碼像素上限檢查。
        with patch.object(web_photo, "MAX_PHOTO_DECODE_PIXELS", 5000):
            self.request("/photo/threshold", json.dumps({"image_base64": b64}), status=400)

        # 閾值覆蓋像素工作量上限檢查。
        with patch.object(web_photo, "MAX_DETECT_THRESHOLDED_PIXELS", 50):
            self.request(
                "/photo/detect",
                json.dumps({"image_base64": b64, "pixel_scale": 20.0, "threshold": 58.8}),
                status=400,
            )

        # HTTP 安全與各端點獨立大小上限（/simulate 4 KiB、/psd 4 MiB、照片 16 MiB 檔 / 22 MiB JSON）。
        self.assertEqual(web.MAX_BODY, 4096)
        self.assertEqual(web.MAX_PSD_BODY, 4 * 1024 * 1024)
        self.assertEqual(web_photo.MAX_PHOTO_FILE_BYTES, 16 * 1024 * 1024)
        self.assertEqual(web.MAX_PHOTO_BODY, 22 * 1024 * 1024)
        self.request("/simulate", " " * (web.MAX_BODY + 1), 413)
        for path, limit in (("/psd", web.MAX_PSD_BODY), ("/photo/threshold", web.MAX_PHOTO_BODY), ("/photo/detect", web.MAX_PHOTO_BODY)):
            with self.subTest(oversized=path):
                with closing(http.client.HTTPConnection(*self.server.server_address, timeout=5)) as conn:
                    conn.putrequest("POST", path)
                    conn.putheader("Content-Type", "application/json")
                    conn.putheader("Content-Length", str(limit + 1))
                    conn.endheaders()
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 413)
                    self.assertIn("error", json.loads(resp.read()))

        self.request("/photo/threshold", "{}", 415, **{"Content-Type": "image/png"})
        self.request("/photo/detect", "{}", 403, Origin="https://example.org")

    def test_rgba_transparent_region_composited_to_white_not_particle(self):
        # Reviewer #4：含透明通道 (0,0,0,0) 的 RGBA PNG 以白色背景合成，不得將透明區域誤判為深色顆粒。
        only_transparent = Image.new("RGBA", (100, 80), (255, 255, 255, 255))
        draw_t = ImageDraw.Draw(only_transparent)
        draw_t.rectangle((20, 20, 29, 29), fill=(0, 0, 0, 0))
        b64_only = _encode_image(only_transparent, "PNG")
        thr_only = self.request("/photo/threshold", json.dumps({"image_base64": b64_only, "threshold": 58.8}))
        self.assertEqual(thr_only["thresholded_pixels"], 0)
        err_only = self.request(
            "/photo/detect",
            json.dumps({"image_base64": b64_only, "pixel_scale": 20.0, "threshold": 58.8}),
            status=400,
        )
        self.assertIn("error", err_only)

        # 透明方塊旁放一顆真實不透明深色顆粒：只應偵測到那 1 顆真實顆粒。
        mixed = only_transparent.copy()
        draw_m = ImageDraw.Draw(mixed)
        draw_m.ellipse((55, 30, 75, 50), fill=(40, 30, 20, 255))
        b64_mixed = _encode_image(mixed, "PNG")
        det_mixed = self.request(
            "/photo/detect",
            json.dumps({"image_base64": b64_mixed, "pixel_scale": 20.0, "threshold": 58.8}),
        )
        self.assertEqual(det_mixed["particle_count"], 1)
        self.assertGreater(det_mixed["clusters"][0]["x"], 50.0)

        # 覆核 #2：RGB 與灰階 L 模式 PNG 搭配 tRNS 透明色亦須白底合成，不可計為顆粒，且共存實心顆粒須正常偵測。
        rgb_trns = Image.new("RGB", (100, 80), "white")
        ImageDraw.Draw(rgb_trns).rectangle((20, 20, 29, 29), fill=(0, 0, 0))
        l_trns = rgb_trns.convert("L")
        for label, im_only, trns_val, solid_fill in (
            ("RGB_tRNS", rgb_trns, (0, 0, 0), (40, 30, 20)),
            ("L_tRNS", l_trns, 0, 35),
        ):
            with self.subTest(transparent_color=label):
                b64_trns_only = _encode_image(im_only, "PNG", transparency=trns_val)
                thr_t = self.request("/photo/threshold", json.dumps({"image_base64": b64_trns_only, "threshold": 58.8}))
                self.assertEqual(thr_t["thresholded_pixels"], 0)
                self.request(
                    "/photo/detect",
                    json.dumps({"image_base64": b64_trns_only, "pixel_scale": 20.0, "threshold": 58.8}),
                    status=400,
                )
                im_both = im_only.copy()
                ImageDraw.Draw(im_both).ellipse((55, 30, 75, 50), fill=solid_fill)
                b64_trns_both = _encode_image(im_both, "PNG", transparency=trns_val)
                det_t = self.request(
                    "/photo/detect",
                    json.dumps({"image_base64": b64_trns_both, "pixel_scale": 20.0, "threshold": 58.8}),
                )
                self.assertEqual(det_t["particle_count"], 1)
                self.assertGreater(det_t["clusters"][0]["x"], 50.0)

    def test_photo_slots_isolated_from_brew_slots(self):
        img = _make_synthetic_image(width=120, height=100)
        b64 = _encode_image(img, "PNG")
        # 佔滿照片併發名額時，照片端點回 503，但沖煮模擬與基準查詢不受阻塞。
        acquired = 0
        while self.server.photo_slots.acquire(blocking=False):
            acquired += 1
            self.addCleanup(self.server.photo_slots.release)
        self.assertGreaterEqual(acquired, 1)
        self.assertIn("error", self.request("/photo/threshold", json.dumps({"image_base64": b64}), 503))
        self.assertIn("error", self.request("/photo/detect", json.dumps({"image_base64": b64, "pixel_scale": 20.0}), 503))
        self.assertTrue(self.request("/baseline"))
        self.assertTrue(self.request("/psd"))
        self.assertTrue(self.request("/simulate", json.dumps(CUSTOM)))

    def test_photo_min_surface_propagates_to_psd_detection_floor_and_censored_bin(self):
        # 100 px/mm 下使用 min_surface=100 px²：偵測回應須回傳 min_surface_px=100，
        # 轉入 /psd 後下限 112.84 μm、B1 截斷；若將同份原格式 CSV 直接匯入（無 min_surface），則採 5 px² 預設（25.23 μm、B1 正常）。
        img = _make_synthetic_image(width=240, height=200)
        b64 = _encode_image(img, "PNG")
        det = self.request(
            "/photo/detect",
            json.dumps({
                "image_base64": b64,
                "pixel_scale": 100.0,
                "threshold": 58.8,
                "params": {"min_surface": 100},
            }),
        )
        self.assertAlmostEqual(det["min_surface_px"], 100.0, places=12)
        # 匯出 CSV 須維持原 7 欄格式。
        self.assertEqual(
            det["csv"].splitlines()[0],
            "ID,SURFACE,ROUNDNESS,SHORT_AXIS,LONG_AXIS,VOLUME,PIXEL_SCALE",
        )
        psd_from_photo = self.request(
            "/psd",
            json.dumps({"csv": det["csv"], "filename": "photo.csv", "min_surface": det["min_surface_px"]}),
        )
        self.assertFalse(psd_from_photo["detection_floor_assumed"])
        self.assertAlmostEqual(psd_from_photo["detection_floor_mm"] * 1000.0, 112.8379167096, places=2)
        self.assertTrue(psd_from_photo["bins"][0]["censored"])

        psd_reimport = self.request("/psd", json.dumps({"csv": det["csv"], "filename": "reimport.csv"}))
        self.assertTrue(psd_reimport["detection_floor_assumed"])
        self.assertAlmostEqual(psd_reimport["detection_floor_mm"] * 1000.0, 25.2313252202, places=2)
        self.assertFalse(psd_reimport["bins"][0]["censored"])


if __name__ == "__main__":
    unittest.main()
