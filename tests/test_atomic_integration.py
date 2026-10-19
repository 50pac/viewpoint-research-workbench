import copy
import hashlib
import json
import sqlite3
from datetime import date

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from test_archive import SyntheticProvider, finish, inputs

from viewpoint_archive.archive import RunArchive
from viewpoint_archive.domain import DocumentMeta


def test_rejected_duplicate_does_not_inflate_another_groups_accepted_coverage(tmp_path):
    class DuplicateGroupProvider(SyntheticProvider):
        def propose(self, task, payload, schema, output_dir, deadline, cancelled):
            result = super().propose(task, payload, schema, output_dir, deadline, cancelled)
            if task == "extract":
                result["financial"] = copy.deepcopy(result["narrative"])
            return result

    archive = RunArchive(tmp_path / "store", DuplicateGroupProvider())
    try:
        ids = inputs(archive, tmp_path)
        result = finish(archive, archive.submit(ids[0], ids[1], "duplicate-groups"))
        assert result["status"] == "partial"
        for doc_id in ids[:2]:
            groups = result["coverage"][doc_id]["groups"]
            assert groups["narrative"]["accepted"] == 1
            assert groups["financial"]["returned"] == 1
            assert groups["financial"]["accepted"] == 0
            assert sum(row["accepted"] for row in groups.values()) == len(result["extractions"][doc_id])
    finally:
        archive.close()


class CrossCutoffProvider(SyntheticProvider):
    def __init__(self, status):
        super().__init__()
        self.status = status
        self.late_document_id = None

    def propose(self, task, payload, schema, output_dir, deadline, cancelled):
        if task != "assess":
            return super().propose(task, payload, schema, output_dir, deadline, cancelled)
        self.calls.append((task, copy.deepcopy(payload)))
        late_id, late_hit = next((evidence_id, hit) for evidence_id, hit in payload["evidence_pool"].items()
                                 if hit["quote"]["document_id"] == self.late_document_id)
        return {"assessments": [
            {"finding_id": item["finding_id"], "side": item["side"], "status": self.status,
             "explanation": "Deliberately cite new-side-only evidence on both sides.",
             "citations": [{"evidence_id": late_id, "text": late_hit["quote"]["text"]}], "follow_up": []}
            for item in payload["items"]]}


class AmbiguousRevenueProvider(SyntheticProvider):
    def propose(self, task, payload, schema, output_dir, deadline, cancelled):
        if task == "extract":
            self.calls.append((task, copy.deepcopy(payload)))
            text = payload["pages"][0]["text"]
            point = {"id": "v1", "topic": "收入", "statement": text, "stance": "neutral",
                     "rationale": text, "quote": {"document_id": payload["document_id"], "page": 1,
                                               "text": text}, "quantity": None,
                     "claim": {"kind": "fact", "subject": "公司整体", "metric": "营业收入",
                               "period": "2025H1", "raw_metric": "营收", "measure": "amount"}}
            return {"narrative": [], "financial": [point], "outlook": [], "risks": [],
                    "coverage": [], "limitations": []}
        if task == "assess":
            self.calls.append((task, copy.deepcopy(payload)))
            return {"assessments": [{"finding_id": item["finding_id"], "side": item["side"],
                    "status": "conflicts", "explanation": "模型认为营业收入有冲突", "follow_up": [],
                    "citations": [{"evidence_id": item["evidence_ids"][0],
                                   "text": payload["evidence_pool"][item["evidence_ids"][0]]["quote"]["text"]}]}
                    for item in payload["items"]]}
        if task == "revise":
            self.calls.append((task, copy.deepcopy(payload)))
            current = payload["current"]
            points = {}
            for side in ("old", "new"):
                point = {key: copy.deepcopy(value) for key, value in current[side].items()
                         if key != "verified_quote"}
                point["claim"]["metric"] = "营业收入"
                point["quantity"] = {"company": "Company", "metric": "营业收入", "period": "2025H1",
                                     "period_type": "累计", "scope": "公司整体", "basis": "未知",
                                     "nature": "actual", "unit": "亿元", "value": "2523.3"}
                points[side] = point
            return {**points, "kind": "uncertain", "explanation": "按复核意见保留原词",
                    "questions": []}
        return super().propose(task, payload, schema, output_dir, deadline, cancelled)


def _chinese_pdf(path, text):
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    document = canvas.Canvas(str(path))
    document.setFont("STSong-Light", 12)
    document.drawString(40, 700, text)
    document.save()
    return path


def test_ambiguous_revenue_conflict_is_downgraded_and_revision_uses_same_source_guard(tmp_path):
    provider = AmbiguousRevenueProvider()
    archive = RunArchive(tmp_path / "store", provider)
    try:
        docs = []
        for name, published, kind, text in [
            ("early", date(2025, 2, 1), "disclosure", "营收口径提示营业收入2511.24亿元"),
            ("old", date(2025, 3, 1), "report", "2025H1营收2523.3亿"),
            ("new", date(2025, 5, 1), "report", "2025H1营收2523.3亿"),
        ]:
            docs.append(archive.ingest(_chinese_pdf(tmp_path / f"{name}.pdf", text), DocumentMeta(
                company="Company", institution="Broker", title=name, kind=kind,
                published_at=published)))
        parent = finish(archive, archive.submit(docs[1].id, docs[2].id, "ambiguous-revenue"))
        assert parent["status"] == "completed", parent["errors"]
        finding = parent["findings"][0]
        assert finding["old"]["claim"]["metric"] == "营收"
        assert {item["status"] for item in finding["evidence"]} == {"insufficient"}
        assert {item["model_status"] for item in finding["evidence"]} == {"conflicts"}
        assert all("模型认为营业收入有冲突" in item["model_explanation"] for item in finding["evidence"])
        assert all(item["citations"] and item["citations"][0]["page"] == 1 for item in finding["evidence"])
        child = finish(archive, archive.fork(parent["id"], "f1", "保留营收原词", "ambiguous-revenue-review"))
        assert child["status"] == "completed", child["errors"]
        for side in ("old", "new"):
            assert child["findings"][0][side]["claim"]["metric"] == "营收"
            assert child["findings"][0][side]["quantity"] is None
        assert any("收入指标保留原文用词" in note for check in child["source_checks"]
                   for note in check["notes"])
        assert archive.read(parent["id"]) == parent
    finally:
        archive.close()


@pytest.mark.parametrize("status", ["supports", "conflicts"])
def test_shared_evidence_pool_does_not_authorize_future_quote_for_old_side(tmp_path, status):
    provider = CrossCutoffProvider(status)
    archive = RunArchive(tmp_path / "store", provider)
    try:
        ids = inputs(archive, tmp_path)
        provider.late_document_id = ids[3]
        result = finish(archive, archive.submit(ids[0], ids[1], f"cross-cutoff-{status}"))

        payload = next(payload for task, payload in provider.calls if task == "assess")
        pool = payload["evidence_pool"]
        old_request = next(item for item in payload["items"] if item["side"] == "old")
        new_request = next(item for item in payload["items"] if item["side"] == "new")
        assert ids[3] in {hit["quote"]["document_id"] for hit in pool.values()}
        assert ids[3] not in {pool[key]["quote"]["document_id"] for key in old_request["evidence_ids"]}
        assert ids[3] in {pool[key]["quote"]["document_id"] for key in new_request["evidence_ids"]}

        assert result["status"] == "partial"
        assert any("引用" in error or "证据" in error for error in result["errors"])
        finding = result["findings"][0]
        old_evidence = next(item for item in finding["evidence"] if item["side"] == "old")
        new_evidence = next(item for item in finding["evidence"] if item["side"] == "new")
        assert old_evidence["status"] == "insufficient" and old_evidence["citations"] == []
        assert finding["review_status"] == "unreviewed"
        assert new_evidence["status"] == status
        assert {quote["document_id"] for quote in new_evidence["citations"]} == {ids[3]}
        calls_before_replay = len(provider.calls)
        assert archive.replay(result["id"]) == result
        assert len(provider.calls) == calls_before_replay
    finally:
        archive.close()


@pytest.mark.parametrize("schema_version,contract", [(2, None), (3, "atomic-v1")])
def test_old_archive_remains_readable_but_cannot_fork_into_current_run(tmp_path, schema_version, contract):
    provider = SyntheticProvider()
    archive = RunArchive(tmp_path / "store", provider)
    try:
        ids = inputs(archive, tmp_path)
        current = finish(archive, archive.submit(ids[0], ids[1], "seed-current"))
        assert current["status"] == "completed", current["errors"]

        legacy = copy.deepcopy(current)
        legacy["id"] = f"legacy-schema-{schema_version}"
        legacy["schema_version"] = schema_version
        if contract is None:
            legacy.pop("viewpoint_contract", None)
            legacy.pop("pairing_rejections", None)
            for viewpoints in legacy["extractions"].values():
                for point in viewpoints:
                    point.pop("claim", None)
            for finding in legacy["findings"]:
                for side in ("old", "new"):
                    if finding[side]:
                        finding[side].pop("claim", None)
        else:
            legacy["viewpoint_contract"] = contract
            for viewpoints in legacy["extractions"].values():
                for point in viewpoints:
                    point["claim"].pop("raw_metric", None)
                    point["claim"].pop("measure", None)
            for finding in legacy["findings"]:
                for side in ("old", "new"):
                    if finding[side]:
                        finding[side]["claim"].pop("raw_metric", None)
                        finding[side]["claim"].pop("measure", None)

        value = json.dumps(legacy, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with sqlite3.connect(archive.root / "archive.sqlite3") as database:
            database.execute(
                "INSERT INTO runs(id,request_id,spec,budget_root,status) VALUES(?,?,?,?,?)",
                (legacy["id"], "legacy-fixture", json.dumps({"old_id": ids[0], "new_id": ids[1]}),
                 legacy["id"], legacy["status"]))
            database.execute("INSERT INTO snapshots(run_id,value,sha256) VALUES(?,?,?)",
                             (legacy["id"], value, hashlib.sha256(value.encode()).hexdigest()))

        calls_before_read = len(provider.calls)
        run_ids_before = {run["id"] for run in archive.runs()}
        assert archive.read(legacy["id"]) == legacy
        assert archive.replay(legacy["id"]) == legacy
        exported = archive.export_snapshot(legacy["id"])
        assert exported["schema_version"] == schema_version
        assert ("claim" in exported["findings"][0]["old"]) == (schema_version == 3)
        assert exported["sources"][ids[0]]["title"] == "old"

        with pytest.raises(ValueError, match="新版完整分析"):
            archive.fork(legacy["id"], "f1", "Review this historical finding.", "legacy-fork")

        assert archive.read(legacy["id"]) == legacy
        assert {run["id"] for run in archive.runs()} == run_ids_before
        assert len(provider.calls) == calls_before_read
        with sqlite3.connect(archive.root / "archive.sqlite3") as database:
            assert database.execute("SELECT COUNT(*) FROM snapshots WHERE run_id=?",
                                    (legacy["id"],)).fetchone()[0] == 1
    finally:
        archive.close()
