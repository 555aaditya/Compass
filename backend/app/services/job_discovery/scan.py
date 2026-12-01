"""Scan orchestration: fetch -> filter -> upsert -> score. Each company is isolated so one failure never aborts a scan."""
from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Company, Job, JobSkill, JobSource, ScanHistory, UserSetting
from app.services.candidate_profile.sync import export_profile
from app.services.job_discovery.aggregators import AGGREGATOR_SOURCES
from app.services.job_discovery.base import BotChallengeError, SourceError, make_client
from app.services.job_discovery.store import canonical_company
from app.services.job_discovery.store import slugify
from app.services.job_discovery.registry import ADAPTERS
from app.services.job_discovery.store import upsert_job
from app.services.job_matching import eligibility as elig_mod
from app.services.job_matching.candidate_index import CandidateIndex
from app.services.job_matching.preferences import Preferences
from app.services.job_matching.requirements import extract_requirements
from app.services.job_matching.scoring import score_job
from app.services.job_matching.tiers import agency
from app.services.job_matching.settings import load_preferences

log = logging.getLogger(__name__)


def evaluate_job(db: Session, job: Job, idx: CandidateIndex, prefs: Preferences, remote_flag=None, country="") -> None:
    """Apply eligibility + scoring to a stored job and persist the result."""
    e = elig_mod.evaluate(job.title, job.location, job.description, job.posted_at, prefs,
                          remote_flag=remote_flag, country=country)
    if job.company and agency(job.company.name):
        e.reject("Recruiter or staffing agency, not the employer")
    job.eligibility, job.eligibility_reasons = e.status, e.reasons
    job.work_mode, job.experience_min, job.experience_max = e.work_mode, e.experience_min, e.experience_max
    reqs = extract_requirements(job.title, job.description)
    job.skills = [JobSkill(term=r.term, category=r.category, priority=r.priority) for r in reqs]
    if e.status == "rejected":
        job.score, job.category, job.analysis, job.score_breakdown = None, "rejected", {}, {}
        return
    res = score_job(title=job.title, description=job.description, posted_at=job.posted_at, reqs=reqs,
                    elig=e, idx=idx, prefs=prefs, company=job.company.name if job.company else "")
    job.score, job.category, job.score_breakdown, job.analysis = (
        res["score"], res["category"], res["breakdown"], res["analysis"])


def recheck_stored(db: Session, prefs: Preferences) -> int:
    """Re-check every listed job against the current rules on each scan. It can only take jobs out: a job a source
    never lists again (an alert email is read once) must not keep a verdict made under older rules or go stale."""
    n = 0
    for job in db.scalars(select(Job).where(Job.active.is_(True), Job.eligibility != "rejected")):
        e = elig_mod.evaluate(job.title, job.location, job.description, job.posted_at, prefs)
        if job.company and agency(job.company.name):
            e.reject("Recruiter or staffing agency, not the employer")
        if e.status == "rejected":
            job.eligibility, job.eligibility_reasons = "rejected", e.reasons
            job.score, job.category, job.analysis, job.score_breakdown = None, "rejected", {}, {}
            n += 1
    db.commit()
    return n


def _prepare_adapter(db: Session, c: Company, settings, n_workday: int):
    """A fresh adapter per company (adapters hold per-run state, and fetches run in threads)."""
    proto = ADAPTERS.get(c.ats)
    if proto is None:
        return None
    adapter = type(proto)()
    if hasattr(adapter, "load_state"):   # query feeds and the mailbox read their keys, queries and progress here
        adapter.load_state(db, settings, load_preferences(db))
    if adapter.name == "workday":   # incremental state: what is stored, and what was already judged
        adapter.pause, adapter.max_details = settings.workday_pause_seconds, settings.workday_max_details
        adapter.max_seconds = max(120.0, settings.workday_total_minutes * 60 / max(n_workday, 1))
        adapter.stored_ids = set(db.scalars(select(JobSource.external_id).join(Job).where(
            Job.company_id == c.id, JobSource.source == "workday")))
        row = db.get(UserSetting, f"seen:{c.id}")
        adapter.seen_ids = set(row.value.get("ids", [])) if row else set()
    return adapter


def _fetch_one(c: Company, adapter, client: httpx.Client):
    try:
        return adapter.fetch(c.name, c.board_token, client), None
    except SourceError as exc:
        return None, exc
    except Exception as exc:  # noqa: BLE001  one broken adapter must not take down the scan
        log.exception("unexpected error fetching %s", c.name)
        return None, SourceError(f"{type(exc).__name__}: {exc}")


def run_scan(db: Session, client: httpx.Client | None = None, only: list[str] | None = None) -> ScanHistory:
    scan = ScanHistory()
    db.add(scan)
    db.commit()
    own_client = client is None
    client = client or make_client()
    settings = get_settings()
    prefs = load_preferences(db)
    idx = CandidateIndex.from_profile(export_profile(db))
    idx.add_declared(prefs.declared_skills)
    now = datetime.now(timezone.utc)
    t_start = time.monotonic()
    results: dict[str, dict] = {}
    try:
        companies = [c for c in db.scalars(select(Company).where(Company.enabled.is_(True)).order_by(Company.priority, Company.id))
                     if (not only or c.name in only) and c.ats in ADAPTERS]
        n_workday = sum(1 for c in companies if c.ats == "workday")
        tasks = [(c, _prepare_adapter(db, c, settings, n_workday)) for c in companies]
        # Non-Workday boards are fetched in parallel (the shared HostLimiter keeps each host polite) and processed
        # straight away, so a slow or throttled Workday phase can never delay or lose their results.
        fetched: dict[int, tuple] = {}
        parallel = [(c, a) for c, a in tasks if a.name != "workday"]
        with ThreadPoolExecutor(max_workers=max(1, settings.scan_workers)) as pool:
            for (c, _), res in zip(parallel, pool.map(lambda t: _fetch_one(t[0], t[1], client), parallel)):
                fetched[c.id] = res
        log.info("fetch phase done in %.0fs for %d boards", time.monotonic() - t_start, len(parallel))
        t_proc = time.monotonic()

        def process_batch(batch):
            for c, adapter in batch:
                raws, exc = fetched[c.id]
                stat = {"fetched": 0, "new": 0, "kept": 0, "rejected": 0, "error": None, "reasons": {}}
                results[c.name] = stat
                if exc is not None:
                    rate_limited = "429" in str(exc)
                    if not rate_limited:
                        c.consecutive_failures += 1
                    c.last_error = str(exc)
                    stat["error"] = str(exc)
                    log.warning("source %s failed: %s", c.name, exc)
                    if ("HTTP 404" in str(exc) or "HTTP 422" in str(exc)) and c.consecutive_failures >= 3:
                        c.enabled = False   # the board is gone: stop asking
                        c.last_error = f"disabled after {c.consecutive_failures} failures: {exc}"
                    db.commit()
                    continue
                stat["fetched"] = len(raws)
                partial = bool(getattr(adapter, "partial", False))
                stat["partial"] = partial
                if adapter.name == "workday":
                    ids = sorted(adapter.seen_ids | adapter.processed_ids)
                    row = db.get(UserSetting, f"seen:{c.id}")
                    if row is None:
                        db.add(UserSetting(key=f"seen:{c.id}", value={"ids": ids}))
                    else:
                        row.value = {"ids": ids}
                seen_ids: set[int] = set()
                aggregated = adapter.name in AGGREGATOR_SOURCES
                for raw in raws:
                    if not raw.url or not raw.title or not raw.company:
                        continue  # missing required fields: never fabricate
                    e = elig_mod.evaluate(raw.title, raw.location, raw.description_text, raw.posted_at, prefs,
                                          remote_flag=raw.remote_flag, country=raw.country)
                    if agency(raw.company):
                        e.reject("Recruiter or staffing agency, not the employer")
                    if e.status == "rejected":
                        stat["rejected"] += 1
                        key = re.sub(r"\d+\+? years.*|\(.*|:.*", "", e.rejections[0]).strip() if e.rejections else "rejected"
                        stat["reasons"][key] = stat["reasons"].get(key, 0) + 1
                        # a job stored by an earlier scan under older rules must not stay "eligible"
                        if raw.external_id:
                            src = db.scalar(select(JobSource).where(JobSource.source == raw.source,
                                                                    JobSource.external_id == raw.external_id))
                            if src is not None and src.job.eligibility != "rejected":
                                stale = src.job
                                stale.eligibility, stale.eligibility_reasons = "rejected", e.reasons
                                stale.score, stale.category, stale.analysis, stale.score_breakdown = None, "rejected", {}, {}
                                stat["rejudged"] = stat.get("rejudged", 0) + 1
                        continue
                    owner = c
                    if aggregated:  # the real employer: an existing company when the name matches, else a disabled row
                        owner = canonical_company(db, raw.company)
                    job, created = upsert_job(db, owner, raw, now)
                    seen_ids.add(job.id)
                    evaluate_job(db, job, idx, prefs, raw.remote_flag, raw.country)
                    stat["kept"] += 1
                    stat["new"] += int(created)
                if hasattr(adapter, "save_state"):
                    adapter.save_state(db)
                if aggregated:
                    # search feeds and alert emails return a sample, so absence proves nothing: expire by age instead
                    cutoff = now - timedelta(days=prefs.freshness_days)
                    for job in db.scalars(select(Job).join(JobSource).where(JobSource.source == adapter.name,
                                                                         Job.active.is_(True))):
                        last = job.last_seen_at if job.last_seen_at.tzinfo else job.last_seen_at.replace(tzinfo=timezone.utc)
                        if last < cutoff:
                            job.active = False
                            if job.status == "discovered":
                                job.status = "expired"
                else:
                    # postings that vanished from a successfully fetched board are expired
                    for job in ([] if partial else db.scalars(select(Job).where(Job.company_id == c.id, Job.active.is_(True)))):
                        if job.id not in seen_ids:   # a partial fetch cannot prove a job disappeared
                            job.active = False
                            if job.status == "discovered":
                                job.status = "expired"
                log.info("source %s: fetched %s, kept %s, rejected %s%s", c.name, stat["fetched"], stat["kept"], stat["rejected"],
                         " (partial: rate limited or capped, continues next scan)" if partial else "")
                c.last_ok_at, c.consecutive_failures, c.last_error = now, 0, None
                db.commit()

        process_batch(parallel)
        # Workday rate-limits per address, so it runs one request at a time with a shared time budget, and a circuit
        # breaker: when several tenants in a row are refused outright, the rest are skipped until the next scan.
        wd_started, wd_refused = time.monotonic(), 0
        for c, a in [t for t in tasks if t[1].name == "workday"]:
            if wd_refused >= settings.workday_give_up_after or time.monotonic() - wd_started > settings.workday_total_minutes * 60:
                results[c.name] = {"fetched": 0, "new": 0, "kept": 0, "rejected": 0, "error": None, "reasons": {},
                                   "skipped": "Workday challenged or throttled this address, or the time budget is spent"}
                continue
            fetched[c.id] = _fetch_one(c, a, client)
            err = fetched[c.id][1]
            if isinstance(err, BotChallengeError):
                wd_refused = settings.workday_give_up_after   # a bot challenge applies to every tenant: stop now
            else:
                wd_refused = wd_refused + 1 if err is not None and "429" in str(err) else 0
            process_batch([(c, a)])
        removed = recheck_stored(db, prefs)
        log.info("process phase done in %.0fs; %d stored jobs no longer pass the current rules", time.monotonic() - t_proc, removed)
        scan.fetched = sum(r["fetched"] for r in results.values())
        scan.new_jobs = sum(r["new"] for r in results.values())
        scan.eligible = sum(r["kept"] for r in results.values())
        scan.status = "ok" if not all(r["error"] for r in results.values()) or not results else "failed"
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.exception("scan crashed")
        scan = db.merge(scan)
        scan.status, scan.error = "failed", str(exc)
    finally:
        if own_client:
            client.close()
    scan.source_results, scan.finished_at = results, datetime.now(timezone.utc)
    db.commit()
    return scan
