"""How well each source performs: postings fetched, jobs kept, how many are relevant, and how many no other source found."""
from __future__ import annotations

import collections

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Job, JobSource
from app.services.job_matching.preferences import Preferences

LABELS = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "smartrecruiters": "SmartRecruiters",
          "amazon": "Amazon", "atlassian": "Atlassian", "oraclehcm": "Oracle HCM", "workday": "Workday",
          "remotive": "Remotive", "remoteok": "Remote OK", "jobicy": "Jobicy", "jobmail": "Alert email",
          "adzuna": "Adzuna", "jooble": "Jooble", "careerjet": "Careerjet", "jsearch": "Google for Jobs (JSearch)",
          "manual": "Manual"}


def label(source: str, external_id: str = "") -> str:
    if source == "jobmail" and ":" in external_id:
        return f"Alert email ({external_id.split(':')[0].title()})"
    return LABELS.get(source, source)


def source_report(db: Session, prefs: Preferences) -> list[dict]:
    jobs = db.scalars(select(Job).where(Job.active.is_(True))).all()
    by: dict[str, list[Job]] = collections.defaultdict(list)
    for j in jobs:
        for name in {label(s.source, s.external_id) for s in j.sources}:
            by[name].append(j)
    rows = []
    for name, js in by.items():
        relevant = [j for j in js if j.eligibility != "rejected" and (j.score or 0) >= 55]
        alertable = [j for j in js if j.eligibility == "eligible" and (j.score or 0) >= prefs.min_match_score]
        unique = [j for j in js if len({label(s.source, s.external_id) for s in j.sources}) == 1]
        rows.append({"source": name, "kept": len(js), "relevant": len(relevant), "alertable": len(alertable), "unique": len(unique)})
    return sorted(rows, key=lambda r: (-r["alertable"], -r["relevant"]))


def format_report(rows: list[dict]) -> str:
    lines = [f"{'source':30} {'kept':>6} {'55+':>5} {'alert':>6} {'unique':>7}"]
    lines += [f"{r['source'][:30]:30} {r['kept']:>6} {r['relevant']:>5} {r['alertable']:>6} {r['unique']:>7}" for r in rows]
    return "\n".join(lines)
