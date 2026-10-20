"""Durable, bounded online acquisition followed by the existing analysis workflow.

Every request owns its selection and progress. Saved originals and parser jobs
are reused after an explicit retry; no local company is substituted on failure.
"""
from __future__ import annotations

import copy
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

from .company_sources import Candidate, Company, MaterialDiscovery, download_candidate
from .domain import DocumentMeta
from .limits import MAX_BATCH_BYTES
from .material_selection import (
    FINANCIAL_COMPARISON_TYPES,
    RESEARCH_SELECTION_TYPES,
    compatible_financial_period,
    financial_candidates,
    recommend_materials,
    research_candidates,
)

ACTIVE = {"queued", "running"}
MODES = {"financial", "research", "comprehensive"}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _mapping(value):
    return asdict(value) if is_dataclass(value) else dict(value)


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
    financial_count, report_count = int(spec.get("financial_count", 2)), int(spec.get("report_count", 2))
    comparison = spec.get("financial_comparison_type", "auto")
    research_selection = spec.get("research_selection", "latest_nearby")
    if comparison not in FINANCIAL_COMPARISON_TYPES:
        raise ValueError("请选择有效的财报比较类型")
    if research_selection not in RESEARCH_SELECTION_TYPES:
        raise ValueError("请选择有效的研报选材方式")
    financial_only_synthesis = spec["mode"] == "comprehensive" and comparison == "annual_interim"
    if financial_count not in {1, 2} or not (0 if financial_only_synthesis else 1) <= report_count <= 6:
        raise ValueError("财报最多选两份，研报最多选六份")
    if comparison == "annual_interim" and (spec["mode"] != "comprehensive" or financial_count != 2):
        raise ValueError("年度与季报经营研判请使用综合分析，并计划选取两份财报")
    normalized = {"request_id": request, "mode": spec["mode"], "company": company,
            "cutoff": str(cutoff), "end_date": str(end), **starts,
            "financial_count": financial_count, "report_count": report_count}
    # Do not append defaults to old specifications: their persisted request
    # fingerprints must remain identical when a client retries after upgrade.
    for key in ("material_start", "material_end", "financial_comparison_type", "research_selection"):
        if key in spec:
            normalized[key] = (str(end) if key == "material_end" else
                starts["financial_start"] if key == "material_start" else spec[key])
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
        return json.loads(row[0]) if row else None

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
        with self.archive._db() as db:
            db.execute("UPDATE online_analysis_jobs SET status=?,value=? WHERE id=?",
                       (job["status"], _json(job), job["id"]))

    def _event(self, job, stage, message):
        job["stage"] = stage
        job["events"].append({"at": _now(), "stage": stage, "message": message})
        self._save(job)

    def submit(self, supplied):
        spec = _normalize(supplied)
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
                while time.monotonic() < retry_at:
                    self._checkpoint(job["id"], deadline)
                    time.sleep(min(0.05, retry_at - time.monotonic()))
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
                if metadata.company not in aliases or metadata.kind != candidate.kind:
                    raise ValueError("下载原文的公司或资料类型与所选目标不一致")
                if metadata.published_at is None or metadata.date_conflict:
                    raise ValueError("原文发布日期缺失或与目录冲突，未进入分析")
                if not date.fromisoformat(job["spec"]["financial_start" if candidate.kind == "disclosure" else "report_start"]) <= metadata.published_at <= date.fromisoformat(job["spec"]["end_date"]):
                    raise ValueError("原文核验后的发布日期超出本次资料范围或历史截止日")
                if candidate.kind == "disclosure" and _filing_period(candidate) != _filing_period(metadata):
                    raise ValueError("原文标题报告期与候选目录不一致，未用该份财报替代所选期间")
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
            material.setdefault("failures", []).append({"at": _now(), "attempt": job["attempt"], "message": str(error)})
            self._event(job, "候选资料未就绪", f"《{candidate.title}》：{error}。将检查其余合格候选。")
            return None

    def _collect(self, job, kind, count, deadline):
        candidates = self._search(job, kind, deadline)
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
        selected, seen_hashes, main_period, attempted = [], set(), None, 0
        # A finite candidate budget prevents a stream of broken links extending a run indefinitely.
        for candidate in candidates:
            if kind == "disclosure" and main_period:
                period = _filing_period(candidate)
                if not compatible_financial_period(period, main_period, comparison):
                    continue
            if attempted >= max(12, count * 3):
                break
            attempted += 1
            material = self._material(job, candidate, deadline)
            if material is None:
                continue
            digest = material.get("sha256") or material.get("provenance", {}).get("sha256")
            if material["document_id"] in selected or (digest and digest in seen_hashes):
                material.update(message="与已选原文重复，未作为独立材料比较")
                self._save(job)
                continue
            job["selected_bytes"] = job.get("selected_bytes", 0) + material.get("bytes", 0)
            if job["selected_bytes"] > MAX_BATCH_BYTES:
                raise ValueError("本次选定资料合计超过 1GB，尚未开始分析；原件保留，请减少资料数量后新建分析。")
            selected.append(material["document_id"])
            if digest:
                seen_hashes.add(digest)
            if kind == "disclosure" and main_period is None:
                main_period = _filing_period(candidate)
            if len(selected) >= count:
                break
        label = "完整财报" if kind == "disclosure" else "研报全文"
        if not selected:
            raise ValueError(f"未取得可用的{label}，尚未开始分析。请检查网络、调整日期或上传原件。")
        selected_materials = [row for row in job["materials"] if row.get("document_id") in selected
                              and row.get("status") == "ready"]
        actual_main = next(row for row in selected_materials if row["document_id"] == selected[0])
        expected = candidates[0] if candidates else None
        actual_candidate = Candidate(**actual_main["candidate"])
        fell_back = expected and (kind == "disclosure" and _filing_period(expected) != _filing_period(actual_candidate)
            or kind == "report" and expected.id != actual_candidate.id)
        if fell_back:
            actual_period = _filing_period(actual_candidate) if kind == "disclosure" else None
            period_label = f"{actual_period[0]}{actual_period[1]}" if actual_period else actual_candidate.published_at
            actual_publication = (actual_main.get("metadata") or {}).get("published_at") or actual_candidate.published_at
            job["gaps"].append(f"最新材料《{expected.title}》未取得可用原文，本次实际主材料为《{actual_candidate.title}》（{period_label}，公开日{actual_publication}）；结论不覆盖缺失的最新资料。")
        if len(selected) < count:
            reason = ("未取得最新季报及其上一完整年度年报，不以其他年份替代，也不将年报与季报直接作同比"
                      if comparison == "annual_interim" else "同类型跨年的可比财报不足，不将季度与年度混作同比") if kind == "disclosure" else "其余候选未取得或核验通过全文"
            job["gaps"].append(f"计划 {count} 份{label}，实际可用 {len(selected)} 份；{reason}。已按实际资料开展分析。")
        if len(selected) == 1:
            job["warnings"].append("当前仅有一篇研报，开展单篇观点与依据分析，不制造前后变化。" if kind == "report"
                                   else "当前仅有一份财报，本次不进行两份财报之间的跨期比较。")
        selected_candidates = [{**row["candidate"], "published_at": (row.get("metadata") or {}).get("published_at")
                                or row["candidate"]["published_at"]} for row in selected_materials]
        plan = recommend_materials(selected_candidates, comparison, len(selected), kind=kind)
        # Keep actual document identity beside the source recommendation; gaps
        # describe the requested count rather than claiming a partial pair works.
        plan["document_ids"] = list(selected)
        plan["requested_count"] = count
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
        for candidate_id in plan["candidate_ids"]:
            self._checkpoint(job["id"], deadline)
            if len(selected) >= 6:
                job["warnings"].append("历史参考财报最多补充 6 份；其余期间仍列缺口，可手动补充后重核。")
                break
            material = self._material(job, by_id[candidate_id], deadline)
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
            if spec["mode"] in {"financial", "comprehensive"}:
                financial = self._collect(job, "disclosure", spec["financial_count"], deadline)
            if spec.get("financial_comparison_type") == "annual_interim" and len(financial) != 2:
                raise ValueError("未取得完整年报与其下一会计年的季报组合，尚未启动综合经营分析；已保存的原件保留，可补充或重试。")
            if spec["mode"] in {"research", "comprehensive"} and spec["report_count"]:
                reports = self._collect(job, "report", spec["report_count"], deadline)
            supporting = []
            if spec.get("financial_comparison_type") == "annual_interim" and len(financial) == 2:
                supporting = self._operating_evidence(job, financial, deadline)
            if reports:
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
                notes = list(dict.fromkeys([summary,
                    *(f"《{row['report_title']}》（{row['report_published_at']}）时点参考：" +
                      ("；".join(f"《{source['title']}》，公开日{source['published_at']}" for source in row["available_sources"])
                       or "尚未取得核验通过的原件") for row in (job.get("evidence_plan") or {}).get("plans", [])),
                    *job["gaps"], *job["warnings"]]))
                run_id = self.archive.submit_analysis({"request_id": f"online-analysis:{identifier}",
                    "mode": spec["mode"], "company": spec["company"], "cutoff": spec["cutoff"],
                    "financial_document_ids": financial, "report_document_ids": reports,
                    "supporting_document_ids": supporting,
                    **{key: spec[key] for key in ("material_start", "material_end", "financial_comparison_type", "research_selection") if key in spec},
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
