# Changelog

## 2026-12-17 — 第二轮审计修复（R01–R13）

这一轮按 fail-closed 收紧自动判定：**不能证明确属本次检索的，一律 `★疑…` 转人工而不给
“无记录”**。会出现更多“疑”，这是有意的。

- **R01**：结果区内的空措辞/零计数若与页面其它明确正计数冲突（如“本次检索共 1 条”
  被排除在 regex 外、附件列表却“暂无数据”），改判 `★疑…`；结果区改从剥离页眉页脚后的
  正文提取；没有配置结果区时，仅凭泛化空措辞不再判无记录。
- **R02**：两行“页眉+页脚”启发式只在**单页** PDF 生效；多页 PDF 的末页日期+URL
  不再当家具删掉，错误说明（如“系统出现异常”）能进入 `bad_page_reason`。
- **R03/R10**：删除 body-text 指纹。表单提交期间监听 context 的 `request` 事件，
  只有**带本次关键词的新请求**（URL 或 POST body）出现，才接受当前结果；轮播/页码/
  按钮文案变化不算，同词同文的真实 POST 恢复可入账。
- **R04**：配置了 `result_url_regex` / `result_selector` 就必须全部满足；正文或 URL
  必须出现检索词；多张新标签必须只有一张通过 `valid_result_page` 才选，否则不选；
  PDF 正文不含检索词时判 `★疑…`（打印样式变了也不再给结论）。
- **R05**：`pg.goto` 的主文档响应状态 401/403/407/412/429/5xx 直接 `batch_blocked`；
  另修 `bad_page_reason` 不再拿 URL 里的 `catalog=429` 当 HTTP 429（只看 title）。
- **R06**：`capture.py one` 先写到 `OUT/.one-*/` 临时件，验证后才发布；目标存在则拒绝
  覆盖；失败隔离临时件；`needs_manual` 仍保留任务页。
- **R07**：`audit_evidence.py` 读原件必须匹配台账 SHA-256；缺 `file` 记 bad；
  `relabel.py` 删掉按 basename 递归找替身，并校验 SHA-256。`--strict` 以真正 read 结果为 1。
- **R08**：`click()` 自身超时也可能已送达——捕获后立刻返回“提交状态不明（不重试）”，
  不再 `continue` 去试下一个按钮或回车。
- **R09**：风控/限流提示优先于泛化的「请稍后重试」；补 too many requests / rate limit；
  状态码只看 title；带明确正计数 + 检索词回显的文章引用不算停批；表单入口、等待中、
  打印件三处统一走 `batch_blocked`。
- **R11**：删除正文 `<20 字` 的一刀切；15 字合法短结果保留。只有单页 + 两行 Chrome
  页眉页脚才判无效（并支持 `Page 1 of 1`/`第1页，共1页` 页码）。
- **R12**：`load_config` 启动时编译 `result_url_regex` / `pdf_result_region_pattern`，
  语法错直接报配置错误；合法正则未命中的件改为隔离并进入人工清单，不再计完成。
- **R13**：`capture.py one` 不再输出 “PDF 初判: 无记录” 这类确定结论；只说明已存文件，
  单页快查没有绑定检索条件。
- 新增 8 项回归 → 合计 40 项。

## 2026-12-17 — 审计修复（AUDIT_REPORT F01–F09 等）

- **F01**：把最后一次 captcha gate 放到 `valid_result_page()` 之前；gate 之后到
  `grab()` 之间不再有任何会等待/改变页面的调用。页面在 gate 期间变了，会被新校验拒绝。
- **F02**：表单提交前记录页面指纹（URL + body text），提交后结果区必须真正变化，
  旧结果才会被当作新结果（不会再把上一个主体的零条归给新主体）。
- **F03**：配置了 `pdf_result_region_pattern` 时，计数和「暂无数据」等空措辞都只在
  结果区内判；区域模式不命中时转人工。（函数参数名为 `result_region_pattern`。）
- **F04/F08**：`capture.py one` 打印前拒绝实时错误/验证页，打印后用共享分类器检查存档
  PDF，无效件隔离；`needs_manual` 时不再关闭任务页，CLI 返回非零退出码。
- **F05**：识别到访问过于频繁 / 认证前置 / WAF 等等站点级原因时 `batch_blocked`，
  停止余下主体并保留断点；其它 unexpected exception 也停止本批。
- **F06**：点击成功之后不再被候选按钮循环的 `except Exception: continue` 吞掉，
  不会对同一按钮二次提交。
- **F07**：剥离页眉页脚后正文为空 / 过短（只剩 Chrome 页眉页脚）的 PDF 判为无效证据页。
- **F09**：`audit_evidence.py` 以台账目录解析 `file`（也兼容 PDF 目录），支持
  `--json FILE` 与 `--json=FILE`；加 `--strict`，有可疑项时退出码 1。
- **F11**：Linux 使用 `opencv-python-headless` 的依赖声明；缺 numpy/OpenCV/字体时
  测试 skip 而不是失败。**F12/F13**：修正状态表 / manual 释义 / 旧函数名与
  ddddocr 对比表的日期及 CI run 编号。
- 测试从 19 项增至 32 项：补 F01–F08 的 runner/one 回归和审计路径单测。

## 2026-12-17 — 本地 captcha resolver

### Added

- `scripts/captcha_resolver.py`：本地图形文字码 / 点选文字 / 滑块拼图 resolver，基于
  ddddocr + OpenCV，不调用外部服务。`detect()`、`resolve(ctx, page)`、
  `ledger_record()`、`describe()` 和 `probe` / `solve` / `selftest` 三个 CLI。
  滑块用结构识别 + 双线索 + 闭环拖动，不依赖站点类名；点选按字符概率做最优分配，
  永不靠低置信度猜测；多轮处理连环验证；检测扫描整个 browser context。
- `references/captcha-resolver.md`：能力边界、调用时机、环境变量、台账字段、实测环境，
  以及 ddddocr 与 ddddocr-rs 的对比选型。
- `tests/`：32 项 unittest，覆盖证据分类/共享工具、点选词解析、分配问题、合成滑块缺口、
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
- 32 项测试只在合成页面/合成图上验证了代码逻辑，不代表任何一个具体政务站的识别率；
  新站仍须按 `verified_sites.json` 的纪律实测后才能改变其 status。
