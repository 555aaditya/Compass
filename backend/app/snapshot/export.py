"""Static, read-only jobs page. Public posting data plus score only: nothing derived from the private wiki."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Job
from app.services.job_discovery.report import label

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Compass jobs</title><meta name="robots" content="noindex,nofollow">
<style>:root{color-scheme:light dark;font-family:system-ui,sans-serif}body{margin:0 auto;max-width:1600px;padding:16px}
input,select{padding:6px;margin:0 6px 8px 0}table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:6px 8px;border-top:1px solid #8884;vertical-align:top}
.nw{white-space:nowrap}td.loc{max-width:320px}
.s{font-weight:600}.excellent{color:#059669}.strong{color:#0284c7}.moderate{color:#d97706}small{color:#888}a{color:#4f46e5}</style></head><body>
<h1>Compass jobs</h1><p><small id="meta"></small></p>
<input id="q" placeholder="Search"><select id="min"><option value="0">Any score</option><option value="70" selected>70+</option><option value="85">85+</option></select>
<select id="el"><option value="">Eligible + uncertain</option><option>eligible</option></select>
<table><thead><tr><th>Score</th><th>Company</th><th>Role</th><th>Location</th><th class="nw">Source</th><th class="nw">Found</th></tr></thead><tbody id="rows"></tbody></table>
<script>
let D;const $=id=>document.getElementById(id),esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function draw(){const q=$("q").value.toLowerCase(),m=+$("min").value,e=$("el").value;
$("rows").innerHTML=D.jobs.filter(j=>(j.score??0)>=m&&(!e||j.eligibility===e)&&(j.company+j.title+j.location).toLowerCase().includes(q)).map(j=>
`<tr><td class="s ${esc(j.category)}">${Math.round(j.score)}</td><td>${esc(j.company)}</td><td><a href="${esc(j.apply_url)}" rel="noopener noreferrer" target="_blank">${esc(j.title)}</a>${j.eligibility==="uncertain"?" <small>(uncertain)</small>":""}</td><td class="loc">${esc(j.location)} <small>${esc(j.work_mode)}</small>${j.relocation?" <small><b>relocation offered</b></small>":""}</td><td class="nw"><small>${esc(j.source)}</small></td><td class="nw">${esc(j.found)}</td></tr>`).join("")}
fetch("jobs.json?t="+Date.now(),{cache:"no-store"}).then(r=>r.json()).then(d=>{D=d;$("meta").textContent=`Snapshot generated ${d.generated_at} (updates when the scheduled scan runs, not live). ${d.jobs.length} jobs.`;draw()});
["q","min","el"].forEach(i=>$(i).addEventListener("input",draw));
</script></body></html>"""


def export_snapshot(db: Session, out_dir: Path, min_score: float = 55, per_company: int = 6) -> int:
    jobs = db.scalars(select(Job).where(Job.active.is_(True), Job.eligibility.in_(["eligible", "uncertain"]),
                                        Job.score >= min_score).order_by(Job.score.desc())).all()
    from app.services.job_discovery.aggregators import AGGREGATOR_SOURCES  # their terms forbid republishing
    count: dict[int, int] = {}
    kept = []
    for j in jobs:
        if any(src.source in AGGREGATOR_SOURCES for src in j.sources) or count.get(j.company_id, 0) >= per_company:
            continue
        count[j.company_id] = count.get(j.company_id, 0) + 1
        kept.append(j)
    jobs = kept
    rows = [{"company": j.company.name, "title": j.title, "location": j.location, "work_mode": j.work_mode,
             "score": j.score, "category": j.category, "eligibility": j.eligibility, "apply_url": j.apply_url,
             "found": j.first_seen_at.strftime("%Y-%m-%d"),
             "relocation": ((j.analysis or {}).get("location_compatibility") or {}).get("status") == "abroad",
             "source": ", ".join(sorted({label(src.source, src.external_id) for src in j.sources}))}
            for j in jobs]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "jobs.json").write_text(json.dumps({"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                                                   "jobs": rows}, indent=1))
    (out_dir / "index.html").write_text(PAGE, encoding="utf-8")
    return len(rows)


def export_full(db: Session, out_dir: Path, password: str, repo: str, min_score: float = 55, min_tier: int = 3) -> int:
    """Every job scoring min_score+ that passes the rules, from every source and with no per-company cap, encrypted with
    the page password so alert-email and search-API jobs are not republished in the open. Removed jobs are left out."""
    from app.snapshot.crypto import encrypt_json
    jobs = db.scalars(select(Job).where(Job.active.is_(True), Job.eligibility.in_(["eligible", "uncertain"]),
                                        Job.score >= min_score, Job.status != "not_interested")
                      .order_by(Job.score.desc())).all()
    jobs = [j for j in jobs if (j.analysis or {}).get("company_tier", 3) <= min_tier]
    rows = [{"key": j.dedup_key, "tier": (j.analysis or {}).get("company_tier", 3), "company": j.company.name, "title": j.title, "location": j.location, "work_mode": j.work_mode,
             "score": j.score, "category": j.category, "eligibility": j.eligibility, "status": j.status,
             "apply_url": j.apply_url, "found": j.first_seen_at.strftime("%Y-%m-%d"),
             "relocation": ((j.analysis or {}).get("location_compatibility") or {}).get("status") == "abroad",
             "why": "; ".join((j.analysis or {}).get("why_matches", [])[:2])[:220],
             "source": ", ".join(sorted({label(src.source, src.external_id) for src in j.sources}))} for j in jobs]
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "jobs": rows}
    (out_dir / "jobs.enc.json").write_text(json.dumps(encrypt_json(payload, password)))
    page = (Path(__file__).with_name("page.html")).read_text(encoding="utf-8").replace("__REPO__", repo)
    (out_dir / "index.html").write_text(page, encoding="utf-8")
    stale = out_dir / "jobs.json"
    if stale.exists():
        stale.unlink()   # never leave the old open list next to the locked one
    return len(rows)
