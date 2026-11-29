"""Official job-search APIs: Adzuna, Jooble, Careerjet, and Google-for-Jobs data through JSearch (RapidAPI).

Each runs the keyword searches in `search_queries` (config/preferences.yml) for India, within a per-scan request
budget, and returns every posting with its real employer. Without a key a source is skipped quietly. Their terms
expect you to link to them and not republish, so these jobs are kept off the public Pages snapshot."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import httpx

from app.services.job_discovery.base import RawJob, SourceError, get_json, post_json
from app.services.job_discovery.greenhouse import parse_dt
from app.services.job_discovery.text import html_to_text

log = logging.getLogger(__name__)


class _SearchAdapter:
    name = ""
    key_fields: tuple[str, ...] = ()
    budget_field = ""

    def __init__(self) -> None:
        self.keys: dict[str, str] = {}
        self.queries: list[str] = []
        self.budget = 0
        self.freshness_days = 14

    def load_state(self, db, settings, prefs) -> None:
        self.keys = {f: getattr(settings, f, "") for f in self.key_fields}
        self.queries = list(prefs.search_queries)
        self.budget = int(getattr(settings, self.budget_field, 0))
        self.freshness_days = prefs.freshness_days

    def configured(self) -> bool:
        return all(self.keys.get(f) for f in self.key_fields)

    def fetch(self, company: str, board_token: str, client: httpx.Client) -> list[RawJob]:
        if not self.configured():
            log.info("%s: no API key configured, skipped", self.name)
            return []
        out: dict[str, RawJob] = {}
        used = 0
        for q in self.queries:
            page = 1
            while used < self.budget:
                used += 1
                try:
                    jobs, more = self.search(client, q, page)
                except SourceError as exc:
                    if not out:
                        raise
                    log.warning("%s: stopping after an error: %s", self.name, exc)
                    return list(out.values())
                for j in jobs:
                    out.setdefault(j.external_id or j.url, j)
                if not more or page >= 3:
                    break
                page += 1
            if used >= self.budget:
                break
        return list(out.values())

    def search(self, client: httpx.Client, query: str, page: int) -> tuple[list[RawJob], bool]:
        raise NotImplementedError


class AdzunaAdapter(_SearchAdapter):
    """https://developer.adzuna.com: GET /v1/api/jobs/in/search/{page}."""
    name, key_fields, budget_field = "adzuna", ("adzuna_app_id", "adzuna_app_key"), "adzuna_max_requests"
    PER_PAGE = 50

    def search(self, client, query, page):
        d = get_json(client, f"https://api.adzuna.com/v1/api/jobs/in/search/{page}", params={
            "app_id": self.keys["adzuna_app_id"], "app_key": self.keys["adzuna_app_key"], "what": query,
            "results_per_page": self.PER_PAGE, "max_days_old": self.freshness_days, "sort_by": "date",
            "content-type": "application/json"})
        jobs = [RawJob(source=self.name, external_id=str(r.get("id", "")), title=html_to_text(r.get("title", "")),
                       company=(r.get("company") or {}).get("display_name", ""), url=r.get("redirect_url", ""),
                       location=(r.get("location") or {}).get("display_name", ""),
                       description_text=html_to_text(r.get("description", "")), posted_at=parse_dt(r.get("created")),
                       country="India") for r in d.get("results", [])]
        return jobs, len(jobs) == self.PER_PAGE


class JoobleAdapter(_SearchAdapter):
    """https://jooble.org/api/about: POST /api/{key}."""
    name, key_fields, budget_field = "jooble", ("jooble_api_key",), "jooble_max_requests"

    def search(self, client, query, page):
        d = post_json(client, f"https://jooble.org/api/{self.keys['jooble_api_key']}",
                      {"keywords": query, "location": "India", "page": str(page)}, attempts=2, backoff=2.0)
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.freshness_days)
        jobs = []
        for r in d.get("jobs", []):
            posted = parse_dt((r.get("updated") or "")[:19])
            posted = posted.replace(tzinfo=timezone.utc) if posted and posted.tzinfo is None else posted
            if posted and posted < cutoff:
                continue
            jobs.append(RawJob(source=self.name, external_id=str(r.get("id", "")), title=html_to_text(r.get("title", "")),
                               company=r.get("company", ""), url=r.get("link", ""), location=r.get("location", ""),
                               description_text=html_to_text(r.get("snippet", "")), posted_at=posted, country="India"))
        return jobs, bool(d.get("jobs")) and d.get("totalCount", 0) > page * len(d.get("jobs", []))


class CareerjetAdapter(_SearchAdapter):
    """Careerjet public search API (affiliate id). It requires a Referer naming the calling page (we send the public
    jobs page) and asks for the end user's IP and user agent; we send ours."""
    name, key_fields, budget_field = "careerjet", ("careerjet_affid",), "careerjet_max_requests"

    def load_state(self, db, settings, prefs) -> None:
        super().load_state(db, settings, prefs)
        self.referer = getattr(settings, "careerjet_referer", "")

    def search(self, client, query, page):
        d = get_json(client, "http://public.api.careerjet.net/search", params={
            "locale_code": "en_IN", "keywords": query, "location": "India", "affid": self.keys["careerjet_affid"],
            "sort": "date", "pagesize": 99, "page": page, "user_ip": "0.0.0.0",
            "user_agent": "compass-job-finder/1.0"},
            headers={"Referer": getattr(self, "referer", "") or "https://555aaditya.github.io/Compass/"})
        if d.get("type") not in (None, "JOBS"):
            return [], False
        jobs = [RawJob(source=self.name, external_id=r.get("url", ""), title=html_to_text(r.get("title", "")),
                       company=r.get("company", ""), url=r.get("url", ""), location=r.get("locations", ""),
                       description_text=html_to_text(r.get("description", "")),
                       posted_at=_rfc_date(r.get("date")), country="India") for r in d.get("jobs", [])]
        return jobs, page < int(d.get("pages", 1) or 1)


def _rfc_date(s: str | None) -> datetime | None:
    from email.utils import parsedate_to_datetime
    try:
        return parsedate_to_datetime(s) if s else None
    except (TypeError, ValueError):
        return None


class JSearchAdapter(_SearchAdapter):
    """Google-for-Jobs results via JSearch on RapidAPI (covers postings from LinkedIn, Naukri, Workday and company
    sites, with full descriptions). Paid beyond a small free tier, so the per-scan budget is low by default."""
    name, key_fields, budget_field = "jsearch", ("jsearch_api_key",), "jsearch_max_requests"

    def search(self, client, query, page):
        # /search was retired; /search-v2 returns {"data": {"jobs": [...], "cursor": ...}}, 10 jobs per request.
        # One request per query: the free plan is 200 requests a month.
        d = get_json(client, "https://jsearch.p.rapidapi.com/search-v2", params={
            "query": f"{query} in India", "num_pages": 1, "country": "in",
            "date_posted": "week" if self.freshness_days <= 7 else "month"},
            headers={"x-rapidapi-key": self.keys["jsearch_api_key"], "x-rapidapi-host": "jsearch.p.rapidapi.com"})
        data = d.get("data") or {}
        rows = data.get("jobs", []) if isinstance(data, dict) else data
        jobs = []
        for r in rows or []:
            exp = r.get("job_required_experience") or {}
            notes = []
            if exp.get("no_experience_required"):
                notes.append("No experience required. Freshers welcome.")
            elif exp.get("required_experience_in_months"):
                notes.append(f"Requires {exp['required_experience_in_months'] / 12:g} years of experience.")
            loc = r.get("job_location") or ", ".join(x for x in (r.get("job_city"), r.get("job_state"), r.get("job_country")) if x)
            jobs.append(RawJob(source=self.name, external_id=str(r.get("job_id", "")), title=r.get("job_title", ""),
                               company=r.get("employer_name", ""), url=r.get("job_apply_link") or r.get("job_google_link", ""),
                               location=loc + (" (Remote)" if r.get("job_is_remote") else ""),
                               description_text="\n".join(notes + [r.get("job_description") or ""]),
                               posted_at=parse_dt(r.get("job_posted_at_datetime_utc")),
                               remote_flag=True if r.get("job_is_remote") else None, country=r.get("job_country", "")))
        return jobs, False
