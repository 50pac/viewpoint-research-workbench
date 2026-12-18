"""Durable, bounded online acquisition followed by the existing analysis workflow.

Every request owns its selection and progress. Saved originals and parser jobs
are reused after an explicit retry; no local company is substituted on failure.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx

from .company_sources import (
    Candidate,
    Company,
    MaterialDiscovery,
    download_candidate,
    source_title_identity,
    verify_local_material,
)
from .domain import DocumentMeta
from .limits import MAX_BATCH_BYTES, MAX_FILE_BYTES, hash_file, validate_file_size
from .material_selection import (
    FINANCIAL_COMPARISON_TYPES,
    MAX_RANGE_FINANCIAL,
    RESEARCH_SELECTION_TYPES,
    compatible_financial_period,
    financial_candidates,
    recommend_materials,
    research_candidates,
)
from .provider import normalize_model_options

ACTIVE = {"queued", "running"}
MODES = {"financial", "research", "comprehensive"}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _mapping(value):
    return asdict(value) if is_dataclass(value) else dict(value)


def _expected_meta_kind(candidate: Candidate) -> str:
    """Map candidate kind to the underlying DocumentMeta literal ('disclosure' or 'report')."""
    if candidate.kind == "supporting":
        return "report" if candidate.id.startswith("eastmoney-ind:") else "disclosure"
    return candidate.kind


def _confirmed_publication(spec, candidate, printed_date):
    """A confirmed authorship date never advances proven source availability.

    Only a structured confirmation is considered; submit separately rechecks it
    against the frozen parent and original PDF before accepting a new request.
    """
    confirmations = spec.get("date_confirmation")
    if candidate.kind == "report" and isinstance(confirmations, list):
        for row in confirmations:
            if (isinstance(row, dict) and row.get("candidate_id") == candidate.id
                    and row.get("verified_date") == str(printed_date)):
                try:
                    return max(printed_date, date.fromisoformat(row["listing_date"]))
                except (ValueError, TypeError, KeyError):
                    break
    return printed_date


def _normalize(supplied):
    spec = copy.deepcopy(supplied)
    request = str(spec.get("request_id", "")).strip()
    if not request or len(request) > 128:
        raise ValueError("请为本次联网分析提供有效请求编号")
    if spec.get("mode") not in MODES:
        raise ValueError("请选择财报分析、研报分析或综合分析")
    company = _mapping(spec.get("company") or {})
    company = {key: str(company.get(key, "")).strip()
               for key in ("name", "short_name", "code", "exchange", "org_id", "source_url")}
    if not company["name"] or not re.fullmatch(r"\d{6}", company["code"]) or not company["exchange"]:
        raise ValueError("请先通过官方公司目录选定公司、六位股票代码和交易所")
    company["short_name"] = company["short_name"] or company["name"]
    end = min(date.fromisoformat(str(spec.get("material_end") or spec.get("end_date") or date.today())),
              date.fromisoformat(str(spec.get("cutoff") or date.today())), date.today())
    cutoff = date.fromisoformat(str(spec.get("cutoff") or date.today()))
    if spec.get("material_end") and date.fromisoformat(str(spec["material_end"])) > min(cutoff, date.today()):
        raise ValueError("材料公开日期结束日不能晚于本次分析截止日或今天")
    starts = {}
    for key, days in (("financial_start", 1096), ("report_start", 365)):
        start = date.fromisoformat(str(spec.get("material_start") or spec.get(key) or end - timedelta(days=days)))
        if start > end:
            raise ValueError("资料检索开始日期晚于截止日期")
        starts[key] = str(start)
    comparison = spec.get("financial_comparison_type", "auto")
    financial_count = int(spec.get("financial_count", MAX_RANGE_FINANCIAL if comparison == "range_analysis" else 2))
    report_count = int(spec.get("report_count", 2))
    research_selection = spec.get("research_selection", "latest_nearby")
    if comparison not in FINANCIAL_COMPARISON_TYPES:
        raise ValueError("请选择有效的财报比较类型")
    if research_selection not in RESEARCH_SELECTION_TYPES:
        raise ValueError("请选择有效的研报选材方式")
    financial_only_synthesis = spec["mode"] == "comprehensive" and comparison == "annual_interim"
    financial_maximum = MAX_RANGE_FINANCIAL if comparison == "range_analysis" else 2
    explicit = None
    if "selected_candidates" in spec:
        manifest = spec["selected_candidates"]
        if not isinstance(manifest, dict) or set(manifest) - {"disclosure", "report", "supporting"}:
            raise ValueError("请提交用户勾选的财报、研报与参考资料清单")
        explicit, candidate_ids = {"disclosure": [], "report": []}, set()
        kinds_to_check = ("disclosure", "report", "supporting") if "supporting" in manifest else ("disclosure", "report")
        for kind in kinds_to_check:
            chosen = manifest.get(kind, [])
            max_allowed = financial_maximum if kind == "disclosure" else (12 if kind == "supporting" else 6)
            if not isinstance(chosen, list) or len(chosen) > max_allowed:
                raise ValueError("勾选资料须为有界列表，财报最多14份、研报最多6份、参考资料最多12份")
            if kind == "supporting" and chosen:
                explicit["supporting"] = []
            for raw in chosen:
                try:
                    candidate = Candidate(**_mapping(raw))
                    if any(not isinstance(getattr(candidate, key), str) for key in
                           ("id", "company_id", "company_name", "code", "exchange", "kind", "title",
                            "period", "published_at", "institution", "source_url")):
                        raise ValueError("候选资料文字字段无效")
                    published = date.fromisoformat(candidate.published_at)
                    eligible_date = _confirmed_publication(spec, candidate, published)
                except (ValueError, TypeError, KeyError) as error:
                    raise ValueError("勾选候选资料字段或公开日期无效，请重新搜索确认") from error
                start = date.fromisoformat(starts["financial_start" if kind == "disclosure" else "report_start"])
                period = _filing_period(candidate) if kind == "disclosure" else None
                if (not isinstance(candidate.id, str) or not candidate.id.strip() or candidate.id in candidate_ids
                        or candidate.company_id != f'{company["exchange"]}:{company["code"]}'
                        or candidate.code != company["code"] or candidate.exchange != company["exchange"]
                        or candidate.source_code and candidate.source_code != company["code"]
                        or candidate.company_name not in {company["name"], company["short_name"]}
                        or candidate.kind != kind or not start <= eligible_date <= end
                        or candidate.fulltext_available is False or not candidate.source_url
                        or not isinstance(candidate.institution, str) or not candidate.institution.strip()
                        or kind == "disclosure" and not period):
                    raise ValueError("勾选资料存在重复编号、公司、期间、日期或全文状态不符，请重新搜索确认")
                if period:
                    from .temporal_material_plan import period_end
                    if period_end(period) > published:
                        raise ValueError("勾选财报公开日期早于报告期结束日")
                candidate_ids.add(candidate.id)
                for field in ("first_announced_at", "corrected_at"):
                    value = getattr(candidate, field)
                    if value and (not isinstance(value, str) or date.fromisoformat(value) > end):
                        raise ValueError("勾选候选资料的版本日期无效，请重新搜索确认")
                explicit[kind].append(asdict(candidate))
        local = {}
        for key in ("financial_document_ids", "report_document_ids", "supporting_document_ids"):
            identifiers = spec.get(key, [])
            if (not isinstance(identifiers, list) or any(not isinstance(value, str) or not value.strip() for value in identifiers)
                    or len(identifiers) != len(set(identifiers))):
                raise ValueError("本地选材编号须为不重复的有效列表")
            local[key] = list(identifiers)
        all_local = sum(local.values(), [])
        if len(all_local) != len(set(all_local)) or len(local["supporting_document_ids"]) > 12:
            raise ValueError("本地材料不能重复选择，辅助资料最多12份")
        financial_count = len(explicit["disclosure"]) + len(local["financial_document_ids"])
        report_count = len(explicit["report"]) + len(local["report_document_ids"])
        if (financial_count > financial_maximum or report_count > 6
                or spec["mode"] == "financial" and (not financial_count or report_count)
                or spec["mode"] == "research" and (financial_count or not report_count)
                or spec["mode"] == "comprehensive" and (not financial_count or not report_count)):
            raise ValueError(f"请按分析模式勾选资料；线上与本地合计财报最多{financial_maximum}份、研报最多6份")
    else:
        if not 1 <= financial_count <= financial_maximum or not (0 if financial_only_synthesis else 1) <= report_count <= 6:
            raise ValueError(f"财报请选择一至{financial_maximum}份，研报最多选六份")
        if comparison == "annual_interim" and (spec["mode"] != "comprehensive" or financial_count != 2):
            raise ValueError("年度与季报经营研判请使用综合分析，并计划选取两份财报")
    normalized = {"request_id": request, "mode": spec["mode"], "company": company,
            "cutoff": str(cutoff), "end_date": str(end), **starts,
            "financial_count": financial_count, "report_count": report_count}
    if explicit is not None:
        normalized.update(selected_candidates=explicit, **local)
    # Do not append defaults to old specifications: their persisted request
    # fingerprints must remain identical when a client retries after upgrade.
    for key in ("material_start", "material_end", "financial_comparison_type", "research_selection"):
        if key in spec:
            normalized[key] = (str(end) if key == "material_end" else
                starts["financial_start"] if key == "material_start" else spec[key])
    if "evidence_gap_confirmations" in spec:
        from .evidence_gap import normalize_confirmations
        normalized["evidence_gap_confirmations"] = normalize_confirmations(spec["evidence_gap_confirmations"])
    normalized.update(normalize_model_options(spec))
    if "use_ai_modern_layers" in spec:
        if type(spec["use_ai_modern_layers"]) is not bool:
            raise ValueError("现代复盘层模型开关须为布尔值")
        normalized["use_ai_modern_layers"] = spec["use_ai_modern_layers"]
    if "fetch_valuation_market" in spec:
        if type(spec["fetch_valuation_market"]) is not bool:
            raise ValueError("估值行情联网开关须为布尔值")
        normalized["fetch_valuation_market"] = spec["fetch_valuation_market"]
    if "valuation_peer_codes" in spec:
        codes = spec["valuation_peer_codes"]
        if (
            not isinstance(codes, list)
            or len(codes) > 12
            or any(not isinstance(c, str) or not re.fullmatch(r"\d{6}", c.strip()) for c in codes)
        ):
            raise ValueError("可比同行证券代码须为最多12个六位数字代码")
        normalized["valuation_peer_codes"] = list(dict.fromkeys(c.strip() for c in codes))
    if "parent_online_job_id" in spec or "date_confirmation" in spec:
        parent, confirmations = spec.get("parent_online_job_id"), spec.get("date_confirmation")
        required = {"candidate_id", "title", "listing_date", "verified_date", "basis"}
        if (not isinstance(parent, str) or not 1 <= len(parent) <= 128
                or not isinstance(confirmations, list) or not 1 <= len(confirmations) <= 20):
            raise ValueError("原文日期确认须关联原始取材任务和有界的确认清单")
        seen = set()
        for row in confirmations:
            if (not isinstance(row, dict) or set(row) != required
                    or any(not isinstance(row[key], str) or not row[key].strip() or len(row[key]) > 2000 for key in required)
                    or row["candidate_id"] in seen):
                raise ValueError("原文日期确认清单无效或存在重复资料")
            date.fromisoformat(row["listing_date"])
            date.fromisoformat(row["verified_date"])
            seen.add(row["candidate_id"])
        normalized.update(parent_online_job_id=parent, date_confirmation=copy.deepcopy(confirmations))
    return normalized


def _filing_period(candidate):
    from .temporal_material_plan import filing_period
    return filing_period(candidate.title, getattr(candidate, "period", ""))


def _transient_download_error(error):
    """Retry transport failures only; identity, content and date refusals persist."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, (httpx.TransportError, TimeoutError)):
            return True
        if isinstance(error, httpx.HTTPStatusError) and error.response.status_code in {429, 500, 502, 503, 504}:
            return True
        error = error.__cause__
    return False


class _Stopped(Exception):
    pass


class OnlineAnalysisManager:
    """One durable queue per archive; network adapters are injectable for tests."""

    def __init__(self, archive, library, *, discovery=None, downloader=None,
                 timeout=900, poll_interval=0.2):
        self.archive, self.library = archive, library
        self.cache_dir = Path(archive.root) / "company-sources"
        self.discovery = discovery or MaterialDiscovery(self.cache_dir)
        self.downloader = downloader or download_candidate
        self.timeout, self.poll_interval = max(0.01, float(timeout)), max(0.01, float(poll_interval))
        self._guard = threading.RLock()
        self._closed = False
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="online-analysis")
        self._futures = []
        with archive._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS online_analysis_jobs (
                id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, spec TEXT NOT NULL,
                status TEXT NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0, value TEXT NOT NULL)""")
            interrupted = db.execute("SELECT value FROM online_analysis_jobs WHERE status IN ('queued','running')").fetchall()
            for (value,) in interrupted:
                job = json.loads(value)
                job.update(status="interrupted", stage="服务中断", updated_at=_now(),
                           error="上次联网取材中断；已保存原件和解析记录保留，请重试继续。")
                job["events"].append({"at": _now(), "stage": "服务中断", "message": job["error"]})
                db.execute("UPDATE online_analysis_jobs SET status=?,value=? WHERE id=?",
                           (job["status"], _json(job), job["id"]))

    def get(self, identifier):
        with self.archive._db() as db:
            row = db.execute("SELECT value FROM online_analysis_jobs WHERE id=?", (identifier,)).fetchone()
        job = json.loads(row[0]) if row else None
        if job:
            for material in job.get("materials", []):
                if material.get("status") == "failed" and not material.get("path"):
                    self._saved_failed_original(job, material)
        return job

    def _saved_failed_original(self, job, material):
        """Recover an inspection reference, never promote a failed verification.

        The downloader saves the PDF and sidecar before metadata verification.
        Older queue errors lost that reference. Reads may project it without
        rewriting history; explicit retries can persist it with their progress.
        File integrity is checked again before download/ingest, not on polling.
        """
        from .company_sources import _source_version
        try:
            candidate = Candidate(**material["candidate"])
            version = _source_version(candidate)
            key = hashlib.sha256(json.dumps(version, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:32]
            legacy = hashlib.sha256(candidate.id.encode()).hexdigest()[:32]
            directory = Path(self.archive.root) / "online-sources"
            for suffix in dict.fromkeys((key, legacy)):
                path, record_path = directory / f"source-{suffix}.pdf", directory / f"source-{suffix}.json"
                if not record_path.is_file() or record_path.stat().st_size > 8 * 1024 * 1024:
                    continue
                record = json.loads(record_path.read_text(encoding="utf-8"))
                if (not isinstance(record, dict) or not isinstance(record.get("candidate"), dict)
                        or _source_version(record["candidate"]) != version
                        or not re.fullmatch(r"[a-f0-9]{64}", str(record.get("sha256") or ""))
                        or not path.is_file() or path.stat().st_size > MAX_FILE_BYTES):
                    continue
                material.update(path=path.resolve().relative_to(Path(self.archive.root).resolve()).as_posix(),
                    bytes=path.stat().st_size, original_reference_recovered=True,
                    provenance={**record, "online_analysis_id": job["id"], "candidate_id": candidate.id,
                                "source_reference_status": "saved_unverified"})
                return
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return  # No other cached candidate is substituted for this selection.

    def jobs(self, company=None, mode=None):
        with self.archive._db() as db:
            rows = db.execute("SELECT value FROM online_analysis_jobs ORDER BY rowid DESC").fetchall()
        result = [json.loads(value) for (value,) in rows]
        if company:
            if isinstance(company, dict) or is_dataclass(company):
                expected = _mapping(company)
                result = [job for job in result if all(not expected.get(key) or
                    job["spec"]["company"].get(key) == expected[key] for key in ("code", "exchange"))
                    and (expected.get("code") or expected.get("name") in {
                        job["spec"]["company"]["name"], job["spec"]["company"]["short_name"]})]
            else:
                result = [job for job in result if str(company) in {
                    *job["spec"]["company"].values(),
                    f'{job["spec"]["company"]["exchange"]}:{job["spec"]["company"]["code"]}'}]
        return [job for job in result if not mode or job["spec"]["mode"] == mode]

    def _save(self, job):
        job["updated_at"] = _now()
        if job.get("explicit_selection_summary") is not None:
            remote = [identifier for ids in job.get("selected_remote_document_ids", {}).values() for identifier in ids]
            local = [row["document_id"] for row in job.get("selected_local_materials", [])]
            job["explicit_selection_summary"].update(
                remote_ready=sum(row["ready"] for row in job.get("explicit_selection_progress", {}).values()),
                local_ready=len(local), covered_by_local=len(job.get("remote_local_reuse", [])),
                unique_document_count=len(set(local + remote)), unique_remote_count=len(set(remote) - set(local)))
        with self.archive._db() as db:
            db.execute("UPDATE online_analysis_jobs SET status=?,value=? WHERE id=?",
                       (job["status"], _json(job), job["id"]))

    def _event(self, job, stage, message):
        job["stage"] = stage
        job["events"].append({"at": _now(), "stage": stage, "message": message})
        self._save(job)

    def submit(self, supplied):
        spec = _normalize(supplied)
        if "date_confirmation" in spec:
            parent = self.get(spec["parent_online_job_id"])
            corrections = self._date_corrections(parent, reverify=True)
            if not corrections or spec != _normalize(self._date_confirmation_spec(parent, corrections)):
                raise ValueError("日期确认与原任务的冻结公司、范围或资料清单不符，请重新确认；不能借日期确认替换材料")
        with self._guard, self.archive._db() as db:
            if self._closed:
                raise RuntimeError("联网资料队列已关闭")
            previous = db.execute("SELECT id,spec FROM online_analysis_jobs WHERE request_id=?",
                                  (spec["request_id"],)).fetchone()
            if previous:
                if previous[1] != _json(spec):
                    raise ValueError("同一请求编号对应不同公司、模式或资料范围")
                return previous[0]
            identifier = uuid.uuid4().hex
            job = {"id": identifier, "spec": spec, "status": "queued", "stage": "等待联网取材",
                   "created_at": _now(), "updated_at": _now(), "attempt": 1,
                   "candidates": {}, "materials": [], "events": [], "warnings": [], "gaps": [],
                   "error": "", "analysis_run_id": ""}
            db.execute("INSERT INTO online_analysis_jobs(id,request_id,spec,status,value) VALUES(?,?,?,?,?)",
                       (identifier, spec["request_id"], _json(spec), "queued", _json(job)))
        with self._guard:
            if self._closed:
                self.cancel(identifier)
            else:
                self._futures.append(self._pool.submit(self._work, identifier))
        return identifier

    def _cancelled(self, identifier):
        if self._closed:
            return True
        with self.archive._db() as db:
            row = db.execute("SELECT cancelled FROM online_analysis_jobs WHERE id=?", (identifier,)).fetchone()
        return row is None or bool(row[0])

    def _checkpoint(self, identifier, deadline):
        if self._cancelled(identifier):
            raise _Stopped("用户取消或服务关闭；已保存原件和解析记录保留。")
        if time.monotonic() >= deadline:
            raise TimeoutError("联网取材或解析等待超过本次时限；已保存进度，可重试继续。")

    def cancel(self, identifier):
        with self._guard:
            job = self.get(identifier)
            if not job or job["status"] not in ACTIVE:
                return
            with self.archive._db() as db:
                db.execute("UPDATE online_analysis_jobs SET cancelled=1 WHERE id=?", (identifier,))
            for material in job["materials"]:
                if material.get("material_job_id") and material.get("status") != "ready":
                    self.library.cancel(material["material_job_id"])
            if job["status"] == "queued":
                job.update(status="cancelled", stage="已取消", error="用户取消；原件继续保留。")
                self._event(job, "已取消", job["error"])

    def retry(self, identifier):
        with self._guard:
            job = self.get(identifier)
            if self._closed:
                raise RuntimeError("联网资料队列已关闭")
            if not job or job["status"] not in {"failed", "interrupted", "cancelled"}:
                raise ValueError("仅失败、中断或取消的联网取材可重试")
            with self.archive._db() as db:
                db.execute("UPDATE online_analysis_jobs SET cancelled=0 WHERE id=?", (identifier,))
            previous_error = job["error"]
            job.update(status="queued", stage="等待继续", error="", attempt=job["attempt"] + 1)
            self._event(job, "等待继续", "已请求重试，将复用已保存原件和解析记录。" +
                        (f"上次中断原因：{previous_error}" if previous_error else ""))
            self._futures.append(self._pool.submit(self._work, identifier))
            return identifier

    def _date_corrections(self, job, *, reverify=False):
        """Offer explicit reconfirmation for one clear printed research date.

        UI reads frozen verification metadata cheaply. Submitting a confirmation
        rechecks the saved original, fingerprint and identity before registering
        a separate request; conflicting or out-of-window dates never qualify.
        """
        if not job or job.get("status") != "failed" or "selected_candidates" not in job["spec"]:
            return []
        spec, options = job["spec"], []
        selected = {raw["id"]: raw for rows in spec["selected_candidates"].values() for raw in rows}
        for material in job.get("materials", []):
            raw = material.get("candidate") or {}
            if (material.get("status") != "failed" or raw.get("id") not in selected
                    or raw != selected[raw["id"]] or raw.get("kind") != "report"
                    or not (material.get("date_confirmation_required")
                            or "原文核验后的公开日由" in material.get("message", ""))):
                continue
            candidate = Candidate(**raw)
            try:
                metadata = DocumentMeta.model_validate(material.get("metadata") or {})
                verification = material.get("provenance", {}).get("verification", {})
                path = (Path(self.archive.root) / material.get("path", "")).resolve()
                digest = material.get("provenance", {}).get("sha256", "")
                if (not path.is_relative_to(Path(self.archive.root).resolve()) or not path.is_file()
                        or not re.fullmatch(r"[a-f0-9]{64}", digest)
                        or metadata.company not in {spec["company"]["name"], spec["company"]["short_name"]}
                        or metadata.kind != "report" or metadata.institution != candidate.institution
                        or metadata.date_conflict or metadata.published_at is None
                        or str(metadata.published_at) == candidate.published_at
                        or not date.fromisoformat(spec["report_start"]) <= max(metadata.published_at, date.fromisoformat(candidate.published_at)) <=
                               min(date.fromisoformat(spec["end_date"]), date.fromisoformat(spec["cutoff"]))
                        or not verification.get("company_matched") or not verification.get("institution_matched")
                        or verification.get("date_conflict") or verification.get("printed_dates") != [str(metadata.published_at)]
                        or verification.get("effective_published_at") != str(metadata.published_at)):
                    continue
                if reverify:
                    checked = verify_local_material(candidate, path, expected_sha256=digest)
                    actual = DocumentMeta.model_validate(checked.metadata)
                    proof = checked.provenance.get("verification", {})
                    if (actual != metadata or proof.get("printed_dates") != [str(metadata.published_at)]
                            or proof.get("date_conflict") or not proof.get("company_matched")
                            or not proof.get("institution_matched")):
                        raise ValueError("原文日期或身份重新核验与已保存记录不符，请重新取得并确认原件")
            except (OSError, ValueError, TypeError, KeyError) as error:
                if reverify:
                    raise ValueError("原件重新核验未通过，不能确认采用原文日期：" + str(error)) from error
                continue
            options.append({"candidate_id": candidate.id, "title": candidate.title,
                "listing_date": candidate.published_at, "verified_date": str(metadata.published_at),
                "basis": "原文首页唯一明确报告日期；公司、A股代码、发布机构和原件指纹已核验。目录日期单独保留，采用原文日期须由用户确认。"})
        return options

    def date_corrections(self, identifier):
        return self._date_corrections(self.get(identifier))

    def _date_confirmation_spec(self, parent, corrections):
        spec = copy.deepcopy(parent["spec"])
        by_id = {row["candidate_id"]: row for row in corrections}
        for rows in spec["selected_candidates"].values():
            for candidate in rows:
                if candidate["id"] in by_id:
                    row = by_id[candidate["id"]]
                    candidate["published_at"] = row["verified_date"]
                    candidate["date_basis"] = (f"目录原标示日期{row['listing_date']}；用户确认采用原文日期{row['verified_date']}；" + row["basis"])
        identity = hashlib.sha256(_json(corrections).encode("utf-8")).hexdigest()[:20]
        spec.update(request_id=f"confirmed-dates:{parent['id']}:{identity}",
                    parent_online_job_id=parent["id"], date_confirmation=copy.deepcopy(corrections))
        return spec

    def confirm_dates(self, identifier):
        parent = self.get(identifier)
        corrections = self._date_corrections(parent)
        if not corrections:
            raise ValueError("当前没有可确认的唯一原文日期；日期冲突、范围外或身份待核的资料不能自动继续")
        return self.submit(self._date_confirmation_spec(parent, corrections))

    def _search(self, job, kind, deadline):
        self._checkpoint(job["id"], deadline)
        spec, company = job["spec"], Company(**job["spec"]["company"])
        if not job["candidates"].get(kind):
            self._event(job, "检索财报" if kind == "disclosure" else "检索研报",
                        "正在查询所选公司的官方披露或公开研报目录。")
            result = self.discovery.search(company, kind=kind,
                start_date=date.fromisoformat(spec["financial_start" if kind == "disclosure" else "report_start"]),
                end_date=date.fromisoformat(spec["end_date"]), cutoff=date.fromisoformat(spec["cutoff"]), limit=50)
            self._checkpoint(job["id"], deadline)
            job["warnings"] = list(dict.fromkeys([*job["warnings"], *result.warnings]))
            eligible, excluded = [], 0
            for value in result.candidates:
                candidate = value if isinstance(value, Candidate) else Candidate(**value)
                start = spec["financial_start" if kind == "disclosure" else "report_start"]
                try:
                    published = date.fromisoformat(candidate.published_at)
                except (ValueError, TypeError):
                    excluded += 1
                    continue
                valid = (candidate.company_id == company.id and candidate.code == company.code
                         and candidate.exchange == company.exchange and candidate.kind == kind
                         and date.fromisoformat(start) <= published <= date.fromisoformat(spec["end_date"])
                         and candidate.fulltext_available is not False
                         and bool(candidate.source_url) and (kind != "report" or bool(candidate.institution.strip()))
                         and (kind != "disclosure" or _filing_period(candidate)))
                if valid:
                    eligible.append(candidate)
                else:
                    excluded += 1
            unique = {candidate.id: candidate for candidate in eligible}
            ordered = sorted(unique.values(), key=lambda row: (row.published_at, row.id), reverse=True)
            if kind == "disclosure":
                ids = [row["id"] for row in financial_candidates(ordered)]
            else:
                ids = [row["id"] for row in research_candidates(ordered)]
            by_id = {row.id: row for row in ordered}
            ordered = [by_id[identifier] for identifier in ids]
            job["candidates"][kind] = [asdict(candidate) for candidate in ordered]
            if excluded:
                job["warnings"].append(f"已排除 {excluded} 份公司、日期、类型不匹配或仅有摘要的候选资料。")
            self._save(job)
        return [Candidate(**value) for value in job["candidates"][kind]]

    def _selected_local(self, job, deadline):
        """Verify only the originals explicitly checked in the local library."""
        spec = job["spec"]
        keys = ("financial_document_ids", "report_document_ids", "supporting_document_ids")
        selected = {key: list(spec.get(key, [])) for key in keys}
        identifiers = sum(selected.values(), [])
        if not identifiers:
            return selected
        documents = {doc.id: doc for doc in self.archive.documents(ids=identifiers)}
        from .material_availability import source_available_dates
        available = source_available_dates(self.archive, documents.values())
        financial, reports, rows = len(spec["selected_candidates"]["disclosure"]), len(spec["selected_candidates"]["report"]), []
        for identifier in identifiers:
            self._checkpoint(job["id"], deadline)
            doc = documents.get(identifier)
            if doc is None:
                raise ValueError("所选本地资料不存在或尚未解析完成，请重新确认清单")
            meta = doc.meta
            if (meta.company not in {spec["company"]["name"], spec["company"]["short_name"]}
                    or meta.published_at is None or available.get(identifier) is None or meta.date_conflict
                    or not date.fromisoformat(spec["financial_start" if meta.kind == "disclosure" else "report_start"])
                           <= available[identifier] <= date.fromisoformat(spec["end_date"])
                    or identifier in selected["financial_document_ids"] and meta.kind != "disclosure"
                    or identifier in selected["report_document_ids"] and meta.kind != "report"):
                raise ValueError("所选本地资料的公司、类型或公开日期不在本次确认范围内")
            financial += meta.kind == "disclosure"
            reports += meta.kind == "report"
            if meta.kind == "disclosure":
                period = _filing_period(meta)
                from .temporal_material_plan import period_end
                if period and period_end(period) > meta.published_at:
                    raise ValueError("本地财报公开日期早于报告期结束日")
            source = self.archive.source_path(doc)
            if not source.is_file():
                raise ValueError("所选本地原件缺失，尚未开始分析；请恢复原件或重新上传后确认清单")
            size = source.stat().st_size
            validate_file_size(size)
            job["selected_bytes"] += size
            if job["selected_bytes"] > MAX_BATCH_BYTES:
                raise ValueError("本次勾选本地与网上资料合计超过1GB，尚未开始分析；请减少资料或缩小范围。")
            rows.append({"document_id": identifier, "title": meta.title, "kind": meta.kind,
                         "published_at": str(meta.published_at), "sha256": doc.sha256, "bytes": size,
                         "available_at": str(available[identifier]),
                         "company": meta.company, "institution": meta.institution, "source_url": meta.source_url,
                         "period": _filing_period(meta),
                         "role": next(key for key in keys if identifier in selected[key])})
        if financial > MAX_RANGE_FINANCIAL or reports > 6:
            raise ValueError("本地与网上勾选合计财报最多14份、研报最多6份（含辅助资料）")
        if len({row["sha256"] for row in rows}) != len(rows):
            raise ValueError("本地清单中有重复原件，请保留一份；不将重复文件当作独立材料")
        for row in rows:
            self._checkpoint(job["id"], deadline)
            if hash_file(self.archive.source_path(documents[row["document_id"]]),
                         cancelled=lambda: self._cancelled(job["id"])) != row["sha256"]:
                raise ValueError("所选本地原件指纹不符，尚未开始分析，请恢复原件后重试")
        job["selected_local_materials"] = rows
        job["selected_source_hashes"] = [row["sha256"] for row in rows]
        self._save(job)
        return selected

    def _matching_local(self, job, candidate, *, digest=None, allow_date_mismatch=False):
        """Recognise an alias only within the explicitly selected role and metadata.

        A matching URL permits checking a pinned original before downloading; a
        matching hash permits reconciling already downloaded originals on retry.
        Neither a title alone nor a same-period report is evidence of identity.
        """
        role = (
            "financial_document_ids"
            if candidate.kind == "disclosure"
            else ("supporting_document_ids" if candidate.kind == "supporting" else "report_document_ids")
        )
        expected_kind = _expected_meta_kind(candidate)
        for row in job.get("selected_local_materials", []):
            matched = (row["sha256"] == digest) if digest else (
                bool(candidate.source_url) and row.get("source_url") == candidate.source_url)
            if not matched:
                continue
            local_period = tuple(row["period"]) if row.get("period") else None
            if (row.get("role") != role or row["kind"] != expected_kind
                    or row.get("company") not in {job["spec"]["company"]["name"], job["spec"]["company"]["short_name"]}
                    or row["published_at"] != candidate.published_at and not allow_date_mismatch
                    or re.sub(r"\s+", "", row.get("institution", "")) != re.sub(r"\s+", "", candidate.institution)
                    or local_period != _filing_period(candidate)):
                raise ValueError("网上候选与已选本地同源原件的用途、公司、报告期、公开日期或机构不一致；不能作为同一材料复用，请重新确认清单")
            if source_title_identity(row.get("title")) != source_title_identity(candidate.title):
                if digest is None:
                    # A mutable URL may now serve a corrected version. Fetch
                    # its actual original instead of reusing an older title.
                    continue
                raise ValueError("相同原件指纹的标题版本声明不一致，不能将更正前后标签当作两份独立原文，也不能静默覆盖所选版本")
            return row
        return None

    def _reuse_selected_local(self, job, candidate, deadline):
        """Reverify a known source URL against its immutable selected original."""
        row = self._matching_local(job, candidate, allow_date_mismatch=candidate.kind == "report")
        if row is None:
            return None
        self._checkpoint(job["id"], deadline)
        document = next(iter(self.archive.documents(ids=[row["document_id"]])), None)
        if document is None:
            raise ValueError("所选本地原件的解析记录缺失，请恢复资料后重试")
        downloaded = verify_local_material(candidate, self.archive.source_path(document), expected_sha256=row["sha256"])
        metadata = DocumentMeta.model_validate(downloaded.metadata)
        if (metadata.date_conflict or str(metadata.published_at) != row["published_at"]
                or metadata.company not in {job["spec"]["company"]["name"], job["spec"]["company"]["short_name"]}
                or metadata.kind != row["kind"] or metadata.institution != candidate.institution):
            raise ValueError("已选本地原件的重新核验与候选日期或身份不一致，请重新确认清单")
        self._checkpoint(job["id"], deadline)
        return {"document_id": row["document_id"], "sha256": row["sha256"], "bytes": row["bytes"],
                "metadata": metadata.model_dump(mode="json"), "provenance": downloaded.provenance,
                "path": self.archive.source_path(document).resolve().relative_to(Path(self.archive.root).resolve()).as_posix(),
                "status": "ready", "message": "网上候选已由同一已选本地原件核验覆盖，无需重复下载或解析",
                "reused_local_document_id": row["document_id"], "gaps": list(document.gaps)}

    def _download_with_retry(self, job, material, candidate, deadline):
        for attempt in range(1, 4):
            self._checkpoint(job["id"], deadline)
            material["download_attempts"] = material.get("download_attempts", 0) + 1
            try:
                return self.downloader(candidate, Path(self.archive.root) / "online-sources",
                    deadline=deadline, cancelled=lambda: self._cancelled(job["id"]), cache_dir=self.cache_dir)
            except Exception as error:
                self._checkpoint(job["id"], deadline)
                if not _transient_download_error(error) or attempt == 3:
                    raise
                self._event(job, "重试临时下载故障", f"《{candidate.title}》本次下载暂时失败，正在重试（第{attempt + 1}/3次）。")
                retry_at = min(deadline, time.monotonic() + 0.25 * attempt)
                while True:
                    self._checkpoint(job["id"], deadline)
                    remaining = retry_at - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(0.05, remaining))
        raise RuntimeError("原文下载重试未完成")

    def _material(self, job, candidate, deadline):
        self._checkpoint(job["id"], deadline)
        material = next((row for row in job["materials"] if row["candidate"]["id"] == candidate.id), None)
        if material is None:
            material = {"candidate": asdict(candidate), "status": "pending", "message": "等待获取全文"}
            job["materials"].append(material)
        if material.get("document_id") and material["status"] == "ready":
            return material
        try:
            reused = self._reuse_selected_local(job, candidate, deadline)
            if reused is not None:
                material.update(reused)
                verified_date = material["metadata"]["published_at"]
                if verified_date != candidate.published_at:
                    material["date_confirmation_required"] = True
                    raise ValueError(f"原文核验后的公开日由{candidate.published_at}变为{verified_date}，请重新确认勾选清单；未自动接受日期变化")
                self._event(job, "复用已选原件", f"《{candidate.title}》与已勾选本地原件一致，已复核身份和指纹，只计一份独立材料。")
                return material
            # Reconcile a parser job written immediately before a process interruption.
            parser_job = self.library.get(material["material_job_id"]) if material.get("material_job_id") else None
            if parser_job is None:
                parser_job = next((row for row in self.library.jobs() if
                    row.get("provenance", {}).get("online_analysis_id") == job["id"] and
                    row.get("provenance", {}).get("candidate_id") == candidate.id), None)
            if parser_job is None:
                self._event(job, "下载与核验", f"正在获取并核验《{candidate.title}》。")
                downloaded = self._download_with_retry(job, material, candidate, deadline)
                self._checkpoint(job["id"], deadline)
                metadata = DocumentMeta.model_validate(downloaded.metadata)
                source_path = Path(downloaded.path).resolve()
                if not source_path.is_relative_to(Path(self.archive.root).resolve()):
                    raise ValueError("联网原件未保存在本项目资料库中")
                provenance = dict(downloaded.provenance, online_analysis_id=job["id"], candidate_id=candidate.id)
                material.update(status="downloaded", path=source_path.relative_to(Path(self.archive.root).resolve()).as_posix(),
                    provenance=provenance, metadata=metadata.model_dump(mode="json"),
                    bytes=source_path.stat().st_size, message="原件已保存，正在核验公司和公开日期")
                self._save(job)
                aliases = {job["spec"]["company"]["name"], job["spec"]["company"]["short_name"]}
                if metadata.company not in aliases or metadata.kind != _expected_meta_kind(candidate):
                    raise ValueError("下载原文的公司或资料类型与所选目标不一致")
                if metadata.published_at is None or metadata.date_conflict:
                    raise ValueError("原文发布日期缺失或与目录冲突，未进入分析")
                if "selected_candidates" in job["spec"] and str(metadata.published_at) != candidate.published_at:
                    material["date_confirmation_required"] = True
                    raise ValueError(f"原文核验后的公开日由{candidate.published_at}变为{metadata.published_at}，请重新确认勾选清单；未自动接受日期变化")
                eligible_date = _confirmed_publication(job["spec"], candidate, metadata.published_at)
                if not date.fromisoformat(job["spec"]["financial_start" if candidate.kind == "disclosure" else "report_start"]) <= eligible_date <= date.fromisoformat(job["spec"]["end_date"]):
                    raise ValueError("原文核验后的发布日期超出本次资料范围或历史截止日")
                if candidate.kind == "disclosure" and _filing_period(candidate) != _filing_period(metadata):
                    raise ValueError("原文标题报告期与候选目录不一致，未用该份财报替代所选期间")
                digest = hash_file(source_path, cancelled=lambda: self._cancelled(job["id"]))
                local = self._matching_local(job, candidate, digest=digest)
                if local is not None:
                    material.update(status="ready", document_id=local["document_id"], sha256=digest,
                        reused_local_document_id=local["document_id"],
                        message="已下载原文与所选本地原件的身份和指纹一致，无需重复解析", gaps=[])
                    self._save(job)
                    return material
                parser_job = self.library.enqueue_batch([{"name": Path(downloaded.path).name,
                    "path": downloaded.path, "metadata": metadata.model_dump(mode="json"),
                    "provenance": provenance}])[0]
            material.update(material_job_id=parser_job["id"], status="parsing", message="正在解析原文并保存证据位置")
            self._event(job, "解析入库", f"正在解析《{candidate.title}》，已保存的原件可供追溯。")
            if parser_job["status"] in {"interrupted", "cancelled", "failed"}:
                old_path = Path(parser_job["path"]) if parser_job.get("path") else None
                if old_path and not old_path.is_file() and material.get("path") and material.get("metadata"):
                    restored_path = (Path(self.archive.root) / material["path"]).resolve()
                    if not restored_path.is_relative_to(Path(self.archive.root).resolve()) or not restored_path.is_file():
                        raise ValueError("迁移后的原件尚未恢复，请先恢复资料快照或重新获取原件")
                    material.setdefault("previous_material_job_ids", []).append(parser_job["id"])
                    parser_job = self.library.enqueue_batch([{"name": restored_path.name, "path": restored_path,
                        "metadata": material["metadata"], "provenance": material["provenance"]}])[0]
                    material["material_job_id"] = parser_job["id"]
                    self._save(job)
                else:
                    parser_job = self.library.retry(parser_job["id"])
            while parser_job["status"] in {"saving", "queued", "parsing"}:
                self._checkpoint(job["id"], deadline)
                time.sleep(min(self.poll_interval, max(0.001, deadline - time.monotonic())))
                parser_job = self.library.get(parser_job["id"])
                if not parser_job:
                    raise ValueError("资料解析任务丢失；原件保留，请重试")
                reading_progress = parser_job.get("parsing_progress")
                if reading_progress and reading_progress != material.get("parsing_progress"):
                    material["parsing_progress"] = dict(reading_progress)
                    material["message"] = (f"已读取 {reading_progress['completed_pages']} / "
                        f"{reading_progress['total_pages']} 个物理页；财务原格与结论将在后续核验")
                    self._save(job)
            self._checkpoint(job["id"], deadline)
            if parser_job["status"] != "completed" or not parser_job.get("document_id"):
                raise ValueError(parser_job.get("error") or "全文解析未完成")
            material.update(status="ready", document_id=parser_job["document_id"], message="全文已解析，可进入分析",
                            bytes=parser_job.get("bytes", material.get("bytes", 0)),
                            sha256=parser_job.get("sha256", ""), gaps=parser_job.get("gaps", []))
            if parser_job.get("metadata"):
                material["metadata"] = parser_job["metadata"]
            if material["gaps"]:
                job["gaps"].extend(f'《{candidate.title}》：{gap}' for gap in material["gaps"])
            self._save(job)
            return material
        except (_Stopped, TimeoutError):
            raise
        except Exception as error:
            material.update(status="failed", message=str(error))
            if not material.get("path"):
                self._saved_failed_original(job, material)
            material.setdefault("failures", []).append({"at": _now(), "attempt": job["attempt"], "message": str(error)})
            self._event(job, "候选资料未就绪", f"《{candidate.title}》：{error}。将检查其余合格候选。")
            return None

    def _collect(self, job, kind, count, deadline):
        explicit = "selected_candidates" in job["spec"]
        candidates = ([Candidate(**raw) for raw in job["spec"]["selected_candidates"][kind]] if explicit
                      else self._search(job, kind, deadline))
        if explicit:
            job["candidates"][kind] = [asdict(candidate) for candidate in candidates]
            kind_label = "财报" if kind == "disclosure" else ("参考资料" if kind == "supporting" else "研报")
            self._event(job, "获取已勾选资料", f"仅获取用户已确认的{count}份{kind_label}，不扩展其他候选。")
        comparison = job["spec"].get("financial_comparison_type", "auto")
        if kind == "disclosure":
            by_id = {candidate.id: candidate for candidate in candidates}
            ordered = financial_candidates(candidates, comparison)
            if comparison == "annual_interim":
                from .material_selection import operating_year
                year = operating_year(ordered)
                ordered = [row for row in ordered if _filing_period(by_id[row["id"]])[0] == year
                           and _filing_period(by_id[row["id"]])[1] != "FY"] + [
                    row for row in ordered if _filing_period(by_id[row["id"]]) == (year - 1, "FY")]
            candidates = [by_id[row["id"]] for row in ordered]
        selected, selected_candidate_ids, main_period, attempted = [], set(), None, 0
        seen_hashes = set(job.get("selected_source_hashes", [])) if explicit else set()
        remote_hashes = job.setdefault("selected_remote_hashes", {}) if explicit else {}
        checked_ids = set()
        # A finite candidate budget prevents a stream of broken links extending a run indefinitely.
        for candidate in candidates:
            if kind == "disclosure" and main_period and not explicit:
                period = _filing_period(candidate)
                if not compatible_financial_period(period, main_period, comparison):
                    continue
            if attempted >= max(12, count * 3):
                break
            attempted += 1
            checked_ids.add(candidate.id)
            material = self._material(job, candidate, deadline)
            if material is None:
                continue
            digest = material.get("sha256") or material.get("provenance", {}).get("sha256")
            local = None
            if explicit and digest and digest not in remote_hashes:
                try:
                    local = self._matching_local(job, candidate, digest=digest)
                    if local is not None:
                        metadata = DocumentMeta.model_validate(material.get("metadata") or {})
                        if (metadata.date_conflict or str(metadata.published_at) != local["published_at"]
                                or metadata.kind != local["kind"] or metadata.institution != candidate.institution
                                or metadata.company not in {job["spec"]["company"]["name"], job["spec"]["company"]["short_name"]}
                                or _filing_period(metadata) != _filing_period(candidate)):
                            raise ValueError("已下载同指纹原件的身份、报告期、日期或机构不一致，不能复用所选本地材料")
                except ValueError as error:
                    job.setdefault("explicit_selection_failures", []).append({"candidate_id": candidate.id,
                        "title": candidate.title, "reason": str(error)})
                    material["message"] = str(error)
                    self._save(job)
                    continue
            if local is not None:
                material.update(document_id=local["document_id"], reused_local_document_id=local["document_id"],
                    message="已由同一已选本地原件核验覆盖，只计一份独立材料")
                job.setdefault("remote_local_reuse", []).append({"candidate_id": candidate.id,
                    "document_id": local["document_id"], "sha256": digest, "role": local["role"],
                    "basis": "原件指纹、用途、公司、报告期、公开日期和发布机构一致"})
            if material["document_id"] in selected or (digest and digest in seen_hashes):
                if local is None:
                    material.update(message="与已选原文重复，未作为独立材料比较")
                    if explicit:
                        job.setdefault("explicit_selection_failures", []).append({"candidate_id": candidate.id,
                            "title": candidate.title, "reason": "与已勾选本地或网上原件重复，请保留一份"})
                    self._save(job)
                    continue
            if local is None:
                job["selected_bytes"] = job.get("selected_bytes", 0) + material.get("bytes", 0)
            if job["selected_bytes"] > MAX_BATCH_BYTES:
                raise ValueError("本次选定资料合计超过 1GB，尚未开始分析；原件保留，请减少资料数量后新建分析。")
            selected.append(material["document_id"])
            selected_candidate_ids.add(candidate.id)
            if digest:
                seen_hashes.add(digest)
                if explicit:
                    remote_hashes[digest] = candidate.id
            if kind == "disclosure" and main_period is None:
                main_period = _filing_period(candidate)
            if len(selected) >= count:
                break
        if explicit:
            job.setdefault("selected_remote_document_ids", {})[kind] = list(selected)
            job["selected_source_hashes"] = sorted(seen_hashes)
            job.setdefault("explicit_selection_progress", {})[kind] = {"selected": count, "ready": len(selected)}
            self._save(job)
            if len(selected) != count:
                kind_label = "财报" if kind == "disclosure" else ("参考资料" if kind == "supporting" else "研报")
                raise ValueError(f"勾选的{count}份{kind_label}中仅{len(selected)}份原件就绪；所选清单未完整，尚未转入分析。成功原件与失败原因已保留，可重试；不会改取未勾选资料。")
        label = "完整财报" if kind == "disclosure" else ("参考资料" if kind == "supporting" else "研报全文")
        if kind == "disclosure" and comparison == "range_analysis":
            unchecked = [asdict(candidate) for candidate in candidates if candidate.id not in checked_ids]
            if unchecked:
                reason = (f"本次最多选{count}份财报" if len(selected) >= count
                          else "本次候选下载与核验次数已达安全上限")
                job["gaps"].append(f"{reason}；目录中另有{len(unchecked)}份候选未核验、未纳入，结论不覆盖全部日期范围内材料。可缩小时间范围另建分析。")
            job["range_unselected_candidates"] = unchecked
            failed = [{"candidate_id": row["candidate"]["id"], "title": row["candidate"]["title"],
                       "reason": row.get("message", "原文未就绪")}
                      for row in job["materials"] if row.get("candidate", {}).get("id") in checked_ids
                      and row.get("status") == "failed"]
            job["range_failed_candidates"] = failed
            if failed:
                job["gaps"].append(f"范围内有{len(failed)}份候选下载、解析或原文核验失败，未纳入本次结论；具体资料与失败原因保留在取材记录，可重试或补充上传。")
        if not selected:
            raise ValueError(f"未取得可用的{label}，尚未开始分析。请检查网络、调整日期或上传原件。")
        selected_materials = [row for row in job["materials"] if row.get("document_id") in selected
                              and row.get("candidate", {}).get("id") in selected_candidate_ids
                              and row.get("status") == "ready"]
        actual_main = next(row for row in selected_materials if row["document_id"] == selected[0])
        expected = candidates[0] if candidates else None
        actual_candidate = Candidate(**actual_main["candidate"])
        fell_back = not explicit and expected and (kind == "disclosure" and _filing_period(expected) != _filing_period(actual_candidate)
            or kind == "report" and expected.id != actual_candidate.id)
        if fell_back:
            actual_period = _filing_period(actual_candidate) if kind == "disclosure" else None
            period_label = f"{actual_period[0]}{actual_period[1]}" if actual_period else actual_candidate.published_at
            actual_publication = (actual_main.get("metadata") or {}).get("published_at") or actual_candidate.published_at
            job["gaps"].append(f"最新材料《{expected.title}》未取得可用原文，本次实际主材料为《{actual_candidate.title}》（{period_label}，公开日{actual_publication}）；结论不覆盖缺失的最新资料。")
        if not explicit and len(selected) < count and not (kind == "disclosure" and comparison == "range_analysis"):
            reason = ("未取得最新季报及其上一完整年度年报，不以其他年份替代，也不将年报与季报直接作同比"
                      if comparison == "annual_interim" else "同类型跨年的可比财报不足，不将季度与年度混作同比") if kind == "disclosure" else "其余候选未取得或核验通过全文"
            job["gaps"].append(f"计划 {count} 份{label}，实际可用 {len(selected)} 份；{reason}。已按实际资料开展分析。")
        if len(selected) == 1 and not explicit:
            job["warnings"].append("当前仅有一篇研报，开展单篇观点与依据分析，不制造前后变化。" if kind == "report"
                                   else "当前仅有一份财报，本次不进行两份财报之间的跨期比较。")
        selected_candidates = [{**row["candidate"], "published_at": (row.get("metadata") or {}).get("published_at")
                                or row["candidate"]["published_at"]} for row in selected_materials]
        if kind == "supporting":
            plan = {"comparison_type": comparison, "selected": selected_candidates, "gaps": [], "reasons": {}}
        else:
            plan = recommend_materials(selected_candidates, comparison, len(selected), kind=kind)
        # Keep actual document identity beside the source recommendation; gaps
        # describe the requested count rather than claiming a partial pair works.
        plan["document_ids"] = list(selected)
        plan["requested_count"] = count
        if kind == "disclosure" and comparison == "range_analysis":
            plan["unselected_candidates"] = job.get("range_unselected_candidates", [])
            plan["failed_candidates"] = job.get("range_failed_candidates", [])
            plan["selection_limit"] = count
            plan["verified_selected_count"] = len(selected)
        job.setdefault("selection_plans", {})[kind] = plan
        self._save(job)
        return selected

    def _historical_evidence(self, job, financial, reports, deadline):
        from .temporal_material_plan import plan_historical_materials

        self._event(job, "按研报时点补充证据", "正在为每篇研报选择其公开日前已披露的季度财报和年报。")
        candidates = self._search(job, "disclosure", deadline)
        if job["spec"].get("financial_comparison_type") == "annual_interim":
            from .temporal_material_plan import period_end
            main_periods = [_filing_period(Candidate(**row["candidate"])) for row in job["materials"]
                            if row.get("document_id") in financial]
            focus = max(map(period_end, main_periods))
            candidates = [row for row in candidates if period_end(_filing_period(row)) <= focus]
        documents = {doc.id: doc for doc in self.archive.documents(ids=reports)} if callable(getattr(self.archive, "documents", None)) else {}
        report_rows = []
        for identifier in reports:
            material = next(row for row in job["materials"] if row.get("document_id") == identifier)
            document = documents.get(identifier)
            metadata = document.meta.model_dump(mode="json") if document else material.get("metadata") or material["candidate"]
            report_rows.append({"id": identifier, "title": metadata.get("title", ""),
                "published_at": str(metadata["published_at"]),
                "text": "\n".join(page.text for page in document.pages[:2]) if document else ""})
        plan = plan_historical_materials(report_rows, [asdict(row) for row in candidates])
        self._checkpoint(job["id"], deadline)
        by_id = {row.id: row for row in candidates}
        used = {row.get("sha256") for row in job["materials"] if row.get("document_id") in financial + reports}
        selected, resolved = [], {}
        range_analysis = job["spec"].get("financial_comparison_type") == "range_analysis"
        reference_limit = min(6, MAX_RANGE_FINANCIAL - len(set(financial))) if range_analysis else 6
        for candidate_id in plan["candidate_ids"]:
            self._checkpoint(job["id"], deadline)
            existing = next((row for row in job["materials"] if row.get("candidate", {}).get("id") == candidate_id
                             and row.get("status") == "ready" and row.get("document_id") in financial), None)
            if len(selected) >= reference_limit and existing is None:
                job["warnings"].append("本次财报合计最多14份，尚未补证的研报历史期间保留缺口；请缩小日期范围后另建分析。"
                    if range_analysis else "历史参考财报最多补充 6 份；其余期间仍列缺口，可手动补充后重核。")
                if not range_analysis:
                    break
                continue
            material = existing or self._material(job, by_id[candidate_id], deadline)
            if not material:
                continue
            published = (material.get("metadata") or {}).get("published_at")
            related = [row for row in plan["plans"] if candidate_id in row["candidate_ids"]
                       and published and published < row["report_published_at"]]
            if not related:
                job["warnings"].append("原文核验后的日期不早于所需研报，未将该份资料作为历史依据。")
                continue
            identifier, digest = material["document_id"], material.get("sha256")
            resolved[candidate_id] = {"document_id": identifier, "published_at": published,
                                      "title": by_id[candidate_id].title}
            if identifier in financial + reports + selected or digest and digest in used:
                continue
            size = material.get("bytes", 0)
            if job.get("selected_bytes", 0) + size > MAX_BATCH_BYTES:
                job["warnings"].append("历史参考资料加入后会超过 1GB，未自动加入；原文保留，可缩小本次选材后重核。")
                resolved.pop(candidate_id, None)
                continue
            job["selected_bytes"] = job.get("selected_bytes", 0) + size
            selected.append(identifier)
            used.add(digest)
        for row in plan["plans"]:
            row["available_sources"] = [resolved[key] for key in row["candidate_ids"] if key in resolved
                and resolved[key]["published_at"] < row["report_published_at"]]
            acquired_periods = {f"{period[0]}{period[1]}" for key in row["candidate_ids"]
                if key in resolved and resolved[key]["published_at"] < row["report_published_at"]
                and (period := _filing_period(by_id[key]))}
            row["missing_periods"] = [period for period in row["requested_periods"] if period not in acquired_periods]
            if row["missing_periods"]:
                job["warnings"].append(f"《{row['report_title']}》发表日前未取得其提及的 {'、'.join(row['missing_periods'])} 完整财报；不以后来披露的信息补证。")
            if not row["available_sources"]:
                job["warnings"].append(f"《{row['report_title']}》尚无核验通过的历史参考财报，相关依据仍待补充。")
        job["evidence_plan"] = plan
        self._save(job)
        return selected

    def _operating_evidence(self, job, financial, deadline):
        """Fill quarterly history within the same user window, never silently annualise."""
        selected_materials = [row for row in job["materials"] if row.get("document_id") in financial]
        years = [_filing_period(Candidate(**row["candidate"]))[0] for row in selected_materials]
        if not years:
            return []
        target = max(years)
        from .temporal_material_plan import period_end
        focus = max(period_end(_filing_period(Candidate(**row["candidate"]))) for row in selected_materials)
        candidates = self._search(job, "disclosure", deadline)
        self._event(job, "补充季度经营序列", "按所选公开日期范围，补充当年及前两年的季报与年报；缺少期间会在结果中列明。")
        used_ids = set(financial)
        used_hashes = {row.get("sha256") for row in selected_materials}
        used_periods = {_filing_period(Candidate(**row["candidate"])) for row in selected_materials}
        chosen = []
        for candidate in candidates:
            period = _filing_period(candidate)
            if (not period or not target - 2 <= period[0] <= target or period in used_periods
                    or period_end(period) > focus):
                continue
            self._checkpoint(job["id"], deadline)
            material = self._material(job, candidate, deadline)
            if not material:
                continue
            identifier, digest = material["document_id"], material.get("sha256")
            if identifier in used_ids or digest and digest in used_hashes:
                continue
            if job.get("selected_bytes", 0) + material.get("bytes", 0) > MAX_BATCH_BYTES:
                job["gaps"].append("季度参考材料加入后超过1GB，已保留原件但未加入本次分析；缺少期间会单独说明。")
                break
            job["selected_bytes"] = job.get("selected_bytes", 0) + material.get("bytes", 0)
            chosen.append(identifier)
            used_ids.add(identifier)
            used_hashes.add(digest)
            used_periods.add(period)
            if len(chosen) >= 12:
                break
        job["operating_evidence_document_ids"] = chosen
        self._save(job)
        return chosen

    def _work(self, identifier):
        job = self.get(identifier)
        deadline = time.monotonic() + self.timeout
        try:
            self._checkpoint(identifier, deadline)
            job.update(status="running", error="", selected_bytes=0)
            self._save(job)
            spec = job["spec"]
            financial, reports = [], []
            explicit = "selected_candidates" in spec
            if explicit:
                job.update(selected_source_hashes=[], selected_remote_document_ids={},
                           selected_remote_hashes={}, remote_local_reuse=[],
                           explicit_selection_progress={}, explicit_selection_failures=[], selected_local_materials=[])
                job["explicit_selection_summary"] = {
                    "selected_remote": sum(len(rows) for rows in spec["selected_candidates"].values()),
                    "selected_local": sum(len(spec.get(key, [])) for key in
                        ("financial_document_ids", "report_document_ids", "supporting_document_ids")),
                    "remote_ready": 0, "local_ready": 0}
            local = self._selected_local(job, deadline) if explicit else {}
            if spec["mode"] in {"financial", "comprehensive"}:
                count = len(spec["selected_candidates"]["disclosure"]) if explicit else spec["financial_count"]
                financial = self._collect(job, "disclosure", count, deadline) if count else []
                financial = list(dict.fromkeys(local.get("financial_document_ids", []) + financial))
            if spec.get("financial_comparison_type") == "annual_interim" and len(financial) != 2:
                raise ValueError("未取得完整年报与其下一会计年的季报组合，尚未启动综合经营分析；已保存的原件保留，可补充或重试。")
            if spec["mode"] in {"research", "comprehensive"} and spec["report_count"]:
                count = len(spec["selected_candidates"]["report"]) if explicit else spec["report_count"]
                reports = self._collect(job, "report", count, deadline) if count else []
                reports = list(dict.fromkeys(local.get("report_document_ids", []) + reports))
            supporting = list(local.get("supporting_document_ids", []))
            if explicit and spec["selected_candidates"].get("supporting"):
                sup_count = len(spec["selected_candidates"]["supporting"])
                remote_sup = self._collect(job, "supporting", sup_count, deadline) if sup_count else []
                supporting = list(dict.fromkeys(supporting + remote_sup))[:12]
            if not explicit and spec.get("financial_comparison_type") == "annual_interim" and len(financial) == 2:
                supporting = self._operating_evidence(job, financial, deadline)
            if reports and not explicit:
                try:
                    historical = self._historical_evidence(job, financial, reports, deadline)
                    for source_id in historical:
                        if source_id not in supporting and len(supporting) < 12:
                            supporting.append(source_id)
                except (_Stopped, TimeoutError):
                    raise
                except Exception as error:
                    job["warnings"].append("历史时点补充取材未完成，已取得的主要资料保留；相关判断仍待补充依据。" + str(error))
            self._checkpoint(identifier, deadline)
            self._event(job, "创建分析任务", "合格全文已入库，正在进入本次独立分析与复核。")
            # Stable identity also covers a crash after submit_analysis but before saving the run id.
            with self._guard:
                self._checkpoint(identifier, deadline)
                requested_financial = spec["financial_count"] if spec["mode"] != "research" else 0
                requested_reports = spec["report_count"] if spec["mode"] != "financial" else 0
                summary = (f"本次联网取材计划财报 {requested_financial} 份、研报 {requested_reports} 份；"
                           f"实际进入分析的全文为财报 {len(financial)} 份、研报 {len(reports)} 份，另有按经营期间或研报时点选择的参考财报 {len(supporting)} 份。")
                if explicit:
                    remote_ready = job["explicit_selection_summary"]["remote_ready"]
                    local_ready = len(job.get("selected_local_materials", []))
                    covered = len(job.get("remote_local_reuse", []))
                    summary = (f"本次仅分析用户勾选资料：勾选主财报{requested_financial}项、研报{requested_reports}项；"
                               f"去重后实际进入分析的独立财报{len(financial)}份、研报{len(reports)}份、辅助资料{len(supporting)}份。"
                               f"网上勾选{remote_ready}项已核验就绪，其中{covered}项由同一已选本地原件覆盖；"
                               f"本地所选原件{local_ready}份已核验。同一原件只计一次，不额外检索、替换或补入未勾选材料。")
                    if len(reports) == 1:
                        job["warnings"].append("当前仅有一篇独立研报，开展单篇观点与依据分析，不制造前后变化。")
                    if len(financial) == 1:
                        job["warnings"].append("当前仅有一份独立财报，本次不进行两份财报之间的跨期比较。")
                notes = list(dict.fromkeys([summary,
                    *(f"《{row['report_title']}》（{row['report_published_at']}）时点参考：" +
                      ("；".join(f"《{source['title']}》，公开日{source['published_at']}" for source in row["available_sources"])
                       or "尚未取得核验通过的原件") for row in (job.get("evidence_plan") or {}).get("plans", [])),
                    *job["gaps"], *job["warnings"]]))
                run_id = self.archive.submit_analysis({"request_id": f"online-analysis:{identifier}",
                    "mode": spec["mode"], "company": spec["company"], "cutoff": spec["cutoff"],
                    "financial_document_ids": financial, "report_document_ids": reports,
                    "supporting_document_ids": supporting,
                    **{key: spec[key] for key in ("material_start", "material_end", "financial_comparison_type", "research_selection",
                                                  "evidence_gap_confirmations", "model_provider", "reasoning_effort",
                                                  "use_ai_modern_layers",
                                                  "fetch_valuation_market", "valuation_peer_codes") if key in spec},
                    "online_acquisition": {"job_id": identifier,
                        "requested_financial_count": requested_financial,
                        "requested_report_count": requested_reports,
                        "notes": [note[:4000] for note in notes[:40]]}})
                job.update(status="completed", analysis_run_id=run_id, error="",
                           financial_document_ids=financial, report_document_ids=reports,
                           supporting_document_ids=supporting)
                job["gaps"] = list(dict.fromkeys(job["gaps"]))
                job["warnings"] = list(dict.fromkeys(job["warnings"]))
                self._event(job, "已转入分析", "资料获取与解析完成；分析进度和结果请查看本次结果与复核。")
        except Exception as error:
            cancelled = isinstance(error, _Stopped) or self._cancelled(identifier)
            job.update(status="cancelled" if cancelled else "failed", stage="已取消" if cancelled else "取材受阻",
                       error=str(error))
            for material in job["materials"]:
                if material.get("material_job_id") and material.get("status") != "ready":
                    self.library.cancel(material["material_job_id"])
            self._event(job, job["stage"], job["error"])

    def wait_idle(self, timeout=60):
        end = time.monotonic() + timeout
        for future in list(self._futures):
            future.result(timeout=max(0.01, end - time.monotonic()))

    def close(self, wait=True):
        with self._guard:
            if not self._closed:
                self._closed = True
                for job in self.jobs():
                    if job["status"] in ACTIVE:
                        self.cancel(job["id"])
        self._pool.shutdown(wait=wait, cancel_futures=True)


def get_online_analysis_manager(archive, library):
    """Cache on the same archive as the existing material parser queue."""
    with archive._guard:
        if not hasattr(archive, "_online_analysis"):
            archive._online_analysis = OnlineAnalysisManager(archive, library)
        return archive._online_analysis
