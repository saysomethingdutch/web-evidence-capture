#!/usr/bin/env python3
"""Local captcha resolver for web-evidence-capture.

The skill's evidence discipline is unchanged: this module only helps get past a
visible human-check gate.  After it returns ``solved`` the caller must still
validate the page, print to a temporary directory and classify the archived
PDF — a captcha disappearing is never, by itself, proof of a search result.

Everything is local (ddddocr + OpenCV + Pillow); no external OCR service is
called.  The design is adapted from the operator's cnki-browser skill:

* click-word: OCR detects character boxes, the classifier scores every required
  character against every box over several rotations, and the best assignment
  is clicked in order.  A low-confidence assignment refreshes the image instead
  of guessing.
* slider: parts are found by DOM structure (not class names), the piece's
  silhouette is derived from two screenshots, its gap is located by shade and
  edge cues, and the drag is closed-loop.
* image text: a visible captcha image + nearby text input, read with
  ddddocr, submitted only above a confidence threshold.

If a shape cannot be recognised, return ``needs_manual``.  Never use this to
retry through access limits, account bans, logins or SMS verification.

CLI:
  python3 scripts/captcha_resolver.py probe   # list visible captcha signals
  python3 scripts/captcha_resolver.py solve   # solve what is visible now
  python3 scripts/captcha_resolver.py selftest
"""
from __future__ import annotations

import argparse
import io
import json
import os
import random
import re
import sys
import time
import urllib.parse

# ── tunables (all overridable by environment) ──────────────────────────────
ENV_PREFIX = "WEB_EVIDENCE_CAPTCHA"
_DISABLED = {"0", "off", "false", "no", "disabled"}


def enabled() -> bool:
    """Global switch.  ``WEB_EVIDENCE_CAPTCHA=off`` restores pure manual mode."""
    return os.environ.get(ENV_PREFIX, "auto").strip().lower() not in _DISABLED


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _attempts() -> int:
    return max(1, _env_int(ENV_PREFIX + "_ATTEMPTS", 4))


def _rounds() -> int:
    return max(1, _env_int(ENV_PREFIX + "_ROUNDS", 3))


def _image_min_score() -> float:
    return _env_float(ENV_PREFIX + "_MIN_SCORE", 0.60)


def _click_min_char_score() -> float:
    return _env_float(ENV_PREFIX + "_MIN_CHAR_SCORE", 0.05)


def _slider_min_conf() -> float:
    return _env_float(ENV_PREFIX + "_SLIDER_MIN_CONF", 2.7)


def _human_wait_default() -> int:
    return max(0, _env_int(ENV_PREFIX + "_WAIT", 0))


def _log(msg: str) -> None:
    print("captcha  " + str(msg), file=sys.stderr, flush=True)


# ── shared JavaScript: an element is usable only if really on screen ───────
_VIS_JS = r"""
  const vis = (e) => {
    if (!e || !e.getBoundingClientRect) return false;
    const r = e.getBoundingClientRect();
    const s = getComputedStyle(e);
    if (r.width < 2 || r.height < 2) return false;
    if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) return false;
    if (r.bottom < -30 || r.right < -30 || r.top > innerHeight + 30 || r.left > innerWidth + 30) return false;
    return true;
  };
"""

# Get a small, cheap view of the page.  We deliberately only accept *short,
# visible* text as a prompt: a long article mentioning 验证码 is not a gate.
_PROBE_BODY = r"""
  const TEXT_RE = /(?:请(?:输入|填写|键入).{0,12}(?:验证码|校验码|图形码)|(?:输入|填写).{0,8}(?:验证码|校验码|图形码)|(?:依次|按顺序).{0,6}(?:点击|单击)|请.{0,2}(?:点击|单击)|(?:拖动|按住|滑动).{0,12}(?:滑块|拼图|验证)|(?:拖动|滑动).{0,4}完成|向右(?:滑动|拖动)|请完成.{0,8}(?:验证|拼图)|安全验证|人机验证|点击.{0,8}(?:完成|进行).{0,8}(?:验证|拼图))/;
  let prompt = '';
  if (document.body) {
    const leaves = document.body.querySelectorAll('*');
    for (const e of leaves) {
      if (e.children.length) continue;
      if (!vis(e)) continue;
      const t = (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim();
      if (t && t.length <= 120 && TEXT_RE.test(t)) { prompt = t; break; }
    }
    if (!prompt) {
      const m = (document.body.innerText || '').match(TEXT_RE);
      if (m) prompt = m[0].slice(0, 120);
    }
  }
  const captchaWords = /(验证码|校验码|图形码|动态码|captcha|verify.?code|check.?code|vcode)/i;
  let captchaInputs = 0;
  for (const e of document.querySelectorAll('input, textarea')) {
    if (!vis(e) || e.type === 'hidden' || e.disabled) continue;
    const h = [e.name || '', e.id || '', e.placeholder || '', e.getAttribute('aria-label') || '',
               e.title || '', typeof e.className === 'string' ? e.className : ''].join(' ');
    if (captchaWords.test(h)) captchaInputs++;
  }
  let captchaImgs = 0;
  for (const e of document.querySelectorAll('img, canvas')) {
    if (!vis(e)) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 40 || r.height < 16) continue;
    const h = [e.getAttribute('src') || '', e.alt || '', e.title || '', e.id || '',
               typeof e.className === 'string' ? e.className : ''].join(' ');
    if (/(验证码|校验码|图形码|captcha|verify.?code|check.?code|vcode|randcode|yzm)/i.test(h)) captchaImgs++;
  }
  let widgets = 0;
  for (const e of document.querySelectorAll(
      '[class*="captcha" i], [id*="captcha" i], [class*="slider" i], [class*="puzzle" i], '
      + '[class*="geetest" i], [class*="yidun" i]')) {
    if (vis(e)) widgets++;
  }
  return {url: location.href, title: document.title, prompt: prompt,
          captchaInputs: captchaInputs, captchaImgs: captchaImgs, widgets: widgets};
"""
PROBE_JS = "() => {" + _VIS_JS + _PROBE_BODY + "}"

_VERIFY_PATH_RE = re.compile(
    r"/(?:verify|verification|captcha|validate|checkcode|verifycode)(?:/|$)", re.I)

_CLICK_RE = re.compile(r"(?:依次|按顺序).{0,6}(?:点击|单击)|(?:点击|单击).{0,4}【")
_SLIDER_RE = re.compile(r"拖动|按住|滑块|滑动|拼图")
_IMAGE_RE = re.compile(r"验证码|校验码|图形码")


def _prompt_kinds(prompt: str) -> set[str]:
    kinds: set[str] = set()
    if _CLICK_RE.search(prompt):
        kinds.add("click_word")
    if _SLIDER_RE.search(prompt):
        kinds.add("slider")
    if _IMAGE_RE.search(prompt):
        kinds.add("image")
    return kinds


def detect(page) -> dict:
    """Return ``{present, kinds, reasons, prompt, url, title}`` for one page.

    This is intentionally conservative: signals are visible short prompts,
    captcha-named inputs/images, captcha-ish widgets, or a /verify/ URL path.
    """
    info = page.evaluate(PROBE_JS) or {}
    url = info.get("url") or page.url or ""
    prompt = (info.get("prompt") or "").strip()
    reasons: list[str] = []
    kinds: set[str] = set(_prompt_kinds(prompt))
    if prompt:
        reasons.append("prompt: " + prompt[:80])
    if info.get("captchaInputs"):
        reasons.append("captcha input x%d" % info["captchaInputs"])
        kinds.add("image")
    if info.get("captchaImgs"):
        reasons.append("captcha image x%d" % info["captchaImgs"])
        kinds.add("image")
    if info.get("widgets"):
        reasons.append("captcha-like widget x%d" % info["widgets"])
    path = urllib.parse.urlparse(url).path
    if _VERIFY_PATH_RE.search(path):
        reasons.append("url: " + path[:120])
    return {
        "present": bool(reasons),
        "kinds": sorted(kinds),
        "reasons": reasons,
        "prompt": prompt,
        "url": url,
        "title": info.get("title") or "",
    }


# ── ddddocr models: loaded once, only when a captcha is actually present ──
_det_model = None
_ocr_model = None


def _ddddocr():
    try:
        import ddddocr  # noqa: F401
    except Exception as exc:  # ImportError or broken install
        raise RuntimeError(
            "ddddocr 不可用（%s）。装依赖：python3 -m pip install ddddocr opencv-python Pillow numpy"
            % exc
        ) from exc
    return ddddocr


def _get_ocr():
    global _ocr_model
    if _ocr_model is None:
        _ocr_model = _ddddocr().DdddOcr(show_ad=False)
    return _ocr_model


def _get_det():
    global _det_model
    if _det_model is None:
        _det_model = _ddddocr().DdddOcr(det=True, show_ad=False)
    return _det_model


def _classify_captcha(png: bytes) -> tuple[str, float]:
    """Return (text, confidence) from ddddocr's probability output."""
    ocr = _get_ocr()
    r = ocr.classification(png, probability=True)
    if isinstance(r, dict):
        text = str(r.get("text") or "").strip()
        conf = float(r.get("confidence") or 0.0)
        return text, conf
    # Older ddddocr builds returned a plain string for classification().
    text = str(r or "").strip()
    return text, (1.0 if text else 0.0)


# ── image-text captcha: captcha image + nearby input ───────────────────────
IMAGE_FIND_JS = r"""(token) => {
""" + _VIS_JS + r"""
  const KEY = /(验证码|校验码|图形码|动态码|captcha|verify.?code|check.?code|vcode|randcode|yzm)/i;
  const inputs = [...document.querySelectorAll('input, textarea')]
      .filter(e => vis(e) && e.type !== 'hidden' && !e.disabled && !e.readOnly);
  const images = [...document.querySelectorAll('img, canvas')].filter(vis)
      .map(e => [e, e.getBoundingClientRect()])
      .filter(([e, r]) => r.width >= 50 && r.height >= 18
              && r.width <= innerWidth * 0.95 && r.height <= innerHeight * 0.7);
  let best = null;
  for (const [img, r] of images) {
    const attrs = [img.getAttribute('src') || '', img.alt || '', img.title || '', img.id || '',
                   typeof img.className === 'string' ? img.className : ''].join(' ');
    let score = 0;
    if (KEY.test(attrs)) score += 5;
    const parent = img.parentElement;
    if (parent && (parent.innerText || '').length < 300 && KEY.test(parent.innerText || '')) score += 2;
    if (r.width >= 80) score += 1;
    const ratio = r.width / Math.max(1, r.height);
    if (ratio >= 1.5 && ratio <= 7) score += 1;
    if (score < 3) continue;
    let inpBest = null, bestCost = 1e9;
    for (const inp of inputs) {
      const ir = inp.getBoundingClientRect();
      const dx = Math.max(0, Math.max(ir.left, r.left) - Math.min(ir.right, r.right));
      const dy = Math.max(0, Math.max(ir.top, r.top) - Math.min(ir.bottom, r.bottom));
      const dist = Math.hypot(dx, dy);
      const ih = [inp.name || '', inp.id || '', inp.placeholder || '',
                  inp.getAttribute('aria-label') || '',
                  typeof inp.className === 'string' ? inp.className : ''].join(' ');
      let cost = dist - (KEY.test(ih) ? 300 : 0);
      if (dist <= 400 && cost < bestCost) { bestCost = cost; inpBest = inp; }
    }
    if (!inpBest) continue;
    let submit = null;
    let scope = img.closest('form') || inpBest.closest('form');
    if (!scope && img.parentElement) scope = img.parentElement.parentElement || img.parentElement;
    if (scope) {
      for (const b of scope.querySelectorAll('button, input[type=submit], input[type=button], a')) {
        if (!vis(b)) continue;
        const bt = ((b.innerText || b.value || '') + ' ' + (b.getAttribute('aria-label') || '')).trim();
        if (/(提交|确认|确定|验证|登录|查询|搜索)/.test(bt)) { submit = b; break; }
      }
    }
    if (!best || score > best.score) {
      img.dataset.wecImg = token + 'i';
      inpBest.dataset.wecInput = token + 'n';
      if (submit) submit.dataset.wecSubmit = token + 's';
      best = {score: score,
              imgSel: '[data-wec-img="' + img.dataset.wecImg + '"]',
              inputSel: '[data-wec-input="' + inpBest.dataset.wecInput + '"]',
              submitSel: submit ? '[data-wec-submit="' + submit.dataset.wecSubmit + '"]' : null};
    }
  }
  return best;
}"""

REFRESH_JS = r"""() => {
""" + _VIS_JS + r"""
  const cands = [...document.querySelectorAll('a, button, span, div, img, label')].filter(vis).filter(e => {
    const t = (e.innerText || e.textContent || '').trim();
    if (t && t.length <= 16 && /(换一张|换一?张|换图|换一[个张图]|刷新|看不清|重新获取)/.test(t)) return true;
    const h = (e.id || '') + ' ' + (typeof e.className === 'string' ? e.className : '');
    return /(refresh|reload|change.?img|get.?code|change.?code)/i.test(h);
  });
  cands.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length);
  if (cands.length) { cands[0].click(); return true; }
  return false;
}"""

_SUCCESS_RE = re.compile(r"验证成功|验证通过|校验成功|验证码正确|拖动成功|拖动通过")
_FAIL_RE = re.compile(
    r"验证码(?:错误|不正确|有误|无效|过期)|验证失败|校验失败|验证不通过|"
    r"滑块验证失败|请重新输入|请输入正确的验证码|拖动失败")


def _find_image(page):
    token = "w" + format(random.getrandbits(36), "x")
    try:
        return page.evaluate(IMAGE_FIND_JS, token)
    except Exception:
        return None


def _click_refresh(page) -> bool:
    """Click a visible "换一张 / 刷新" control, if there is one."""
    try:
        ok = page.evaluate(REFRESH_JS)
    except Exception:
        ok = False
    if ok:
        page.wait_for_timeout(random.randint(800, 1200))
    return bool(ok)


def _wait_captcha_outcome(page, timeout: float = 5.0) -> str:
    """Wait after a submission; 'gone' / 'success' / 'fail' / 'timeout'."""
    end = time.time() + timeout
    while time.time() < end:
        page.wait_for_timeout(250)
        try:
            d = detect(page)
        except Exception:
            # Navigation: try again until the new page is readable.
            continue
        if not d["present"]:
            return "gone"
        try:
            text = page.locator("body").inner_text(timeout=1200)
        except Exception:
            continue
        if _SUCCESS_RE.search(text):
            return "success"
        if _FAIL_RE.search(text):
            return "fail"
    return "timeout"


def _solve_image(page, attempts: int | None = None) -> dict:
    """OCR a visible image captcha and submit a high-confidence reading."""
    attempts = attempts or _attempts()
    started = time.time()
    errors: list[str] = []
    for i in range(attempts):
        cand = _find_image(page)
        if not cand:
            errors.append("没有找到可配对的验证码图片/输入框")
            break
        try:
            png = page.locator(cand["imgSel"]).first.screenshot(timeout=4000)
            text, conf = _classify_captcha(png)
        except Exception as exc:
            errors.append("%s: %s" % (type(exc).__name__, str(exc)[:120]))
            _click_refresh(page)
            continue
        if not text or len(text) < 2 or len(text) > 12 or conf < _image_min_score():
            _log("image OCR 把握不够（%r conf=%.2f），换图，不猜" % (text[:20], conf))
            errors.append("low confidence")
            _click_refresh(page)
            continue
        try:
            inp = page.locator(cand["inputSel"]).first
            inp.fill(text)
            if cand.get("submitSel"):
                page.locator(cand["submitSel"]).first.click(timeout=3000)
            else:
                inp.press("Enter")
        except Exception as exc:
            errors.append("%s: %s" % (type(exc).__name__, str(exc)[:120]))
            continue
        outcome = _wait_captcha_outcome(page)
        if outcome in ("gone", "success"):
            return {"solved": True, "method": "image", "attempts": i + 1,
                    "seconds": round(time.time() - started, 2), "detail": "ocr confidence %.2f" % conf}
        if outcome == "fail":
            _log("image OCR 提交后提示验证失败，换图重试")
            _click_refresh(page)
        else:
            _log("image OCR 提交后 %.1fs 内没有确认，按未解决处理" % 5.0)
        errors.append("outcome=" + outcome)
    return {"solved": False, "method": "image", "attempts": attempts,
            "seconds": round(time.time() - started, 2), "detail": "; ".join(errors[-3:])}


# ── click-word captcha: ddddocr det + per-character probability ────────────
CLICK_FIND_JS = r"""(token) => {
""" + _VIS_JS + r"""
  const text = (document.body && document.body.innerText) || '';
  const m = text.match(/(?:请|按)?(?:依次|按顺序)?\s*(?:点击|单击)\s*[：:]?\s*[【\[「]([^】\]」]{1,40})[】\]」]/);
  const prompt = m ? m[0].slice(0, 200) : '';
  const imgs = [...document.querySelectorAll('img, canvas')].filter(vis)
      .map(e => [e, e.getBoundingClientRect()])
      .filter(([e, r]) => r.width >= 120 && r.height >= 40
              && r.width <= innerWidth * 0.95 && r.height <= innerHeight * 0.8)
      .sort((a, b) => (b[1].width * b[1].height) - (a[1].width * a[1].height))
      .slice(0, 3);
  const out = [];
  for (const [e, r] of imgs) {
    const a = [e.alt || '', e.title || '', e.id || '',
               typeof e.className === 'string' ? e.className : ''].join(' ').toLowerCase();
    if (/logo|icon|avatar|qrcode|二维码/.test(a)) continue;
    e.dataset.wecClick = token + out.length;
    out.push({imgSel: '[data-wec-click="' + e.dataset.wecClick + '"]',
              w: r.width, h: r.height, x: r.left, y: r.top});
  }
  return {prompt: prompt, images: out};
}"""


def parse_click_words(text: str) -> list[str]:
    """Extract the ordered characters from “请依次点击【呢,场,小】”."""
    m = re.search(
        r"(?:请|按)?(?:依次|按顺序)?\s*(?:点击|单击)\s*[：:]?\s*[【\[「]([^】\]」]{1,40})[】\]」]",
        text or "",
    )
    if not m:
        return []
    parts = [x.strip() for x in re.split(r"[,，、\s]+", m.group(1)) if x.strip()]
    if not (1 <= len(parts) <= 8) or any(len(x) > 4 for x in parts):
        return []
    return parts


def _char_probs(png: bytes):
    """(steps, charset) probability matrix for one crop."""
    import numpy as np

    r = _get_ocr().classification(png, probability=True)
    if not isinstance(r, dict):
        raise RuntimeError("ddddocr 不支持 probability 输出，请升级到 1.6.x")
    arr = np.asarray(r["probabilities"], dtype=float)
    if arr.ndim == 3:       # [steps, batch, chars] — the 1.6.x layout
        arr = arr[:, 0, :]
    if arr.ndim != 2:
        raise RuntimeError("unexpected ddddocr probability shape: %r" % (arr.shape,))
    return arr, r.get("charset")


def _crop_variants(crop):
    """The captcha rotates characters; score a few rotations too (cnki-browser)."""
    out = [crop]
    for ang in (-40, -25, -12, 12, 25, 40):
        out.append(crop.rotate(ang, expand=True, fillcolor=(255, 255, 255)))
    return out


def _best_assignment(scores):
    """Maximise sum(log score) over distinct boxes, one box per required char.

    Returns (box indices in required-character order, chosen scores) or None.
    """
    import numpy as np

    s = np.asarray(scores, dtype=float)
    n, m = s.shape
    if m < n or n == 0:
        return None
    # n is small (usually 3–5), so a bitmask DP is comfortably fast.
    dp: dict[int, tuple[float, tuple[int, ...]]] = {0: (0.0, ())}
    for i in range(n):
        nxt: dict[int, tuple[float, tuple[int, ...]]] = {}
        for mask, (total, path) in dp.items():
            for j in range(m):
                if mask & (1 << j):
                    continue
                newmask = mask | (1 << j)
                value = total + float(np.log(max(s[i, j], 1e-12)))
                if newmask not in nxt or value > nxt[newmask][0]:
                    nxt[newmask] = (value, path + (j,))
        dp = nxt
    if not dp:
        return None
    _, path = max(dp.values(), key=lambda x: x[0])
    return list(path), [float(s[i, path[i]]) for i in range(n)]


def plan_clicks(png: bytes, chars: list[str], min_score: float | None = None):
    """Return click points (image pixels) in the required order, or None."""
    import numpy as np
    from PIL import Image

    if min_score is None:
        min_score = _click_min_char_score()
    try:
        det = _get_det()
        ocr = _get_ocr()
        boxes = det.detection(png)
        if not boxes or len(boxes) < len(chars):
            return None
        charset = ocr.get_charset()
        index = {c: i for i, c in enumerate(charset)}
        if any(c not in index for c in chars):
            return None
        im = Image.open(io.BytesIO(png)).convert("RGB")
        S = np.zeros((len(chars), len(boxes)))
        for j, (x1, y1, x2, y2) in enumerate(boxes):
            crop = im.crop((max(0, x1 - 3), max(0, y1 - 3), x2 + 3, y2 + 3))
            mats = []
            for variant in _crop_variants(crop):
                buf = io.BytesIO()
                variant.save(buf, "PNG")
                m, _ = _char_probs(buf.getvalue())
                mats.append(m)
            for i, ch in enumerate(chars):
                S[i, j] = max(float(m[:, index[ch]].max()) for m in mats)
        best = _best_assignment(S)
        if not best:
            return None
        path, chosen = best
        _log("click-word char scores " + " ".join(
            "%s=%.2f" % (c, s) for c, s in zip(chars, chosen)))
        if min(chosen) < min_score:
            return None
        pts = []
        for i in range(len(chars)):
            x1, y1, x2, y2 = boxes[path[i]]
            pts.append(((x1 + x2) / 2 + random.uniform(-3, 3),
                        (y1 + y2) / 2 + random.uniform(-2, 2)))
        return pts
    except Exception as exc:
        _log("click-word plan failed: %s: %s" % (type(exc).__name__, str(exc)[:160]))
        return None


def _solve_click_word(page, attempts: int | None = None) -> dict:
    attempts = attempts or _attempts()
    started = time.time()
    last_words: list[str] = []
    for i in range(attempts):
        token = "c" + format(random.getrandbits(36), "x")
        try:
            probe = page.evaluate(CLICK_FIND_JS, token) or {}
        except Exception as exc:
            return {"solved": False, "method": "click_word", "attempts": i + 1,
                    "seconds": round(time.time() - started, 2),
                    "detail": "%s: %s" % (type(exc).__name__, str(exc)[:120])}
        words = parse_click_words(probe.get("prompt") or "")
        images = probe.get("images") or []
        if not words or not images:
            return {"solved": False, "method": "click_word", "attempts": i + 1,
                    "seconds": round(time.time() - started, 2),
                    "detail": "没有识别到点选提示或图片"}
        last_words = words
        chosen = images[0]
        try:
            loc = page.locator(chosen["imgSel"]).first
            png = loc.screenshot(timeout=4000)
            pts = plan_clicks(png, words)
            if not pts:
                _log("click-word 把握不够，换图（不猜）")
                _click_refresh(page)
                continue
            from PIL import Image
            shot = Image.open(io.BytesIO(png))
            sx = chosen["w"] / max(1, shot.width)
            sy = chosen["h"] / max(1, shot.height)
            box = loc.bounding_box() or chosen
            for x, y in pts:
                px = box["x"] + x * sx
                py = box["y"] + y * sy
                page.mouse.move(px, py, steps=random.randint(8, 16))
                time.sleep(random.uniform(0.25, 0.55))
                page.mouse.click(px, py)
        except Exception as exc:
            _log("click-word 执行失败：%s" % str(exc)[:120])
            _click_refresh(page)
            continue
        outcome = _wait_click_outcome(page)
        if outcome in ("gone", "success"):
            return {"solved": True, "method": "click_word", "attempts": i + 1,
                    "seconds": round(time.time() - started, 2),
                    "detail": "chars=" + ",".join(last_words)}
        _log("click-word 第 %d 次结果：%s" % (i + 1, outcome))
        _click_refresh(page)
    return {"solved": False, "method": "click_word", "attempts": attempts,
            "seconds": round(time.time() - started, 2),
            "detail": "未通过；chars=" + ",".join(last_words)}


def _wait_click_outcome(page, timeout: float = 4.5) -> str:
    end = time.time() + timeout
    while time.time() < end:
        page.wait_for_timeout(250)
        try:
            d = detect(page)
        except Exception:
            continue
        if not d["present"]:
            return "gone"
        try:
            text = page.locator("body").inner_text(timeout=1200)
        except Exception:
            continue
        if _SUCCESS_RE.search(text):
            return "success"
        if _FAIL_RE.search(text):
            return "fail"
    return "timeout"


# ── slider captcha: structural parts, silhouette, two cues, closed-loop drag ─
SLIDER_FIND_JS = r"""() => {
""" + _VIS_JS + r"""
  const hasImg = e => e.tagName === 'IMG' || e.tagName === 'CANVAS'
    || (getComputedStyle(e).backgroundImage || 'none') !== 'none'
    || !!e.querySelector('img,canvas');
  const all = [...document.querySelectorAll('body *')].filter(vis);
  const imgs = all.filter(e => (e.tagName === 'IMG' || e.tagName === 'CANVAS'
    || (getComputedStyle(e).backgroundImage || 'none') !== 'none'));
  const bgs = imgs.map(e => [e, e.getBoundingClientRect()])
    .filter(([e, r]) => r.width >= 200 && r.height >= 80
      && r.width <= innerWidth * 0.8 && r.height <= innerHeight * 0.8)
    .sort((a, b) => b[1].width * b[1].height - a[1].width * a[1].height);
  const tag = (e) => { e.dataset.wecSlider = e.dataset.wecSlider
      || Math.random().toString(36).slice(2); return e.dataset.wecSlider; };
  const R = r => ({x: r.left, y: r.top, w: r.width, h: r.height});
  for (const [bg, rb] of bgs) {
    const pieces = all.filter(e => e !== bg && !e.contains(bg) && hasImg(e))
      .map(e => [e, e.getBoundingClientRect()])
      .filter(([e, r]) => r.width >= rb.width * 0.08 && r.width <= rb.width * 0.45
        && r.height <= rb.height * 1.05
        && r.left >= rb.left - 5 && r.left < rb.left + rb.width * 0.35
        && r.top < rb.bottom && r.bottom > rb.top)
      .sort((a, b) => a[1].left - b[1].left);
    const handles = all.map(e => [e, e.getBoundingClientRect()])
      .filter(([e, r]) => getComputedStyle(e).cursor === 'pointer'
        && r.width >= 24 && r.width <= 140 && r.height >= 20 && r.height <= 90
        && r.top >= rb.top + rb.height * 0.5 && r.top <= rb.bottom + 120
        && r.left >= rb.left - 5 && r.left < rb.left + rb.width * 0.4
        && !(r.top < rb.bottom - 5 && r.bottom > rb.top + 5))
      .sort((a, b) => (a[1].top - b[1].top) || (a[1].left - b[1].left));
    if (pieces.length && handles.length) {
      return {bg: tag(bg), piece: tag(pieces[0][0]), handle: tag(handles[0][0]),
              rb: R(rb), rp: R(pieces[0][1]), rh: R(handles[0][1])};
    }
  }
  return null;
}"""


def _sel(info: dict, role: str) -> str:
    return '[data-wec-slider="%s"]' % info[role]


def find_slider(page):
    """Return tagged slider geometry, or None.  Parts are found by structure."""
    try:
        info = page.evaluate(SLIDER_FIND_JS)
    except Exception:
        return None
    if not info:
        return None
    return info


def slider_target(full_png: bytes, back_png: bytes, rp: dict, rb: dict):
    """Where the piece's left edge must go (CSS px, relative to the background).

    full_png is the background with the piece shown, back_png the same with the
    piece hidden.  Their difference is the piece silhouette; shade and edge cues
    each propose a gap x; confidence = best / best-elsewhere.
    """
    import numpy as np
    import cv2

    F = cv2.imdecode(np.frombuffer(full_png, np.uint8), cv2.IMREAD_COLOR)
    B = cv2.imdecode(np.frombuffer(back_png, np.uint8), cv2.IMREAD_COLOR)
    if F is None or B is None or F.shape != B.shape:
        return None, 0.0
    s = B.shape[1] / rb["w"]
    x0 = max(0, int((rp["x"] - rb["x"]) * s))
    y0 = max(0, int((rp["y"] - rb["y"]) * s))
    w = min(int(rp["w"] * s), B.shape[1] - x0)
    h = min(int(rp["h"] * s), B.shape[0] - y0)
    if w < 8 or h < 8:
        return None, 0.0
    d = np.abs(F[y0:y0 + h, x0:x0 + w].astype(int) - B[y0:y0 + h, x0:x0 + w].astype(int)).sum(axis=2)
    mask = cv2.morphologyEx((d > 40).astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    ys, xs = np.where(mask)
    if len(ys) < 50:
        return None, 0.0
    mx0, mx1, my0, my1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    m = mask[my0:my1, mx0:mx1]
    ring = cv2.dilate(m, np.ones((9, 9), np.uint8)) - m
    inside = m.astype(np.float32) / m.sum()
    outside = ring.astype(np.float32) / max(ring.sum(), 1)
    band = cv2.cvtColor(B, cv2.COLOR_BGR2GRAY).astype(np.float32)[y0 + my0:y0 + my1]
    if band.shape[0] < m.shape[0]:
        return None, 0.0
    W = band.shape[1] - m.shape[1]
    start = x0 + mx0 + m.shape[1]
    if W <= start + 2:
        return None, 0.0

    def confidence(score):
        score = score.copy()
        score[:start] = -1
        gx = int(np.argmax(score))
        best = float(score[gx])
        far = np.abs(np.arange(len(score)) - gx) > m.shape[1] * 0.6
        far[:start] = False
        second = float(score[far].max()) if far.any() else 0.0
        return int(gx), best / max(second, 1e-6)

    # cue 1: the gap is a darker/lighter copy of the piece (strong on Tencent)
    a = cv2.filter2D(band, -1, inside, anchor=(0, 0), borderType=cv2.BORDER_CONSTANT)
    b = cv2.filter2D(band, -1, outside, anchor=(0, 0), borderType=cv2.BORDER_CONSTANT)
    shade = np.abs(b - a)[0, :W]
    gx1, c1 = confidence(shade)
    # cue 2: the gap's outline has the piece's shape (strong on kns)
    outline = cv2.morphologyEx(m * 255, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    edges = cv2.Canny(band.astype(np.uint8), 50, 150)
    res = cv2.matchTemplate(edges, outline, cv2.TM_CCORR_NORMED)
    edge = res.max(axis=0)[:W] if res.shape[1] >= W else np.pad(res.max(axis=0), (0, W - res.shape[1]))
    gx2, c2 = confidence(edge)
    if abs(gx1 - gx2) <= 3 * s and max(c1, c2) >= 1.5:
        gx = (gx1 + gx2) // 2
        conf = max(_slider_min_conf(), max(c1, c2) * 1.5)
        cue = "both"
    elif c1 >= c2:
        gx, conf, cue = gx1, c1, "shade"
    else:
        gx, conf, cue = gx2, c2, "edge"
    _log("slider cues shade=%.0f@%.1f edge=%.0f@%.1f -> %s" % (gx1 / s, c1, gx2 / s, c2, cue))
    return (gx - mx0) / s, conf


def _wait_slider_outcome(page, piece_sel: str, start_x: float, timeout: float = 4.5) -> str:
    end = time.time() + timeout
    while time.time() < end:
        page.wait_for_timeout(250)
        try:
            d = detect(page)
        except Exception:
            continue
        if not d["present"]:
            return "pass"
        try:
            text = page.locator("body").inner_text(timeout=1200)
        except Exception:
            continue
        if "成功" in text:
            return "pass"
        if re.search(r"失败|错误|再试|请重试", text):
            return "fail"
        try:
            box = page.locator(piece_sel).first.bounding_box()
            if box and abs(box["x"] - start_x) < 2:
                return "fail"
        except Exception:
            pass
    return "none"


def _solve_slider(page, attempts: int | None = None) -> dict:
    attempts = attempts or _attempts()
    started = time.time()
    for i in range(attempts):
        info = find_slider(page)
        if not info:
            return {"solved": False, "method": "slider", "attempts": i + 1,
                    "seconds": round(time.time() - started, 2),
                    "detail": "没有找到滑块结构（或已解决）"}
        bg_sel, piece_sel, handle_sel = _sel(info, "bg"), _sel(info, "piece"), _sel(info, "handle")
        try:
            bg = page.locator(bg_sel).first
            piece = page.locator(piece_sel).first
            handle = page.locator(handle_sel).first
            bg.scroll_into_view_if_needed(timeout=3000)
            page.wait_for_timeout(120)
            info = find_slider(page)
            if not info:
                return {"solved": False, "method": "slider", "attempts": i + 1,
                        "seconds": round(time.time() - started, 2), "detail": "滑块结构消失"}
            bg_sel, piece_sel, handle_sel = _sel(info, "bg"), _sel(info, "piece"), _sel(info, "handle")
            bg = page.locator(bg_sel).first
            piece = page.locator(piece_sel).first
            handle = page.locator(handle_sel).first
            full = bg.screenshot(timeout=4000)
            page.evaluate(
                "(s) => { const e = document.querySelector(s); "
                "e.dataset.wecVis = e.style.visibility; e.style.visibility = 'hidden'; }",
                piece_sel,
            )
            try:
                back = bg.screenshot(timeout=4000)
            finally:
                page.evaluate(
                    "(s) => { const e = document.querySelector(s); "
                    "if (e) e.style.visibility = e.dataset.wecVis || ''; }",
                    piece_sel,
                )
            target, conf = slider_target(full, back, info["rp"], info["rb"])
        except Exception as exc:
            _log("slider 截图/定位失败：%s" % str(exc)[:120])
            _click_refresh(page)
            continue
        _log("slider target=%s conf=%.1f" % (None if target is None else round(target, 1), conf))
        if target is None or conf < _slider_min_conf():
            _click_refresh(page)
            continue
        try:
            bg_box = bg.bounding_box()
            piece_box = piece.bounding_box()
            handle_box = handle.bounding_box()
            if not bg_box or not piece_box or not handle_box:
                _click_refresh(page)
                continue
            start_x = piece_box["x"]
            sx, sy = handle_box["x"] + handle_box["width"] / 2, handle_box["y"] + handle_box["height"] / 2
            page.mouse.move(sx, sy, steps=random.randint(5, 9))
            time.sleep(random.uniform(0.15, 0.3))
            page.mouse.down()
            time.sleep(random.uniform(0.08, 0.15))
            hand, moved, last = 0.0, False, None
            for _ in range(120):
                box = piece.bounding_box()
                if not box:
                    break
                pos = box["x"] - bg_box["x"]
                if last is not None and abs(pos - last) > 0.3:
                    moved = True
                last = pos
                err = target - pos
                if abs(err) < 0.8:
                    break
                if hand > 25 and not moved:
                    break
                step = max(0.6, min(abs(err) * 0.45, 14)) * (1 if err > 0 else -1)
                hand += step
                page.mouse.move(sx + hand, sy + random.uniform(-0.8, 0.8))
                time.sleep(random.uniform(0.01, 0.025))
            time.sleep(random.uniform(0.15, 0.3))
            page.mouse.up()
            if not moved:
                _log("slider 滑块没有跟随手柄，部件认错了")
                return {"solved": False, "method": "slider", "attempts": i + 1,
                        "seconds": round(time.time() - started, 2), "detail": "piece did not follow handle"}
            verdict = _wait_slider_outcome(page, piece_sel, start_x)
            if verdict == "pass":
                return {"solved": True, "method": "slider", "attempts": i + 1,
                        "seconds": round(time.time() - started, 2),
                        "detail": "target=%.1f conf=%.1f" % (target, conf)}
            _log("slider 第 %d 次：%s" % (i + 1, verdict))
            _click_refresh(page)
        except Exception as exc:
            _log("slider 拖动失败：%s" % str(exc)[:120])
            try:
                page.mouse.up()
            except Exception:
                pass
            _click_refresh(page)
            continue
    return {"solved": False, "method": "slider", "attempts": attempts,
            "seconds": round(time.time() - started, 2), "detail": "未能通过滑块验证"}


# ── orchestration ──────────────────────────────────────────────────────────
def _pages(ctx, anchor=None):
    try:
        pages = list(ctx.pages)
    except Exception:
        pages = []
    if anchor is not None:
        pages = [p for p in pages if p is anchor] + [p for p in pages if p is not anchor]
    out = []
    for p in pages:
        try:
            if not p.is_closed():
                out.append(p)
        except Exception:
            continue
    return out


def _scan(ctx, anchor=None):
    """Return (page, detection) for the first page with a captcha signal."""
    for pg in _pages(ctx, anchor):
        try:
            d = detect(pg)
        except Exception:
            continue
        if d.get("present"):
            return pg, d
    return None


def _dispatch(page, detection, attempts: int) -> dict:
    """Try solver(s) matching the detected shape.  Never raises."""
    kinds = set(detection.get("kinds") or [])
    candidates = []
    if "click_word" in kinds:
        candidates.append(("click_word", _solve_click_word))
    if "slider" in kinds:
        candidates.append(("slider", _solve_slider))
    if "image" in kinds:
        candidates.append(("image", _solve_image))
    # A wordless widget or a misnamed one: check the generic structure too.
    if not candidates:
        candidates = [("slider", _solve_slider), ("image", _solve_image)]
    tried = []
    total_attempts = 0
    total_seconds = 0.0
    for name, fn in candidates:
        t0 = time.time()
        try:
            r = fn(page, attempts)
        except Exception as exc:
            r = {"solved": False, "method": name, "attempts": 0,
                 "seconds": round(time.time() - t0, 2),
                 "detail": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
        elapsed = time.time() - t0
        total_seconds += elapsed
        total_attempts += int(r.get("attempts") or 0)
        tried.append({
            "method": name,
            "solved": bool(r.get("solved")),
            "attempts": int(r.get("attempts") or 0),
            "seconds": round(elapsed, 2),
            "detail": str(r.get("detail") or "")[:300],
        })
        if r.get("solved"):
            return {"solved": True, "method": name, "attempts": total_attempts,
                    "seconds": round(total_seconds, 2),
                    "detail": "; ".join(x["method"] + ":" + x["detail"] for x in tried)[:500],
                    "tried": tried}
        _log("%s solver 未通过（%s）" % (name, str(r.get("detail") or "")[:120]))
    return {"solved": False, "method": tried[-1]["method"] if tried else "unknown",
            "attempts": total_attempts,
            "seconds": round(total_seconds, 2),
            "detail": "; ".join(x["method"] + ":" + x["detail"] for x in tried)[:500],
            "tried": tried}


def _wait_for_human(ctx, anchor, seconds: int) -> bool:
    """Give the operator a chance to clear the gate in the visible browser."""
    if seconds <= 0:
        return False
    _log("自动没过，等人处理 %d 秒（在专用浏览器窗口里完成验证）" % seconds)
    deadline = time.time() + seconds
    while time.time() < deadline:
        time.sleep(1.5)
        try:
            if _scan(ctx, anchor) is None:
                _log("检测到验证已被人清除")
                return True
        except Exception:
            continue
    return False


def resolve(ctx, page=None, *, max_rounds: int | None = None, human_wait: int | None = None) -> dict:
    """Detect and try to clear visible captcha(s).  Never raises for solver issues.

    Returns ``state``:
      * ``none``        no captcha signal
      * ``solved``      auto-solved and no captcha signal remains
      * ``human_solved`` operator cleared it while waiting
      * ``needs_manual`` captcha still visible; stop / hand to operator
      * ``disabled``    ``WEB_EVIDENCE_CAPTCHA=off``

    Callers MUST still verify the result page and classify the archived PDF.
    A solved captcha proves the gate was passed, not that the search happened.
    """
    started = time.time()
    if page is None:
        for p in _pages(ctx):
            page = p
            break
    if not enabled():
        return {"state": "disabled", "rounds": [], "attempts": 0,
                "seconds": round(time.time() - started, 2)}
    rounds = max_rounds if max_rounds is not None else _rounds()
    wait_s = _human_wait_default() if human_wait is None else max(0, int(human_wait))

    found = _scan(ctx, page)
    if not found:
        return {"state": "none", "rounds": [], "attempts": 0,
                "seconds": round(time.time() - started, 2)}
    rounds_out = []
    total_attempts = 0
    last_url = found[0].url
    for _ in range(rounds):
        pg, det = found
        try:
            last_url = pg.url
        except Exception:
            pass
        outcome = _dispatch(pg, det, _attempts())
        total_attempts += int(outcome.get("attempts") or 0)
        rounds_out.append(outcome)
        if outcome.get("solved"):
            _log("solved by %s (attempts=%s)" % (outcome.get("method"), outcome.get("attempts")))
            time.sleep(random.uniform(0.8, 1.4))
            found = _scan(ctx, pg)
            if not found:
                break
            # Some sites chain a second challenge (e.g. slider then click-word).
            _log("仍有验证信号，继续下一轮")
            continue
        break

    if _scan(ctx, page) is None:
        state = "solved" if any(r.get("solved") for r in rounds_out) else "none"
    else:
        state = "needs_manual"
        if _wait_for_human(ctx, page, wait_s):
            state = "human_solved"

    return {
        "state": state,
        "rounds": rounds_out,
        "attempts": total_attempts,
        "seconds": round(time.time() - started, 2),
        "page_url": last_url,
    }


def ledger_record(result: dict) -> dict:
    """Compact, JSON-safe record for the run ledger (does not touch the PDF)."""
    if not result or result.get("state") in (None, "none", "disabled"):
        return {"state": (result or {}).get("state", "none")}
    methods = []
    for r in result.get("rounds") or []:
        if r.get("solved"):
            methods.append(r.get("method") or "unknown")
    return {
        "state": result.get("state"),
        "methods": methods,
        "attempts": result.get("attempts", 0),
        "seconds": result.get("seconds", 0),
    }


def describe(result: dict) -> str:
    st = result.get("state")
    if st == "none":
        return "未发现验证码信号"
    if st == "disabled":
        return "验证码自动识别已关闭（WEB_EVIDENCE_CAPTCHA=off）"
    if st == "solved":
        methods = ",".join(r.get("method", "?") for r in result.get("rounds") or [] if r.get("solved"))
        return "已自动通过（%s，共 %s 次尝试，%.1fs）" % (
            methods or "?", result.get("attempts", 0), result.get("seconds", 0))
    if st == "human_solved":
        return "等待后由人工通过（%.1fs）" % result.get("seconds", 0)
    detail = "; ".join(str(r.get("detail") or "") for r in result.get("rounds") or [])[:240]
    return "仍需人工处理" + ("（%s）" % detail if detail else "")


# ── CLI ────────────────────────────────────────────────────────────────────
def _connect(pw, port: int | None = None):
    import capture
    if port is not None:
        capture.PORT = port
    return capture.connect(pw)


def _print_json(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_probe(port: int | None) -> int:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = _connect(pw, port)
        ctx = browser.contexts[0]
        rows = []
        for i, pg in enumerate(_pages(ctx)):
            try:
                d = detect(pg)
            except Exception as exc:
                d = {"error": str(exc)}
            d = dict(d)
            d["page"] = i
            d["slider_structure"] = bool(find_slider(pg))
            rows.append(d)
        _print_json({"pages": rows})
    return 0 if any(r.get("present") for r in rows) else 1


def cmd_solve(port: int | None, wait_s: int | None) -> int:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = _connect(pw, port)
        ctx = browser.contexts[0]
        res = resolve(ctx, None, human_wait=wait_s)
        _log(describe(res))
        _print_json(res)
    return 0 if res.get("state") in ("none", "solved", "human_solved") else 1


def _selftest() -> int:
    """Small dependency-free sanity check of the slider geometry (numpy/cv2)."""
    try:
        import numpy as np
        import cv2

        rng = np.random.default_rng(7)
        B = cv2.cvtColor(rng.integers(60, 220, (150, 300, 3), dtype=np.uint8), cv2.COLOR_RGB2BGR)
        # piece silhouette (square + circle) pasted at the start,
        # with a darker gap copy at x=190 in the background
        mask = np.zeros((150, 300), np.uint8)
        cv2.rectangle(mask, (20, 50), (70, 100), 255, -1)
        cv2.circle(mask, (60, 80), 20, 255, -1)
        # full has the piece visible: give the piece a distinctly different texture
        F = B.copy()
        F[mask > 0] = (90, 180, 200)
        gap = np.zeros_like(mask)
        gap[:, 190:] = mask[:, :-190]
        B[gap > 0] = (B[gap > 0] * 0.45).astype(np.uint8)
        _, fb = cv2.imencode(".png", F)
        _, bb = cv2.imencode(".png", B)
        target, conf = slider_target(fb.tobytes(), bb.tobytes(),
                                      {"x": 20, "y": 0, "w": 60, "h": 150},
                                      {"x": 0, "y": 0, "w": 300, "h": 150})
        print("selftest slider target=%s conf=%.2f" % (target, conf))
        if target is None or abs(target - 210) > 5:
            print("FAIL: expected gap near 210")
            return 1
    except Exception as exc:
        print("selftest skipped/error: %s: %s" % (type(exc).__name__, exc))
        return 1
    print("selftest ok")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="web-evidence-capture local captcha resolver")
    ap.add_argument("command", choices=["probe", "solve", "selftest"])
    ap.add_argument("--port", type=int, default=None, help="CDP port (default: capture.PORT / 9222)")
    ap.add_argument("--wait", type=int, default=None, help="seconds to wait for a human after auto attempts")
    args = ap.parse_args(argv)
    if args.command == "selftest":
        return _selftest()
    if args.command == "probe":
        return cmd_probe(args.port)
    return cmd_solve(args.port, args.wait)


if __name__ == "__main__":
    raise SystemExit(main())
