# web-evidence-capture

把网页检索结果批量固定为合规证据 PDF 的技能。判据、流程和翻车案例看 [`SKILL.md`](SKILL.md)。

## 安装

需要 Python 3.10+、Google Chrome 和 poppler（`pdftotext` / `pdfunite`）。Python 依赖：

```bash
python3 -m pip install -r requirements.txt
```

仅做打印和判定的部分只需要 Playwright；本地验证码识别（`scripts/captcha_resolver.py`）另需
ddddocr、OpenCV、numpy、Pillow。装了 ddddocr 之后这些会被一起装上。

## 快速自检

```bash
python3 -m unittest discover -s tests -v
python3 scripts/captcha_resolver.py selftest
```

`selftest` 造一张合成滑块图，验证几何定位不联网也能跑。完整的浏览器测试需要本机 Chrome。

## 本仓库与安装版

这份是上传到 GitHub 的版本，与本机安装的版本有三处不同：

- 没有 `scripts/project_examples/`：那是一个真实项目的全部工作脚本，含项目主体和人员信息，不上传。
- 没有 `scripts/留痕/`：那是真实项目的留痕 PDF，不上传。
- 正文和脚本里出现的真实公司名，都换成了"某公司""某某某光电"这类占位名。

`SKILL.md` 里提到 `scripts/project_examples/` 的地方，在这份里找不到对应目录，属于正常情况。

## 2026-12-17：本地 captcha resolver

新增 [`scripts/captcha_resolver.py`](scripts/captcha_resolver.py)，支持图形文字码、点选文字、
滑块拼图三类本地识别（ddddocr + OpenCV，不联网），已接入 `capture.py one` 和
`runner_template.py`。它与证据链的分界和开关见
[`references/captcha-resolver.md`](references/captcha-resolver.md)：
**过验证 ≠ 检索成功，仍然必须按原规则验证结果页并判存档 PDF**。
