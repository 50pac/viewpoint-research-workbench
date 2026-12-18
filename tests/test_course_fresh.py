"""Fresh install: actual PDF ingestion, Python calculations and immutable evidence replay."""
import json
import time
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

import pdfplumber
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

from viewpoint_archive.analysis_workflow import _history_for_selected_pdf
from viewpoint_archive.archive import ArchiveReader, RunArchive
from viewpoint_archive.domain import DocumentMeta


class _Offline:
    model = "offline-test"

    def propose(self, *args, **kwargs):
        raise AssertionError("Financial table binding must run without a model.")


def _disclosure(path):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = Canvas(str(path), pagesize=(600, 800), invariant=1)
    for title, rows in (
        ("资产负债表", [("资产总计", "500", "400"), ("负债合计", "200", "160")]),
        ("利润表", [
            ("营业收入", "1000", "900"), ("营业成本", "600", "500"),
            ("归属于母公司股东的净利润", "90", "75"), ("净利润", "100", "80"),
        ]),
        ("现金流量表", [("经营活动产生的现金流量净额", "120", "100")]),
    ):
        stock = title == "资产负债表"
        pdf.setFont("STSong-Light", 8)
        pdf.drawString(40, 790, "样本股份有限公司2025年年度报告")
        pdf.drawString(40, 760, "合并" + title)
        pdf.drawString(40, 740, "2025年12月31日" if stock else "2025年1—12月")
        pdf.drawString(40, 720, "单位：元 币种：人民币")
        rows.insert(0, ("项目", "2025年12月31日", "2024年12月31日") if stock else ("项目", "2025年度", "2024年度"))
        for i in range(len(rows) + 1):
            pdf.line(40, 680 - i * 16, 560, 680 - i * 16)
        for x in (40, 310, 430, 560):
            pdf.line(x, 680, x, 680 - len(rows) * 16)
        for i, row in enumerate(rows):
            for x, text in zip((40, 310, 430), row, strict=True):
                pdf.drawString(x + 2, 669 - i * 16, text)
        pdf.showPage()
    pdf.save()


class FreshFinancialTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "financial-workspace.json"
        self.original = (Path(__file__).resolve().parents[1] / self.config.name).read_bytes()
        self.config.write_bytes(self.original)

    def _analyze(self, archive, *, code="600001"):
        source = self.root / "filing.pdf"
        _disclosure(source)
        doc = archive.ingest(source, DocumentMeta(
            company="样本股份有限公司", institution="样本股份有限公司", kind="disclosure",
            title="样本股份有限公司2025年年度报告", published_at=date(2026, 3, 1),
        ))
        identifier = archive.submit_analysis({
            "mode": "financial", "company": {"name": doc.meta.company, "code": code},
            "financial_comparison_type": "range_analysis", "cutoff": "2026-04-01",
            "financial_document_ids": [doc.id], "request_id": "source-only",
            "use_ai_modern_layers": False, "fetch_valuation_market": False,
        })
        deadline = time.monotonic() + 60
        while archive.analysis_progress(identifier)["status"] in {"queued", "running"}:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        result = archive.read(identifier)
        self.assertEqual(len(result["financial_result"]["reports"]), 1, result["errors"])
        self.assertEqual(result["model_new_attempts"], 0)
        self.assertEqual(self.config.read_bytes(), self.original)
        return identifier, result, result["financial_result"]["reports"][0]

    @skipUnless(pdfplumber.__version__ == "0.11.10", "Native binding requires the locked PDF parser")
    def test_source_only_install_binds_and_replays_selected_pdf(self):
        with closing(RunArchive(self.root / "store", _Offline(), financial_config=self.config)) as archive:
            identifier, result, row = self._analyze(archive)
            self.assertEqual(result["status"], "completed", result["errors"])
            self.assertEqual(row["source_binding"]["status"], "ready")
            self.assertEqual(row["filing_id"], "600001-2025FY")
            self.assertEqual(row["receipt"], {})
            self.assertIn(row["historical_review_gap"], result["limitations"])
            review = row["analysis"]["source_review"]
            self.assertEqual(review["historical_eligibility"], "not_verified")
            self.assertEqual(review["historical_review_gap"], row["historical_review_gap"])
            comparisons = {item["metric"]: item for item in row["analysis"]["comparisons"]}
            for metric, difference in (("revenue", "100"), ("parent_profit", "15"), ("operating_cash_flow", "20")):
                self.assertEqual(comparisons[metric]["arithmetic"]["difference_cny"], difference)
            self.assertEqual(archive.replay(identifier), result)
        reader = ArchiveReader(self.root / "store", financial_config=self.config)
        self.assertEqual(reader.replay(identifier), result)
        proof = self.root / row["preparation_proof"]["path"]
        proof.write_bytes(proof.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "准备证明核验失败"):
            reader.replay(identifier)

    def test_missing_issuer_code_keeps_proof_and_does_not_invent_values(self):
        with closing(RunArchive(self.root / "store", _Offline(), financial_config=self.config)) as archive:
            identifier, result, row = self._analyze(archive, code="")
            self.assertEqual(result["status"], "partial")
            self.assertIn(row["historical_review_gap"], result["limitations"])
            self.assertIsNone(row["filing_id"])
            self.assertEqual(row["preparation"]["state"], "needs_period_confirmation")
            self.assertEqual(row["reading"]["pages"], 3)
            self.assertFalse(row["analysis"])
            self.assertFalse(row["receipt"])
            self.assertEqual(archive.replay(identifier), result)
        reader = ArchiveReader(self.root / "store", financial_config=self.config)
        self.assertEqual(reader.replay(identifier), result)
        proof = self.root / row["preparation_proof"]["path"]
        proof.write_bytes(proof.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "准备证明核验失败"):
            reader.replay(identifier)

    @skipUnless(pdfplumber.__version__ != "0.11.10", "This path applies to an unsupported PDF parser")
    def test_unsupported_parser_does_not_bypass_native_binding_checks(self):
        with closing(RunArchive(self.root / "store", _Offline(), financial_config=self.config)) as archive:
            identifier, result, row = self._analyze(archive)
            self.assertEqual(result["status"], "partial")
            self.assertIn("解析器版本", " ".join(result["errors"]))
            self.assertEqual(row["filing_id"], "600001-2025FY")
            self.assertEqual(row["reading"]["pages"], 3)
            self.assertFalse(row["analysis"])
            self.assertFalse(row["receipt"])
            self.assertIn(row["historical_review_gap"], result["limitations"])
            self.assertEqual(archive.replay(identifier), result)

    def test_existing_history_with_wrong_hash_does_not_fall_back(self):
        ledger = self.root / json.loads(self.original)["ledger"]["path"]
        ledger.parent.mkdir(parents=True)
        ledger.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "散列不符"):
            _history_for_selected_pdf(self.config)

    def test_unfinished_restore_is_not_a_clean_install(self):
        facts = self.root / json.loads(self.original)["facts"]["path"]
        facts.parent.mkdir(parents=True)
        facts.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            _history_for_selected_pdf(self.config)

    def test_malformed_and_out_of_root_configs_are_not_treated_as_missing_history(self):
        for key, value in (("schema_version", "unexpected"), ("financial_root", "../outside")):
            self.config.write_text(json.dumps({**json.loads(self.original), key: value}), encoding="utf-8")
            with self.assertRaises(ValueError):
                _history_for_selected_pdf(self.config)
