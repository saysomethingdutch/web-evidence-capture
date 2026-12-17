"""Tests for the local captcha resolver.

The pure-numpy/OpenCV tests need ddddocr's dependencies; the browser tests need
Playwright + a local Chrome.  Missing optional pieces skip instead of failing.
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import captcha_resolver as cr  # noqa: E402

CHROME = os.environ.get(
    "WEB_EVIDENCE_CHROME",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)
try:
    from playwright.sync_api import sync_playwright  # noqa: F401

    HAVE_PLAYWRIGHT = True
except Exception:  # pragma: no cover - optional dependency
    HAVE_PLAYWRIGHT = False

try:
    import cv2  # noqa: F401
    import numpy  # noqa: F401

    HAVE_NUMPY_CV2 = True
except Exception:  # pragma: no cover - optional dependency
    HAVE_NUMPY_CV2 = False


class PureTests(unittest.TestCase):
    def test_parse_click_words_bracket_variants(self):
        self.assertEqual(cr.parse_click_words("请依次点击【呢,场,小】"), ["呢", "场", "小"])
        self.assertEqual(cr.parse_click_words("请依次单击[A B C]"), ["A", "B", "C"])
        self.assertEqual(cr.parse_click_words("请按顺序点击「甲、乙」"), ["甲", "乙"])
        self.assertEqual(cr.parse_click_words("请输入验证码"), [])

    @unittest.skipUnless(HAVE_NUMPY_CV2, "需要 numpy 与 OpenCV")
    def test_best_assignment_uses_each_box_once(self):
        path, scores = cr._best_assignment([[0.9, 0.1, 0.1], [0.2, 0.8, 0.1]])
        self.assertEqual(path, [0, 1])
        self.assertAlmostEqual(scores[0], 0.9)
        self.assertAlmostEqual(scores[1], 0.8)

    @unittest.skipUnless(HAVE_NUMPY_CV2, "需要 numpy 与 OpenCV")
    def test_best_assignment_refuses_too_few_boxes(self):
        self.assertIsNone(cr._best_assignment([[0.9], [0.8]]))

    @unittest.skipUnless(HAVE_NUMPY_CV2, "需要 numpy 与 OpenCV")
    def test_slider_target_selftest(self):
        # Generates a synthetic background/piece/gap and checks the gap is found.
        self.assertEqual(cr._selftest(), 0)

    def test_ledger_record_is_json_safe(self):
        rec = cr.ledger_record({"state": "solved", "attempts": 2, "seconds": 3.2,
                                "rounds": [{"method": "slider", "solved": True}]})
        self.assertEqual(rec["state"], "solved")
        self.assertEqual(rec["methods"], ["slider"])
        self.assertEqual(cr.ledger_record({"state": "none"}), {"state": "none"})


@unittest.skipUnless(HAVE_PLAYWRIGHT and os.path.exists(CHROME), "需要 Playwright 与本地 Chrome")
class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(executable_path=CHROME, headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()

    def _new_context(self):
        ctx = self.browser.new_context(viewport={"width": 1000, "height": 800})
        self.addCleanup(ctx.close)
        return ctx

    def test_plain_prose_is_not_a_captcha(self):
        ctx = self._new_context()
        page = ctx.new_page()
        page.set_content("<h1>普通页面</h1><p>这里介绍验证码的用途。</p>")
        self.assertFalse(cr.detect(page)["present"])

    def test_image_captcha_signals(self):
        ctx = self._new_context()
        page = ctx.new_page()
        page.set_content(
            '<div><input placeholder="请输入验证码" id="code">'
            '<img alt="验证码" width="120" height="40" '
            'src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7">'
            "</div>"
        )
        d = cr.detect(page)
        self.assertTrue(d["present"])
        self.assertIn("image", d["kinds"])
        self.assertIsNotNone(cr._find_image(page))

    def test_click_word_prompt(self):
        ctx = self._new_context()
        page = ctx.new_page()
        page.set_content(
            '<div class="verify-box"><p>请依次点击【呢,场,小】</p>'
            '<img width="300" height="100" alt="验证码图片" '
            'src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7">'
            "</div>"
        )
        d = cr.detect(page)
        self.assertTrue(d["present"])
        self.assertIn("click_word", d["kinds"])
        self.assertEqual(cr.parse_click_words(d["prompt"]), ["呢", "场", "小"])

    def test_slider_structure_is_found_without_class_names(self):
        ctx = self._new_context()
        page = ctx.new_page()
        page.set_content(
            '<div id="cap" class="captcha-slider" style="position:relative;width:340px;height:220px">'
            '<div id="bg" style="background-image:url(data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7);'
            'background-size:cover;width:300px;height:150px;position:absolute;left:0;top:0"></div>'
            '<div id="pc" style="position:absolute;left:20px;top:40px;width:50px;height:50px;'
            'background-image:url(data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7)"></div>'
            '<div id="hd" style="position:absolute;left:0px;top:160px;width:50px;height:40px;'
            'cursor:pointer;background:#ccc"></div></div>'
        )
        self.assertTrue(cr.detect(page)["present"])
        info = cr.find_slider(page)
        self.assertIsNotNone(info)
        self.assertEqual(info["rb"]["w"], 300)
        self.assertEqual(info["rp"]["w"], 50)
        self.assertEqual(info["rh"]["h"], 40)

    def test_resolve_none_and_disabled(self):
        ctx = self._new_context()
        page = ctx.new_page()
        page.set_content("<h1>普通页面</h1>")
        self.assertEqual(cr.resolve(ctx, page)["state"], "none")
        with mock.patch.dict(os.environ, {"WEB_EVIDENCE_CAPTCHA": "off"}):
            self.assertEqual(cr.resolve(ctx, page)["state"], "disabled")


if __name__ == "__main__":
    unittest.main()
