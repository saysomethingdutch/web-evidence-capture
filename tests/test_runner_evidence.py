"""Regression tests for the audit's evidence-chain findings F01/F02/F03.

These run the real runner_template main loop, real Chrome printing, pdftotext
and the shared classifier.  They are intentionally heavier than the unit tests
and are skipped when Chrome/Playwright are unavailable.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

CHROME = os.environ.get(
    "WEB_EVIDENCE_CHROME",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)
ORIGIN = "https://fixture.invalid"

try:
    import playwright.sync_api as pw_api
    from playwright.sync_api import sync_playwright

    import capture
    import captcha_resolver
    import runner_template as runner

    HAVE_RUNNER_E2E = True
except Exception:  # pragma: no cover - optional dependencies
    HAVE_RUNNER_E2E = False


def _state_none():
    return {"state": "none", "rounds": [], "attempts": 0, "seconds": 0.0}


def _state_solved():
    return {
        "state": "solved", "attempts": 1, "seconds": 0.1,
        "rounds": [{"method": "fixture", "solved": True, "attempts": 1, "detail": "fixture"}],
    }


@unittest.skipUnless(HAVE_RUNNER_E2E and os.path.exists(CHROME),
                     "需要 Playwright、captcha_resolver 与本地 Chrome")
class RunnerEvidenceRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(executable_path=CHROME, headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()

    def _context(self, routes):
        ctx = self.browser.new_context(offline=True, service_workers="block")
        self.addCleanup(ctx.close)

        def handler(route):
            path = urlsplit(route.request.url).path
            body = routes.get(path)
            if body is None:
                route.abort()
            else:
                route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

        ctx.route("**/*", handler)
        return ctx

    def _run(self, ctx, cfg, routes, resolve=None, targets=None):
        tmp = tempfile.mkdtemp(prefix="wec-test-")
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        site_cfg = dict(cfg, name="Offline")
        config = {
            "sites": {"X": site_cfg},
            "targets": targets or [["A", "sampleA", "SAMPLE-A"]],
            "out": "pdf", "log": "ledger.json", "gap": [0, 0],
        }
        cfg_path = os.path.join(tmp, "config.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False)

        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["runner_template.py", "--config=" + cfg_path]), \
             contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf), \
             mock.patch.object(runner, "sync_playwright", lambda: contextlib.nullcontext(None)), \
             mock.patch.object(runner, "connect",
                               lambda p: SimpleNamespace(contexts=[ctx])):
            if resolve is not None:
                with mock.patch.object(captcha_resolver, "resolve", resolve):
                    rc = runner.main()
            else:
                rc = runner.main()
        ledger = os.path.join(tmp, "ledger.json")
        if os.path.exists(ledger):
            with open(ledger, encoding="utf-8") as f:
                data = json.load(f)
        else:
            data = {}
        return rc, buf.getvalue(), tmp, data

    def _routes(self):
        return {
            "/search": "<title>检索</title><h1>搜索结果</h1><p>SAMPLE-A 共 1 条</p><p>记录 REC-001</p>",
            "/home": ("<title>个人中心</title><h1>个人中心</h1><p>最近检索 SAMPLE-A</p>"
                      "<h2>我的收藏</h2><p>共 0 条</p>"),
            "/form": "<title>表单检索</title><p>离线合成表单</p>",
        }

    def test_f01_page_change_during_final_gate_is_rejected(self):
        """F01: after the last captcha gate, revalidation must happen before grab."""
        ctx = self._context(self._routes())
        calls = {"n": 0}

        def resolve(_ctx, page, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return _state_none()
            page.goto(ORIGIN + "/home")       # simulate a change during the gate
            return _state_solved()

        cfg = {"type": "url", "tmpl": ORIGIN + "/search?q={q}",
               "result_url_regex": r"/search\?", "settle_ms": 0}
        rc, out, tmp, ledger = self._run(ctx, cfg, self._routes(), resolve)
        self.assertEqual(rc, 2, out)
        self.assertEqual(calls["n"], 2, out)
        self.assertFalse(ledger, out)
        self.assertFalse(os.path.exists(os.path.join(tmp, "pdf", "ledger.json")))
        self.assertNotIn("✓ 无记录", out)

    def test_f02_previous_form_result_is_not_a_new_result(self):
        """F02: the old result block must not be credited to the new keyword."""
        prev = (
            "<label>关键词 <input id='q'></label>"
            "<button id='search' type='button'>查询</button>"
            "<section id='submitted'><h1>搜索结果</h1>"
            "<p>上次查询：SAMPLE-OLD　共 0 条</p>"
            "<p>这是上一次查询留下、足以通过旧版结果区检查的说明文字。</p></section>"
            "<div id='ticker'>1</div>"
            "<script>setInterval(()=>{const x=document.getElementById('ticker');"
            "x.textContent=+x.textContent+1},50)</script>"
        )
        routes = dict(self._routes())
        routes["/form"] = "<title>表单检索</title>" + prev
        ctx = self._context(routes)
        cfg = {"type": "form", "url": ORIGIN + "/form", "input": "#q", "button": "#search",
               "result_selector": "#submitted", "result_timeout": 1,
               "entry_settle_ms": 0, "settle_ms": 0}
        rc, out, tmp, ledger = self._run(ctx, cfg, routes, lambda *a, **k: _state_none())
        self.assertEqual(rc, 2, out)
        self.assertFalse(ledger, out)
        self.assertIn("属于本次查询的结果页信号", out)

    def test_f02_fresh_form_result_is_still_accepted(self):
        """A real keyword-bearing request plus a refreshed page is accepted."""
        form = (
            "<form method='get' action='/search'>"
            "<label>关键词 <input id='q' name='q'></label>"
            "<button id='search' type='submit'>查询</button></form>"
        )
        routes = dict(self._routes())
        routes["/form"] = "<title>表单检索</title>" + form
        ctx = self._context(routes)
        cfg = {"type": "form", "url": ORIGIN + "/form", "input": "#q", "button": "#search",
               "result_url_regex": r"/search\?", "result_timeout": 2,
               "entry_settle_ms": 0, "settle_ms": 0}
        rc, out, tmp, ledger = self._run(ctx, cfg, routes, lambda *a, **k: _state_none())
        self.assertEqual(rc, 0, out)
        self.assertEqual(ledger["A|X"]["result"], "★有结果需核阅", out)
        self.assertIn("结果计数为非零", ledger["A|X"]["reason"])

    def test_f02_same_text_real_post_refresh_is_accepted(self):
        """R10: a real POST may legitimately return identical text."""
        page = (
            "<form method='post' action='/form'><input id='q' name='q'>"
            "<button id='search' type='submit'>查询</button></form>"
            "<section id='submitted'><h1>搜索结果</h1>"
            "<p>检索主体 SAMPLE-A 共 1 条</p><p>记录 REC-001 完整列表。</p></section>"
        )
        ctx = self.browser.new_context(offline=True, service_workers="block")
        self.addCleanup(ctx.close)
        ctx.route("**/*", lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=page))
        cfg = {"type": "form", "url": ORIGIN + "/form", "input": "#q", "button": "#search",
               "result_selector": "#submitted", "result_timeout": 2,
               "entry_settle_ms": 0, "settle_ms": 0}
        rc, out, tmp, ledger = self._run(ctx, cfg, {}, lambda *a, **k: _state_none())
        self.assertEqual(rc, 0, out)
        self.assertEqual(ledger["A|X"]["result"], "★有结果需核阅", out)

    def test_f05_access_limit_stops_remaining_targets(self):
        """F05: a risk-control page must stop the batch, not just one item."""
        routes = dict(self._routes())
        routes["/search"] = "<title>信息服务</title><h1>信息服务</h1><p>访问过于频繁。</p>"
        ctx = self._context(routes)
        opened = []
        ctx.on("page", lambda p: opened.append(p))
        cfg = {"type": "url", "tmpl": ORIGIN + "/search?q={q}",
               "result_url_regex": r"/search\?", "settle_ms": 0}
        targets = [["A", "sampleA", "SAMPLE-A"], ["B", "sampleB", "SAMPLE-B"]]
        rc, out, tmp, ledger = self._run(
            ctx, cfg, routes, lambda *a, **k: _state_none(), targets=targets)
        self.assertEqual(rc, 2, out)
        self.assertEqual(len(opened), 1, out)
        self.assertIn("访问过于频繁", out)
        self.assertFalse(ledger)

    def test_r09_article_quoting_block_phrase_is_not_a_batch_stop(self):
        routes = dict(self._routes())
        routes["/search"] = (
            "<title>资料</title><h1>搜索结果</h1>"
            "<p>SAMPLE-A 共 1 条</p>"
            "<p>使用手册：遇到“访问过于频繁”提示的说明。</p>")
        ctx = self._context(routes)
        cfg = {"type": "url", "tmpl": ORIGIN + "/search?q={q}",
               "result_url_regex": r"/search\?", "settle_ms": 0}
        rc, out, tmp, ledger = self._run(ctx, cfg, routes, lambda *a, **k: _state_none())
        self.assertEqual(rc, 0, out)
        self.assertTrue(ledger, out)

    def test_r09_form_entry_limit_stops_the_batch(self):
        routes = dict(self._routes())
        routes["/form"] = "<title>资料</title><p>访问过于频繁</p>"
        ctx = self._context(routes)
        opened = []
        ctx.on("page", lambda p: opened.append(p))
        cfg = {"type": "form", "url": ORIGIN + "/form", "input": "#q",
               "button": "#search", "result_selector": "#submitted",
               "result_timeout": 1, "entry_settle_ms": 0, "settle_ms": 0}
        targets = [["A", "sampleA", "SAMPLE-A"], ["B", "sampleB", "SAMPLE-B"]]
        rc, out, tmp, ledger = self._run(
            ctx, cfg, routes, lambda *a, **k: _state_none(), targets=targets)
        self.assertEqual(rc, 2, out)
        self.assertEqual(len(opened), 1, out)
        self.assertIn("整批停止", out)

    def test_f06_exception_after_click_does_not_click_twice(self):
        """F06: once a click has fired, an error must not fall through and click again."""
        form = (
            "<label>关键词 <input id='q'></label>"
            "<button id='search' onclick=\"this.dataset.clicks=Number(this.dataset.clicks||0)+1\">查询</button>"
            "<section id='submitted'>上次查询：SAMPLE-OLD 共 0 条。</section>"
        )
        routes = dict(self._routes())
        routes["/form"] = "<title>表单检索</title>" + form
        ctx = self._context(routes)
        calls = {"n": 0}
        seen_clicks = []

        def resolve(_ctx, page, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return _state_none()
            seen_clicks.append(page.evaluate(
                "document.querySelector('#search').dataset.clicks || '0'"))
            raise RuntimeError("fixture-only service error")

        cfg = {"type": "form", "url": ORIGIN + "/form", "input": "#q", "button": "#search",
               "result_selector": "#submitted", "result_timeout": 1,
               "entry_settle_ms": 0, "settle_ms": 0}
        rc, out, tmp, ledger = self._run(ctx, cfg, routes, resolve)
        self.assertEqual(seen_clicks, ["1"], out)
        self.assertEqual(rc, 2, out)
        self.assertIn("RuntimeError", out)
        self.assertFalse(ledger)

    def test_f04_capture_one_error_page_is_not_saved(self):
        routes = dict(self._routes())
        routes["/search"] = ("<title>资料查询</title><h1>资料查询</h1>"
                             "<p>系统出现异常，请稍后重试。本次请求未完成。</p>")
        ctx = self._context(routes)
        tmp = tempfile.mkdtemp(prefix="wec-one-")
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        out = io.StringIO()
        with mock.patch.object(capture, "OUT", tmp), \
             mock.patch.object(pw_api, "sync_playwright", lambda: contextlib.nullcontext(None)), \
             mock.patch.object(capture, "connect",
                               lambda p: SimpleNamespace(contexts=[ctx])), \
             mock.patch.object(captcha_resolver, "resolve", lambda *a, **k: _state_none()), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = capture.cmd_one(ORIGIN + "/search?q=SAMPLE-A", "single.pdf")
        self.assertEqual(rc, 2, out.getvalue())
        self.assertFalse(os.path.exists(os.path.join(tmp, "single.pdf")))
        self.assertIn("实时页面判为无效", out.getvalue())

    def test_f08_one_blocked_returns_nonzero_and_keeps_page(self):
        ctx = self._context(self._routes())
        pages = []
        ctx.on("page", lambda p: pages.append(p))
        blocked = {"state": "needs_manual", "rounds": [], "attempts": 0, "seconds": 0.0}
        out = io.StringIO()
        with mock.patch.object(capture, "OUT", tempfile.mkdtemp(prefix="wec-one-")), \
             mock.patch.object(pw_api, "sync_playwright", lambda: contextlib.nullcontext(None)), \
             mock.patch.object(capture, "connect",
                               lambda p: SimpleNamespace(contexts=[ctx])), \
             mock.patch.object(captcha_resolver, "resolve", lambda *a, **k: blocked), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = capture.cmd_one(ORIGIN + "/search?q=SAMPLE-A", "single.pdf")
        self.assertEqual(rc, 2, out.getvalue())
        self.assertEqual(len(pages), 1)
        self.assertFalse(pages[0].is_closed())
        self.assertIn("任务页已保留", out.getvalue())

    def test_f05_real_http_429_stops_without_printing(self):
        ctx = self.browser.new_context(offline=True, service_workers="block")
        self.addCleanup(ctx.close)
        ctx.route("**/*", lambda route: route.fulfill(
            status=429, content_type="text/html; charset=utf-8",
            body="<title>资料查询</title><h1>资料查询</h1>"
                 "<p>访问受限。本次查询未完成，当前页面仅为结果框架。</p><p>暂无数据</p>"))
        cfg = {"type": "url", "tmpl": ORIGIN + "/search?q={q}",
               "result_url_regex": r"/search\?", "settle_ms": 0}
        rc, out, tmp, ledger = self._run(
            ctx, cfg, {}, lambda *a, **k: _state_none(),
            targets=[["A", "sampleA", "SAMPLE-A"], ["B", "sampleB", "SAMPLE-B"]])
        self.assertEqual(rc, 2, out)
        self.assertIn("HTTP 429", out)
        self.assertFalse(ledger)

    def test_f06_one_does_not_overwrite_an_existing_file(self):
        ctx = self._context(self._routes())
        tmp = tempfile.mkdtemp(prefix="wec-one-exists-")
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        original = os.path.join(tmp, "single.pdf")
        with open(original, "wb") as f:
            f.write(b"ORIGINAL-FILE-BYTES")
        out = io.StringIO()
        with mock.patch.object(capture, "OUT", tmp), \
             mock.patch.object(pw_api, "sync_playwright", lambda: contextlib.nullcontext(None)), \
             mock.patch.object(capture, "connect",
                               lambda p: SimpleNamespace(contexts=[ctx])), \
             mock.patch.object(captcha_resolver, "resolve", lambda *a, **k: _state_none()), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = capture.cmd_one(ORIGIN + "/search?q=SAMPLE-A", "single.pdf")
        self.assertEqual(rc, 2, out.getvalue())
        with open(original, "rb") as f:
            self.assertEqual(f.read(), b"ORIGINAL-FILE-BYTES")
        self.assertIn("不覆盖", out.getvalue())


if __name__ == "__main__":
    unittest.main()
