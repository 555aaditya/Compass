"""Workday career sites. Uses the public JSON feed the careers page itself loads (POST /wday/cxs/<tenant>/<site>/jobs).
Polite by design: one request at a time, a pause between requests, Retry-After honoured, and the list is pre-filtered
with the eligibility rules so only plausible postings cost a detail request. If Workday rate-limits us we stop."""
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

from app.services.job_discovery.base import RawJob, SourceError, get_json, post_json
from app.services.job_discovery.text import html_to_text

PAUSE = 0.6


def _posted(text: str, now: datetime) -> datetime | None:
    t = (text or "").lower()
    if "today" in t:
        return now
    if "yesterday" in t:
        return now - timedelta(days=1)
    m = re.search(r"(\d+)\+?\s*days?", t)
    return now - timedelta(days=int(m.group(1))) if m else None   # "Posted 30+ Days Ago" -> at least 30


class WorkdayAdapter:
    """board_token = "host|tenant|site", e.g. "nvidia.wd5.myworkdayjobs.com|nvidia|NVIDIAExternalCareerSite"."""
    name = "workday"
    PAGE, MAX = 20, 400

    def fetch(self, company: str, board_token: str, client: httpx.Client) -> list[RawJob]:
        from app.services.job_matching import eligibility
        from app.services.job_matching.preferences import Preferences
        host, tenant, site = (board_token.split("|") + ["", ""])[:3]
        root = f"https://{host}/wday/cxs/{tenant}/{site}"
        prefs, now = Preferences(), datetime.now(timezone.utc)
        applied: dict = {}
        # India filter: find the country facet from a first call, otherwise fall back to a text search
        first = post_json(client, f"{root}/jobs", {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
        for f in first.get("facets", []):
            for v in (f.get("values") or []):
                if f.get("facetParameter", "").lower().endswith("country") and (v.get("descriptor") or "").lower() == "india":
                    applied = {f["facetParameter"]: [v["id"]]}
        body_text = "" if applied else "India"
        postings, offset = [], 0
        while offset < self.MAX:
            time.sleep(PAUSE)
            d = post_json(client, f"{root}/jobs", {"appliedFacets": applied, "limit": self.PAGE, "offset": offset, "searchText": body_text})
            page = d.get("jobPostings", [])
            postings += page
            offset += self.PAGE
            if len(page) < self.PAGE or offset >= d.get("total", 0):
                break
        out = []
        for p in postings:
            location, title = p.get("locationsText", ""), p.get("title", "")
            posted = _posted(p.get("postedOn", ""), now)
            if eligibility.evaluate(title, location, "", posted, prefs).status == "rejected":
                continue
            desc, url, country = "", f"https://{host}/en-US/{site}{p.get('externalPath', '')}", ""
            try:
                time.sleep(PAUSE)
                info = get_json(client, f"{root}{p['externalPath']}", attempts=2).get("jobPostingInfo", {})
                desc = html_to_text(info.get("jobDescription", ""))
                url = info.get("externalUrl") or url
                location = info.get("location") or location
                if info.get("startDate"):
                    posted = datetime.strptime(info["startDate"][:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
                country = (info.get("country") or {}).get("descriptor", "") if isinstance(info.get("country"), dict) else ""
            except (SourceError, KeyError, ValueError):
                pass
            out.append(RawJob(source=self.name, external_id=(p.get("bulletFields") or [p.get("externalPath", "")])[0],
                              title=title, company=company, url=url, location=location, description_text=desc,
                              posted_at=posted, country=country))
        return out
