import copy
import hashlib
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_quarterly_facts import _source

from viewpoint_archive.corpus import parse_pdf
from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.historical_quarterly import (
    extend_historical_quarters,
    load_historical_quarterly_candidates,
)
from viewpoint_archive.publication_history import Decision
from viewpoint_archive.research_financial_bridge import _encoded, _publish, verify_financial_bundle


def setup(tmp_path,monkeypatch,*,years=(2024,),same_day=False,blocked_new=False,company="样本股份有限公司"):
    financial = tmp_path/"financial"
    financial.mkdir()
    objects = financial/"objects"
    objects.mkdir()
    materials = []
    for year in years:
        folder = tmp_path/str(year)
        folder.mkdir()
        evidence = _source(folder,year=year)
        data = (folder/"quarters.pdf").read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        pdf_name = f"objects/{sha}.pdf"
        (financial/pdf_name).write_bytes(data)
        doc = parse_pdf(financial/pdf_name,DocumentMeta(company=company,institution=company,title=f"{year}年年度报告",kind="disclosure",published_at=None))
        raw = doc.model_dump_json().encode()
        name = f"objects/{hashlib.sha256(raw).hexdigest()}.json"
        (financial/name).write_bytes(raw)
        assert evidence.pdf_sha256 == doc.sha256
        materials.append(SimpleNamespace(company=company,period=f"{year}FY",source=SimpleNamespace(
            filing_id=f"600001-{year}FY",pdf_sha256=sha,pdf_object=pdf_name,text_object=name)))
    research = []
    for name,day in (("old",date(2025,11,3)),("new",date(2026,4,4))):
        source = tmp_path/years[0].__str__()/"quarters.pdf"
        doc = parse_pdf(source,DocumentMeta(company=company,institution="样例券商",title="研报",kind="report",published_at=day,date_note="封面"))
        research.append(doc.model_copy(update={"id":name}))

    class Workspace:
        financial_root = financial

        def catalog(self,*,company,cutoff):
            decisions = []
            for material in materials:
                day = cutoff if same_day else date(int(material.period[:4])+1,4,1)
                blocked = blocked_new and cutoff.year == 2026
                decisions.append(Decision(filing_id=material.source.filing_id,code="version_relation_unproven" if blocked else "selected",day=day,event_ids=("official-event",),detail="测试资格决定"))
            return SimpleNamespace(materials=materials,decisions=decisions,ledger_sha256="a"*64)

    from viewpoint_archive import historical_quarterly
    monkeypatch.setattr(historical_quarterly.FinancialWorkspace,"open",classmethod(lambda cls,config:Workspace()))
    root = tmp_path/"archive"
    root.mkdir()
    bundle = {"schema_version":"research-financial-v1","reports":[{"filing_id":"600001-2025FY","pdf_sha256":"f"*64,"filing_document_id":"latest","attachments":[]}],"quarterly_facts":[],"conclusions":[],"issues":[]}
    bundle["proof"] = _publish(root,_encoded(bundle))
    return root,research,bundle,materials


def test_adds_original_quarters_and_proof_without_changing_old_bundle_or_schema(tmp_path,monkeypatch):
    root,reports,bundle,materials = setup(tmp_path,monkeypatch)
    before = copy.deepcopy(bundle)
    calls = []

    def ingest(path,meta):
        calls.append((path,meta))
        return parse_pdf(path,meta)

    result = extend_historical_quarters(root,"unused",reports,{},bundle,ingest_document=ingest)
    assert bundle == before and result["bundle"]["schema_version"] == bundle["schema_version"]
    assert len(calls) == 1 and len(result["added_documents"]) == 1
    entry = result["bundle"]["quarterly_facts"][0]
    assert len(entry["values"]) == 16 and entry["available_before"] == ["new","old"]
    assert entry["annual_tieout"] == {} and entry["annual_tieout_state"] == "not_checked_no_annual_analysis"
    assert len(entry["historical_source_qualification"]) == 2
    latest = parse_pdf(calls[0][0],calls[0][1]).model_copy(update={"id":"latest","sha256":"f"*64})
    docs = {d.id:d for d in [latest,*result["added_documents"]]}
    verify_financial_bundle(root,result["bundle"],docs)


def test_each_report_uses_own_qualification_and_same_day_is_not_assumed(tmp_path,monkeypatch):
    root,reports,bundle,_ = setup(tmp_path,monkeypatch,blocked_new=True)
    selected = load_historical_quarterly_candidates("unused",reports,bundle)
    assert selected["candidates"][0]["available_before"] == ["old"]
    # The fake catalog deliberately says selected on the cutoff itself; helper
    # still refuses, independently of the existing ledger's stricter rules.
    root2 = tmp_path/"same"
    root2.mkdir()
    _,reports,bundle,_ = setup(root2,monkeypatch,same_day=True)
    assert not load_historical_quarterly_candidates("unused",reports,bundle)["candidates"]


def test_hard_limit_and_duplicates_are_visible(tmp_path,monkeypatch):
    _,reports,bundle,materials = setup(tmp_path,monkeypatch,years=(2024,2023,2022))
    selected = load_historical_quarterly_candidates("unused",reports,bundle)
    assert [r["filing_id"] for r in selected["candidates"]] == ["600001-2024FY","600001-2023FY"]
    assert selected["omitted_candidates"] == 1
    bundle["quarterly_facts"] = [{"pdf_sha256":materials[0].source.pdf_sha256}]
    selected = load_historical_quarterly_candidates("unused",reports,bundle)
    assert len(selected["candidates"]) == 2 and selected["candidates"][0]["filing_id"] == "600001-2023FY"
    with pytest.raises(ValueError,match="最多两份"):
        load_historical_quarterly_candidates("unused",reports,bundle,max_filings=3)


def test_no_registration_callback_never_silently_adds_unarchived_sources(tmp_path,monkeypatch):
    root,reports,bundle,_ = setup(tmp_path,monkeypatch)
    result = extend_historical_quarters(root,"unused",reports,{},bundle)
    assert not result["bundle"]["quarterly_facts"] and not result["added_documents"]
    assert result["bundle"]["historical_quarterly_extension"]["issues"]


def test_already_archived_qualified_source_is_reused_without_new_import(tmp_path,monkeypatch):
    root,reports,bundle,_ = setup(tmp_path,monkeypatch)
    selected = load_historical_quarterly_candidates("unused",reports,bundle)["candidates"][0]
    doc = parse_pdf(Path(selected["source_path"]),DocumentMeta.model_validate(selected["metadata"]))
    result = extend_historical_quarters(root,"unused",reports,{doc.id:doc},bundle)
    assert len(result["bundle"]["quarterly_facts"]) == 1 and not result["added_documents"]


def test_wrong_registration_bytes_cannot_expand_coverage(tmp_path,monkeypatch):
    root,reports,bundle,_ = setup(tmp_path,monkeypatch)

    def bad_ingest(path,meta):
        return parse_pdf(path,meta).model_copy(update={"sha256":"b"*64})

    result = extend_historical_quarters(root,"unused",reports,{},bundle,ingest_document=bad_ingest)
    assert not result["bundle"]["quarterly_facts"]
    assert "原件不一致" in result["bundle"]["historical_quarterly_extension"]["issues"][0]
