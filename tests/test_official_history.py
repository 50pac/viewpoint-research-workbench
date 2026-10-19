"""Exercise the saved official protocol, classification, and attachment trust boundary."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from viewpoint_archive._official_history import EvidenceRef, audit_links, audit_official, pin, read_ref

ENDPOINT = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
REGULAR = "category_ndbg_szsh;category_bndbg_szsh;category_yjdbg_szsh;category_sjdbg_szsh;"
ISSUERS = {"600690": ("gssh0600690", "sse"), "000333": ("9900005965", "szse")}


def write_json(root, name, value):
    content = (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode()
    (root / name).write_bytes(content)
    return content


def row(title="2025年年度报告", *, code="600690", number=1, milliseconds=None):
    return {
        "secCode": code, "orgId": ISSUERS[code][0], "announcementId": str(number),
        "announcementTitle": title, "announcementTime": milliseconds,
        "adjunctUrl": f"finalpage/2026-03-31/{number}.PDF",
    }


def make_capture(root, *, rows=None):
    rows = rows or {"600690": [row(milliseconds=1743091200000)], "000333": []}
    capture = {
        "schema_version": "official-capture-probe-v1", "source": ENDPOINT,
        "scope": "2024-10-01~2026-10-16", "capture_id": "test", "errors": [], "queries": [],
    }
    for code, (org, column) in ISSUERS.items():
        for kind in ("regular", "all"):
            values = rows.get(code, [])
            query = {"code": code, "org_id": org, "kind": kind, "capture_finished": True,
                     "union_count": len(values), "pages": []}
            for index in range(max(1, (len(values) + 29) // 30)):
                number = index + 1
                filename = f"{code}-{kind}-{number}.json"
                body = write_json(root, filename, {
                    "announcements": values[index * 30:(index + 1) * 30],
                    "totalAnnouncement": len(values), "totalRecordNum": len(values),
                    "totalpages": len(values) // 30, "hasMore": number * 30 < len(values),
                })
                receipt = {
                    "url": ENDPOINT, "final_url": ENDPOINT, "method": "POST", "status": 200,
                    "capture_state": "captured", "started_at": "2026-10-16T05:00:00+00:00",
                    "finished_at": "2026-10-16T05:00:01+00:00", "body_file": filename,
                    "body_sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body),
                    "data": {"stock": f"{code},{org}", "column": column, "pageNum": number,
                             "pageSize": 30, "seDate": capture["scope"],
                             "category": "" if kind == "all" else REGULAR, "sortName": "time",
                             "sortType": "desc", "tabName": "fulltext", "isHLtitle": "false"},
                }
                receipt_name = filename.replace(".json", ".receipt.json")
                write_json(root, receipt_name, receipt)
                query["pages"].append({"page": number, "pass": 1, "body": filename, "receipt": receipt_name})
            capture["queries"].append(query)
    write_json(root, "capture.json", capture)
    return capture


def audited(root, capture=None):
    if capture is not None:
        write_json(root, "capture.json", capture)
    return audit_official(root, pin(root, "capture.json"))


def coverage(audit, code="600690", kind="all"):
    return next(item for item in audit.coverage if item.code == code and item.kind == kind)


def change_body(root, filename, update):
    body = json.loads((root / filename).read_bytes())
    update(body)
    content = write_json(root, filename, body)
    receipt_name = filename.replace(".json", ".receipt.json")
    receipt = json.loads((root / receipt_name).read_bytes())
    receipt.update(body_sha256=hashlib.sha256(content).hexdigest(), bytes=len(content))
    write_json(root, receipt_name, receipt)


def test_closed_protocol_uses_unique_rows_not_floor_totalpages(tmp_path):
    make_capture(tmp_path, rows={"600690": [row(number=n) for n in range(31)]})
    audit = audited(tmp_path)
    assert len(audit.records) == 31
    assert all(item.state == "closed_bounded" for item in audit.coverage)
    assert coverage(audit).observed_day == date(2026, 10, 16)
    assert len(coverage(audit).body_refs) == 2


def test_day_is_beijing_date_not_attachment_path_or_utc_date(tmp_path):
    instant = datetime(2025, 3, 27, 17, 20, tzinfo=timezone.utc)
    make_capture(tmp_path, rows={"600690": [row(milliseconds=int(instant.timestamp() * 1000))]})
    record = audited(tmp_path).records[0]
    assert record.day == date(2025, 3, 28)
    assert "2026-03-31" in record.attachment_url


@pytest.mark.parametrize("milliseconds", [None, "1743091200000", True, 10**100])
def test_invalid_or_unknown_time_never_borrows_url_date(tmp_path, milliseconds):
    make_capture(tmp_path, rows={"600690": [row(milliseconds=milliseconds)]})
    audit = audited(tmp_path)
    assert audit.records[0].day is None
    assert coverage(audit).state == "closed_bounded"


@pytest.mark.parametrize(("title", "role", "periods"), [
    ("海尔智家股份有限公司海尔智家2025年第一季度报告", "full", ("2025Q1",)),
    ("2025年半年度报告（修订版）", "revised_full", ("2025H1",)),
    ("关于2024年年度报告、2025年第一季度报告的更正公告", "notice", ("2024FY", "2025Q1")),
    ("关于2024年年度报告及摘要的更正公告", "notice", ("2024FY",)),
    ("关于2024年年度报告及审计报告的更正公告", "notice", ("2024FY",)),
    ("关于修订2024年年度报告及募集资金管理制度的公告", "notice", ("2024FY",)),
    ("关于财务报告更正的公告", "ambiguous_notice", ()),
    ("关于前期会计差错更正的公告", "ambiguous_notice", ()),
    ("关于前期会计差错更正及审计报告调整的公告", "ambiguous_notice", ()),
    ("关于财务报表更正及审计报告调整的公告", "ambiguous_notice", ()),
    ("关于年度报告及审计报告的更正公告", "ambiguous_notice", ()),
    ("独立董事年度报告工作制度（2025年修订）", "other", ()),
    ("2025年年度报告工作制度（修订）", "other", ()),
    ("独立董事2025年年度报告修订说明", "other", ()),
    ("年报信息披露重大差错责任追究制度（2025年修订）", "other", ()),
    ("公司章程修正案(2025年4月)", "other", ()),
    ("2025年年度报告_摘要", "other", ()),
    ("关于2025年年度报告摘要的更正公告", "other", ()),
    ("2025年年度报告（英文版）", "other", ()),
    ("关于召开2025年半年度报告业绩说明会的公告", "other", ()),
    ("2025年年度审计报告", "other", ()),
    ("关于审计报告调整的公告", "other", ()),
    ("财务报告管理制度（2025年修订）", "other", ()),
    ("关于2025年业绩预告的修正公告", "other", ()),
])
def test_title_classification_uses_complete_financial_title_and_exclusions(tmp_path, title, role, periods):
    make_capture(tmp_path, rows={"600690": [row(title)]})
    record = audited(tmp_path).records[0]
    assert (record.role, record.periods) == (role, periods)


def test_missing_page_cannot_be_repaired_by_claimed_union_count(tmp_path):
    capture = make_capture(tmp_path, rows={"600690": [row(number=n) for n in range(31)]})
    capture["queries"][1]["pages"].pop()
    result = coverage(audited(tmp_path, capture))
    assert result.state != "closed_bounded"
    assert "query_not_closed" in result.reasons


def test_duplicate_ids_and_pages_are_not_silently_deduplicated(tmp_path):
    capture = make_capture(tmp_path, rows={"600690": [row(number=n) for n in range(31)]})
    duplicate = dict(capture["queries"][1]["pages"][0])
    duplicate["pass"] = 2
    capture["queries"][1]["pages"].append(duplicate)
    result = coverage(audited(tmp_path, capture))
    assert result.state == "conflict"
    assert {"duplicate_announcement_id", "duplicate_page_number", "multiple_or_unsupported_passes"} <= set(
        result.reasons
    )


@pytest.mark.parametrize(("change", "reason"), [
    (lambda body: body.update(totalpages=1), "observed_totalpages_protocol_mismatch"),
    (lambda body: body.update(totalRecordNum=4), "announcement_totals_conflict"),
    (lambda body: body.update(hasMore=True), "has_more_conflict"),
    (lambda body: body["announcements"][0].update(orgId="wrong"), "record_issuer_mismatch"),
    (lambda body: body["announcements"][0].update(secCode="000333"), "record_issuer_mismatch"),
    (lambda body: body["announcements"][0].update(adjunctUrl="https://example.com/a.pdf"),
     "record_identity_or_attachment_invalid"),
])
def test_protocol_conflicts_remain_refusals(tmp_path, change, reason):
    make_capture(tmp_path)
    change_body(tmp_path, "600690-all-1.json", change)
    result = coverage(audited(tmp_path))
    assert result.state == "conflict"
    assert reason in result.reasons


def test_changing_total_between_pages_is_a_conflict(tmp_path):
    make_capture(tmp_path, rows={"600690": [row(number=n) for n in range(31)]})
    change_body(tmp_path, "600690-all-2.json", lambda body: body.update(totalAnnouncement=32, totalRecordNum=32))
    result = coverage(audited(tmp_path))
    assert result.state == "conflict"
    assert "totals_changed_between_pages" in result.reasons


def test_wrong_query_cannot_launder_another_issuers_record_into_closed_coverage(tmp_path):
    make_capture(tmp_path)
    change_body(tmp_path, "600690-all-1.json", lambda body: body["announcements"].__setitem__(
        0, row(code="000333", number=999, milliseconds=1743091200000)
    ))
    audit = audited(tmp_path)
    assert coverage(audit, "000333").state == "closed_bounded"
    assert coverage(audit, "600690").state == "conflict"
    assert all(record.announcement_id != "999" for record in audit.records)


@pytest.mark.parametrize("key,value", [("searchkey", "财报"), ("pageSize", 100), ("category", REGULAR)])
def test_hidden_request_filter_or_unsupported_page_size_is_not_accepted(tmp_path, key, value):
    make_capture(tmp_path)
    name = "600690-all-1.receipt.json"
    receipt = json.loads((tmp_path / name).read_bytes())
    receipt["data"][key] = value
    write_json(tmp_path, name, receipt)
    assert "request_protocol_or_filter_mismatch" in coverage(audited(tmp_path)).reasons


def test_missing_query_is_explicitly_incomplete(tmp_path):
    capture = make_capture(tmp_path)
    capture["queries"].pop(1)
    result = coverage(audited(tmp_path, capture))
    assert result.state == "incomplete" and result.reasons == ("missing_query",)


def test_duplicate_query_is_not_a_second_way_to_fill_coverage(tmp_path):
    capture = make_capture(tmp_path)
    capture["queries"].append(capture["queries"][1])
    result = coverage(audited(tmp_path, capture))
    assert result.state == "conflict" and "duplicate_query" in result.reasons


def test_http_failure_without_body_is_retained(tmp_path):
    capture = make_capture(tmp_path)
    capture["queries"][1]["pages"][0]["body"] = None
    name = "600690-all-1.receipt.json"
    receipt = json.loads((tmp_path / name).read_bytes())
    receipt.update(status=503, capture_state="failed")
    write_json(tmp_path, name, receipt)
    result = coverage(audited(tmp_path, capture))
    assert result.state == "failed"
    assert {"http_failure", "capture_failed", "response_body_missing"} <= set(result.reasons)


def test_no_timezone_cannot_supply_observed_day(tmp_path):
    make_capture(tmp_path)
    name = "600690-all-1.receipt.json"
    receipt = json.loads((tmp_path / name).read_bytes())
    receipt["finished_at"] = "2026-10-16T05:00:01"
    write_json(tmp_path, name, receipt)
    result = coverage(audited(tmp_path))
    assert result.state == "failed" and result.observed_day is None


def test_regular_all_disagreement_cannot_supply_verified_date(tmp_path):
    make_capture(tmp_path)
    change_body(tmp_path, "600690-regular-1.json", lambda body: body["announcements"][0].update(
        announcementTime=1743177600000
    ))
    assert "regular_all_record_conflict" in coverage(audited(tmp_path)).reasons


def test_response_mutation_is_integrity_error_not_an_empty_query(tmp_path):
    make_capture(tmp_path)
    (tmp_path / "600690-all-1.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="收据"):
        audited(tmp_path)


@pytest.mark.parametrize("name", ["../outside.json", "/outside.json", "C:/outside.json", "a\\b.json"])
def test_evidence_reference_rejects_unsafe_paths(name):
    with pytest.raises(ValueError):
        EvidenceRef(path=name, sha256="0" * 64)


def test_pinned_file_cannot_be_replaced_under_same_name(tmp_path):
    (tmp_path / "one.json").write_bytes(b"original")
    reference = pin(tmp_path, "one.json")
    (tmp_path / "one.json").write_bytes(b"substitute")
    with pytest.raises(ValueError, match="散列"):
        read_ref(tmp_path, reference)
    with pytest.raises(ValueError, match="越过"):
        pin(tmp_path, tmp_path.parent / "outside.json")


def make_links(root, *, content=b"%PDF-1.7\nactual attachment bytes", **changes):
    (root / "one.pdf").write_bytes(content)
    url = "https://static.cninfo.com.cn/finalpage/2025-03-28/1.PDF"
    item = {
        "announcement_id": "1", "source_url": url, "final_url": url, "status": 200,
        "capture_state": "captured", "body_file": "one.pdf", "sha256": hashlib.sha256(content).hexdigest(),
        "size_bytes": len(content), "equal_original_bytes": True, "expected_original_sha256": "0" * 64,
    }
    item.update(changes)
    write_json(root, "links.json", {"schema_version": "alternate-link-capture-v1", "items": [item]})
    return item


def test_attachment_equality_claim_is_ignored(tmp_path):
    make_links(tmp_path)
    result, = audit_links(tmp_path, pin(tmp_path, "links.json"))
    assert result.body.sha256 != "0" * 64
    assert result.receipt == pin(tmp_path, "links.json")


@pytest.mark.parametrize("changes", [
    {"sha256": "0" * 64}, {"size_bytes": 1}, {"body_file": "../outside.pdf"},
    {"final_url": "https://example.com/one.pdf"}, {"capture_state": "failed"},
])
def test_invalid_attachment_claims_are_rejected(tmp_path, changes):
    make_links(tmp_path, **changes)
    with pytest.raises(ValueError):
        audit_links(tmp_path, pin(tmp_path, "links.json"))


def test_successful_html_attachment_is_rejected_even_with_matching_hash(tmp_path):
    make_links(tmp_path, content=b"<html>login page</html>")
    with pytest.raises(ValueError, match="PDF"):
        audit_links(tmp_path, pin(tmp_path, "links.json"))


def test_failed_attachment_without_body_remains_failed(tmp_path):
    make_links(tmp_path, status=404, capture_state="failed", body_file=None)
    item, = audit_links(tmp_path, pin(tmp_path, "links.json"))
    assert item.status == 404 and item.body is None


def test_duplicate_attachment_records_are_not_silently_selected(tmp_path):
    item = make_links(tmp_path)
    write_json(tmp_path, "links.json", {"schema_version": "alternate-link-capture-v1", "items": [item, item]})
    with pytest.raises(ValueError, match="重复"):
        audit_links(tmp_path, pin(tmp_path, "links.json"))


def test_actual_preserved_capture_and_attachments():
    root = Path(__file__).resolve().parents[1] / "data/publication-history-20261016"
    active = root / "captures/20261016T055335Z-aa5960b2/capture.json"
    assert active.is_file(), "the competition source fixture must remain present"
    audit = audit_official(root, pin(root, active))
    assert len(audit.records) == 587
    assert all(item.state == "closed_bounded" for item in audit.coverage)
    full = [item for item in audit.records if item.role == "full"]
    assert len(full) == 16
    assert all(item.day is not None and len(item.periods) == 1 for item in full)
    links = audit_links(root, pin(root, "links/20261016T055627Z-9910b9c3/links.json"))
    assert len(links) == 5 and all(item.status == 200 and item.body is not None for item in links)


@pytest.mark.parametrize("capture_name", ["20261016T054808Z-a8e5b28b", "20261016T055106Z-ef6dac99"])
def test_actual_failed_pagination_attempts_never_become_closed(capture_name):
    root = Path(__file__).resolve().parents[1] / "data/publication-history-20261016"
    audit = audit_official(root, pin(root, f"captures/{capture_name}/capture.json"))
    assert coverage(audit, "000333").state != "closed_bounded"
