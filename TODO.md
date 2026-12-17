# TODO

## captcha_resolver

- [ ] **iframe 内验证码**（2026-12-17 用户点名先记）。现在 `detect()` / `resolve()` 只扫
  顶层 document，Playwright 的 `page.locator` 也不穿透 frame，所以页面里
  `<iframe src="…captcha…">` 的那类验证会走 `needs_manual`。做法：遍历 `page.frames`，
  在每个 Frame 上跑 `evaluate`/locator，把返回的 frame 和它的页面坐标带回求解器；
  `<iframe>` 元素本身有偏移量，截图坐标要按该 frame 的 bounding box 换算。
  同源/跨域 frame 的 `evaluate` 可用性、iframe 嵌套和 sandbox 都要各写 fixture 测试。
  现在的 HTML 测试都用单文档，没有覆盖这一层。
- [ ] **带语义条件的点选验证（版权保护中心著作权查询，用户 2026-12-17 截图）**。
  例：「请点击大写Y颜色一样的大写J」——既不是
  `请依次点击【…】` 的显式字表，也要先从字形里分出「是哪个字 + 什么颜色」，再解
  颜色/形状关系。实测（用户 2026-12-17 截图，640×322 的验证码区域）ddddocr 的
  detection 只给出 2 个框、还要靠识别器读字形，覆盖不了全部 3D 彩色字。
  要支持得先做彩色字形分割 + 逐字识别 + 颜色聚类 + 提示句式解析；没有实测通过前
  不打开。用户认为若能解决意义较大，可以考虑 fork ddddocr 做专项适配；先做真实
  样本集、验证 OCR/det 是否够用，再决定要不要改模型。
- [ ] 真实站点回归集（脱敏的截图 + 成功判定）和成功率统计；现在的 38 项测试只覆盖
  合成 HTML/合成图，不能代表任何具体政务站。
