"""Apply what you marked on the jobs page: "applied" and "remove". The page syncs an encrypted feedback file to the
repo's `feedback` branch; each scan decrypts it with PAGE_PASSWORD and updates the job records before alerts run."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Application, Job
from app.snapshot.crypto import decrypt_json

log = logging.getLogger(__name__)
OPEN = ("discovered", "shortlisted", "resume_generated", "awaiting_approval")


def apply_feedback(db: Session, items: dict) -> dict:
    """items: {job_key: {"applied": bool, "removed": bool}}. Idempotent; returns counts of changes made."""
    keys = list(items)
    jobs = {j.dedup_key: j for j in db.scalars(select(Job).where(Job.dedup_key.in_(keys)))} if keys else {}
    changed = {"applied": 0, "removed": 0, "reopened": 0, "unknown": 0}
    for key, mark in items.items():
        job = jobs.get(key)
        if job is None:
            changed["unknown"] += 1
            continue
        if mark.get("removed"):
            if job.status != "not_interested":
                job.status = "not_interested"
                db.add(Application(job_id=job.id, status="not_interested", note="removed on the jobs page"))
                changed["removed"] += 1
        elif mark.get("applied"):
            if job.status in OPEN:
                job.status = "applied"
                from datetime import datetime, timezone
                job.applied_at = job.applied_at or datetime.now(timezone.utc)
                db.add(Application(job_id=job.id, status="applied", note="marked on the jobs page"))
                changed["applied"] += 1
        elif job.status in ("applied", "not_interested") and any(
                a.note.endswith("on the jobs page") for a in db.scalars(select(Application).where(Application.job_id == job.id))):
            job.status = "discovered"   # unticked on the page (only undoes what the page itself set)
            changed["reopened"] += 1
    db.commit()
    return changed


def load_feedback_file(path: Path, password: str) -> dict:
    if not path.is_file() or not password:
        return {}
    try:
        data = decrypt_json(json.loads(path.read_text()), password)
        return data.get("items", {})
    except Exception as exc:  # noqa: BLE001  a bad or stale file must never break a scan
        log.warning("could not read page feedback: %s", type(exc).__name__)
        return {}
