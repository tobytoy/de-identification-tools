"""
unittest 測試範例：驗證 PDF 去識別化（redact / clean-text）、PDF Token 稽核與 Hydra 設定載入。
執行方式：
  conda activate toby
  python -m unittest discover -s tests -p "test_*_unittest.py" -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import pymupdf
from hydra import compose, initialize_config_dir

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
CONFIGS_DIR = ROOT_DIR / "configs"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from pdf_audit import audit_one_pdf
from pdf_deidentify import extract_clean_text, redact_pdf_inplace


class TestPdfDeidentifyAndAudit(unittest.TestCase):
    """使用臨時產生的合成 PDF 驗證去識別化與稽核流程（不依賴本地 datas/）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp.name)
        self.sample_pdf = self.tmp_dir / "sample_report.pdf"

        doc = pymupdf.open()
        doc.set_metadata({"author": "王小明", "title": "內部測試報告"})
        page = doc.new_page()
        page.insert_text(
            (72, 72),
            "Contact: 0912-345-678 | Email: ming.wang@thb.gov.tw | ID: A123456789",
            fontsize=11,
        )
        doc.save(str(self.sample_pdf))
        doc.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_extract_clean_text_native(self):
        out_md = self.tmp_dir / "out_clean.md"
        res = extract_clean_text(
            str(self.sample_pdf),
            str(out_md),
            engine_name="native",
            salt="UNITTEST-SALT",
        )
        self.assertEqual(res["mode"], "clean-text")
        self.assertTrue(out_md.exists())

        content = out_md.read_text(encoding="utf-8")
        self.assertNotIn("0912-345-678", content)
        self.assertNotIn("ming.wang@thb.gov.tw", content)
        self.assertNotIn("A123456789", content)

    def test_redact_pdf_inplace_removes_pii_and_metadata(self):
        out_pdf = self.tmp_dir / "out_redacted.pdf"
        res = redact_pdf_inplace(
            str(self.sample_pdf),
            str(out_pdf),
            engine_name="presidio",
            fill_text=True,
            salt="UNITTEST-SALT",
        )
        self.assertEqual(res["mode"], "redact")
        self.assertGreaterEqual(res["redacted_boxes"], 3)
        self.assertTrue(out_pdf.exists())

        # 驗證輸出 PDF 底層已無原始個資且 Metadata 已清空
        doc = pymupdf.open(str(out_pdf))
        extracted = "\n".join(pg.get_text("text") for pg in doc)
        meta = doc.metadata
        doc.close()

        self.assertNotIn("0912-345-678", extracted)
        self.assertNotIn("ming.wang@thb.gov.tw", extracted)
        self.assertNotIn("A123456789", extracted)
        self.assertFalse(meta.get("author"))

    def test_audit_one_pdf_returns_valid_record(self):
        rec = audit_one_pdf(str(self.sample_pdf))
        self.assertEqual(rec["pages"], 1)
        self.assertGreater(rec["non_ws_chars"], 0)
        self.assertIn(
            rec["grade"],
            {"A_high_quality", "B_mixed_charts", "english_or_numeric", "scanned_image"},
        )


class TestHydraConfigs(unittest.TestCase):
    """驗證所有 Hydra Task 與 Engine 設定組合皆可正確解析。"""

    def test_compose_all_tasks_and_engines(self):
        tasks = ["audit", "pdf_deidentify", "text_deidentify", "corpus_pipeline"]
        engines = ["native", "presidio"]

        with initialize_config_dir(version_base="1.3", config_dir=str(CONFIGS_DIR)):
            for task in tasks:
                for engine in engines:
                    with self.subTest(task=task, engine=engine):
                        cfg = compose(
                            config_name="config",
                            overrides=[f"task={task}", f"engine={engine}"],
                        )
                        self.assertEqual(cfg.task.name, task)
                        self.assertEqual(cfg.engine.name, engine)
                        self.assertEqual(cfg.dataset.name, "主權AI訓練語料_案由二")


if __name__ == "__main__":
    unittest.main()
