"""Unit tests for the shared evidence classifier (stdlib unittest only)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import evidence_core as ec  # noqa: E402


class EvidenceCoreTests(unittest.TestCase):
    def test_strip_print_furniture_keeps_body(self):
        page = "标题 2026-01-01\n共找到 0 条结果\nhttps://example.com 1/1\n"
        self.assertEqual(ec.strip_print_furniture(page), "共找到 0 条结果")

    def test_zero_count_is_empty_result(self):
        result, reason = ec.classify_pdf_text("某站搜索结果页面（测试）\n共检索到 0 条记录\n")
        self.assertEqual(result, "无记录")
        self.assertIn("0", reason)

    def test_positive_count_needs_review(self):
        result, _ = ec.classify_pdf_text("某站搜索结果页面（测试）\n为您找到 12 条结果\n")
        self.assertEqual(result, "★有结果需核阅")

    def test_error_page_is_not_an_empty_result(self):
        result, reason = ec.classify_pdf_text("某站检索页面（测试）\n抱歉，出了点小问题，请稍后重试")
        self.assertTrue(result.startswith("⚠无效证据页"), result)
        self.assertIn("错误", reason)

    def test_loading_title_does_not_invalidate_body(self):
        # The title is the header; only the body may be used for loading checks.
        self.assertIsNone(ec.bad_page_reason("相关结果约 0 个", title="加载中", url="https://x"))

    def test_audit_uses_the_shared_furniture_helper(self):
        import audit_evidence

        self.assertIs(audit_evidence.strip_print_furniture, ec.strip_print_furniture)

    def test_sidebar_empty_phrase_does_not_override_the_result_region(self):
        text = ("页眉\n搜索结果：样本编号 REC-001 名称 SAMPLE-A 类别 公示信息，"
                "本条记录可在详情页查看。\n我的收藏\n暂无数据\n页脚")
        pattern = r"搜索结果(.*?)我的收藏"
        result, _ = ec.classify_pdf_text(text, keyword="SAMPLE-A",
                                         result_region_pattern=pattern)
        self.assertTrue(result.startswith("★"), result)

    def test_region_zero_count_still_means_empty(self):
        text = "页眉\n搜索结果 SAMPLE-A 共 0 条，未找到相关结果。\n我的收藏\n暂无数据\n页脚"
        result, _ = ec.classify_pdf_text(text, keyword="SAMPLE-A",
                                         result_region_pattern=r"搜索结果(.*?)我的收藏")
        self.assertEqual(result, "无记录")

    def test_configured_region_that_does_not_match_is_manual(self):
        result, reason = ec.classify_pdf_text(
            "页眉\n搜索结果 SAMPLE-A 共 0 条，这是足够长的正文。\n页脚",
            keyword="SAMPLE-A", result_region_pattern="不存在的区域(.*?)")
        self.assertTrue(result.startswith("★"), result)
        self.assertIn("结果区", reason)

    def test_bodyless_print_with_only_header_and_footer_is_invalid(self):
        text = ("资料查询                                        12/17/26, 12:15 PM\n"
                "\n\n\n"
                "https://fixture.invalid/search?q=SAMPLE-A                  1/1\n\f")
        self.assertEqual(ec.strip_print_furniture(text).strip(), "")
        result, reason = ec.classify_pdf_text(text, keyword="SAMPLE-A")
        self.assertTrue(result.startswith("⚠无效证据页"), (result, reason))

    def test_audit_evidence_resolves_file_relative_to_ledger(self):
        import audit_evidence

        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "pdf"))
            pdf = os.path.join(d, "pdf", "one.pdf")
            with open(pdf, "wb") as f:
                f.write(b"%PDF-fake")
            ledger = os.path.join(d, "ledger.json")
            rec = {"file": "pdf/one.pdf"}
            # The documented invocation passes the PDF directory as outdir.
            # The new resolution still starts from the ledger's directory.
            self.assertEqual(
                audit_evidence._resolve_evidence_path(ledger, os.path.join(d, "pdf"), rec),
                pdf,
            )
            self.assertEqual(
                audit_evidence._resolve_evidence_path(ledger, d, rec), pdf)

    def test_blocking_reason_is_limited_to_auth_and_risk_control(self):
        self.assertTrue(ec.is_blocking_reason("错误/风控页：访问过于频繁"))
        self.assertTrue(ec.is_blocking_reason("认证前置页：请先登录"))
        self.assertFalse(ec.is_blocking_reason("未找到可复核的结果页结构信号"))

    def test_attachment_empty_does_not_override_a_positive_main_total(self):
        text = (
            "资料查询                                        12/17/26, 2:57 PM\n\n\n\n\n"
            "  离线合成样本，仅供软件回归测试，不是实际检索凭证。\n"
            "  信息中心 公开目录 资料查询 我的收藏 历史记录 办事指南 常见问题 使用帮助\n"
            "  本次检索共 1 条\n  搜索结果\n  编号 REC-001 名称 SAMPLE-A\n"
            "  附件列表：暂无数据\n  我的收藏\n\n"
            "https://fixture.invalid/search?q=SAMPLE-A                       1/1\n\f"
        )
        result, _ = ec.classify_pdf_text(text, keyword="SAMPLE-A",
                                         result_region_pattern="搜索结果(.*?)我的收藏")
        self.assertTrue(result.startswith("★"), result)

    def test_two_page_self_paged_error_on_last_page_is_not_dropped(self):
        text = (
            "离线合成样本，仅供软件回归测试，不是实际检索凭证。\n"
            "信息中心 公开目录 资料查询 我的收藏 历史记录 办事指南 常见问题 使用帮助\n"
            "搜索结果\n     共0条\nSAMPLE-A\n"
            "未找到相关结果。您可以检查输入的关键词或调整日期范围后重新查询。\n"
            "本次检索的结果和查询条件均在第一页，下面是导出状态。\n"
            "https://fixture.invalid/search?q=SAMPLE-A 1/2\n\f"
            "二〇二六年十二月十七日 导出状态：系统出现异常，请稍后重试\n"
            "https://fixture.invalid/status 2/2\n\f"
        )
        self.assertIn("系统出现异常", ec.strip_print_furniture(text))
        result, _ = ec.classify_pdf_text(text, keyword="SAMPLE-A")
        self.assertTrue(result.startswith("⚠无效证据页"), result)

    def test_empty_phrase_without_a_configured_region_is_not_enough(self):
        text = ("页眉\n搜索结果\n编号 REC-001 名称 SAMPLE-A 类别公示信息\n"
                "暂无数据\n页脚")
        result, _ = ec.classify_pdf_text(text, keyword="SAMPLE-A")
        self.assertTrue(result.startswith("★"), result)


if __name__ == "__main__":
    unittest.main()
