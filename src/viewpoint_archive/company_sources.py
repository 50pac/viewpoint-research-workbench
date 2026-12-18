"""Public A-share company and document discovery, separate from selected downloads.

CNInfo's public directory/profile/announcement endpoints and Eastmoney's public
report list/detail pages are adapters, not guaranteed APIs. Schema/network failures
remain explicit and cached results are labelled. No login, paywall, or OCR bypass.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import subprocess
import tempfile
import time
import unicodedata
from collections import Counter
from contextlib import nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Literal
from urllib.parse import urljoin, urlsplit

import httpx
import pdfplumber

from viewpoint_archive.domain import DocumentMeta
from viewpoint_archive.limits import MAX_FILE_BYTES, MAX_PDF_PAGES, hash_file
from viewpoint_archive.sources import SourceFetchError, _atomic_write, _checkpoint, stream_pdf

DIRECTORY_URL = "https://www.cninfo.com.cn/new/data/szse_stock.json"
PROFILE_URL = "https://www.cninfo.com.cn/data20/companyOverview/getCompanyInfo"
SEARCH_URL = "https://www.cninfo.com.cn/new/information/topSearch/query"
ANNOUNCEMENTS_URL = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
REPORTS_URL = "https://reportapi.eastmoney.com/report/list"
_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ViewpointWorkbench/1.0)",
            "Referer": "https://www.cninfo.com.cn/"}
_BROKERS = {
    "www.guosen.com.cn": "国信证券", "www.htsec.com": "海通证券",
    "www.citics.com": "中信证券", "www.cicc.com": "中金公司",
    "www.csc108.com": "中信建投证券", "www.gf.com.cn": "广发证券",
    "www.gjzq.com.cn": "国金证券", "www.cmschina.com": "招商证券",
    "www.swsc.com.cn": "西南证券", "www.xyzq.com.cn": "兴业证券",
    "www.swsresearch.com": "申万宏源研究", "www.htsc.com.cn": "华泰证券",
}
_ALLOWED_HOSTS = frozenset({"www.cninfo.com.cn", "static.cninfo.com.cn", "www.sse.com.cn",
                          "www.szse.cn", "disc.static.szse.cn", "www.bse.cn",
                          "data.eastmoney.com", "pdf.dfcfw.com", *_BROKERS})
_DATE = re.compile(r"(?<!\d)(20\d{2})[ \t\u3000]*[年./-][ \t\u3000]*(\d{1,2})"
                   r"[ \t\u3000]*[月./-][ \t\u3000]*(\d{1,2})(?!\d)[ \t\u3000]*日?")


class SourceLookupError(ValueError):
    """A source lookup failed; this is not an empty successful search."""


@dataclass(frozen=True)
class Company:
    code: str
    name: str
    short_name: str
    exchange: str
    org_id: str = ""
    source_url: str = ""
    verified: bool = True

    @property
    def id(self) -> str:
        return f"{self.exchange}:{self.code}"

    @property
    def label(self) -> str:
        return f"{self.code} · {self.name}（{self.short_name}，{self.exchange}）"


@dataclass
class CompanySearchResult:
    companies: list[Company]
    warnings: list[str]


@dataclass(frozen=True)
class Candidate:
    id: str
    company_id: str
    company_name: str
    code: str
    exchange: str
    kind: Literal["disclosure", "report"]
    title: str
    period: str
    published_at: str
    institution: str
    source_name: str
    source_url: str
    download_url: str = ""
    downloaded: bool = False
    verification: str = "来源目录匹配；原文待下载核验"
    fulltext_available: bool | None = None
    date_basis: str = ""
    org_id: str = ""
    short_name: str = ""
    recommended_pair_id: str = ""
    source_code: str = ""
    # Point-in-time version dates derived from the same listing (evidence-gap fill).
    first_announced_at: str = ""
    corrected_at: str = ""


def link_filing_versions(items):
    """Link 更新后/修订版 full texts to their original within one listing.

    A revision inherits the original's first announcement date; the original
    records the earliest later revision as its correction date.  Only dates
    the listing itself shows are used, so no extra network request is made.
    """
    from dataclasses import replace

    from .temporal_material_plan import REVISION_PATTERN, filing_period

    def key(item):
        return filing_period(item.title, item.period) if "摘要" not in item.title else None

    originals, revisions = {}, {}
    for item in items:
        period = key(item)
        if period:
            (revisions if REVISION_PATTERN.search(item.title) else originals).setdefault(period, []).append(item.published_at)
    linked = []
    for item in items:
        period = key(item)
        if not period:
            linked.append(item)
        elif REVISION_PATTERN.search(item.title):
            earlier = [day for day in originals.get(period, []) if day <= item.published_at]
            linked.append(replace(item, first_announced_at=min(earlier, default=item.published_at),
                                  corrected_at=item.published_at))
        else:
            later = [day for day in revisions.get(period, []) if day > item.published_at]
            linked.append(replace(item, first_announced_at=item.published_at, corrected_at=min(later, default="")))
    return linked


@dataclass
class DiscoveryResult:
    candidates: list[Candidate]
    warnings: list[str]
    resume_state: dict | None = None


@dataclass
class DownloadedMaterial:
    path: Path
    metadata: DocumentMeta
    provenance: dict


def _company(value: Company | dict) -> Company:
    if isinstance(value, Company):
        return value
    fields = Company.__dataclass_fields__
    data = {key: val for key, val in value.items() if key in fields}
    data.setdefault("short_name", data.get("name", ""))
    return Company(**data)


def _candidate(value: Candidate | dict) -> Candidate:
    return value if isinstance(value, Candidate) else Candidate(**value)


def _clean(value: object) -> str:
    return html.unescape(re.sub(r"<[^>]*>", "", str(value or ""))).strip()


def source_title_identity(value: object) -> str:
    """Whitespace and typographic width are presentation; version words are not."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", _clean(value)))


def _source_version(candidate: Candidate | dict) -> dict:
    raw = asdict(candidate) if isinstance(candidate, Candidate) else candidate
    fields = ("id", "company_id", "code", "exchange", "company_name", "institution", "kind", "period",
              "source_url", "download_url", "org_id", "source_code")
    return {**{key: str(raw.get(key, "")) for key in fields}, "title": source_title_identity(raw.get("title"))}


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, value: dict) -> None:
    _atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))


def _client_context(client: httpx.Client | None):
    return nullcontext(client) if client else httpx.Client(timeout=10, trust_env=False, follow_redirects=False)


def _json(response: httpx.Response) -> dict | list:
    response.raise_for_status()
    if len(response.content) > 8 * 1024 * 1024:
        raise SourceLookupError("公开查询响应异常过大，请缩小检索范围")
    try:
        value = response.json()
    except ValueError as exc:
        raise SourceLookupError("公开来源未返回有效数据，可能需要稍后重试或手动上传") from exc
    if not isinstance(value, (dict, list)):
        raise SourceLookupError("公开查询数据格式已变化，不能当作没有找到资料")
    return value


def _query_json(client: httpx.Client, method: str, url: str, *, deadline: float | None = None,
                **kwargs) -> dict | list:
    """Retry a transient public lookup once; rate limits and schema changes stay explicit."""
    deadline = deadline or time.monotonic() + 16
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SourceLookupError("公开资料查询已超时，请稍后重试或补充上传")
        response = None
        try:
            response = client.request(method, url, timeout=min(8, remaining), **kwargs)
            return _json(response)
        except (httpx.TransportError, httpx.HTTPStatusError, SourceLookupError) as exc:
            transient = (isinstance(exc, httpx.TransportError)
                         or isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in {500, 502, 503, 504}
                         or isinstance(exc, SourceLookupError) and response is not None
                         and "未返回有效数据" in str(exc))
            if attempt or not transient:
                raise


def _fresh(record: dict, seconds: int = 7 * 86400) -> bool:
    try:
        age = time.time() - float(record.get("fetched_at", 0))
        return 0 <= age < seconds
    except (ValueError, TypeError, OverflowError):
        return False


def _exchange(code: str) -> str:
    if re.fullmatch(r"(?:60|68)\d{4}", code):
        return "上交所"
    if re.fullmatch(r"(?:00|30)\d{4}", code):
        return "深交所"
    if re.fullmatch(r"(?:[48]\d|92)\d{4}", code):
        return "北交所"
    raise SourceLookupError(f"不支持或无法确认的 A 股代码：{code}")


def _parse_company(row: dict) -> Company | None:
    if not isinstance(row, dict):
        raise SourceLookupError("巨潮公司搜索列表格式变化")
    if row.get("category") != "A股":
        return None
    code, name, org = str(row.get("code", "")), _clean(row.get("zwjc")), str(row.get("orgId", ""))
    if not re.fullmatch(r"\d{6}", code) or not name or not org:
        raise SourceLookupError("巨潮公司目录字段缺失，停止使用该查询响应")
    return Company(code, name, name, _exchange(code), org, DIRECTORY_URL, False)


class CompanyDirectory:
    """Search all A shares and resolve selected names against official company profiles."""

    def __init__(self, cache_dir: Path, *, client: httpx.Client | None = None):
        self.cache_dir, self.client = Path(cache_dir), client

    def search(self, query: str, limit: int = 20) -> CompanySearchResult:
        query = query.strip()
        if not query:
            return CompanySearchResult([], [])
        limit = min(max(int(limit), 1), 30)
        warnings, rows = [], []
        catalog = self.cache_dir / "a-share-companies.json"
        cached = _read(catalog)
        fresh = _fresh(cached)
        with _client_context(self.client) as client:
            try:
                data = cached if fresh else _query_json(client, "GET", DIRECTORY_URL, headers=_HEADERS)
                if not isinstance(data, dict) or not isinstance(data.get("stockList"), list):
                    raise SourceLookupError("巨潮 A 股公司目录格式变化")
                rows = data["stockList"]
                if not rows or any(not isinstance(row, dict) for row in rows):
                    raise SourceLookupError("巨潮 A 股公司目录为空或损坏")
                if not fresh:
                    _write(catalog, {"stockList": rows, "fetched_at": time.time()})
            except (httpx.HTTPError, OSError, ValueError) as exc:
                if (isinstance(cached.get("stockList"), list) and cached["stockList"]
                        and all(isinstance(row, dict) for row in cached["stockList"])):
                    rows = cached["stockList"]
                    warnings.append(f"在线公司目录暂不可用，使用已缓存目录：{type(exc).__name__}")
                else:
                    warnings.append(f"A 股完整目录暂不可用，改用巨潮官方公司搜索：{type(exc).__name__}")
            term = query.casefold()
            matches = [row for row in rows if term in str(row.get("code", "")).casefold()
                       or term in _clean(row.get("zwjc")).casefold()
                       or term in str(row.get("pinyin", "")).casefold()]
            # The official top-search also accepts legal/full names omitted from the short-name directory.
            if not matches:
                try:
                    response = _query_json(client, "POST", SEARCH_URL,
                                           data={"keyWord": query, "maxNum": limit}, headers=_HEADERS)
                    if not isinstance(response, list):
                        raise SourceLookupError("巨潮公司搜索格式变化")
                    matches = response
                except (httpx.HTTPError, ValueError) as exc:
                    raise SourceLookupError(f"无法获取或核验 A 股公司名称；没有把检索失败当作无匹配：{type(exc).__name__}") from exc
            matches.sort(key=lambda row: (str(row.get("code")) != query,
                                          _clean(row.get("zwjc")) != query, str(row.get("code"))))
            companies = []
            profile_deadline = time.monotonic() + 25
            for row in matches:
                company = _parse_company(row)
                if company is None or any(item.id == company.id for item in companies):
                    continue
                profile_path = self.cache_dir / f"company-{company.code}.json"
                profile = _read(profile_path)
                try:
                    if not _fresh(profile):
                        if time.monotonic() >= profile_deadline:
                            raise SourceLookupError("本批全称核验时间已用完，请输入更准确的公司名称或代码")
                        raw = _query_json(client, "GET", PROFILE_URL, params={"scode": company.code},
                                          headers=_HEADERS, deadline=profile_deadline)
                        records = raw.get("data", {}).get("records", []) if isinstance(raw, dict) else []
                        record = next((item for item in records if str(item.get("SECCODE")) == company.code), None)
                        if not record or not record.get("ORGNAME"):
                            raise SourceLookupError("公司全称字段缺失")
                        profile = {"name": _clean(record["ORGNAME"]), "fetched_at": time.time()}
                        _write(profile_path, profile)
                except (httpx.HTTPError, ValueError, OSError, TypeError) as exc:
                    warnings.append(f"{company.code} 全称暂未更新（{type(exc).__name__}），请以代码和交易所核对")
                if profile.get("name"):
                    company = replace(company, name=profile["name"], verified=True,
                                      source_url=f"{PROFILE_URL}?scode={company.code}")
                else:
                    company = replace(company, name=f"{company.short_name}〔全称待核验〕")
                companies.append(company)
                if len(companies) >= limit:
                    break
        return CompanySearchResult(companies, warnings)


def _date(value: object) -> date:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, timezone(timedelta(hours=8))).date()
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise SourceLookupError("来源发布日期无法识别，未将该条材料作为可用全文") from exc


def _period(title: str) -> str:
    match = re.search(r"(20\d{2})\s*(?:年)?\s*(半年度|半年报|中报|年度|年报|第?一季度|一季报|第?三季度|三季报|Q[1-4]|H[12])",
                      title, re.I)
    if not match:
        return "待原文确认"
    year, period = match.groups()
    period = period.upper()
    if period in {"年度", "年报"}:
        return f"{year}年度"
    if period in {"半年度", "半年报", "中报"}:
        return f"{year}H1"
    if period in {"第一季度", "一季度", "一季报"}:
        return f"{year}Q1"
    if period in {"第三季度", "三季度", "三季报"}:
        return f"{year}Q3"
    return year + period


def _safe_url(url: str) -> str:
    if not isinstance(url, str) or any(ord(char) < 32 or char == "\\" for char in url):
        raise ValueError("来源网址格式无效")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname not in _ALLOWED_HOSTS
            or parsed.port not in (None, 443) or parsed.username or parsed.password):
        raise ValueError("仅下载已登记的官方来源或公开研报平台 HTTPS 原文链接")
    return url


_FILING_CATEGORIES = "category_ndbg_szsh;category_bndbg_szsh;category_yjdbg_szsh;category_sjdbg_szsh"
_EVENT_ANNOUNCEMENT_CATEGORIES = (
    "category_yjygjxz_szsh;category_qyfpxzcs_szsh;category_rcjy_szsh;category_zdsx_szsh"
)


def _year_slices(start: date, end: date) -> list[tuple[date, date]]:
    """Split a multi-year window into inclusive calendar-year ranges (cninfo-disclosure pattern)."""
    slices: list[tuple[date, date]] = []
    for year in range(start.year, end.year + 1):
        left = start if year == start.year else date(year, 1, 1)
        right = end if year == end.year else date(year, 12, 31)
        if left <= right:
            slices.append((left, right))
    return slices


_REPORT_PAGE_LIMIT = 12  # Bound queries even if the service ignores pageNo or changes its page size.


def _report_entry(row: dict, company: Company, start: date, end: date) -> Candidate:
    """Validate a single listing. A bad row must not destroy good rows on other pages."""
    if not isinstance(row, dict):
        raise SourceLookupError("条目格式异常")
    if str(row.get("stockCode")) != company.code:
        raise SourceLookupError("股票代码不符")
    try:
        published = _date(row.get("publishDate"))
    except (SourceLookupError, OverflowError, OSError, ValueError) as exc:
        raise SourceLookupError("日期无法识别") from exc
    if not start <= published <= end:
        raise SourceLookupError("日期超出范围")
    identifier = str(row.get("infoCode", ""))
    institution = next((name for key in ("orgSName", "orgName")
                        if isinstance(row.get(key), str) and (name := _clean(row[key]))), "")
    title = _clean(row["title"]) if isinstance(row.get("title"), str) else ""
    if not re.fullmatch(r"AP[0-9]+", identifier) or not institution or not title:
        raise SourceLookupError("缺少机构、标题或可追溯编号")
    return Candidate(
        f"eastmoney:{identifier}", company.id, company.name, company.code, company.exchange, "report",
        title, _period(title), str(published), institution, "东方财富研报中心（转载平台）",
        f"https://data.eastmoney.com/report/zw_stock.jshtml?infocode={identifier}",
        verification="目录代码匹配；公司、券商与发布日期须经原文核验", fulltext_available=None,
        date_basis="平台标示的研报日期，下载后与原文核对", short_name=company.short_name)


class MaterialDiscovery:
    def __init__(self, cache_dir: Path, *, client: httpx.Client | None = None):
        self.cache_dir, self.client = Path(cache_dir), client

    def search(self, company: Company | dict, *, kind: str = "disclosure", start_date: date | None = None,
               end_date: date | None = None, cutoff: date | None = None, limit: int = 50,
               include_announcements: bool = False, by_year: bool = False,
               include_ir_records: bool = False, include_industry_reports: bool = False,
               resume_from: dict | None = None) -> DiscoveryResult:
        company = _company(company)
        if not re.fullmatch(r"\d{6}", company.code):
            raise SourceLookupError("联网找资料前须选定已匹配股票代码的公司")
        if kind not in {"disclosure", "report"}:
            raise ValueError("资料类型须为财报公告或研报")
        end = min(end_date or date.today(), cutoff or date.max)
        start = start_date or end - timedelta(days=1096 if kind == "disclosure" else 365)
        if start > end:
            raise ValueError("开始日期晚于结束日期或历史截止日")
        limit = min(max(int(limit), 1), 200)
        try:
            with _client_context(self.client) as client:
                if kind == "disclosure":
                    result = self._filings(
                        client, company, start, end, limit,
                        include_announcements=include_announcements,
                        include_ir_records=include_ir_records,
                        by_year=by_year,
                        resume_from=resume_from,
                    )
                else:
                    result = self._reports(
                        client, company, start, end, limit,
                        include_industry_reports=include_industry_reports,
                        resume_from=resume_from,
                    )
        except (httpx.HTTPError, OSError) as exc:
            raise SourceLookupError(f"联网检索失败（{type(exc).__name__}），可稍后重试或上传原件") from exc
        unique = {item.id: item for item in result.candidates}
        ordered = sorted(unique.values(), key=lambda item: (item.published_at, item.id), reverse=True)
        if kind == "report":
            paired = []
            for index, item in enumerate(ordered):
                previous = next((old for old in ordered[index + 1:] if old.institution == item.institution
                                 and old.published_at < item.published_at), None)
                paired.append(replace(item, recommended_pair_id=previous.id if previous else ""))
            ordered = paired
        records = _read(self.cache_dir / "download-index.json")
        ordered = [replace(item, downloaded=bool(records.get(item.id, {}).get("sha256"))
                           and Path(records.get(item.id, {}).get("path", "")).is_file()) for item in ordered]
        _write(self.cache_dir / f"candidates-{company.code}-{kind}.json",
               {"fetched_at": datetime.now(timezone.utc).isoformat(), "start": str(start), "end": str(end),
                "items": [asdict(item) for item in ordered], "resume_state": result.resume_state})
        return DiscoveryResult(ordered, result.warnings, resume_state=result.resume_state)

    def _ir_records(self, client, company: Company, start: date, end: date, limit: int,
                    deadline: float) -> tuple[list[Candidate], list[str]]:
        """Fetch official CNINFO Investor Relations Q&A PDFs (投资者关系活动记录表)."""
        if not company.org_id:
            return [], []
        column = "sse" if company.exchange in {"SSE", "上交所"} else "szse"
        ir_items: list[Candidate] = []
        warnings: list[str] = []
        try:
            data = _query_json(
                client, "POST", ANNOUNCEMENTS_URL,
                data={
                    "pageNum": 1, "pageSize": min(30, limit), "column": column, "tabName": "relation",
                    "plate": "", "stock": f"{company.code},{company.org_id}", "searchkey": "",
                    "secid": "", "category": "", "trade": "", "seDate": f"{start}~{end}",
                    "sortName": "", "sortType": "", "isHLtitle": "true",
                },
                headers=_HEADERS, deadline=deadline,
            )
            announcements = data.get("announcements") or []
        except (SourceLookupError, httpx.HTTPError, OSError) as exc:
            return [], [f"巨潮机构调研纪要检索未完成（{type(exc).__name__}），财报清单已保留。"]
        for row in announcements:
            adjunct = str(row.get("adjunctUrl") or "").strip()
            if not adjunct.lower().endswith(".pdf"):
                continue
            ann_id = str(row.get("announcementId") or "").strip()
            if not ann_id:
                continue
            raw_title = re.sub(r"<[^>]+>", "", str(row.get("announcementTitle") or "")).strip()
            if not raw_title:
                continue
            ts = row.get("announcementTime")
            try:
                published = datetime.fromtimestamp(int(ts) / 1000, tz=timezone(timedelta(hours=8))).date()
            except (TypeError, ValueError, OSError):
                continue
            if not start <= published <= end:
                continue
            pdf_url = f"https://static.cninfo.com.cn/{adjunct.lstrip('/')}"
            ir_items.append(Candidate(
                id=f"cninfo-ir:{ann_id}",
                company_id=company.id,
                company_name=company.name,
                code=company.code,
                exchange=company.exchange,
                kind="supporting",
                title=raw_title,
                period="机构调研纪要",
                published_at=str(published),
                institution=company.name,
                source_name="巨潮资讯 · 投资者关系活动记录表",
                source_url=pdf_url,
                download_url=pdf_url,
                verification="官方巨潮机构调研原件",
                fulltext_available=True,
                date_basis="巨潮官方披露日期",
                short_name=company.short_name,
            ))
            if len(ir_items) >= limit:
                break
        return ir_items, warnings

    def _industry_reports(self, client, company: Company, start: date, end: date,
                          ind_code: str, ind_name: str, limit: int,
                          deadline: float) -> tuple[list[Candidate], list[str]]:
        """Fetch Eastmoney sector/industry reports (qType=1) for the company's industry as supporting context."""
        if not ind_code:
            return [], []
        try:
            data = _query_json(
                client, "GET", REPORTS_URL,
                params={
                    "industryCode": ind_code, "pageSize": 50, "industry": "*",
                    "rating": "*", "ratingChange": "*", "beginTime": str(start), "endTime": str(end),
                    "pageNo": 1, "fields": "", "qType": 1,
                },
                headers=dict(_HEADERS, Referer="https://data.eastmoney.com/report/"),
                deadline=deadline,
            )
            rows = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), list) else []
        except (SourceLookupError, httpx.HTTPError, OSError) as exc:
            return [], [f"东方财富行业研报检索未完成（{type(exc).__name__}），个股研报清单已保留。"]
        scored: list[tuple[int, str, Candidate]] = []
        seen_ids: set[str] = set()
        short_clean = (company.short_name or "").strip()
        for row in rows:
            info_code = str(row.get("infoCode") or "").strip()
            title = str(row.get("title") or "").strip()
            org = str(row.get("orgSName") or row.get("orgName") or "").strip()
            pub_raw = str(row.get("publishDate") or "")[:10]
            if not info_code or not title or not org or info_code in seen_ids:
                continue
            try:
                published = date.fromisoformat(pub_raw)
            except ValueError:
                continue
            if not start <= published <= end:
                continue
            seen_ids.add(info_code)
            score = 0
            if short_clean and short_clean in title:
                score += 10
            if any(kw in title for kw in ("深度", "专题", "点评", "拐点", "景气", "复盘")):
                score += 3
            cand = Candidate(
                id=f"eastmoney-ind:{info_code}",
                company_id=company.id,
                company_name=company.name,
                code=company.code,
                exchange=company.exchange,
                kind="supporting",
                title=f"〔行业研报〕{title}",
                period=f"行业研报 · {ind_name}" if ind_name else "行业研报",
                published_at=str(published),
                institution=org,
                source_name="东方财富行业研报（补充参考）",
                source_url=f"https://data.eastmoney.com/report/zw_industry.jshtml?infocode={info_code}",
                verification="所属行业研报补充参考（非单公司点评）",
                fulltext_available=None,
                date_basis="平台标示的行业研报日期",
                short_name=company.short_name,
            )
            scored.append((score, str(published), cand))
        scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return [c for _, _, c in scored[:limit]], []

    def _filings(self, client, company, start, end, limit, *, include_announcements: bool = False,
                 include_ir_records: bool = False, by_year: bool = False,
                 resume_from: dict | None = None) -> DiscoveryResult:
        deadline = time.monotonic() + 45
        if not company.org_id:
            raw = _query_json(client, "POST", SEARCH_URL, data={"keyWord": company.code, "maxNum": 10},
                              headers=_HEADERS, deadline=deadline)
            if not isinstance(raw, list):
                raise SourceLookupError("巨潮公司机构标识查询格式变化")
            rows = [_parse_company(row) for row in raw]
            match = next((row for row in rows if row and row.code == company.code), None)
            if not match:
                raise SourceLookupError("该股票代码尚未匹配到巨潮公司机构标识")
            company = replace(company, org_id=match.org_id)
        categories = (
            f"{_FILING_CATEGORIES};{_EVENT_ANNOUNCEMENT_CATEGORIES}"
            if include_announcements else _FILING_CATEGORIES
        )
        slices = _year_slices(start, end) if by_year else [(start, end)]
        items: list[Candidate] = []
        if resume_from and isinstance(resume_from.get("collected"), list):
            items.extend(_candidate(row) for row in resume_from["collected"])
        start_slice = int(resume_from.get("slice_index", 0)) if resume_from else 0
        start_page_first = int(resume_from.get("next_page", 1)) if resume_from else 1
        warnings: list[str] = []
        resume_state: dict | None = None
        has_more_truncated = False

        for slice_index, (slice_start, slice_end) in enumerate(slices):
            if slice_index < start_slice:
                continue
            first_page = start_page_first if slice_index == start_slice else 1
            data: dict = {}
            page = first_page
            for page in range(first_page, 5):
                try:
                    data = _query_json(client, "POST", ANNOUNCEMENTS_URL, data={
                        "pageNum": page, "pageSize": 50, "column": "szse", "tabName": "fulltext",
                        "stock": f"{company.code},{company.org_id}", "searchkey": "", "secid": "", "plate": "",
                        "category": categories,
                        "trade": "", "seDate": f"{slice_start}~{slice_end}", "sortName": "time",
                        "sortType": "desc", "isHLtitle": "false"}, headers=_HEADERS, deadline=deadline)
                    if not isinstance(data, dict) or "announcements" not in data:
                        raise SourceLookupError("巨潮公告查询格式变化，未当作零结果")
                except (SourceLookupError, httpx.HTTPError, OSError) as exc:
                    if page == 1 and slice_index == 0 and not items:
                        raise
                    warnings.append(
                        f"巨潮 {slice_start}~{slice_end} 第 {page} 页未取到（{type(exc).__name__}），"
                        "已保留此前候选，可从断点续查。"
                    )
                    resume_state = {
                        "kind": "disclosure",
                        "slice_index": slice_index,
                        "next_page": page,
                        "collected": [asdict(item) for item in items],
                    }
                    break
                rows = data["announcements"]
                if rows is None and int(data.get("totalAnnouncement", 0)) == 0:
                    break
                if not isinstance(rows, list):
                    raise SourceLookupError("巨潮公告列表无法读取")
                for row in rows:
                    if not isinstance(row, dict):
                        raise SourceLookupError("巨潮公告条目格式变化")
                    source_code = str(row.get("secCode", ""))
                    # BSE migrated to 920xxx codes in 2025. Keep older filings only
                    # when the official issuer identifier AND short name still agree.
                    historical_bse_code = (company.exchange == "北交所" and company.code.startswith("920")
                                           and bool(re.fullmatch(r"[48]\d{5}", source_code))
                                           and _clean(row.get("secName")) == company.short_name
                                           and str(row.get("orgId")) == company.org_id)
                    if ((source_code != company.code and not historical_bse_code)
                            or str(row.get("orgId")) != company.org_id):
                        warnings.append("已排除与所选公司代码或机构标识不符的公告")
                        continue
                    published = _date(row.get("announcementTime"))
                    if not start <= published <= end:
                        continue
                    title = _clean(row.get("announcementTitle"))
                    identifier, adjunct = str(row.get("announcementId", "")), str(row.get("adjunctUrl", ""))
                    if not identifier or not title:
                        raise SourceLookupError("公告缺少可追溯的标题或编号")
                    if re.search(r"港股公告|H\s*股(?:公告|年报)|英文|English|\b(?:GDR|ADR)\b|"
                                 r"(?:境外|海外|美国|全球)存托|存托凭证.*(?:境外|海外)", title, re.I):
                        warnings.append("已排除港股、境外存托或英文披露，避免与目标 A 股财报混合口径")
                        continue
                    abstract = "摘要" in title
                    url = urljoin("https://static.cninfo.com.cn/", adjunct) if adjunct else ""
                    if url:
                        _safe_url(url)
                    period = _period(title)
                    is_periodic = period != "待原文确认"
                    source_label = "巨潮资讯（官方披露）" if is_periodic else "巨潮资讯（相关公告）"
                    items.append(Candidate(
                        f"cninfo:{identifier}", company.id, company.name, company.code, company.exchange,
                        "disclosure", title, period if is_periodic else "相关公告", str(published),
                        company.name, source_label,
                        f"https://www.cninfo.com.cn/new/disclosure/detail?stockCode={source_code}"
                        f"&announcementId={identifier}", url, verification=("仅摘要，不能替代完整财报" if abstract
                        else (f"官方目录历史代码 {source_code}、机构标识与简称匹配；原文待核验"
                              if historical_bse_code else "官方目录公司代码与机构标识匹配；原文待核验")),
                        fulltext_available=bool(url) and not abstract, date_basis="巨潮官方公告披露日期（北京时间）",
                        org_id=company.org_id, short_name=company.short_name, source_code=source_code))
                if len(items) >= limit or not data.get("hasMore"):
                    break
            if resume_state is not None:
                break
            if data.get("hasMore") and (page == 4 or len(items) >= limit):
                has_more_truncated = True
            if len(items) >= limit:
                break
        if len(items) > limit or has_more_truncated:
            warnings.append(f"候选最多展示 {limit} 份，请缩小日期范围查找其余资料")
        result_items = list(link_filing_versions(items[:limit]))
        if include_ir_records:
            ir_items, ir_warnings = self._ir_records(client, company, start, end, min(20, limit), deadline)
            result_items.extend(ir_items)
            warnings.extend(ir_warnings)
        return DiscoveryResult(
            result_items,
            list(dict.fromkeys(warnings)),
            resume_state=resume_state,
        )

    def _reports(self, client, company, start, end, limit, *,
                 include_industry_reports: bool = False,
                 resume_from: dict | None = None) -> DiscoveryResult:
        size = min(50, limit)
        params = {
            "industryCode": "*", "pageSize": size, "industry": "*", "rating": "*", "ratingChange": "*",
            "beginTime": str(start), "endTime": str(end), "pageNo": 1, "fields": "", "qType": 0,
            "code": company.code}
        deadline = time.monotonic() + 45
        warnings: list[str] = []
        items: dict[str, Candidate] = {}
        scope = {"company_id": company.id, "start": str(start), "end": str(end), "limit": limit}
        if resume_from and (resume_from.get("kind") != "report" or resume_from.get("scope") != scope):
            warnings.append("原检索断点与本次公司、日期或数量范围不符，已重新从首页检索。")
            resume_from = None
        if resume_from:
            for row in resume_from["collected"]:
                item = _candidate(row)
                if (item.company_id != company.id or item.code != company.code or item.kind != "report"
                        or not start <= _date(item.published_at) <= end):
                    raise SourceLookupError("断点包含范围外资料，请重新检索")
                items[item.id] = item
        start_page = int(resume_from.get("next_page", 1)) if resume_from else 1
        total = int(resume_from["total"]) if resume_from and resume_from.get("total") is not None else None
        resume_state: dict | None = None
        skipped = Counter(resume_from.get("skipped", {})) if resume_from else Counter()
        conflicts = set(resume_from.get("conflicts", [])) if resume_from else set()
        ind_code, ind_name = "", ""
        # Some responses cap the effective page size below the value we request.
        # Count distinct, eligible listings against the limit, not raw rows.
        last_page = int(resume_from.get("last_page", 1)) if resume_from else 1
        for page in range(start_page, _REPORT_PAGE_LIMIT + 1):
            try:
                data = _query_json(client, "GET", REPORTS_URL, params={**params, "pageNo": page},
                    headers=dict(_HEADERS, Referer="https://data.eastmoney.com/report/"), deadline=deadline)
                if (not isinstance(data, dict) or not isinstance(data.get("data"), list)
                        or not re.fullmatch(r"[0-9]{1,9}", str(data.get("hits", "")))):
                    raise SourceLookupError("东方财富研报接口格式变化，不能视为没有研报")
                hits = int(data["hits"])
            except (SourceLookupError, httpx.HTTPError, OSError) as exc:
                if page == 1 and not items:
                    raise
                warnings.append(f"东方财富第 {page} 页未取到（{type(exc).__name__}），此前候选已保留，可重试检索。")
                resume_state = {
                    "kind": "report",
                    "scope": scope,
                    "next_page": page,
                    "last_page": last_page,
                    "total": total,
                    "skipped": dict(skipped),
                    "conflicts": sorted(conflicts),
                    "collected": [asdict(item) for item in items.values()],
                }
                break
            if total is None:
                total = hits
            reported_pages = str(data.get("TotalPage", data.get("totalPage", "")))
            last_page = max(last_page, (hits + size - 1) // size)
            if re.fullmatch(r"[0-9]{1,9}", reported_pages):
                last_page = max(last_page, int(reported_pages))
            elif page == 1 and 0 < len(data["data"]) < min(hits, size):
                # Some gateways omit TotalPage and enforce a smaller request cap.
                actual_size = len(data["data"])
                last_page = max(last_page, (hits + actual_size - 1) // actual_size)
            if (hits != total or str(data.get("pageNo", page)) != str(page)
                    or len(data["data"]) != min(size, max(0, total - (page - 1) * size))):
                warnings.append(f"东方财富第 {page} 页的数量或页码与目录不一致，当前清单可能不完整。")
            for row in data["data"]:
                if not ind_code and isinstance(row, dict) and row.get("indvInduCode"):
                    ind_code = str(row.get("indvInduCode") or "").strip()
                    ind_name = str(row.get("indvInduName") or "").strip()
                try:
                    item = _report_entry(row, company, start, end)
                except SourceLookupError as exc:
                    skipped[str(exc)] += 1
                    continue
                if item.id in conflicts:
                    continue
                previous = items.get(item.id)
                if previous is None:
                    items[item.id] = item
                elif (previous.published_at, previous.institution, source_title_identity(previous.title)) != (
                        item.published_at, item.institution, source_title_identity(item.title)):
                    # The listing cannot establish which version is correct. Do not elect one silently.
                    conflicts.add(item.id)
                    del items[item.id]
                else:
                    skipped["重复编号"] += 1
            if page >= last_page or len(items) >= limit:
                break
        else:
            warnings.append(f"已达到单次查询 {_REPORT_PAGE_LIMIT} 页上限，请按日期分段检索。")
        if skipped:
            warnings.append("东方财富目录已跳过" + "、".join(f"{key} {n} 条" for key, n in skipped.items()) + "。")
        if conflicts:
            warnings.append(f"另有 {len(conflicts)} 个研报编号的机构、日期或标题冲突，已排除，请核对原件。")
        ordered = sorted(items.values(), key=lambda item: (item.published_at, item.id), reverse=True)
        if total is not None and total > limit and len(ordered) >= limit:
            warnings.append(f"东方财富目录列出 {total} 条，本次最多展示 {limit} 份候选，可缩小日期范围。")
        elif total is not None and len(ordered) < min(total, limit):
            warnings.append(f"东方财富目录列出 {total} 条，目前得到 {len(ordered)} 份独立候选，可重试或补充上传。")
        final_items = list(ordered[:limit])
        if include_industry_reports:
            if not ind_code:
                # Fallback wide lookup to discover the company's Eastmoney industryCode
                try:
                    probe = _query_json(
                        client, "GET", REPORTS_URL,
                        params={**params, "pageSize": 5, "pageNo": 1, "beginTime": "2020-01-01"},
                        headers=dict(_HEADERS, Referer="https://data.eastmoney.com/report/"),
                        deadline=deadline,
                    )
                    for prow in (probe.get("data") or []):
                        if isinstance(prow, dict) and prow.get("indvInduCode"):
                            ind_code = str(prow.get("indvInduCode") or "").strip()
                            ind_name = str(prow.get("indvInduName") or "").strip()
                            break
                except (SourceLookupError, httpx.HTTPError, OSError):
                    pass
            ind_items, ind_warnings = self._industry_reports(client, company, start, end, ind_code, ind_name, 15, deadline)
            final_items.extend(ind_items)
            warnings.extend(ind_warnings)
        return DiscoveryResult(final_items, list(dict.fromkeys(warnings)), resume_state=resume_state)


def candidate_from_url(company: Company | dict, url: str, *, kind: str, title: str,
                       published_at: date, institution: str = "") -> Candidate:
    """Accept a public source URL as a candidate; never mark it verified from user labels."""
    company, url = _company(company), _safe_url(url.strip())
    if kind not in {"disclosure", "report"}:
        raise ValueError("来源材料类型无效")
    host = urlsplit(url).hostname
    broker = _BROKERS.get(host, "")
    if kind == "report" and not broker and host not in {"data.eastmoney.com", "pdf.dfcfw.com"}:
        raise ValueError("该网址尚未登记为券商官方站或公开研报平台，请上传原件")
    return Candidate("url:" + hashlib.sha256(url.encode()).hexdigest()[:24], company.id, company.name,
                     company.code, company.exchange, kind, title.strip() or "待核验原文标题", _period(title),
                     str(published_at), institution.strip() or broker or company.name,
                     f"{broker}官网" if broker else str(host), url,
                     url if urlsplit(url).path.lower().endswith(".pdf") else "",
                     verification="用户提供的网址与元数据，原文待核验", fulltext_available=None,
                     date_basis="用户提供日期，原文待核验", org_id=company.org_id, short_name=company.short_name)


def _resolve_pdf(client: httpx.Client, candidate: Candidate, deadline: float,
                 cancelled: Callable[[], bool]) -> str:
    if candidate.fulltext_available is False:
        raise SourceLookupError("该候选仅有摘要，不能作为完整财报；请另选全文或上传原件")
    if candidate.download_url:
        return _safe_url(candidate.download_url)
    _checkpoint(deadline, cancelled)
    url = _safe_url(candidate.source_url)
    response = client.get(url, headers=_HEADERS, timeout=min(10, max(.1, deadline - time.monotonic())))
    response.raise_for_status()
    if response.is_redirect:
        raise SourceLookupError("来源详情页已重定向，请使用更新后的公开原文网址或上传")
    if len(response.content) > 8 * 1024 * 1024:
        raise SourceLookupError("来源详情页异常过大，已停止读取")
    links = re.findall(r'href\s*=\s*["\']([^"\']+\.pdf(?:\?[^"\']*)?)["\']', response.text, re.I)
    if not links:
        raise SourceLookupError("只找到摘要页，未找到可公开下载的 PDF 全文；请补充上传原件")
    urls = list(dict.fromkeys(_safe_url(urljoin(url, html.unescape(link))) for link in links))
    if len(urls) != 1:
        raise SourceLookupError("页面包含多个 PDF，无法确定所选研报全文，请提供直接原文链接")
    return urls[0]


def _cover_without_template_tags(page) -> str:
    """Remove only literal Word template tags before reconstructing cover text.

    Some broker PDFs print ``[Table_StockNameRptType]`` underneath the actual
    stock heading. Text extraction interleaves both layers and splits the company
    name and ticker. Detect the tag within its own font/line; never delete an
    entire font layer or turn unrelated body text into a company heading.
    """
    layers: dict[tuple, list] = {}
    for char in page.chars:
        layers.setdefault((char.get("fontname"), round(float(char["top"]))), []).append(char)
    excluded: set[int] = set()
    for chars in layers.values():
        chars.sort(key=lambda char: char["x0"])
        text = "".join(char["text"] for char in chars)
        spans = [(match.start(), match.end()) for match in re.finditer(r"\[Table_[A-Za-z0-9_]+\]", text)]
        offset = 0
        for char in chars:
            end = offset + len(char["text"])
            if any(offset < stop and end > start for start, stop in spans):
                excluded.add(id(char))
            offset = end
    if not excluded:
        return page.extract_text() or ""
    return pdfplumber.utils.extract_text([char for char in page.chars if id(char) not in excluded]) or ""


def _vertical_cover_publishers(page) -> list[dict]:
    """Recover complete native-glyph mastheads in the cover's outer margins.

    Upright CJK glyphs are often placed one below another rather than rotated.
    Full-width extraction then interleaves their publisher name with body text.
    Only a standalone, contiguous margin column ending in 证券研究报告 qualifies;
    never search for an institution substring in prose or source credits.
    """
    columns: list[list] = []
    for char in page.chars:
        if not char.get("text", "").strip():
            continue
        if not (char["x1"] <= page.width * .08 or char["x0"] >= page.width * .92):
            continue
        column = next((items for items in columns
                       if abs(char["x0"] - items[0]["x0"]) <= 2), None)
        if column is None:
            columns.append([char])
        else:
            column.append(char)
    result = []
    signature = re.compile(r"([\u4e00-\u9fff]{2,12}证券(?:股份有限公司|有限责任公司|有限公司)?)证券研究报告")
    for column in columns:
        runs: list[list] = []
        seen = set()
        for char in sorted(column, key=lambda value: (value["top"], value["x0"])):
            key = (char["text"], round(char["x0"], 1), round(char["top"], 1))
            if key in seen:
                continue  # Identically positioned duplicate text layers are one glyph.
            seen.add(key)
            if not runs:
                runs.append([char])
                continue
            previous = runs[-1][-1]
            height = max(char["bottom"] - char["top"], previous["bottom"] - previous["top"])
            step = char["top"] - previous["top"]
            if height > 0 and height * .65 <= step <= height * 1.65:
                runs[-1].append(char)
            else:
                runs.append([char])
        for run in runs:
            text = "".join(char["text"] for char in run)
            match = signature.fullmatch(text)
            if not match or any(len(char["text"]) != 1 for char in run):
                continue
            result.append({"publisher": match[1], "text": text, "page": 1,
                           "bbox": [round(min(char["x0"] for char in run), 3),
                                    round(min(char["top"] for char in run), 3),
                                    round(max(char["x1"] for char in run), 3),
                                    round(max(char["bottom"] for char in run), 3)],
                           "basis": "封面外侧连续原生字形竖排机构与证券研究报告完整署名"})
    return result


def _publisher_verification(texts: list[str], institution: str, *, cover_publishers=()) -> dict:
    """Prefer publisher signatures/declarations; a broker quotation is not ownership.

    Broker logos can be images. Consistent ``资料来源：...，某证券研究所``
    production credits remain usable when there is no conflicting publisher.
    """
    issuer = re.sub(r"\s+", "", re.sub(r"(股份有限公司|有限责任公司|有限公司)$", "", institution))
    lines = [re.sub(r"\s+", "", line) for text in texts for line in text.splitlines() if line.strip()]
    joined = "\n".join(lines)
    plain = "".join(lines)
    cover_headings = {re.sub(r"\s+", "", line) for line in texts[0].splitlines()[:8]} if texts else set()

    def canonical(value):
        return re.sub(r"(?:(?:股份有限公司|有限责任公司|有限公司|经济研究所|研究所|研究院|研究中心|研究部))+(?:整理)?$", "", value)

    def expected(value):
        name = canonical(value)
        # Directories sometimes omit only the legal broker suffix “证券”. This
        # alias is available solely after an explicit securities publisher has
        # been identified; no institution core characters are removed.
        return name == issuer or name.endswith("证券") and name[:-2] == issuer

    strong, credits = [item["publisher"] for item in cover_publishers], []
    for line in lines:
        # A standalone masthead is evidence; prose mentioning another firm's
        # prediction or source, analyst biographies and references are not.
        brand = re.fullmatch(r"([\u4e00-\u9fff]{2,12}证券(?:股份有限公司|有限责任公司|有限公司)?"
                             r"(?:研究所|研究院|研究中心|研究部)?|中金公司|申万宏源研究)"
                             r"(?:证券研究报告|公司研究|公司点评|研究报告)?", line)
        # Two-column covers are often read as one line: a left-column section
        # label, then the right-column masthead. Only these fixed labels may
        # precede it, so narrative text naming another broker never qualifies.
        # Without this split the masthead pattern above would read the label as
        # part of the broker name and report a false publisher conflict.
        column = re.fullmatch(r"(?:投资要点|核心观点|报告要点|主要观点|投资建议|事件|事项|要点)"
                              r"([一-鿿]{2,12}证券(?:股份有限公司|有限责任公司|有限公司)?"
                              r"(?:研究所|研究院|研究中心|研究部))", line)
        if column and line in cover_headings:
            strong.append(column[1])
        elif brand and line in cover_headings:
            strong.append(brand[1])
        # Standard legal disclaimer naming the issuing broker as “本公司”.
        disclaimer = re.fullmatch(r"([一-鿿]{2,12}证券(?:股份有限公司|有限责任公司|有限公司))"
                                  r"[（(]以下简称[“\"]?本公司[”\"]?[）)].*", line)
        if disclaimer:
            strong.append(disclaimer[1])
        if re.match(r"^(?:资料来源|数据来源|图表来源|来源)[:：]", line):
            final_credit = re.split(r"[，,、：:;；]", line)[-1]
            if re.fullmatch(r"[\u4e00-\u9fff]{2,12}证券(?:经济研究所|研究所|研究院|研究中心|研究部)(?:整理)?", final_credit):
                credits.append(final_credit)
    publisher_name = (r"([\u4e00-\u9fff]{2,12}证券(?:股份有限公司|有限责任公司|有限公司)?|"
                      r"中金公司|申万宏源研究)")
    strong.extend(re.findall(r"本报告由" + publisher_name + r"(?:在|向|提供|发布|出具|编制|制作)", plain))
    strong.extend(re.findall(r"本(?:研究)?报告版权归[“\"]?" + publisher_name + r"[”\"]?", plain))
    # A legal preparation footer is a publisher declaration even when the
    # cover's short brand omits “证券”. Keep this new form line-anchored so a
    # quoted third-party declaration does not establish report ownership.
    strong.extend(re.findall(r"^本(?:研究)?报告由" + publisher_name
                             + r"分析师(?:编制|制作|出具|发布)", joined, re.M))
    for label in ("发布机构", "出品机构", "版权归属"):
        strong.extend(re.findall(label + r"[:：]([^\n，。；;]{2,40})", joined))
    # English broker cover labels need not be Chinese standalone mastheads.
    # Keep them limited to cover headings with no quotation/source vocabulary.
    if issuer.isascii() and issuer:
        for line in texts[0].splitlines()[:8] if texts else []:
            if issuer in re.sub(r"\s+", "", line) and not re.search(r"来源|引用|摘自|预测来源|\b(?:source|cited|quoted)\b", line, re.I):
                strong.append(issuer)
                break
    if strong:
        matched = all(expected(value) for value in strong)
        return {"matched": matched, "basis": "封面发布机构署名或报告归属声明" if matched else
                "原文发布机构署名与目录机构不一致或出现多个发布机构"}
    if credits and all(expected(value) for value in credits):
        return {"matched": True, "basis": "报告内研究所制表来源署名一致；未发现冲突发布机构"}
    return {"matched": False, "basis": "缺少可归属于所选机构的发布署名，普通引用不能作为发布依据"}


_MARKET_DATA_CUE = re.compile(
    r"市场数据|行情数据?|收盘价?|基础数据|数据日期|交易日期|股价日期|价格日期|基准日|股价基准|估值日期|"
    r"相关研[究报]|历史研[究报]|截至|期末|期初|资产负债表|as\s+of",
    re.I,
)
_EXPLICIT_REPORT_DATE_LABEL = re.compile(r"^(?:报告日期|发布日期|发布时间|出刊日期|研究日期)\s*[:：]?\s*")
_INLINE_EXPLICIT_REPORT_DATE = re.compile(
    r"(?:报告日期|发布日期|发布时间|出刊日期|研究日期)\s*[:：]?\s*" + _DATE.pattern
)


def _normalize_ocr_cover_text(text: str) -> str:
    """Collapse inter-character CJK/punctuation spaces emitted by OCR while preserving lines."""
    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Normalize fullwidth decimal dot inside tickers like "000988 ． SZ"
        line = line.replace("．", ".")
        # Remove spaces between CJK characters, digits, and brackets/dots
        line = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", line)
        line = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\d（(])", "", line)
        line = re.sub(r"(?<=[\d）)])\s+(?=[\u4e00-\u9fff])", "", line)
        line = re.sub(r"(?<=[（(])\s+|\s+(?=[）)])", "", line)
        line = re.sub(r"(?<=\d)\s*\.\s*(?=[A-Za-z]{2}\b)", ".", line)
        line = re.sub(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", r"\1年\2月\3日", line)
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def _ocr_cover_banner(path: Path) -> str:
    """Run bounded local OCR on the top 34% cover banner of page 1 when native text lacks code/date.

    Uses Windows built-in WinRT OcrEngine on Windows (zero extra dependencies, offline),
    or optional rapidocr/pytesseract when installed. Always degrades safely to ``""``.
    """
    try:
        import pypdfium2 as pdfium
    except Exception:
        return ""

    with tempfile.TemporaryDirectory(prefix="cover-ocr-") as tmp_dir:
        png_path = Path(tmp_dir) / "cover_banner.png"
        pdf = pdfium.PdfDocument(str(path))
        try:
            if len(pdf) == 0:
                return ""
            page = pdf[0]
            try:
                bitmap = page.render(scale=2.5)
                try:
                    img = bitmap.to_pil()
                finally:
                    bitmap.close()
            finally:
                page.close()
        finally:
            pdf.close()

        width, height = img.size
        crop = img.crop((0, 0, width, max(1, int(height * 0.34))))
        crop.save(png_path, format="PNG")

        if os.name == "nt":
            ps_script = (
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
                "$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]; "
                "$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]; "
                "$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]; "
                "$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | "
                "Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 "
                "-and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
                "function Await($op, $t) { $tk = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $tk.Wait(); $tk.Result }; "
                "$f = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:COVER_OCR_PNG)) ([Windows.Storage.StorageFile]); "
                "$s = Await ($f.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream]); "
                "try { "
                "$d = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder]); "
                "$b = Await ($d.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap]); "
                "$e = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages(); "
                "if ($e) { $r = Await ($e.RecognizeAsync($b)) ([Windows.Media.Ocr.OcrResult]); "
                "foreach ($l in $r.Lines) { Write-Output $l.Text } } "
                "} finally { $s.Dispose() }"
            )
            try:
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                    env={**os.environ, "COVER_OCR_PNG": str(png_path)},
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=12,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    return _normalize_ocr_cover_text(proc.stdout)
            except Exception:
                pass

        # Optional cross-platform fallback if rapidocr_onnxruntime or pytesseract is installed
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]

            res, _ = RapidOCR()(str(png_path))
            if res:
                return _normalize_ocr_cover_text("\n".join(str(item[1]) for item in res if len(item) >= 2))
        except Exception:
            pass
        try:
            import pytesseract  # type: ignore[import-not-found]

            txt = pytesseract.image_to_string(crop, lang="chi_sim+eng")
            if txt.strip():
                return _normalize_ocr_cover_text(txt)
        except Exception:
            pass
    return ""


def _isolated_cover_dates(page):
    """Read native isolated sidebar dates when full-width text interleaves columns.

    This is a bounded fallback, not a scan for every date in the report. Prior
    market-data, financial-period and related-research labels in that column
    disqualify a date; multiple remaining dates still require confirmation.
    """
    words = page.extract_words()
    result = []
    for word in words:
        if (word["top"] > page.height * .40 or word["x0"] < page.width * .50
                or not _DATE.fullmatch(word["text"].strip())):
            continue
        neighbors = [other for other in words if other is not word and abs(other["top"] - word["top"]) <= 3
                     and other["x1"] >= word["x0"] - 10 and other["x0"] <= word["x1"] + 10]
        if neighbors:
            continue  # An embedded body date is not an isolated publication field.
        context = [char for char in page.chars if word["top"] - 48 <= char["top"] <= word["bottom"]
                   and char["x1"] >= word["x0"] - 20 and char["x0"] <= word["x1"] + 20]
        preceding = pdfplumber.utils.extract_text(context) or ""
        metadata = [char for char in page.chars if word["top"] - 120 <= char["top"] < word["top"] - 3
                    and char["x1"] >= word["x0"] - 4 and char["x0"] <= word["x1"] + 20]
        metadata_text = pdfplumber.utils.extract_text(metadata) or ""
        lines = [line.strip() for line in metadata_text.splitlines() if line.strip()]
        contact = lines[-1] if lines else ""
        if (not _MARKET_DATA_CUE.search(preceding)
                and re.search(r"分析师|研究员", metadata_text)
                and re.search(r"@|\+?\(?\d[\d ()（）+-]{6,}\d", contact)):
            result.append((word["top"], word["text"].strip()))
    return result


def _parse_dates_unique(texts: list[str]) -> list[date]:
    found: list[date] = []
    for match in _DATE.finditer("\n".join(texts)):
        try:
            value = date(*(int(part) for part in match.groups()))
            if value not in found:
                found.append(value)
        except ValueError:
            continue
    return found


def _verify_pdf(path: Path, candidate: Candidate) -> dict:
    has_cover_images = False
    with pdfplumber.open(path) as pdf:
        if len(pdf.pages) > MAX_PDF_PAGES:
            raise SourceLookupError(f"原文共 {len(pdf.pages)} 页，超过 {MAX_PDF_PAGES} 页上限；没有截取前部代替全文")
        has_cover_images = bool(pdf.pages and getattr(pdf.pages[0], "images", None))
        first_texts = [(_cover_without_template_tags(page) if index == 0 else page.extract_text() or "")
                       for index, page in enumerate(pdf.pages[:3])]
        # Back-page legal disclaimer text (used ONLY for explicit publisher copyright check, never company/ticker)
        back_page_text = (pdf.pages[-1].extract_text() or "") if len(pdf.pages) > 3 and candidate.kind == "report" else ""
        cover_publishers = _vertical_cover_publishers(pdf.pages[0]) if pdf.pages and candidate.kind == "report" else []
        header = "\n".join(first_texts)
        cover = first_texts[0] if first_texts else ""

        # Header dates may be drawn twice with different font layers. Preserve both
        # printed values instead of reading dates from the related-research list.
        # Distinguish explicit report dates from market-data/closing-price dates.
        market_date_texts: list[str] = []

        def publication_lines(text: str) -> tuple[list[str], list[str]]:
            explicit_out: list[str] = []
            general_out: list[str] = []
            previous = ""
            for line in text.splitlines()[:18]:
                cleaned = line.strip()
                if not cleaned:
                    continue
                # Record market-data dates separately so dual-date covers stay transparent
                market_hit = _MARKET_DATA_CUE.search(cleaned)
                if market_hit:
                    tail = cleaned[market_hit.start():]
                    if _DATE.search(tail):
                        market_date_texts.append(tail)
                    # Check if an explicit report-date label appears BEFORE the market-data cue on the same line
                    prefix_before_market = cleaned[:market_hit.start()].strip()
                    inline_rep = _INLINE_EXPLICIT_REPORT_DATE.search(prefix_before_market)
                    if inline_rep:
                        explicit_out.append(inline_rep.group(0))
                    else:
                        leading_date = _DATE.match(prefix_before_market)
                        if leading_date and not _MARKET_DATA_CUE.search(previous):
                            general_out.append(leading_date.group(0))
                    previous = cleaned
                    continue

                labelled = _EXPLICIT_REPORT_DATE_LABEL.match(cleaned)
                inline_labelled = _INLINE_EXPLICIT_REPORT_DATE.search(cleaned) if not labelled else None
                dated_prefix = _DATE.match(cleaned, labelled.end() if labelled else 0)
                suffix = cleaned[dated_prefix.end():].strip() if dated_prefix else ""
                category_suffix = bool(re.fullmatch(
                    r"[\s/／|｜·—-]*(?:(?:证券研究报告|公司研究|公司快报|公司报告|公司点评|公司深度|"
                    r"首次覆盖|动态点评|研究报告|行业研究|行业报告|事件点评|投资研究|"
                    # A cover date line may end with the rating action, e.g. "2026年11月02日（维持）".
                    r"[（(](?:维持|首次|首次覆盖|上调|下调|调高|调低)(?:评级)?[）)])[\s/／|｜·—-]*)+", suffix))
                negative_context = bool(_MARKET_DATA_CUE.search(previous))
                if negative_context and _DATE.fullmatch(cleaned):
                    market_date_texts.append(cleaned)
                elif labelled and dated_prefix:
                    explicit_out.append(dated_prefix.group(0))
                elif inline_labelled:
                    explicit_out.append(inline_labelled.group(0))
                elif "证券研究报告" in cleaned and _DATE.search(cleaned):
                    explicit_out.append(cleaned)
                elif dated_prefix and category_suffix and not negative_context:
                    explicit_out.append(dated_prefix.group(0))
                elif _DATE.fullmatch(cleaned) and not negative_context:
                    general_out.append(cleaned)
                previous = cleaned
            return explicit_out, general_out

        explicit_date_texts, general_date_texts = publication_lines(cover)
        date_texts = [*explicit_date_texts, *general_date_texts]
        layers: dict[tuple, list] = {}
        for char in pdf.pages[0].chars if pdf.pages else []:
            if char.get("top", 1e6) <= pdf.pages[0].height * .30:
                key = (char.get("fontname"), round(float(char["top"])))
                layers.setdefault(key, []).append(char)
        positioned_dates = []
        for (_font, top), chars in layers.items():
            line_band = "".join(char["text"] for char in sorted(
                (char for char in pdf.pages[0].chars if abs(float(char["top"]) - top) <= 3),
                key=lambda char: char["x0"]))
            if _MARKET_DATA_CUE.search(line_band) and not _INLINE_EXPLICIT_REPORT_DATE.search(line_band):
                continue
            exp_found, gen_found = publication_lines(
                "".join(char["text"] for char in sorted(chars, key=lambda char: char["x0"]))
            )
            positioned_dates.extend((top, text) for text in (*exp_found, *gen_found))
        if positioned_dates:
            first_date_top = min(top for top, _text in positioned_dates)
            top_band_texts = [text for top, text in positioned_dates if abs(top - first_date_top) <= 3]
            date_texts.extend(top_band_texts)
            if len(_parse_dates_unique(top_band_texts)) > 1:
                # Overlapping different dates at the exact same header y-band always remain a conflict
                explicit_date_texts.extend(top_band_texts)
        if not date_texts and pdf.pages and candidate.kind == "report":
            isolated = [text for _top, text in _isolated_cover_dates(pdf.pages[0])]
            date_texts.extend(isolated)
            general_date_texts.extend(isolated)

    identity_text = cover[:700] if candidate.kind == "report" else cover
    cover_normalized = re.sub(r"\s+", "", identity_text)
    names = [candidate.short_name, candidate.company_name]
    name_match = any(name and re.sub(r"\s+", "", name) in cover_normalized for name in names)
    code_match = bool(re.search(rf"(?<!\d){re.escape(candidate.code)}(?!\d)", identity_text))

    # Bounded image-cover OCR fallback for reports whose ticker/date is rendered inside a banner image
    cover_ocr_used = False
    cover_ocr_text = ""
    if candidate.kind == "report" and has_cover_images and (not code_match or not date_texts):
        cover_ocr_text = _ocr_cover_banner(path)
        if cover_ocr_text:
            cover_ocr_used = True
            identity_text = cover_ocr_text + "\n" + identity_text
            cover_normalized = re.sub(r"\s+", "", identity_text)
            name_match = name_match or any(name and re.sub(r"\s+", "", name) in cover_normalized for name in names)
            code_match = code_match or bool(re.search(rf"(?<!\d){re.escape(candidate.code)}(?!\d)", identity_text))
            if not date_texts:
                ocr_exp, ocr_gen = publication_lines(cover_ocr_text)
                explicit_date_texts.extend(ocr_exp)
                general_date_texts.extend(ocr_gen)
                date_texts.extend((*ocr_exp, *ocr_gen))

    if candidate.kind == "report":
        # A/H listings can share the issuer name. A mismatching ticker attached
        # to that name is stronger evidence than a later peer/related-stock mention.
        for name in filter(None, names):
            prefix = re.escape(re.sub(r"\s+", "", name))
            headings = [re.search(prefix + pattern, cover_normalized, re.I) for pattern in (
                r"[（(]([^()（）]{1,80})[）)]",
                r"[:：·—-]*((?:\d{5,6}(?:\.(?:HK|SH|SZ|BJ))?)(?!\d))")]
            heading = min((match for match in headings if match), key=lambda match: match.start(), default=None)
            if heading:
                tickers = re.findall(r"(?<!\d)\d{5,6}(?!\d)", heading.group(1))
                if tickers and candidate.code not in tickers:
                    raise SourceLookupError("下载原文首页公司标题标示其他证券代码，不能将同名港股或其他证券当作目标 A 股研报")
        if not code_match:
            raise SourceLookupError("下载原文首页未能确认目标 A 股股票代码；同名公司或仅有港股代码的研报不能自动匹配")
    is_industry_supporting = candidate.kind == "supporting" and str(candidate.id).startswith("eastmoney-ind:")
    if not name_match and not code_match and not is_industry_supporting:
        raise SourceLookupError("下载原文首页未核实目标公司名称或股票代码（可能为扫描件或错配文件），请补充核验")
    publisher_texts = [cover_ocr_text + "\n" + first_texts[0], *first_texts[1:]] if (cover_ocr_used and first_texts) else list(first_texts)
    publisher = (_publisher_verification(publisher_texts, candidate.institution, cover_publishers=cover_publishers)
                 if candidate.kind == "report" else
                 {"matched": True, "basis": "所属行业研报补充参考"} if is_industry_supporting else
                 {"matched": name_match or code_match, "basis": "财报或机构调研首页公司名称或股票代码匹配"})
    if candidate.kind == "report" and not publisher["matched"] and back_page_text:
        fallback_pub = _publisher_verification([*publisher_texts, back_page_text], candidate.institution, cover_publishers=cover_publishers)
        if fallback_pub["matched"]:
            publisher = fallback_pub
    institution_match = publisher["matched"]
    if candidate.kind == "report" and not institution_match:
        raise SourceLookupError("原文前 3 页未能核实所选券商，不能按转载平台标签认定发布机构，请核对原件")

    explicit_dates = _parse_dates_unique(explicit_date_texts)
    all_dates = _parse_dates_unique(date_texts)
    market_dates = _parse_dates_unique(market_date_texts)
    # When cover has one unambiguous explicitly labelled report date, do not let secondary
    # unlabelled/market-data dates trigger a false date conflict (keep market_data_dates separately).
    if len(explicit_dates) == 1:
        dates = explicit_dates
    else:
        dates = all_dates
    market_dates = [d for d in market_dates if d not in dates]

    proposed = _date(candidate.published_at)
    # For research the printed report date and platform date are independently recorded.
    # A filing's board-signoff date need not equal the official disclosure timestamp.
    date_match = proposed in dates
    conflict = candidate.kind == "report" and len(dates) != 1
    warnings = []
    if cover_ocr_used:
        warnings.append("封面顶部图像经本地 OCR 补充识别（已核对公司代码与报告日期）")
    if candidate.kind == "report" and not institution_match:
        warnings.append("原文前 3 页未自动确认券商名称，机构仍待核验")
    if candidate.kind == "report" and conflict:
        warnings.append("原文页眉出现多个日期，需要核验覆盖文字层" if len(dates) > 1 else
                        ("原文日期与平台日期不一致" if dates else "原文日期未能自动定位，日期待核验"))
    elif candidate.kind == "report" and not date_match:
        warnings.append(f"平台日期 {proposed} 与原文日期 {dates[0]} 不一致；采用原文明确标示日期")
    if market_dates and len(dates) == 1:
        warnings.append(f"封面另含市场数据基准日 {'、'.join(str(d) for d in market_dates)}，已与报告日期 {dates[0]} 区分")
    if not header.strip() and not cover_ocr_text.strip():
        warnings.append("扫描页尚无可检索文本；本次不执行 OCR")
    return {"company_matched": name_match or code_match, "code_matched": code_match,
            "institution_matched": institution_match, "date_matched": date_match,
            "institution_basis": publisher["basis"],
            "printed_dates": [str(value) for value in dates], "date_conflict": conflict,
            "effective_published_at": str(dates[0]) if candidate.kind == "report" and len(dates) == 1 else str(proposed),
            "platform_date_differs": candidate.kind == "report" and bool(dates) and not date_match,
            "checked_pages": min(3, len(first_texts)), "warnings": warnings,
            **({"market_data_dates": [str(d) for d in market_dates]} if market_dates else {}),
            **({"cover_ocr_used": True, "cover_ocr_basis": "封面顶部图像本地OCR补充核验"} if cover_ocr_used else {}),
            **({"institution_witnesses": cover_publishers} if cover_publishers else {}),
            "scope": "仅校验来源元数据，不代表全文内容和图表已核实"}


def verify_local_material(candidate: Candidate | dict, path: Path, *, expected_sha256: str) -> DownloadedMaterial:
    """Check a pinned local original with the same identity rules as online intake.

    The printed report date is distinct from the platform listing date. A
    conflicting date remains flagged; content quality and human review stay open.
    This function never downloads, writes files, or marks a viewpoint verified.
    """
    candidate, path = _candidate(candidate), Path(path)
    if not re.fullmatch(r"[a-f0-9]{64}", expected_sha256):
        raise SourceLookupError("本地原件需要有效的 SHA-256 指纹")
    if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
        raise SourceLookupError("本地原件不存在或超过文件大小限制")
    if hash_file(path) != expected_sha256:
        raise SourceLookupError("本地原件与记录的 SHA-256 指纹不一致")
    verification = _verify_pdf(path, candidate)
    note = candidate.date_basis + "；" + "；".join(verification["warnings"])
    meta_kind = (
        ("report" if candidate.id.startswith("eastmoney-ind:") else "disclosure")
        if candidate.kind == "supporting"
        else candidate.kind
    )
    metadata = DocumentMeta(company=candidate.short_name or candidate.company_name,
                            institution=candidate.institution, title=candidate.title, kind=meta_kind,
                            published_at=_date(verification["effective_published_at"]), source_url=candidate.source_url,
                            date_conflict=verification["date_conflict"], date_note=note.rstrip("；"))
    return DownloadedMaterial(path, metadata, {
        "sha256": expected_sha256, "candidate": asdict(candidate), "verification": verification,
        "original_source_url": candidate.source_url, "date_basis": candidate.date_basis,
    })


def download_candidate(candidate: Candidate | dict, output_dir: Path, *, client: httpx.Client | None = None,
                       deadline: float | None = None, cancelled: Callable[[], bool] | None = None,
                       cache_dir: Path | None = None) -> DownloadedMaterial:
    candidate, output_dir = _candidate(candidate), Path(output_dir)
    deadline, cancelled = deadline or time.monotonic() + 180, cancelled or (lambda: False)
    _checkpoint(deadline, cancelled)
    version = _source_version(candidate)
    key = hashlib.sha256(json.dumps(version, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    path, record_path = output_dir / f"source-{key}.pdf", output_dir / f"source-{key}.json"
    record = _read(record_path)
    if not record:
        # Old caches remain usable only for the exact same version claim.
        # Changed claims use separate paths and preserve originals pinned by an
        # earlier failed task or date confirmation.
        legacy_key = hashlib.sha256(candidate.id.encode()).hexdigest()[:32]
        legacy_path, legacy_record_path = output_dir / f"source-{legacy_key}.pdf", output_dir / f"source-{legacy_key}.json"
        legacy_record = _read(legacy_record_path)
        if legacy_record and _source_version(legacy_record.get("candidate", {})) == version:
            path, record_path, record = legacy_path, legacy_record_path, legacy_record
    cached = (_source_version(record.get("candidate", {})) == version
              and path.is_file() and path.stat().st_size <= MAX_FILE_BYTES
              and record.get("sha256") == hash_file(path, cancelled=cancelled))
    if not cached:
        try:
            with _client_context(client) as live:
                url = _resolve_pdf(live, candidate, deadline, cancelled)
                record = stream_pdf(live, url, path, deadline, cancelled, url_validator=_safe_url,
                                    max_bytes=MAX_FILE_BYTES)
        except SourceFetchError:
            raise
        except (httpx.HTTPError, OSError, ValueError) as exc:
            raise SourceLookupError(f"原文下载失败：{exc}") from exc
    _checkpoint(deadline, cancelled)
    try:
        material = verify_local_material(candidate, path, expected_sha256=record["sha256"])
    except Exception as exc:
        # Persist the original and failed verification for inspection; never ingest it as verified.
        _write(record_path, dict(record, candidate=asdict(candidate), verification_error=str(exc)))
        raise SourceLookupError(f"原件已保存，来源核验未通过：{exc}") from exc
    record.update(material.provenance, status="cached" if cached else "downloaded")
    _write(record_path, record)
    if cache_dir:
        index_path = Path(cache_dir) / "download-index.json"
        index = _read(index_path)
        index[candidate.id] = {"sha256": record["sha256"], "path": str(path), "source_url": candidate.source_url}
        _write(index_path, index)
    return DownloadedMaterial(path, material.metadata, record)
