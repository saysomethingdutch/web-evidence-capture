# Changelog

## 2026-12-17 — 本地 captcha resolver

### Added

- `scripts/captcha_resolver.py`：本地图形文字码 / 点选文字 / 滑块拼图 resolver，基于
  ddddocr + OpenCV，不调用外部服务。`detect()`、`resolve(ctx, page)`、
  `ledger_record()`、`describe()` 和 `probe` / `solve` / `selftest` 三个 CLI。
  滑块用结构识别 + 双线索 + 闭环拖动，不依赖站点类名；点选按字符概率做最优分配，
  永不靠低置信度猜测；多轮处理连环验证；检测扫描整个 browser context。
- `references/captcha-resolver.md`：能力边界、调用时机、环境变量、台账字段、实测环境，
  以及 ddddocr 与 ddddocr-rs 的对比选型。
- `tests/`：19 项 unittest，覆盖证据分类/共享工具、点选词解析、分配问题、合成滑块缺口、
  Playwright 下的验证码信号与滑块结构，以及本地 HTTPServer 上的图形码 / 滑块端到端。
- `requirements.txt`；README 增加安装与自检说明。

### Changed

- `scripts/capture.py`：`one` 在打印前调用 resolver；`--no-captcha` 可关自动识别。
  另外 `start` 显式打开 `about:blank` 并 `start_new_session=True`，`connect` 在没有
  page tab 时经 HTTP `/json/new` 补一个空白页（`connect_over_cdp` 的 no-page 类报错）。
- `scripts/runner_template.py`：goto 之后、等待结果时、grab 之前接入 resolver。自动不通过
  抛 `CaptchaBlocked` 并**整批停止**等人工；台账新增 `captcha` 字段（state / methods /
  attempts / seconds），PDF 不变。
- `SKILL.md`：新增判定纪律 2c「验证码通过 ≠ 检索成功」；重写「人机配合」为本地 resolver
  优先 / 登录实名人工 / 风控停止；更新脚本与参考索引。
- `references/site-patterns.md` E 型与 `references/pitfalls.md` 无头限制同步更新。
- `scripts/audit_evidence.py`：删除自己复制的 `strip_furniture`，改用
  `evidence_core.strip_print_furniture`，避免两处漂移。
- `scripts/evidence_core.py`：导出 `strip_print_furniture`。

### Known limits

- 不处理登录、短信、实名认证、机构账号、iframe 内验证码、reCAPTCHA/hCaptcha。
- 19 项测试只在合成页面/合成图上验证了代码逻辑，不代表任何一个具体政务站的识别率；
  新站仍须按 `verified_sites.json` 的纪律实测后才能改变其 status。
