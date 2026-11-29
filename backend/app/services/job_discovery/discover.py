"""Find which public job boards exist for a list of companies, and keep the ones that hire in India or remotely.

Candidates come from (1) the Y Combinator companies-hiring dataset (yc-oss.github.io, public JSON) restricted to
companies that hire remotely or in India, and (2) config/company_names.txt, one company per line, edited by you.
Each name is tried as a board slug on Greenhouse, Lever, Ashby and SmartRecruiters through the shared HostLimiter.
Results are merged into config/boards.json, which the scan reads."""
from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.services.job_discovery.base import HostLimiter, make_client
from app.services.job_matching import eligibility as elig

log = logging.getLogger(__name__)
YC_URL = "https://yc-oss.github.io/api/companies/hiring.json"
YC_REGIONS = {"Remote", "Partly Remote", "Fully Remote", "India", "South Asia", "Asia"}


def slug_variants(name: str, website: str = "") -> list[str]:
    base = re.sub(r"\(.*?\)|[^a-z0-9 ]", "", name.lower()).strip()
    out = [base.replace(" ", ""), base.replace(" ", "-"), base.split(" ")[0] if base else ""]
    host = urlparse(website).netloc.lower().removeprefix("www.") if website else ""
    if host:
        out.append(host.split(".")[0])
    seen, res = set(), []
    for s in out:
        if len(s) > 2 and s not in seen:
            seen.add(s)
            res.append(s)
    return res[:4]


def candidates(client: httpx.Client, names_file: Path | None) -> list[tuple[str, str]]:
    out: dict[str, str] = {}
    try:
        for co in client.get(YC_URL, timeout=60).json():
            if YC_REGIONS & set(co.get("regions") or []):
                out[co["name"]] = co.get("website", "")
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("could not load the YC dataset: %s", exc)
    if names_file and names_file.is_file():
        for line in names_file.read_text().splitlines():
            line = line.split("#")[0].strip()
            if line:
                name, _, site = line.partition("|")
                out.setdefault(name.strip(), site.strip())
    return sorted(out.items())


def _relevant(locations: list[str]) -> int:
    prefs = elig.Preferences()
    n = 0
    for loc in locations:
        mode = elig.detect_work_mode(loc, "", None)
        ok, _ = elig.check_location(loc, "", mode, prefs)
        if ok == "yes" or (ok == "uncertain" and mode == "remote"):
            n += 1
    return n


def probe(client: httpx.Client, name: str, slug: str) -> list[dict]:
    hits = []
    tries = (("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
              lambda d: [(j.get("location") or {}).get("name", "") for j in d.get("jobs", [])]),
             ("lever", f"https://api.lever.co/v0/postings/{slug}?mode=json",
              lambda d: [(j.get("categories") or {}).get("location", "") or "" for j in d] if isinstance(d, list) else []),
             ("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
              lambda d: [(j.get("location") or "") + " " + " ".join(str(x.get("location", "") if isinstance(x, dict) else x)
                                                                   for x in (j.get("secondaryLocations") or []))
                         for j in d.get("jobs", [])]))
    for ats, url, locs in tries:
        try:
            r = client.get(url)
            if r.status_code != 200:
                continue
            locations = locs(r.json())
        except (httpx.HTTPError, ValueError):
            continue
        if locations:
            hits.append({"name": name, "ats": ats, "token": slug, "total": len(locations), "relevant": _relevant(locations)})
    return hits


def discover(out_path: Path, names_file: Path | None, workers: int = 16, limit: int | None = None) -> dict:
    client = make_client(HostLimiter())
    cands = candidates(client, names_file)[:limit]
    log.info("probing %d companies", len(cands))
    found: dict[str, dict] = {}
    if out_path.is_file():
        found = {f"{b['ats']}:{b['token']}": b for b in json.loads(out_path.read_text()).get("boards", [])}

    def work(item):
        name, site = item
        best: dict[str, dict] = {}
        for slug in slug_variants(name, site):
            for h in probe(client, name, slug):
                if h["relevant"] and (h["ats"] not in best or h["relevant"] > best[h["ats"]]["relevant"]):
                    best[h["ats"]] = h
        return list(best.values())

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for hits in pool.map(work, cands):
            for h in hits:
                found[f"{h['ats']}:{h['token']}"] = h
    boards = sorted(found.values(), key=lambda b: (-b["relevant"], b["name"].lower()))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"boards": boards}, indent=1))
    return {"candidates": len(cands), "boards": len(boards)}
