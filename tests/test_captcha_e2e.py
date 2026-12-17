"""End-to-end: local synthetic site -> image captcha -> resolver -> result page.

This exercises the whole page loop (detect → OCR → fill → submit → gone) with no
external network.  It is skipped when ddddocr/Pillow/Playwright are unavailable.
"""
from __future__ import annotations

import base64
import io
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import captcha_resolver as cr  # noqa: E402

CHROME = os.environ.get(
    "WEB_EVIDENCE_CHROME",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)
FONT = os.environ.get(
    "WEB_EVIDENCE_TEST_FONT",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
)

try:
    import ddddocr  # noqa: F401
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    from playwright.sync_api import sync_playwright

    HAVE_E2E = True
except Exception:  # pragma: no cover - optional dependencies
    HAVE_E2E = False


CAPTCHA_HTML = """<!doctype html><html><body><h1>请完成安全验证</h1>
<form method="get" action="/search">
<input name="q" value="demo"><br>
<input name="code" placeholder="请输入验证码" autocomplete="off"><br>
<img src="/captcha.png" alt="验证码" width="160" height="60"><br>
<button type="submit">提交</button></form></body></html>"""
RESULT_HTML = """<!doctype html><html><body><h1>检索结果</h1>
<p>共检索到 0 条结果</p></body></html>"""


@unittest.skipUnless(HAVE_E2E and os.path.exists(CHROME) and os.path.exists(FONT),
                     "需要 ddddocr、Pillow、Playwright、本地 Chrome 与测试字体")
class ImageCaptchaE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        im = Image.new("RGB", (160, 60), "white")
        font = ImageFont.truetype(FONT, 32)
        ImageDraw.Draw(im).text((8, 8), "A7K9", font=font, fill="black")
        buf = io.BytesIO()
        im.save(buf, "PNG")
        cls.image = buf.getvalue()
        cls.expected = ddddocr.DdddOcr(show_ad=False).classification(cls.image)

        image = cls.image
        expected = cls.expected.lower()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                if u.path == "/captcha.png":
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.end_headers()
                    self.wfile.write(image)
                    return
                if u.path == "/search" and q.get("code"):
                    if q["code"][0].lower() == expected:
                        self.send_response(302)
                        self.send_header("Location", "/result")
                        self.end_headers()
                        return
                    body = CAPTCHA_HTML.replace(
                        "</form>", "<p>验证码错误，请重新输入</p></form>").encode()
                elif u.path == "/result":
                    body = RESULT_HTML.encode()
                else:
                    body = CAPTCHA_HTML.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(executable_path=CHROME, headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def test_image_captcha_then_result_page(self):
        ctx = self.browser.new_context(viewport={"width": 1000, "height": 800})
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.goto(f"http://127.0.0.1:{self.server.server_port}/search?q=demo")
        self.assertTrue(cr.detect(page)["present"])
        res = cr.resolve(ctx, page)
        self.assertEqual(res["state"], "solved", res)
        self.assertEqual(res["attempts"], 1, res)
        self.assertIn("共检索到 0 条结果", page.inner_text("body"))
        self.assertIn("/result", page.url)


def _data_uri(image) -> str:
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


@unittest.skipUnless(HAVE_E2E and os.path.exists(CHROME),
                     "需要 ddddocr、Pillow、numpy、Playwright 与本地 Chrome")
class SliderCaptchaE2E(unittest.TestCase):
    """A synthetic slider whose gap must be found from the screenshot."""

    @classmethod
    def setUpClass(cls):
        yy, xx = np.mgrid[0:150, 0:300]
        base = (80 + xx / 300 * 120).astype(np.uint8)
        bg = np.stack([base, (base * 0.8).astype(np.uint8),
                       (base * 0.6).astype(np.uint8)], axis=2).copy()
        mask = (((np.mgrid[0:50, 0:50][1] - 25) ** 2
                 + (np.mgrid[0:50, 0:50][0] - 25) ** 2) <= 23 ** 2).astype(np.uint8) * 255
        gap = np.zeros((150, 300), np.uint8)
        gap[40:90, 210:260] = mask
        bg[gap > 0] = (bg[gap > 0].astype(float) * 0.3).astype(np.uint8)
        piece = np.zeros((50, 50, 4), np.uint8)
        piece[..., 0], piece[..., 1], piece[..., 2], piece[..., 3] = 30, 180, 220, mask
        bg_uri = _data_uri(Image.fromarray(bg, "RGB"))
        piece_uri = _data_uri(Image.fromarray(piece, "RGBA"))

        cls.html = """
<html><body style="margin:0">
<div id="cap" class="captcha-slider" style="position:relative;width:340px;height:220px">
  <div id="bg" style="position:absolute;left:0;top:0;width:300px;height:150px;
       background-image:url('%s');background-size:cover">
    <div id="pc" style="position:absolute;left:20px;top:40px;width:50px;height:50px;
         background-image:url('%s');background-size:50px 50px"></div>
  </div>
  <div id="hd" style="position:absolute;left:0;top:160px;width:50px;height:40px;
       cursor:pointer;background:#ccc"></div>
  <p id="msg"></p>
</div>
<script>
let drag=null, sx=null;
hd.addEventListener('pointerdown', e=>{drag=true; sx=e.clientX; e.preventDefault();});
document.addEventListener('pointermove', e=>{ if(!drag)return; pc.style.left=(20+e.clientX-sx)+'px'; });
document.addEventListener('pointerup', e=>{ if(!drag)return; drag=false;
  const left=parseFloat(pc.style.left);
  if(Math.abs(left-210)<8){ msg.textContent='验证成功'; cap.style.display='none'; }
  else { msg.textContent='验证失败，请重试'; }
});
</script></body></html>""" % (bg_uri, piece_uri)
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(executable_path=CHROME, headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()

    def test_slider_resolved_by_structure(self):
        ctx = self.browser.new_context(viewport={"width": 1000, "height": 800})
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_content(self.html)
        page.wait_for_timeout(300)
        self.assertTrue(cr.detect(page)["present"])
        res = cr.resolve(ctx, page)
        self.assertEqual(res["state"], "solved", res)
        self.assertEqual(res["rounds"][0]["method"], "slider", res)
        self.assertEqual(page.locator("#msg").inner_text(), "验证成功")


@unittest.skipUnless(HAVE_E2E and os.path.exists(CHROME),
                     "需要 ddddocr、Pillow、Playwright 与本地 Chrome")
class ClickWordOcrTest(unittest.TestCase):
    def test_plan_clicks_on_generated_image(self):
        font_path = "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"
        if not os.path.exists(font_path):
            self.skipTest("需要本机 Arial Unicode 字体")
        im = Image.new("RGB", (400, 100), "white")
        draw = ImageDraw.Draw(im)
        font = ImageFont.truetype(font_path, 48)
        for i, ch in enumerate("A7K9"):
            draw.text((10 + i * 95, 10), ch, font=font, fill="black")
        buf = io.BytesIO()
        im.save(buf, "PNG")
        pts = cr.plan_clicks(buf.getvalue(), list("A7K9"))
        self.assertIsNotNone(pts)
        self.assertEqual(len(pts), 4)
        self.assertEqual(sorted(p[0] for p in pts), [p[0] for p in pts])


if __name__ == "__main__":
    unittest.main()
