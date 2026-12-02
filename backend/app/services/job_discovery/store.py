"""Persistence of discovered jobs: dedup, source association, history."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Company, Job, JobSource
from app.services.job_discovery.base import RawJob
from app.services.job_discovery.text import normalise_title
from app.services.job_discovery.watchlist import AGGREGATORS, INDIA_MANUAL, MANUAL, VERIFIED, WORKDAY_BLOCKED


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def _discovered_rows(known: set[str]) -> list[tuple]:
    """Boards found by `discover` (config/boards.json). Hand-curated entries always win on name or board."""
    import json

    from app.core.config import get_settings
    path = get_settings().boards_path
    if not path.is_file():
        return []
    taken = {(v[1], v[2]) for v in VERIFIED}
    rows = []
    for b in json.loads(path.read_text()).get("boards", []):
        if b["name"] in known or (b["ats"], b["token"]) in taken:
            continue
        rows.append((b["name"], b["ats"], b["token"], "india" if b.get("relevant") else "global", 4, True))
        known.add(b["name"])
    return rows


def seed_companies(db: Session) -> int:
    n = 0
    have = {c.name: c for c in db.scalars(select(Company))}
    curated = [(*v, True) for v in VERIFIED] + [(*a, True) for a in AGGREGATORS] + [
        (m, "manual", "", "india" if m in INDIA_MANUAL else "global", 5, False) for m in MANUAL]
    rows = curated + _discovered_rows({r[0] for r in curated})
    for c in have.values():
        if c.ats == "workday" and c.name in WORKDAY_BLOCKED and c.enabled:
            c.enabled = False
            c.last_error = "Workday answers non-browser clients with a Cloudflare bot challenge; use the career link"
    for name, ats, token, region, prio, enabled in rows:
        if name in have:
            c = have[name]
            if enabled:
                # the curated list is the source of truth for where a company's board is and how important it is
                moved = (c.ats, c.board_token) != (ats, token)
                if c.ats == "manual" or (moved and (c.last_ok_at is None or (c.last_error or "").startswith("disabled after"))):
                    c.enabled = True
                c.ats, c.board_token, c.region, c.priority = ats, token, region, prio
            continue
        db.add(Company(name=name, slug=slugify(name), ats=ats, board_token=token, region=region,
                       priority=prio, enabled=enabled))
        n += 1
    db.commit()
    return n


def dedup_key(company_slug: str, title: str, location: str) -> str:
    primary_loc = re.split(r"[;|/]", location)[0]
    primary_loc = re.sub(r"[^a-z ]+", "", primary_loc.lower()).strip()
    raw = f"{company_slug}|{normalise_title(title)}|{primary_loc}"
    return hashlib.sha256(raw.encode()).hexdigest()[:40]


def upsert_job(db: Session, company: Company, raw: RawJob, now: datetime | None = None) -> tuple[Job, bool]:
    """Insert or refresh a canonical job. Returns (job, created)."""
    now = now or datetime.now(timezone.utc)
    key = dedup_key(company.slug, raw.title, raw.location)
    job = db.scalar(select(Job).where(Job.dedup_key == key))
    if job is None:
        # same posting under a different title/location spelling: match by source id or URL
        sid = db.scalar(select(JobSource).where(JobSource.source == raw.source,
                                                JobSource.external_id == raw.external_id)) if raw.external_id else None
        job = sid.job if sid else db.scalar(select(Job).where(Job.apply_url == raw.url))
    created = job is None
    if created:
        job = Job(dedup_key=key, company_id=company.id, title=raw.title, title_norm=normalise_title(raw.title),
                  apply_url=raw.url, first_seen_at=now)
        db.add(job)
    job.location, job.description = raw.location, raw.description_text or job.description
    if raw.url and raw.url != job.apply_url and raw.source == (job.sources[0].source if job.sources else raw.source):
        job.apply_url = raw.url   # a source can change or fix its link (signed alert links, moved postings)
    job.external_id = raw.external_id or job.external_id
    job.posted_at = raw.posted_at or job.posted_at
    job.last_seen_at, job.active = now, True
    if job.status == "expired":
        job.status = "discovered"
    db.flush()
    src = db.scalar(select(JobSource).where(JobSource.job_id == job.id, JobSource.source == raw.source,
                                            JobSource.external_id == raw.external_id))
    if src is None:
        db.add(JobSource(job_id=job.id, source=raw.source, external_id=raw.external_id, url=raw.url))
    else:
        src.seen_at, src.url = now, raw.url
    return job, created


_SUFFIXES = re.compile(r"\b(private|pvt|limited|ltd|llc|llp|inc|incorporated|corp|corporation|co|gmbh|plc|"
                       r"technologies|technology|tech|solutions|services|software|labs|india|global|group|the|development|centres?|centers?|"
                       r"private limited|operations|systems|consulting|digital)\b\.?", re.I)


def company_key(name: str) -> str:
    """'Amazon Development Centre (India) Pvt. Ltd.' and 'Amazon' compare equal enough: drop legal and filler words."""
    n = re.sub(r"\(.*?\)", " ", name.lower())
    n = _SUFFIXES.sub(" ", n)
    return re.sub(r"[^a-z0-9]+", "", n) or re.sub(r"[^a-z0-9]+", "", name.lower())


def canonical_company(db: Session, name: str) -> Company:
    """Match an employer named by a feed or an email to a company we already track, so the same job from two sources
    becomes one record; otherwise create a disabled row (it is never scanned directly)."""
    name = re.sub(r"\s+", " ", name).strip()[:200]
    exact = db.scalar(select(Company).where(Company.name == name))
    if exact:
        return exact
    key = company_key(name)
    if len(key) >= 3:
        for c in db.scalars(select(Company)):
            if company_key(c.name) == key:
                return c
    c = Company(name=name, slug=slugify(name), ats="aggregator", board_token="", enabled=False, priority=6)
    db.add(c)
    db.flush()
    return c


def retire_sources(db: Session) -> dict:
    """Sources that were switched off (watchlist.RETIRED_SOURCES, RETIRED_ALERT_SITES): disable their company rows,
    retire jobs only they found and drop them from jobs found elsewhere too, so a removed source disappears from the
    page, the report and alerts at the next scan."""
    from app.services.job_discovery.watchlist import RETIRED_ALERT_SITES, RETIRED_SOURCES
    out = {"companies": 0, "jobs": 0}
    for c in db.scalars(select(Company).where(Company.ats.in_(RETIRED_SOURCES), Company.enabled.is_(True))):
        c.enabled, c.last_error = False, "source removed"
        out["companies"] += 1

    def retired(x) -> bool:
        return x.source in RETIRED_SOURCES or (x.source == "jobmail" and x.external_id.split(":")[0] in RETIRED_ALERT_SITES)

    for job in db.scalars(select(Job).where(Job.active.is_(True))):
        gone = [x for x in job.sources if retired(x)]
        if not gone:
            continue
        kept = [x for x in job.sources if not retired(x)]
        if not kept:
            job.active = False
            if job.status == "discovered":
                job.status = "expired"
            out["jobs"] += 1
            continue
        if job.apply_url in {x.url for x in gone}:
            job.apply_url = kept[0].url
        for x in gone:
            job.sources.remove(x)
    db.commit()
    return out
