"""Tests for automatic two-stage post-PDF review (deterministic + review sub-agent)."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.evidence_review import PdfEvidenceReview, PdfReviewSubagent
from viewpoint_archive.pdf_evidence_pipeline import build_document_evidence_bundle
from viewpoint_archive.provider import ModelFailure, _strict_schema, make_prompt

pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))


def _make_pdf_with_margin_mismatch(path: Path) -> Path:
    style = ParagraphStyle("cn", fontName="STSong-Light", fontSize=11, leading=16)
    doc = SimpleDocTemplate(str(path), pagesize=A4)
    story = [
        Paragraph("华工科技产业股份有限公司 2025年年度报告", style),
        Paragraph("单位：人民币元  合并口径  2025年1-12月", style),
        Paragraph("报告期内，光联接业务毛利率提升主要系海外800G高速光模块放量所致。", style),
        Spacer(1, 10),
        Paragraph("主营业务分产品情况", style),
        Table(
            [
                ["分产品", "营业收入", "营业成本", "毛利率"],
                # True margin = (1000 - 700) / 1000 = 30.00%, but printed 5.00% -> triggers arithmetic mismatch!
                ["光联接业务", "1,000,000.00", "700,000.00", "5.00%"],
                ["激光智能装备", "2,000,000.00", "1,400,000.00", "30.00%"],
            ],
            style=TableStyle([
                ("FONTNAME", (0, 0), (-1, -1), "STSong-Light"),
                ("FONTSIZE", (0, 0), (-1, -1), 10),
                ("GRID", (0, 0), (-1, -1), 0.7, colors.black),
            ]),
        ),
    ]
    doc.build(story)
    return path


class _FakeReviewProvider:
    model = "fake-review-subagent-v1"

    def __init__(self, response: dict | None = None, *, fail: bool = False):
        self.calls: list[tuple[str, dict]] = []
        self._response = response or {
            "verdict": "minor_issues",
            "summary": "子 Agent 复查完成：发现 1 处毛利率算术偏差及 1 处引句可进一步精简。",
            "issues": [
                {
                    "code": "subagent_column_shift_check",
                    "severity": "warning",
                    "physical_page": 1,
                    "field_or_anchor": "看分业务毛利 · 光联接业务",
                    "message": "光联接业务列示毛利率 5.00% 与收入/成本重算值 30.00% 差异过大，疑似误读增减列。",
                    "suggestion": "核对原表第 4 列列头是否为“毛利率比上年同期增减”。",
                    "auto_fixable": False,
                }
            ],
            "false_positive_alert_ids": [],
        }
        self._fail = fail

    def cached_response(self, task: str, payload: dict, schema: dict, calls_dir: Path):
        schema = _strict_schema(schema)
        prompt = make_prompt(task, payload)
        for folder in sorted(Path(calls_dir).glob("*"), reverse=True):
            if not folder.is_dir():
                continue
            try:
                status = json.loads((folder / "status.json").read_text(encoding="utf-8"))
                if status.get("status") != "received" or status.get("model") != self.model or status.get("task") != task:
                    continue
                if (folder / "input.txt").read_text(encoding="utf-8") != prompt:
                    continue
                if _strict_schema(json.loads((folder / "schema.json").read_text(encoding="utf-8"))) != schema:
                    continue
                return json.loads((folder / "result.json").read_text(encoding="utf-8")), folder.name
            except (OSError, ValueError):
                continue
        return None

    def propose(self, task, payload, schema, output_dir, deadline, cancelled):
        self.calls.append((task, payload))
        if self._fail:
            raise ModelFailure("timeout", "模拟子 Agent 超时")
        prompt = make_prompt(task, payload)
        (output_dir / "input.txt").write_text(prompt, encoding="utf-8")
        (output_dir / "schema.json").write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        (output_dir / "result.json").write_text(json.dumps(self._response, ensure_ascii=False), encoding="utf-8")
        (output_dir / "status.json").write_text(
            json.dumps({"status": "received", "model": self.model, "task": task}, ensure_ascii=False),
            encoding="utf-8",
        )
        return self._response


def test_auto_subagent_review_triggers_after_first_pdf_check_and_caches_on_repeat(tmp_path):
    pdf_path = _make_pdf_with_margin_mismatch(tmp_path / "mismatch_2025fy.pdf")
    meta = DocumentMeta(
        company="华工科技产业股份有限公司",
        institution="华工科技产业股份有限公司",
        title="2025年年度报告",
        kind="disclosure",
        published_at=date(2026, 3, 26),
        date_note="巨潮官方披露日期",
    )
    provider = _FakeReviewProvider()
    reading_dir = tmp_path / "reading"
    calls_dir = tmp_path / "subagent-calls"

    # 1. First PDF check automatically runs deterministic Stage-1 AND invokes the Review Sub-Agent
    doc, rec, bundle = build_document_evidence_bundle(
        pdf_path,
        meta,
        reading_dir=reading_dir,
        stock_code="000988",
        explanation_query="毛利率 光模块",
        use_docling=False,
        auto_review=True,
        use_review_subagent=True,
        review_provider=provider,
        review_calls_dir=calls_dir,
    )
    assert len(provider.calls) == 1
    assert provider.calls[0][0] == "pdf_review"
    assert bundle.review is not None

    review = PdfEvidenceReview.model_validate(bundle.review)
    # Deterministic arithmetic audit caught the 30% vs 5% mismatch
    assert review.arithmetic_checked_rows == 2
    assert review.arithmetic_mismatches == 1
    assert any(f.code == "segment_margin_arithmetic_mismatch" and f.source == "deterministic" for f in review.findings)
    # Sub-agent findings merged cleanly with source="subagent"
    assert review.subagent_status == "completed"
    assert review.subagent_model == "fake-review-subagent-v1"
    assert review.subagent_verdict == "minor_issues"
    assert review.subagent_model_calls == 1
    assert any(f.code == "subagent_column_shift_check" and f.source == "subagent" for f in review.findings)
    assert review.overall_status == "needs_attention"

    # 2. Repeating on the exact same PDF hits the sub-agent cache with 0 new model calls
    _, _, bundle2 = build_document_evidence_bundle(
        pdf_path,
        meta,
        reading_dir=reading_dir,
        stock_code="000988",
        explanation_query="毛利率 光模块",
        use_docling=False,
        auto_review=True,
        use_review_subagent=True,
        review_provider=provider,
        review_calls_dir=calls_dir,
    )
    assert len(provider.calls) == 1  # No extra model call!
    review2 = PdfEvidenceReview.model_validate(bundle2.review)
    assert review2.subagent_status == "cached"
    assert review2.subagent_model_calls == 0


def test_subagent_degrades_explicitly_when_unavailable_or_failed(tmp_path):
    pdf_path = _make_pdf_with_margin_mismatch(tmp_path / "degrade.pdf")
    meta = DocumentMeta(
        company="华工科技",
        institution="华工科技",
        title="2025年年度报告",
        kind="disclosure",
        published_at=date(2026, 3, 26),
        date_note="巨潮官方披露日期",
    )

    # Case A: No provider available
    _, _, b_unavail = build_document_evidence_bundle(
        pdf_path,
        meta,
        reading_dir=tmp_path / "r1",
        use_docling=False,
        review_subagent=PdfReviewSubagent(provider=None, auto_resolve_provider=False),
    )
    rev_unavail = PdfEvidenceReview.model_validate(b_unavail.review)
    assert rev_unavail.subagent_status == "unavailable"
    assert rev_unavail.arithmetic_mismatches == 1  # Stage 1 still fully preserved

    # Case B: Provider raises ModelFailure
    _, _, b_fail = build_document_evidence_bundle(
        pdf_path,
        meta,
        reading_dir=tmp_path / "r2",
        use_docling=False,
        review_provider=_FakeReviewProvider(fail=True),
    )
    rev_fail = PdfEvidenceReview.model_validate(b_fail.review)
    assert rev_fail.subagent_status == "failed"
    assert "ModelFailure" in rev_fail.subagent_error
    assert rev_fail.arithmetic_mismatches == 1
