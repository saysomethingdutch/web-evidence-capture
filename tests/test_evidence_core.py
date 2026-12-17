"""Unit tests for the shared evidence classifier (stdlib unittest only)."""
from __future__ import annotations

import os
import sys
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


if __name__ == "__main__":
    unittest.main()
