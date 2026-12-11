"""Reusable two-year material catalog builder (CNInfo, Eastmoney, Wind import, optional AKShare/Tushare).

Inputs: stock code / company and cutoff date (defaulting to a two-year window).
Outputs: deduplicated candidates + three standard reconciliation checklists:
1. Expected periodic filings & missing periods (keeping initial & revised versions)
2. Broker reports by quarter, institution & filing event
3. Catalogued items missing verified local originals (supporting resume / retry)
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .company_sources import (
    Candidate,
    Company,
    CompanyDirectory,
    MaterialDiscovery,
    SourceLookupError,
    _clean,
    _company,
    _period,
    _safe_url,
    link_filing_versions,
    source_title_identity,
)
from .material_coverage import summarize_three_checklists

# Column aliases commonly exported from Wind / Choice / local spreadsheets.
_FIELD_ALIASES = {
    "code": ("股票代码", "证券代码", "代码", "windcode", "stock_code", "ts_code", "code"),
    "title": ("标题", "报告标题", "报告名称", "公告标题", "title", "report_title", "name"),
    "published_at": (
        "发布日期", "研报日期", "公告日期", "公开日期", "日期",
        "published_at", "publish_date", "ann_date", "report_date", "date",
    ),
    "institution": ("机构", "发布机构", "券商", "研究机构", "机构名称", "org_name", "institution", "broker"),
    "kind": ("类型", "资料类型", "分类", "kind", "type", "category"),
    "period": ("报告期", "期间", "period", "report_period"),
    "source_url": ("链接", "网址", "原文链接", "url", "source_url"),
    "source_name": ("来源", "渠道", "source", "source_name"),
}
_CODE_DIGITS = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_DATE_PARSE = re.compile(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})")


@dataclass
class TwoYearCatalogResult:
    company: Company
    start_date: str
    end_date: str
    candidates: list[Candidate]
    expected_filings: list[dict]
    broker_reports: list[dict]
    missing_originals: list[dict]
    warnings: list[str] = field(default_factory=list)
    resume_states: dict[str, dict] = field(default_factory=dict)


def _normalize_date(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    match = _DATE_PARSE.search(text)
    if match:
        y, m, d = (int(part) for part in match.groups())
        try:
            return date(y, m, d).isoformat()
        except ValueError:
            return ""
    if re.fullmatch(r"20\d{6}", text):
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8])).isoformat()
        except ValueError:
            return ""
    return ""


def _normalize_code(value: object) -> str:
    match = _CODE_DIGITS.search(str(value or ""))
    return match.group(1) if match else ""


def _normalize_kind(raw_kind: object, title: str, institution: str, company_name: str) -> str:
    text = str(raw_kind or "").strip().casefold()
    if any(token in text for token in ("report", "研报", "研究", "点评", "深度", "覆盖")):
        return "report"
    if any(token in text for token in ("disclosure", "财报", "年报", "季报", "半年报", "公告")):
        return "disclosure"
    if re.search(r"年度报告|半年度报告|季度报告|业绩预告|业绩快报|公告", title):
        return "disclosure"
    if institution and institution != company_name:
        return "report"
    return "report"


def _map_row(raw: dict[str, Any]) -> dict[str, str]:
    lowered = {str(k).strip().casefold(): ("" if v is None else str(v).strip()) for k, v in raw.items()}
    mapped: dict[str, str] = {}
    for canonical, aliases in _FIELD_ALIASES.items():
        for alias in aliases:
            if alias.casefold() in lowered and lowered[alias.casefold()]:
                mapped[canonical] = lowered[alias.casefold()]
                break
        mapped.setdefault(canonical, "")
    return mapped


def _read_xlsx_rows(payload: bytes) -> list[dict[str, str]]:
    """Read the first worksheet of an .xlsx file using only Python's standard library."""
    ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            for si in root.findall("main:si", ns):
                shared.append("".join(node.text or "" for node in si.findall(".//main:t", ns)))
        sheet_names = sorted(
            name for name in archive.namelist()
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
        )
        if not sheet_names:
            return []
        sheet = ET.fromstring(archive.read(sheet_names[0]))
        grid: list[list[str]] = []
        for row_node in sheet.findall(".//main:sheetData/main:row", ns):
            cells: dict[int, str] = {}
            max_col = -1
            for cell in row_node.findall("main:c", ns):
                ref = cell.attrib.get("r", "")
                col_letters = "".join(ch for ch in ref if ch.isalpha()).upper()
                col_idx = 0
                for ch in col_letters:
                    col_idx = col_idx * 26 + (ord(ch) - ord("A") + 1)
                col_idx = max(0, col_idx - 1) if col_letters else (max_col + 1)
                cell_type = cell.attrib.get("t", "")
                val = ""
                if cell_type == "inlineStr":
                    val = "".join(t.text or "" for t in cell.findall(".//main:t", ns))
                else:
                    v_node = cell.find("main:v", ns)
                    if v_node is not None and v_node.text is not None:
                        if cell_type == "s" and v_node.text.isdigit():
                            idx = int(v_node.text)
                            val = shared[idx] if 0 <= idx < len(shared) else ""
                        else:
                            val = v_node.text
                cells[col_idx] = val.strip()
                max_col = max(max_col, col_idx)
            if max_col >= 0:
                grid.append([cells.get(i, "") for i in range(max_col + 1)])
        if len(grid) < 2:
            return []
        headers = [h.strip() for h in grid[0]]
        return [
            {headers[i]: (r[i] if i < len(r) else "") for i in range(len(headers)) if headers[i]}
            for r in grid[1:]
            if any(cell.strip() for cell in r)
        ]


def parse_local_catalog_rows(
    rows: list[dict[str, Any]],
    company: Company | dict,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    default_source: str = "Wind目录导入（待补原件）",
) -> tuple[list[Candidate], list[str]]:
    """Normalize local / Wind catalog rows into standard Candidate entries."""
    comp = _company(company)
    candidates: list[Candidate] = []
    warnings: list[str] = []
    skipped_code = 0
    skipped_date = 0

    for raw in rows:
        if not isinstance(raw, dict):
            continue
        mapped = _map_row(raw)
        row_code = _normalize_code(mapped["code"])
        if row_code and comp.code and row_code != comp.code:
            skipped_code += 1
            continue
        title = _clean(mapped["title"])
        published = _normalize_date(mapped["published_at"])
        if not title or not published:
            continue
        pub_date = date.fromisoformat(published)
        if (start_date and pub_date < start_date) or (end_date and pub_date > end_date):
            skipped_date += 1
            continue
        institution = _clean(mapped["institution"])
        kind = _normalize_kind(mapped["kind"], title, institution, comp.name)
        period = mapped["period"] or _period(title)
        raw_url = mapped["source_url"].strip()
        safe_url = ""
        if raw_url:
            try:
                safe_url = _safe_url(raw_url)
            except ValueError:
                safe_url = ""
        source_name = mapped["source_name"] or default_source
        fingerprint = hashlib.sha256(
            f"{comp.code}|{kind}|{published}|{institution}|{source_title_identity(title)}".encode("utf-8")
        ).hexdigest()[:20]
        candidates.append(Candidate(
            id=f"localcat:{fingerprint}",
            company_id=comp.id,
            company_name=comp.name,
            code=comp.code,
            exchange=comp.exchange,
            kind="report" if kind == "report" else "disclosure",
            title=title,
            period=period,
            published_at=published,
            institution=institution or (comp.name if kind == "disclosure" else "机构待核"),
            source_name=source_name,
            source_url=safe_url,
            download_url=safe_url if safe_url.lower().endswith(".pdf") else "",
            downloaded=False,
            verification="本地/Wind目录导入；尚缺原件，需补齐PDF后核验",
            fulltext_available=None if kind == "report" else ("摘要" not in title),
            date_basis="本地导入目录日期，补齐原件后核对",
            org_id=comp.org_id,
            short_name=comp.short_name,
            source_code=comp.code,
        ))
    if skipped_code:
        warnings.append(f"本地目录导入已跳过 {skipped_code} 条与目标代码 {comp.code} 不符的记录。")
    if skipped_date:
        warnings.append(f"本地目录导入已跳过 {skipped_date} 条不在所选日期窗口内的记录。")
    return link_filing_versions(candidates), warnings


def import_local_catalog(
    source: Path | bytes,
    company: Company | dict,
    *,
    filename: str = "",
    start_date: date | None = None,
    end_date: date | None = None,
    default_source: str = "Wind目录导入（待补原件）",
) -> tuple[list[Candidate], list[str]]:
    """Import a Wind or local catalog from CSV, JSON, or XLSX."""
    if isinstance(source, Path):
        filename = filename or source.name
        payload = source.read_bytes()
    else:
        payload = source
    suffix = Path(filename).suffix.lower()
    if suffix == ".json":
        parsed = json.loads(payload.decode("utf-8-sig"))
        rows = parsed if isinstance(parsed, list) else parsed.get("items", []) if isinstance(parsed, dict) else []
    elif suffix == ".xlsx":
        rows = _read_xlsx_rows(payload)
    else:
        text = payload.decode("utf-8-sig", errors="replace")
        rows = list(csv.DictReader(io.StringIO(text)))
    return parse_local_catalog_rows(
        rows, company, start_date=start_date, end_date=end_date, default_source=default_source
    )


def fetch_akshare_announcements(
    company: Company | dict,
    start_date: date,
    end_date: date,
) -> tuple[list[Candidate], list[str]]:
    """Optional AKShare announcement adapter; degrades explicitly if akshare is unavailable."""
    comp = _company(company)
    try:
        import akshare as ak  # type: ignore[import-not-found]
    except ImportError:
        return [], ["当前环境未安装 akshare，已跳过 AKShare 公告补充（仍使用巨潮官方披露检索）。"]
    func = getattr(ak, "stock_zh_a_disclosure_report_cninfo", None)
    if func is None:
        return [], ["当前 akshare 版本不含公告检索接口，已跳过。"]
    try:
        frame = func(
            symbol=comp.code,
            market="沪深京",
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
        )
        rows = frame.to_dict(orient="records") if hasattr(frame, "to_dict") else []
    except Exception as exc:
        return [], [f"AKShare 公告接口调用未完成（{type(exc).__name__}），已保留其他渠道目录。"]
    normalized = [
        {
            "code": row.get("代码") or comp.code,
            "title": row.get("公告标题") or row.get("标题") or "",
            "published_at": row.get("公告时间") or row.get("日期") or "",
            "institution": comp.name,
            "kind": "disclosure",
            "source_url": row.get("公告链接") or "",
            "source_name": "AKShare（巨潮公告）",
        }
        for row in rows
    ]
    return parse_local_catalog_rows(
        normalized, comp, start_date=start_date, end_date=end_date, default_source="AKShare（巨潮公告）"
    )


def fetch_tushare_catalog(
    company: Company | dict,
    start_date: date,
    end_date: date,
    *,
    token: str | None = None,
) -> tuple[list[Candidate], list[str]]:
    """Optional Tushare adapter for anns_d and report_rc when token & package are present."""
    comp = _company(company)
    api_token = (token or os.environ.get("TUSHARE_TOKEN") or "").strip()
    if not api_token:
        return [], ["未配置 TUSHARE_TOKEN，已跳过 Tushare anns_d / report_rc 目录补充。"]
    try:
        import tushare as ts  # type: ignore[import-not-found]
    except ImportError:
        return [], ["当前环境未安装 tushare，已跳过 Tushare 目录补充。"]

    suffix = ".SH" if comp.exchange == "上交所" else ".SZ" if comp.exchange == "深交所" else ".BJ"
    ts_code = f"{comp.code}{suffix}"
    pro = ts.pro_api(api_token)
    raw_rows: list[dict[str, Any]] = []
    warnings: list[str] = []

    for endpoint, kind, source_label in (
        ("anns_d", "disclosure", "Tushare anns_d"),
        ("report_rc", "report", "Tushare report_rc"),
    ):
        try:
            frame = pro.query(
                endpoint,
                ts_code=ts_code,
                start_date=start_date.strftime("%Y%m%d"),
                end_date=end_date.strftime("%Y%m%d"),
            )
            records = frame.to_dict(orient="records") if hasattr(frame, "to_dict") else []
            for rec in records:
                raw_rows.append({
                    "code": comp.code,
                    "title": rec.get("title") or rec.get("report_title") or "",
                    "published_at": rec.get("ann_date") or rec.get("report_date") or "",
                    "institution": rec.get("org_name") or (comp.name if kind == "disclosure" else ""),
                    "kind": kind,
                    "source_url": rec.get("url") or "",
                    "source_name": source_label,
                })
        except Exception as exc:
            warnings.append(f"Tushare {endpoint} 查询未完成（{type(exc).__name__}），保留其他来源目录。")
    candidates, parse_warnings = parse_local_catalog_rows(
        raw_rows, comp, start_date=start_date, end_date=end_date, default_source="Tushare 目录"
    )
    return candidates, warnings + parse_warnings


def _dedupe_candidates(candidates: list[Candidate]) -> list[Candidate]:
    """Merge multi-source candidates, preferring official/direct URLs over Wind/local stubs."""
    by_key: dict[tuple[str, str, str, str], Candidate] = {}
    priority = {"巨潮资讯（官方披露）": 3, "巨潮资讯（相关公告）": 2, "东方财富研报中心（转载平台）": 2}
    for item in candidates:
        key = (item.kind, item.published_at, item.institution, source_title_identity(item.title))
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = item
            continue
        if priority.get(item.source_name, 1) > priority.get(existing.source_name, 1):
            by_key[key] = item
        elif not existing.source_url and item.source_url:
            by_key[key] = item
    return sorted(by_key.values(), key=lambda c: (c.published_at, c.id), reverse=True)


def _archive_matches(candidate: Candidate, local_docs: list[Any]) -> bool:
    """Check whether a catalog candidate already has a verified local original."""
    cand_title = source_title_identity(candidate.title)
    for doc in local_docs:
        meta = getattr(doc, "meta", None)
        if meta is None or getattr(meta, "kind", None) != candidate.kind:
            continue
        if candidate.source_url and getattr(meta, "source_url", "") == candidate.source_url:
            return True
        if (str(getattr(meta, "published_at", "")) == candidate.published_at
                and source_title_identity(getattr(meta, "title", "")) == cand_title):
            return True
    return False


class TwoYearCatalogBuilder:
    """Orchestrate a reusable two-year catalog from stock code + cutoff date."""

    def __init__(self, cache_dir: Path, *, client=None):
        self.cache_dir = Path(cache_dir)
        self.client = client

    def build(
        self,
        company_or_code: Company | dict | str,
        *,
        cutoff: date | None = None,
        window_days: int = 730,
        local_documents: list[Any] = (),
        include_announcements: bool = True,
        wind_files: list[Path] = (),
        use_akshare: bool = False,
        use_tushare: bool = False,
        tushare_token: str | None = None,
        resume_states: dict[str, dict] | None = None,
    ) -> TwoYearCatalogResult:
        end_date = cutoff or date.today()
        start_date = end_date - timedelta(days=window_days)
        warnings: list[str] = []

        if isinstance(company_or_code, str):
            found = CompanyDirectory(self.cache_dir, client=self.client).search(company_or_code, limit=5)
            warnings.extend(found.warnings)
            if not found.companies:
                raise SourceLookupError(f"未在官方目录中找到股票代码或公司：{company_or_code}")
            company = found.companies[0]
        else:
            company = _company(company_or_code)

        discovery = MaterialDiscovery(self.cache_dir, client=self.client)
        resume_in = resume_states or {}
        next_resume: dict[str, dict] = {}
        collected: list[Candidate] = []

        for kind, extra in (
            ("disclosure", {"include_announcements": include_announcements, "by_year": True, "limit": 200}),
            ("report", {"limit": 200}),
        ):
            try:
                res = discovery.search(
                    company, kind=kind, start_date=start_date, end_date=end_date,
                    resume_from=resume_in.get(kind), **extra,
                )
                collected.extend(res.candidates)
                warnings.extend(res.warnings)
                if res.resume_state:
                    next_resume[kind] = res.resume_state
            except SourceLookupError as exc:
                warnings.append(str(exc))

        for path in wind_files:
            imported, imp_warnings = import_local_catalog(
                path, company, start_date=start_date, end_date=end_date
            )
            collected.extend(imported)
            warnings.extend(imp_warnings)

        if use_akshare:
            ak_items, ak_warnings = fetch_akshare_announcements(company, start_date, end_date)
            collected.extend(ak_items)
            warnings.extend(ak_warnings)

        if use_tushare:
            ts_items, ts_warnings = fetch_tushare_catalog(
                company, start_date, end_date, token=tushare_token
            )
            collected.extend(ts_items)
            warnings.extend(ts_warnings)

        merged = _dedupe_candidates(collected)
        coverage_rows: list[dict[str, Any]] = []
        matched_ids: set[str] = set()

        for doc in local_documents:
            meta = getattr(doc, "meta", None)
            if meta is None:
                continue
            pub = str(getattr(meta, "published_at", "") or "")
            if pub:
                try:
                    pub_date = date.fromisoformat(pub[:10])
                    if not (start_date <= pub_date <= end_date):
                        continue
                except ValueError:
                    pass
            matched_ids.add(str(getattr(doc, "id", "")))
            if hasattr(meta, "model_dump"):
                doc_value: Any = doc
            else:
                doc_value = {
                    "id": str(getattr(doc, "id", "")),
                    "kind": str(getattr(meta, "kind", "disclosure") or "disclosure"),
                    "title": str(getattr(meta, "title", "") or ""),
                    "company": str(getattr(meta, "company", "") or ""),
                    "institution": str(getattr(meta, "institution", "") or ""),
                    "published_at": pub,
                    "source_url": str(getattr(meta, "source_url", "") or ""),
                }
            coverage_rows.append({
                "kind": getattr(meta, "kind", "disclosure"),
                "value": doc_value,
                "candidate": None,
                "published_at": pub,
                "institution": getattr(meta, "institution", ""),
                "online": False,
                "downloaded": True,
            })

        for item in merged:
            if _archive_matches(item, local_documents):
                continue
            coverage_rows.append({
                "kind": item.kind,
                "value": asdict(item),
                "candidate": asdict(item),
                "published_at": item.published_at,
                "institution": item.institution,
                "online": True,
                "downloaded": item.downloaded,
            })

        checklists = summarize_three_checklists(coverage_rows, start_date=start_date, end_date=end_date)
        return TwoYearCatalogResult(
            company=company,
            start_date=str(start_date),
            end_date=str(end_date),
            candidates=merged,
            expected_filings=checklists["filings"],
            broker_reports=checklists["reports"],
            missing_originals=checklists["missing_originals"],
            warnings=list(dict.fromkeys(warnings)),
            resume_states=next_resume,
        )
