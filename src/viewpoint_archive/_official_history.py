"""Audit preserved CNINFO responses without guessing dates or repairing pagination."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Literal
from urllib.parse import urljoin, urlsplit

from pydantic import Field, field_validator

from viewpoint_archive.domain import Record

_ENDPOINT = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
_STATIC = "https://static.cninfo.com.cn/"
_BEIJING = timezone(timedelta(hours=8), "Asia/Shanghai")
_MAX_BYTES = 64 * 1024 * 1024
_REGULAR = "category_ndbg_szsh;category_bndbg_szsh;category_yjdbg_szsh;category_sjdbg_szsh;"
_ISSUERS = {
    "600690": ("gssh0600690", "sse", ("海尔智家股份有限公司", "海尔智家")),
    "000333": ("9900005965", "szse", ("美的集团股份有限公司", "美的集团")),
}
_REPORT = re.compile(
    r"(20\d{2})年(半年度报告|年度报告|第?一季度报告|第?三季度报告|半年报|年报|一季报|三季报)"
)
_REVISED = re.compile(r"（(?:修订(?:版|稿)?|修正(?:版|稿)?|更正(?:版|后)?|更新(?:版|稿)?|补充(?:版|后)?)）")
_CHANGES = re.compile(r"更正|补充|修正|修订|更新|取消|撤回|会计差错")
_FINANCIAL = re.compile(r"年度报告|半年度报告|季度报告|年报|半年报|季报|财务报告|财务报表|会计差错|定期报告")
_GOVERNANCE = re.compile(r"章程|制度|管理办法|议事规则|实施细则|工作规则|计划的规则")


class EvidenceRef(Record):
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("path")
    @classmethod
    def relative_path(cls, value: str) -> str:
        _checked_relative(value)
        return value


def _checked_relative(value: str) -> PurePosixPath:
    if (not isinstance(value, str) or not value or "\\" in value or ":" in value
            or value.startswith("/") or any(part in {"", ".", ".."} for part in value.split("/"))):
        raise ValueError("证据路径必须是无越界成分的相对路径")
    return PurePosixPath(value)


def _path(root: Path, relative: str) -> Path:
    candidate = (root.resolve() / _checked_relative(relative)).resolve()
    if not candidate.is_relative_to(root.resolve()):
        raise ValueError("证据路径越过来源目录")
    return candidate


def _bytes(path: Path) -> bytes:
    try:
        if not path.is_file() or path.stat().st_size > _MAX_BYTES:
            raise ValueError("证据文件缺失或超过大小上限")
        with path.open("rb") as handle:
            content = handle.read(_MAX_BYTES + 1)
    except OSError as exc:
        raise ValueError(f"证据文件无法读取：{type(exc).__name__}") from exc
    if len(content) > _MAX_BYTES:
        raise ValueError("证据文件超过大小上限")
    return content


def pin(root: Path, path: str | Path) -> EvidenceRef:
    """Pin an existing file within root; relative inputs are relative to that root."""
    root = Path(root).resolve()
    candidate = Path(path)
    if candidate.is_absolute():
        candidate = candidate.resolve()
        if not candidate.is_relative_to(root):
            raise ValueError("证据路径越过来源目录")
        relative = candidate.relative_to(root).as_posix()
    else:
        relative = str(path).replace("\\", "/")
    content = _bytes(_path(root, relative))
    return EvidenceRef(path=relative, sha256=hashlib.sha256(content).hexdigest())


def read_ref(root: Path, ref: EvidenceRef) -> bytes:
    """Verify both the resolved path and its actual bytes at every read."""
    checked = EvidenceRef.model_validate(ref.model_dump())
    content = _bytes(_path(Path(root), checked.path))
    if hashlib.sha256(content).hexdigest() != checked.sha256:
        raise ValueError("证据散列不符")
    return content


class OfficialRecord(Record):
    announcement_id: str
    code: str
    org_id: str
    title: str
    attachment_url: str
    time_ms: int | None
    day: date | None
    role: Literal["full", "revised_full", "notice", "ambiguous_notice", "other"]
    periods: tuple[str, ...]
    response: EvidenceRef
    row_index: int = Field(ge=0)


class Coverage(Record):
    code: str
    org_id: str
    kind: Literal["regular", "all"]
    start: date
    end: date
    observed_day: date | None
    state: Literal["closed_bounded", "failed", "incomplete", "conflict"]
    reasons: tuple[str, ...]
    body_refs: tuple[EvidenceRef, ...]
    receipt_refs: tuple[EvidenceRef, ...]


class OfficialAudit(Record):
    capture_ref: EvidenceRef
    coverage: tuple[Coverage, ...]
    records: tuple[OfficialRecord, ...]


class AttachmentEvidence(Record):
    announcement_id: str
    url: str
    final_url: str
    status: int | None
    body: EvidenceRef | None
    receipt: EvidenceRef


def _json(content: bytes) -> dict:
    try:
        value = json.loads(content)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("证据不是有效JSON对象") from exc
    if not isinstance(value, dict):
        raise ValueError("证据不是JSON对象")
    return value


def _child(root: Path, parent: EvidenceRef, name: str) -> EvidenceRef:
    relative = _checked_relative(name)
    return pin(root, (PurePosixPath(parent.path).parent / relative).as_posix())


def _day(milliseconds: object) -> date | None:
    if type(milliseconds) is not int:
        return None
    try:
        instant = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=milliseconds)
        return instant.astimezone(_BEIJING).date()
    except (OverflowError, ValueError):
        return None


def _observed(receipt: dict) -> date | None:
    try:
        start = datetime.fromisoformat(receipt["started_at"])
        finish = datetime.fromisoformat(receipt["finished_at"])
        if start.utcoffset() is None or finish.utcoffset() is None or finish < start:
            return None
        return finish.astimezone(_BEIJING).date()
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _period(match: re.Match) -> str:
    label = match[2]
    suffix = ("H1" if label in {"半年度报告", "半年报"} else "FY" if label in {"年度报告", "年报"}
              else "Q1" if "一" in label else "Q3")
    return match[1] + suffix


def _financial_target(title: str, start: int, end: int) -> bool:
    following = title[end:]
    first_clause = re.split(r"及|和|、|与", following, maxsplit=1)[0]
    preceding = re.sub(r"20\d{2}年$", "", title[:start])
    return not re.match(
        r"[_：:]?摘要|（?英文|（?English|业绩说明会|业绩会|业绩预告"
        r"|(?:更正)?(?:工作|管理|披露|编制)?制度",
        following, re.I,
    ) and not _GOVERNANCE.search(first_clause) and not re.search(
        r"独立董事(?:的)?$|董事履职$|监事会工作$", preceding,
    )


def _classify(code: str, title: str) -> tuple[str, tuple[str, ...]]:
    title = re.sub(r"\s+", "", title).replace("(", "（").replace(")", "）")
    for prefix in _ISSUERS.get(code, ("", "", ()))[2]:
        if title.startswith(prefix):
            title = title[len(prefix):].lstrip("：:")
    matches = tuple(_REPORT.finditer(title))
    periods = tuple(dict.fromkeys(_period(match) for match in matches))
    if len(matches) == 1 and matches[0].start() == 0:
        suffix = title[matches[0].end():]
        # Short aliases are useful for notices but never establish an exact full-text title.
        if matches[0][2].endswith("报告"):
            if suffix in {"", "全文", "（全文）"}:
                return "full", periods
            if _REVISED.fullmatch(suffix):
                return "revised_full", periods
    # Attach exclusions to their report phrase. A separate audit report or governance
    # text in a mixed correction title does not erase an explicitly targeted financial report.
    targets = tuple(match for match in matches if _financial_target(title, match.start(), match.end()))
    if _CHANGES.search(title) and targets:
        return "notice", tuple(dict.fromkeys(_period(match) for match in targets))
    if _CHANGES.search(title) and any(
        _financial_target(title, match.start(), match.end()) for match in _FINANCIAL.finditer(title)
    ):
        return "ambiguous_notice", ()
    if matches and not targets:
        return "other", ()
    if (_GOVERNANCE.search(title)
            or any(word in title for word in ("英文", "English", "业绩预告", "业绩说明会", "业绩会",
                                               "审计报告", "摘要"))):
        return "other", ()
    return "other", ()


def _attachment_url(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    url = urljoin(_STATIC, raw)
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != "static.cninfo.com.cn" or parts.query or parts.fragment
            or not re.fullmatch(r"/finalpage/\d{4}-\d{2}-\d{2}/\d+\.PDF", parts.path, re.I)):
        return ""
    return url


def _record(row: dict, response: EvidenceRef, index: int) -> OfficialRecord:
    code = str(row.get("secCode", ""))
    title = row.get("announcementTitle")
    title = title if isinstance(title, str) else ""
    milliseconds = row.get("announcementTime")
    milliseconds = milliseconds if type(milliseconds) is int else None
    role, periods = _classify(code, title)
    return OfficialRecord(
        announcement_id=str(row.get("announcementId", "")), code=code,
        org_id=str(row.get("orgId", "")), title=title,
        attachment_url=_attachment_url(row.get("adjunctUrl")), time_ms=milliseconds,
        day=_day(milliseconds), role=role, periods=periods, response=response, row_index=index,
    )


def _request_valid(receipt: dict, *, code: str, org: str, kind: str, number: int, scope: str) -> bool:
    issuer = _ISSUERS.get(code)
    if issuer is None or issuer[0] != org:
        return False
    expected = {
        "category": "" if kind == "all" else _REGULAR, "column": issuer[1], "isHLtitle": "false",
        "pageNum": number, "pageSize": 30, "seDate": scope, "sortName": "time",
        "sortType": "desc", "stock": f"{code},{org}", "tabName": "fulltext",
    }
    return (receipt.get("url") == receipt.get("final_url") == _ENDPOINT
            and receipt.get("method") == "POST" and receipt.get("data") == expected
            and type(receipt["data"].get("pageNum")) is int
            and type(receipt["data"].get("pageSize")) is int)


def _query(root: Path, capture_ref: EvidenceRef, capture: dict, query: dict,
           start: date, end: date) -> tuple[Coverage, list[OfficialRecord]]:
    code, org, kind = query["code"], query["org_id"], query["kind"]
    reasons: list[str] = []
    states: set[str] = set()

    def reject(state: str, reason: str) -> None:
        states.add(state)
        reasons.append(reason)

    body_refs, receipt_refs, observations, records = [], [], [], []
    pages = query.get("pages", [])
    if not isinstance(pages, list) or any(not isinstance(page, dict) for page in pages):
        raise ValueError("官方查询页列表格式错误")
    if query.get("capture_finished") is not True:
        reject("incomplete", "capture_not_finished")
    if not pages:
        reject("incomplete", "missing_query_pages")
    numbers = [page.get("page") for page in pages]
    valid_numbers = all(type(number) is int and number > 0 for number in numbers)
    if not valid_numbers or numbers != list(range(1, len(pages) + 1)):
        reject("incomplete", "page_numbers_not_contiguous")
    if valid_numbers and len(set(numbers)) != len(numbers):
        reject("conflict", "duplicate_page_number")
    if any(type(page.get("pass")) is not int or page["pass"] != 1 for page in pages):
        reject("conflict", "multiple_or_unsupported_passes")
    totals: list[int] = []
    seen_ids: set[str] = set()
    seen_bodies: set[str] = set()
    previous_time: int | None = None
    for page in pages:
        receipt_ref = _child(root, capture_ref, page["receipt"])
        receipt_refs.append(receipt_ref)
        receipt = _json(read_ref(root, receipt_ref))
        observed = _observed(receipt)
        if observed is None:
            reject("failed", "observed_day_unknown")
        else:
            observations.append(observed)
        if not _request_valid(receipt, code=code, org=org, kind=kind,
                              number=page.get("page"), scope=capture["scope"]):
            reject("conflict", "request_protocol_or_filter_mismatch")
        if type(receipt.get("status")) is not int or receipt["status"] != 200:
            reject("failed", "http_failure")
        if receipt.get("capture_state") != "captured":
            reject("failed", "capture_failed")
        body_name = page.get("body")
        if not body_name:
            reject("failed", "response_body_missing")
            continue
        body_ref = _child(root, capture_ref, body_name)
        body_refs.append(body_ref)
        body_bytes = read_ref(root, body_ref)
        if (receipt.get("body_file") != body_name
                or receipt.get("body_sha256") != body_ref.sha256
                or type(receipt.get("bytes")) is not int or receipt["bytes"] != len(body_bytes)):
            raise ValueError("官方响应与保存收据不符")
        if body_ref.sha256 in seen_bodies:
            reject("conflict", "duplicate_response_body")
        seen_bodies.add(body_ref.sha256)
        try:
            body = _json(body_bytes)
        except ValueError:
            reject("failed", "response_not_json")
            continue
        total = body.get("totalAnnouncement")
        if (type(total) is not int or total < 0 or type(body.get("totalRecordNum")) is not int
                or body["totalRecordNum"] != total):
            reject("conflict", "announcement_totals_conflict")
            total = None
        else:
            totals.append(total)
            if type(body.get("totalpages")) is not int or body["totalpages"] != total // 30:
                reject("conflict", "observed_totalpages_protocol_mismatch")
        rows = body.get("announcements")
        if rows is None and total == 0:
            rows = []
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            reject("failed", "announcement_rows_invalid")
            continue
        if total is not None and type(page.get("page")) is int:
            expected_count = max(0, min(30, total - (page["page"] - 1) * 30))
            if len(rows) != expected_count:
                reject("incomplete", "page_row_count_mismatch")
            expected_more = page["page"] * 30 < total
            if type(body.get("hasMore")) is not bool or body["hasMore"] != expected_more:
                reject("conflict", "has_more_conflict")
        for index, row in enumerate(rows):
            record = _record(row, body_ref, index)
            if record.code != code or record.org_id != org:
                reject("conflict", "record_issuer_mismatch")
            else:
                records.append(record)
            if not re.fullmatch(r"\d+", record.announcement_id) or not record.title or not record.attachment_url:
                reject("conflict", "record_identity_or_attachment_invalid")
            if record.announcement_id in seen_ids:
                reject("conflict", "duplicate_announcement_id")
            seen_ids.add(record.announcement_id)
            if record.day is not None and not start <= record.day <= end:
                reject("conflict", "record_outside_query_window")
            if record.time_ms is not None:
                if previous_time is not None and record.time_ms > previous_time:
                    reject("conflict", "record_sort_order_conflict")
                previous_time = record.time_ms
    if len(set(totals)) > 1:
        reject("conflict", "totals_changed_between_pages")
    if totals:
        expected_pages = max(1, (totals[0] + 29) // 30)
        if len(pages) != expected_pages or len(seen_ids) != totals[0] or len(records) != totals[0]:
            reject("incomplete", "query_not_closed")
    elif pages:
        reject("incomplete", "total_not_established")
    if "union_count" in query and query["union_count"] != len(seen_ids):
        reject("conflict", "claimed_union_count_mismatch")
    if any((error.get("code") == code and error.get("kind") == kind)
           or not error.get("code") or not error.get("kind") for error in capture["errors"]):
        reject("incomplete", "capture_reported_error")
    state = next((state for state in ("failed", "conflict", "incomplete") if state in states), "closed_bounded")
    return Coverage(code=code, org_id=org, kind=kind, start=start, end=end,
                    observed_day=min(observations) if observations else None, state=state,
                    reasons=tuple(dict.fromkeys(reasons)), body_refs=tuple(body_refs),
                    receipt_refs=tuple(receipt_refs)), records


def audit_official(root: Path, capture_ref: EvidenceRef) -> OfficialAudit:
    """Recompute official date/title records and bounded protocol coverage from raw files."""
    capture = _json(read_ref(root, capture_ref))
    if (capture.get("schema_version") != "official-capture-probe-v1" or capture.get("source") != _ENDPOINT
            or not isinstance(capture.get("queries"), list) or not isinstance(capture.get("errors"), list)
            or any(not isinstance(error, dict) for error in capture["errors"])):
        raise ValueError("不支持的官方捕获格式")
    try:
        scope = capture["scope"].split("~")
        start, end = (date.fromisoformat(value) for value in scope)
        if start > end:
            raise ValueError
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise ValueError("官方查询窗口无效") from exc
    groups: dict[tuple[str, str], list[tuple[Coverage, list[OfficialRecord]]]] = {}
    for query in capture["queries"]:
        if (not isinstance(query, dict) or not isinstance(query.get("code"), str)
                or not isinstance(query.get("org_id"), str) or query.get("kind") not in {"regular", "all"}):
            raise ValueError("官方查询身份格式错误")
        pair = query["code"], query["kind"]
        groups.setdefault(pair, []).append(_query(root, capture_ref, capture, query, start, end))
    for code in _ISSUERS:
        for kind in ("regular", "all"):
            groups.setdefault((code, kind), [])
    coverages: list[Coverage] = []
    collected: dict[tuple[str, str], OfficialRecord] = {}
    for (code, kind), entries in sorted(groups.items()):
        if not entries:
            coverages.append(Coverage(
                code=code, org_id=_ISSUERS[code][0], kind=kind, start=start, end=end,
                observed_day=None, state="incomplete", reasons=("missing_query",), body_refs=(), receipt_refs=(),
            ))
            continue
        coverage = entries[0][0]
        if len(entries) != 1:
            coverage = coverage.model_copy(update={
                "state": "conflict", "reasons": (*coverage.reasons, "duplicate_query"),
                "body_refs": tuple(ref for item, _ in entries for ref in item.body_refs),
                "receipt_refs": tuple(ref for item, _ in entries for ref in item.receipt_refs),
            })
        if kind == "all":
            for _, records in entries:
                for record in records:
                    collected.setdefault((record.code, record.announcement_id), record)
        coverages.append(coverage)
    for code in _ISSUERS:
        regular = groups[(code, "regular")]
        all_entries = groups[(code, "all")]
        if len(regular) != 1 or len(all_entries) != 1:
            continue
        if regular[0][0].state != "closed_bounded" or all_entries[0][0].state != "closed_bounded":
            continue
        regular_rows, all_rows = regular[0][1], all_entries[0][1]
        by_id = {row.announcement_id: row for row in all_rows}
        mismatch = any(row.announcement_id not in by_id or _identity(row) != _identity(by_id[row.announcement_id])
                       for row in regular_rows)
        if mismatch:
            coverages = [item.model_copy(update={
                "state": "conflict", "reasons": (*item.reasons, "regular_all_record_conflict"),
            }) if item.code == code else item for item in coverages]
    return OfficialAudit(capture_ref=capture_ref, coverage=tuple(coverages),
                         records=tuple(collected[key] for key in sorted(collected)))


def _identity(record: OfficialRecord) -> tuple:
    return tuple(getattr(record, key) for key in (
        "announcement_id", "code", "org_id", "title", "attachment_url", "time_ms", "day", "role", "periods",
    ))


def audit_links(root: Path, links_ref: EvidenceRef) -> tuple[AttachmentEvidence, ...]:
    """Verify saved attachment bytes; claimed equality with an original is never trusted."""
    value = _json(read_ref(root, links_ref))
    if value.get("schema_version") != "alternate-link-capture-v1" or not isinstance(value.get("items"), list):
        raise ValueError("不支持的替代附件捕获格式")
    result = []
    seen: set[str] = set()
    for item in value["items"]:
        if not isinstance(item, dict):
            raise ValueError("替代附件记录格式无效")
        announcement_id = item.get("announcement_id")
        if not isinstance(announcement_id, str) or not re.fullmatch(r"\d+", announcement_id):
            raise ValueError("替代附件公告编号无效")
        if announcement_id in seen:
            raise ValueError("替代附件公告编号重复，不能静默选择")
        seen.add(announcement_id)
        url, final_url = item.get("source_url", ""), item.get("final_url", "")
        if not _attachment_url(url) or (final_url and not _attachment_url(final_url)):
            raise ValueError("替代附件来源URL无效")
        status = item.get("status")
        if status is not None and type(status) is not int:
            raise ValueError("替代附件HTTP状态无效")
        body = None
        if item.get("body_file"):
            body = _child(root, links_ref, item["body_file"])
            content = read_ref(root, body)
            if (body.sha256 != item.get("sha256") or type(item.get("size_bytes")) is not int
                    or item["size_bytes"] != len(content)):
                raise ValueError("替代附件与保存收据的散列或长度不符")
            if status == 200 and not content.startswith(b"%PDF-"):
                raise ValueError("成功附件没有PDF文件头")
        if status == 200 and (item.get("capture_state") != "captured" or body is None or not final_url):
            raise ValueError("成功附件缺少实际PDF或捕获收据")
        result.append(AttachmentEvidence(announcement_id=announcement_id, url=url, final_url=final_url,
                                         status=status, body=body, receipt=links_ref))
    return tuple(result)
