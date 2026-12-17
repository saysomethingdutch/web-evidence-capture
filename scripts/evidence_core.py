#!/usr/bin/env python3
"""网页留痕的共享判定与台账工具。

runner 与 relabel 必须共用这一层，否则两边的词表或优先级一旦漂移，
同一份 PDF 会被判成两个结论。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from typing import Any


EMPTY_PHRASES = (
    "未找到相关结果", "没有找到相关", "未找到与", "暂无数据", "暂无相关",
    "未查询到", "没有符合条件", "无符合条件记录", "没有找到", "未能搜到",
)

ERROR_PHRASES = (
    # 「已撤稿或删除」是内容不存在页，不是空结果页。实测呼和浩特市自然资源局
    # 对带全角括号的公司名返回此页，却被当成结果页存进底稿并判了「疑模糊匹配」——
    # 判定纪律第 2 条「站点报错 ≠ 检索无结果」在这里被破了。
    "页面已撤稿或删除", "已撤稿或删除", "您访问的页面不存在", "页面不存在或已删除",
    "对不起，您访问的页面", "站点不存在", "源站不可达",

    "出了点小问题", "系统出现异常", "请稍后重试", "请返回重试", "网络不给力",
    "服务异常", "访问过于频繁", "请求被阻断", "拒绝访问", "页面不存在",
    "not found", "service unavailable", "too many requests",

    # 云加速节点的网关错误页。实测北京法院网检索时结果页最后一页是
    # 「Error 502 网关错误 / 云节点 / 源服务器」，前面几页却是正常首页内容 ——
    # 单看首页会以为检索成功了，其实检索请求根本没到源站。
    "网关错误", "网关超时", "bad gateway", "gateway timeout", "源服务器",
)

# 前端还在渲染就打印 = 存下一张半成品。这几个词出现在正文里，说明结果区没定型。
# 实测信用中国（内蒙古）结果页只有一行「正在搜索，请稍后...」，
# 新疆法院网留着「请稍候」，都被当成有效结果页存了下来。
LOADING_PHRASES = (
    "正在搜索", "正在加载", "正在查询", "加载中", "请稍后", "请稍候", "数据加载中",
)

AUTH_PHRASES = (
    "请登录后继续", "登录后方可", "尚未登录", "请先登录", "扫码登录",
    "请输入验证码", "安全验证", "人机验证", "拖动滑块",
)

COUNT_PATTERNS = (
    re.compile(r"共(?:检索到|查询到|找到|有)?(?:约)?([0-9,，]+)(?:条|篇|个|项)"),
    re.compile(r"为您找到(?:约)?([0-9,，]+)(?:条|篇|个|项)"),
    re.compile(r"找到(?:约)?([0-9,，]+)(?:条|篇|个|项)"),
    # 「找到记录约 0 条，耗时 0.16 秒」——上海市公安局的措辞，动词和数字之间夹了名词。
    # 正则贴着「找到」写会漏掉它，于是一张回显了主体全称、明写 0 条的标准无记录页，
    # 被判成「未出现可复核计数、需人工确认」。**动宾之间要允许夹一个短名词。**
    re.compile(r"(?:找到|检索到|查询到|搜索到)[^0-9]{0,6}?(?:约)?([0-9,，]+)\s*(?:条|篇|个|项)"),
    # 「为您筛选到 379 条结果」——青岛市政府网站统一检索用的措辞，不含「找到」。
    # 漏掉它会让一个明明返回了结果的页面被判成「未出现可复核计数」。
    re.compile(r"筛选到(?:约)?([0-9,，]+)(?:条|篇|个|项)"),
    re.compile(r"相关结果[:：]?\s*(?:约)?([0-9,，]+)\s*(?:条|篇|个|项)"),
)


def compact(text: str) -> str:
    return re.sub(r"\s+", "", (text or "")).lower()


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_json(path: str, payload: Any) -> None:
    """同进程崩溃时不留下半截 JSON；多进程并发仍应使用独立台账。"""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ledger-", suffix=".json", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _counts(flat: str) -> list[int]:
    nums: list[int] = []
    for pattern in COUNT_PATTERNS:
        for raw in pattern.findall(flat):
            try:
                nums.append(int(raw.replace(",", "").replace("，", "")))
            except ValueError:
                pass
    return nums


def has_positive_count(text: str) -> bool:
    """True when text contains an explicit positive result count."""
    return any(n > 0 for n in _counts(compact(text)))


_COUNT_CONTEXT_IGNORE_RE = re.compile(r"收藏|点赞|评论|浏览|关注|粉丝|分享|喜欢|下载")


def _has_other_positive_count(body_flat: str, scope_flat: str) -> bool:
    """A positive count outside the result area that looks like the query total.

    Counts explicitly labelled as favourites, comments, views etc. are noise.
    If any unlabelled positive count is found, an "empty" conclusion conflicts
    with the page and must go to manual review (audit R01).
    """
    for pattern in COUNT_PATTERNS:
        for m in pattern.finditer(body_flat):
            try:
                n = int(m.group(1).replace(",", "").replace("，", ""))
            except (ValueError, IndexError):
                continue
            if n <= 0:
                continue
            # Look only at the label immediately before the count: in
            # 我的收藏 共 9 条 the word 收藏 belongs to the count; the short
            # tail after a main total may mention 收藏 later in the page.
            context = body_flat[max(0, m.start() - 12):m.start()]
            if not _COUNT_CONTEXT_IGNORE_RE.search(context):
                return True
    return False


def bad_page_reason(text: str, title: str = "", url: str = "") -> str | None:
    """只匹配明确的错误/认证语句；不要用裸“登录”二字误伤正常结果页导航栏。"""
    flat = compact("\n".join((title, url, text[:4000])))
    if not flat:
        return "页面正文为空"
    # 多提示同时出现时（如「访问过于频繁，请稍后重试」），先认能决定整批停止的
    # 风控/限流词，不能被前面较泛的「请稍后重试」抢走（审计 R09）。
    for hint in BLOCKING_REASON_HINTS:
        if compact(hint) in flat:
            return f"错误/风控页：{hint}"
    for phrase in ERROR_PHRASES:
        if compact(phrase) in flat:
            return f"错误/风控页：{phrase}"
    for phrase in AUTH_PHRASES:
        if compact(phrase) in flat:
            return f"认证前置页：{phrase}"
    # 加载态**只看正文，不看标题**。单页应用常常把 <title> 一直留在「加载中」，
    # 正文却早已渲染完 —— 内蒙古公安厅的检索页正文明写「相关结果约 0 个／
    # 很抱歉！未能搜到您想要的内容」，标题却还是「加载中」，
    # 把标题算进来就会把一份完好的空结果件判成半成品。
    body_flat = compact(text[:4000])
    for phrase in LOADING_PHRASES:
        if compact(phrase) in body_flat:
            return f"页面未渲染完：正文留着「{phrase}」"
    # 状态码只在标题里认，不能在正文里搜。
    # 正文里的 403/412/429 极可能是正常内容：实测克拉玛依市政府检索结果页被判成
    # 「HTTP/WAF 拦截页」，元凶是新闻链接里的一段哈希 …bbdc429dad33…，其中含 429。
    # 正常证据被误扔进隔离区，比漏判一个拦截页更糟——拦截页还有正文空、
    # ERROR_PHRASES 等多重兜底，而误伤是静默的。
    # 只看标题。URL 的查询参数可能正好有 catalog=429（审计 R09 的 ordinary_code），
    # 把 URL 拼进来会把正常结果页误认成 HTTP/WAF 拦截页。
    head = compact(title)
    if re.search(r"(?:^|[^0-9])(?:403|412|429)(?:[^0-9]|$)", head):
        return "HTTP/WAF 拦截页"
    return None


def _extract_result_region(text: str, result_region_pattern: str | None) -> str | None:
    if not result_region_pattern:
        return None
    try:
        m = re.search(result_region_pattern, text, flags=re.S | re.I)
    except re.error:
        return None
    if not m:
        return None
    return m.group(1) if m.lastindex else m.group(0)


def strip_print_furniture(text: str) -> str:
    """去掉每页的首行（页眉：标题+时间）和末行（页脚：网址+页码）。"""
    out = []
    raw_pages = text.split("\f")
    single_page = len([p for p in raw_pages if p.strip()]) == 1
    for page in raw_pages:
        lines = [x for x in page.splitlines() if x.strip()]
        if len(lines) > 2:
            lines = lines[1:-1]
        elif single_page and len(lines) == 2 and _looks_like_print_furniture_only(lines):
            # A body-less print has exactly two lines: the Chrome header and footer.
            # Only do this for a single-page print: on page 2 of a multi-page
            # document, a date + URL line can be real body text (audit R02).
            # A short but real two-line body must survive too.
            lines = []
        out.append("\n".join(lines))
    return "\n".join(out)


_PRINT_FOOTER_RE = re.compile(r"(?:https?://|www\.)\S+", re.I)
_PRINT_PAGENUM_RE = re.compile(
    r"(?:^|\s)(?:\d{1,3}\s*/\s*\d{1,3}"
    r"|Page\s+\d{1,3}\s+of\s+\d{1,3}"
    r"|第?\s*\d{1,3}\s*页[，,\s]*(?:共|总)?\s*\d{1,3}\s*页)\s*$", re.I)
_PRINT_HEADER_DATE_RE = re.compile(
    r"\b\d{1,4}[./-]\d{1,2}[./-]\d{1,4}\b|\b\d{1,2}:\d{2}\b|年.{0,3}月|月.{0,3}日")


def _looks_like_print_furniture_only(lines: list[str]) -> bool:
    """True when two lines are Chrome's header (title + date) and footer (URL + n/N)."""
    return bool(
        _PRINT_FOOTER_RE.search(lines[1])
        and _PRINT_PAGENUM_RE.search(lines[1])
        and _PRINT_HEADER_DATE_RE.search(lines[0])
    )


def classify_pdf_text(
    text: str,
    keyword: str | None = None,
    result_region_pattern: str | None = None,
) -> tuple[str, str]:
    """从最终 PDF 文本判定证据状态。

    通用解析器不会用“全文出现检索词”证明命中，因为搜索框、标题和面包屑都会
    回显检索词。只有站点配置提供了可复核的结果区正则时，才在结果区内判断
    “真命中/疑拆词”；否则非零结果统一交人工核阅。
    """
    body = strip_print_furniture(text)
    body_flat = compact(body)
    # A short result line is legal (e.g. “搜索结果 SAMPLE-A 共0条”); do not
    # reject it by a length heuristic.  Only a truly empty body is invalid here.
    if len(body_flat) < 5:
        return "⚠无效证据页", "剥离页眉页脚后正文为空或过短"

    # **判定前先剥掉打印页眉页脚。** 页眉印的是 document.title，单页应用常年停在
    # 「加载中」；页脚印的是完整网址。这两行是打印器加的，不是页面内容 ——
    # 拿它们去判「页面未渲染完」会把一份正文完好的空结果件判成半成品
    # （内蒙古公安厅：正文写着「相关结果约 0 个」，页眉写着「加载中」）。
    # 页眉页脚里的异常另有两道关拦：grab() 的标题粗筛、archive() 对实时正文的判定。
    reason = bad_page_reason(body)
    if reason:
        if not (keyword and has_positive_count(body) and compact(keyword) in body_flat):
            return "⚠无效证据页", reason

    if keyword and compact(keyword) not in body_flat:
        # The footer URL also contains the keyword; only the body (after
        # removing print furniture) proves what was actually printed.
        return "★疑模糊匹配需甄别", "存档 PDF 正文中未出现检索词，主体归属不能确认"

    # **零结果 / 空措辞也要在「已配置的结果区」里找。** 只看全页时，侧栏收藏夹的
    # “暂无数据”会把主列表明明有记录的结果页判成无记录（实测 list_sidebar）。
    # 配置了结果区却提取不到时，不能退回全页判空，直接转人工。
    region = _extract_result_region(body, result_region_pattern) if result_region_pattern else None
    if result_region_pattern and region is None:
        return "★疑模糊匹配需甄别", "配置的结果区正则未命中，需人工确认"
    scope_flat = compact(region) if region is not None else compact(text)
    counts = _counts(scope_flat)
    positive_counts = [n for n in counts if n > 0]
    zero_count = any(n == 0 for n in counts)
    empty_hit = next((p for p in EMPTY_PHRASES if compact(p) in scope_flat), None)

    # 同一页既写非零计数又写“暂无”时，后者常来自侧栏/空模块；不能直接判无记录。
    if positive_counts:
        if region is not None and keyword:
            core = compact(keyword)
            if core and core not in compact(region):
                return "★疑模糊匹配需甄别", (
                    f"结果计数为非零（{max(positive_counts)}），但配置的结果区不含完整检索词"
                )
        return "★有结果需核阅", f"结果计数为非零（{max(positive_counts)}）"

    if zero_count:
        if _has_other_positive_count(body_flat, scope_flat):
            return "★疑模糊匹配需甄别", "结果区零计数与页面中的其它正计数冲突，需人工确认"
        return "无记录", "结果计数明确为 0"
    if empty_hit:
        if result_region_pattern is None:
            return "★疑模糊匹配需甄别", "未配置结果区，正文里的空措辞不能单独证明该主体无记录"
        if _has_other_positive_count(body_flat, scope_flat):
            return "★疑模糊匹配需甄别", "结果区空措辞与页面中的其它正计数冲突，需人工确认"
        return "无记录", f"页面明确显示“{empty_hit}”"

    # 没有可复核的零结果或非零计数，不能靠关键词回显猜结论。
    return "★疑模糊匹配需甄别", "结果页未出现可复核计数或明确空结果，需人工确认"


def result_family(result: str) -> str:
    if result == "无记录" or "无记录" in result:
        return "empty"
    if "无效证据页" in result:
        return "invalid"
    return "nonempty"


# 这些是站点级别的访问控制/认证提示，不是"这一条没查到"。
# runner 遇到它们必须整批停下，不能把其余主体继续跑完。
BLOCKING_REASON_HINTS = (
    "访问过于频繁", "访问频率过高", "访问受限", "请求被阻断", "拒绝访问",
    "访问被拒绝", "访问异常", "异常访问", "账号被封", "账号封禁", "账号异常",
    "封禁", "WAF", "HTTP/WAF 拦截页", "too many requests", "too many request",
    "rate limit", "rate limited",
)


def is_blocking_reason(reason: str | None) -> bool:
    """True for auth / risk-control page reasons returned by bad_page_reason()."""
    if not reason:
        return False
    if reason.startswith("认证前置页"):
        return True
    return any(hint in reason for hint in BLOCKING_REASON_HINTS)
