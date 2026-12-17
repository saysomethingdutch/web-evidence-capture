# Captcha resolver — 本地图形 / 点选 / 滑块验证

`scripts/captcha_resolver.py`。设计参照本机 `cnki-browser` 的 `cnki_captcha.py`
（同一套路径：ddddocr 本地推理 + OpenCV，无外部模型、无网络请求）。

## 它不是结果页判据

这是最重要的边界。resolver 只负责**清掉人机验证这道门**，不是结果页验证的替代。

`resolve(ctx, pg)` 返回 `state="solved"` 之后仍然必须走完整条链：

1. 按 `SKILL.md` 判定纪律第 1 条重新读 URL / 结果区 / 检索字段，确认真的到了结果页；
2. 打印到临时目录（`grab(...)`）；
3. 从**存档 PDF** 重新分类（`evidence_core.classify_pdf_text`）；
4. 错误页 / 认证页 / 仍有验证信号的页面进隔离区，不得计完成。

**「验证码过了，页面没结果」不是「无记录」。** 验证码消失以后，页面可能是空白、首页、
旧标签，或者仍停在验证页——这些都只能按原来的结果页判据处理。

## 三种形态

| 形态 | 识别方式 | 做法 |
|---|---|---|
| 图形文字码 | 可见的验证码图片 + 附近的输入框（占位符/name/id 含 验证码/captcha 等），或标题里有短提示 | ddddocr `classification(probability=True)` → 平均置信度≥0.60、文本 2–12 字符才提交；不够就换图，不猜 |
| 点选文字（`请依次点击【呢,场,小】`） | 短提示里的方括号词 + 最大的可见图片 | ddddocr `detection` 找字框；对每框多角度旋转，问分类器「这个必需字在每格的概率」；最优分配；最低字分 <0.05 就换图 |
| 滑块拼图 | 不依赖任何类名：把「最大 image-bearing 元素」当背景、8–45% 宽且在左侧的当拼块、其下方的小 pointer 元素当手柄 | 隐藏拼块前后截图求轮廓；阴影 + 边缘两种线索给出的缺口位置一致才拖；闭环拖动（每步读拼块真实位置）；置信度 <2.7 就换图 |

`resolve` 连续处理最多 `..._ROUNDS`(默认 3) 轮，能处理「滑块 → 点选」「点选 → 点选」
这类连环验证。候选验证可能在另一个标签页里，检查整个 browser context，不只看当前页。

**不做**：登录、短信、实名认证、机构账号；iframe 里的验证码（当前不跨 frame）；
reCAPTCHA / hCaptcha 这类交互式人机验证；任何外部打码平台。
iframe 跨 frame 支持和「颜色/形状一样」的语义点选已记在 [`TODO.md`](../TODO.md)，
没有实测通过前不要声称支持。

## 为什么不需要逐站写选择器

- **可见性**先过关：元素要有真实宽高、不是 `display:none`/`visibility:hidden`、在
  视口附近。隐藏的 captcha 组件（很多站都预置一个）不触发。
- **滑块只看结构关系**：背景是最大的带图元素，拼块是它里面左侧、占 8–45% 宽的
  带图元素，手柄是下方的小 pointer 元素；不用 `.verify-sub-block` 这类类名。
- **点选看文字提示**：从可见短文本找「请依次点击【…】」，再把 `【】` 里的字交给
  ddddocr 的检测框和字符概率去分配，不用站点给的坐标。
- **图形码看邻接关系**：属性/占位符含验证码语义的图片与其附近输入框配对。
- **每轮重新检测**：一轮验证通过后重新 `detect`，连环验证（如滑块→点选）继续做；
  结果信号仍由原来的 `valid_result_page` 和存档 PDF 判，和 resolver 无关。
- 认不出就 `needs_manual`。所谓「自适应」不是保证任意站点的验证码都能过。

## 接入

`runner_template.py` 在每次 goto 后、`_wait_result` 轮询中、最后一次 `valid_result_page`
之前调用 `captcha_resolver.resolve`。**最后一个 gate 之后先重新 `valid_result_page` 再
立即 `grab`**，中间不放可能等待或改变页面的调用——否则会把旧 proof 拼到新页面
（audit F01，已修）。`capture.py one` 打印前会拒绝实时的错误/验证页，打印后再判存档
PDF，无效则移入 `异常页_不得作为底稿/`；`needs_manual` 时保留任务页并非零退出。

`resolve` 的 state 与调用方去向：

| state | 含义 | 调用方 |
|---|---|---|
| `none` / `disabled` | 没有信号 / 被开关关闭 | 继续原流程 |
| `solved` / `human_solved` | 自动或等候人工清掉，已确认无残留 | 继续，但仍必须结果页验证 + 存档 PDF 判定 |
| `needs_manual` | 仍有人机验证 | runner 抛 `CaptchaBlocked`，整批停止等人工；CLI 非零退出 |

重跑用台账断点续跑；不要继续下一个主体。

自定义 runner 只需两行：

```python
import captcha_resolver

res = captcha_resolver.resolve(ctx, pg)          # 默认扫整个 context
if res["state"] == "needs_manual":
    raise SystemExit("captcha needs manual: " + captcha_resolver.describe(res))
# state=solved 后，仍必须做 valid_result_page() 并判存档 PDF
```

`ctx` 是 Playwright BrowserContext，`pg` 是当前页面（可为 None）。返回值：

```json
{"state": "solved", "attempts": 2, "seconds": 3.4,
 "page_url": "https://...", "rounds": [
   {"method": "slider", "solved": true, "attempts": 1, "detail": "target=..."}
 ]}
```

`state` 除上表五种外没有别的；只有 `needs_manual` 会让 runner 抛 `CaptchaBlocked`。

### CLI

```bash
python3 scripts/captcha_resolver.py probe   # 体检：逐页列出信号与滑块结构，不点击
python3 scripts/captcha_resolver.py solve   # 尝试解当前浏览器里看得见的验证
python3 scripts/captcha_resolver.py selftest # 合成背景/拼块/缺口，不联网，验证几何
```

`--port 9222` 指定 CDP 端口。`probe` 的退出码 0 表示有信号；`solve` 退出码 0 表示
无验证或已通过，1 表示仍需人工（配合 shell 的 `&&` 用前注意）。

### 台账字段

自动过验证时，runner 在台账记录里加：

```json
"captcha": [{"state": "solved", "methods": ["click_word"], "attempts": 2, "seconds": 7.1}]
```

**PDF 一个字节都不变**。这是审计痕迹：复核人能看到本份留痕在打印之前经过自动
人机验证。`relabel.py` / `audit_evidence.py` 不读这个字段，结论仍只来自存档 PDF。

## 开关与阈值

| 环境变量 | 默认 | 作用 |
|---|---:|---|
| `WEB_EVIDENCE_CAPTCHA` | `auto` | `off`/`0` 恢复纯人工模式 |
| `WEB_EVIDENCE_CAPTCHA_ATTEMPTS` | `4` | 每种形态每次尝试的图片/提交次数上限 |
| `WEB_EVIDENCE_CAPTCHA_ROUNDS` | `3` | 连环验证最多几轮 |
| `WEB_EVIDENCE_CAPTCHA_MIN_SCORE` | `0.60` | 图形文字码的 ddddocr 平均置信度阈值 |
| `WEB_EVIDENCE_CAPTCHA_MIN_CHAR_SCORE` | `0.05` | 点选文字的最优分配最低字概率 |
| `WEB_EVIDENCE_CAPTCHA_SLIDER_MIN_CONF` | `2.7` | 滑块缺口的置信度阈值（best/次优） |
| `WEB_EVIDENCE_CAPTCHA_WAIT` | `0` | 自动失败后等人在有头窗口里处理的秒数（默认不等） |

阈值都偏保守：把握不够宁可换图或返回 `needs_manual`，不提交低置信度答案。
自动失败后**不要**连续重试同一主体；触发访问受限、封禁、申诉提示时整批停并转人工。
不要用打码平台、短信接码、轮换账号等方式「绕过」站点控制。

## 依赖与实测环境

```bash
python3 -m pip install -r requirements.txt
```

本机实测环境（2026-12-17）：macOS、Python 3.14.7、ddddocr 1.6.1、opencv-python
5.0.0.93、numpy 2.5.4、Pillow 13.0.0、playwright 1.64.1、onnxruntime 1.31.1。
ddddocr 官方 README 写「最大 Python 3.12」，但本机 3.14.7 跑通；保守选官方支持
的 Python 3.10–3.12 更稳。系统还要有 Google Chrome、poppler（`pdftotext`）。

`python3 -m unittest discover -s tests -v` 现有 38 项：证据分层 / `strip_print_furniture`
共享；点选词解析；分配问题；合成滑块缺口；Playwright 下的验证码信号/滑块结构；
本地 HTTPServer 上的图形码（识别→填框→提交→结果页）和滑块（结构→拖动→成功）端到端。
另有 10 项用真 Chrome 打印/共享分类器跑的 runner 证据回归：F01 校验后跳转、
F02 旧结果/真实请求、R05 实际 HTTP 429、R06 不覆盖原文件、F05 限流停批、
F06 点击后异常不二次提交、F04/F08 单页拒收与退出码。
**这些用合成页面和合成图，不代表任何具体政务站的识别成功率**；新站要实测，
按 `verified_sites.json` 的纪律重新验证。

CNKI 的实测数字来自 `cnki-browser`（同一套算法、知网专用选择器）：点选 15/15，
滑块（下载门）15/15、kns 10/10，点选每次 11–19 秒。这些数字**不能**直接套到别的站。

## ddddocr 与 ddddocr-rs：为什么选原版

对比抓取日期：2026-12-17（GitHub API）。原版是 [sml2h3/ddddocr](https://github.com/sml2h3/ddddocr)，
Rust 移植是 [mzdk100/ddddocr-rs](https://github.com/mzdk100/ddddocr-rs)。

| | 原版 Python ddddocr | ddddocr-rs |
|---|---|---|
| 社区 | ~15,030 stars / 2,378 forks / 123 open issues | ~27 stars / 3 forks / 1 open issue |
| 最新提交 / 仓库推送 | 默认分支 `c40f56f`，2026-03-06；`pushed_at` 2026-03-10；PyPI 1.6.1 | 默认分支 `651d969`，2026-12-14；crate 0.1.1 |
| 能力 | classification、`probability` + confidence、目标检测 `detection`、`slide_match` / `slide_comparison`、颜色过滤、自定义模型、字符集、HTTP API | **只有 classification**（返回 `String`） |
| 置信度 | 有（逐 step 概率） | 无；无法按阈值拒答 |
| 检测 / 点选字 | 有 | 无 → 点选验证码做不了 |
| 滑块 | 有（内置两个匹配算法；本 skill 自己用 OpenCV 结构解法） | 无 |
| 模型 | 包内带 common_old/common/common_det.onnx | 要自己另找 `ddddocr.onnx`；README 说可从原版仓库拿 |
| 依赖 | Python + onnxruntime，已在本机与 cnki-browser 实跑 | Rust ≥1.92、ort 2.0.0-rc.15（预发布） |
| 工程状态 | 长期维护；本机已有实测 | GitHub Actions run `49253426931`（2026-12-14）：Build 成功、Run tests 失败；[issue #1](https://github.com/mzdk100/ddddocr-rs/issues/1)「识别正确率是0，全部乱码」仍 open |

结论：**用原版 Python ddddocr**。它不但是我们需要的唯一一个同时具备「检测 + 概率」
的实现，而且在本机与 `cnki-browser` 已有可复现的成功数据。ddddocr-rs 目前只能做
「给一张图返回一串字」，缺少本 skill 做置信度拒绝、点选、滑块需要的接口；它的
「全乱码」issue 和红 CI 也说明没有达到能进入证据链路的状态。除非以后要在纯 Rust
服务里做只用 classification 的小工具，并且自己补模型、置信度和准确率评测，否则
不值得换成它。

参考：
[ddddocr README](https://github.com/sml2h3/ddddocr#readme) ·
[ddddocr-rs README](https://github.com/mzdk100/ddddocr-rs#readme) ·
[ddddocr-rs issue #1](https://github.com/mzdk100/ddddocr-rs/issues/1)
