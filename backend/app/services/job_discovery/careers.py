"""Adapters for companies' own public career-site feeds (the JSON their pages load; robots.txt allows them)."""
from datetime import datetime, timezone

import httpx

from app.services.job_discovery.base import RawJob, get_json, with_department
from app.services.job_discovery.text import html_to_text


class AmazonAdapter:
    """amazon.jobs search feed, filtered to one country code (board_token, e.g. IND)."""
    name = "amazon"
    PAGE, MAX = 100, 2200

    def fetch(self, company: str, board_token: str, client: httpx.Client) -> list[RawJob]:
        out, offset = [], 0
        while offset < self.MAX:
            data = get_json(client, "https://www.amazon.jobs/en/search.json", params={
                "normalized_country_code[]": board_token or "IND", "result_limit": self.PAGE, "offset": offset, "sort": "recent"})
            jobs = data.get("jobs", [])
            for j in jobs:
                parts = [("", "description"), ("Basic qualifications:", "basic_qualifications"),
                         ("Preferred qualifications:", "preferred_qualifications")]
                desc = "\n\n".join((h + "\n" if h else "") + html_to_text(j.get(k) or "") for h, k in parts
                                    if (j.get(k) or "").strip())
                try:
                    posted = datetime.strptime(j.get("posted_date", ""), "%B %d, %Y").replace(tzinfo=timezone.utc)
                except ValueError:
                    posted = None
                out.append(RawJob(source=self.name, external_id=str(j.get("id_icims") or j.get("id")), title=j.get("title", ""),
                                  company=company, url="https://www.amazon.jobs" + j.get("job_path", ""),
                                  location=j.get("normalized_location") or j.get("location", ""),
                                  description_text=with_department(desc, j.get("job_category")),
                                  posted_at=posted, country=j.get("country_code", "") or ""))
            offset += self.PAGE
            if len(jobs) < self.PAGE or offset >= data.get("hits", 0):
                break
        return out


class AtlassianAdapter:
    name = "atlassian"

    def fetch(self, company: str, board_token: str, client: httpx.Client) -> list[RawJob]:
        out = []
        for j in get_json(client, "https://www.atlassian.com/endpoint/careers/listings"):
            post = j.get("portalJobPost") or {}
            html = " ".join(j.get(k) or "" for k in ("overview", "responsibilities", "qualifications"))
            try:
                posted = datetime.strptime(post.get("updatedDate", ""), "%Y-%m-%d %I:%M %p").replace(tzinfo=timezone.utc)
            except ValueError:
                posted = None
            locs = j.get("locations") or []
            out.append(RawJob(source=self.name, external_id=str(j.get("id", "")), title=j.get("title", ""), company=company,
                              url=post.get("portalUrl", ""), location="; ".join(l.replace(" - Remote", "") if "India" in l else l for l in locs),
                              description_html=html, description_text=with_department(html_to_text(html), j.get("category")),
                              posted_at=posted,
                              remote_flag=True if any("Remote" in l for l in locs) else None))
        return out


class OracleHcmAdapter:
    """Oracle Cloud HCM career sites (JPMorgan Chase and others): the public REST feed the careers page itself calls.
    board_token = "host|siteNumber|locationId", e.g. "jpmc.fa.oraclecloud.com|CX_1001|300000000289360" (India).
    The list is pre-filtered with the eligibility rules so only plausible postings cost a detail request."""
    name = "oraclehcm"
    PAGE, MAX = 50, 400

    def fetch(self, company: str, board_token: str, client: httpx.Client) -> list[RawJob]:
        from app.services.job_matching import eligibility
        from app.services.job_matching.preferences import Preferences
        host, site, loc = (board_token.split("|") + ["", ""])[:3]
        base = f"https://{host}/hcmRestApi/resources/latest"
        prefs, reqs, offset = Preferences(), [], 0
        while offset < self.MAX:
            finder = f"findReqs;siteNumber={site},limit={self.PAGE},offset={offset},sortBy=POSTING_DATES_DESC" + (f",locationId={loc}" if loc else "")
            item = (get_json(client, f"{base}/recruitingCEJobRequisitions",
                             params={"onlyData": "true", "expand": "requisitionList", "finder": finder}).get("items") or [{}])[0]
            page = item.get("requisitionList", [])
            reqs += page
            offset += self.PAGE
            if len(page) < self.PAGE or offset >= item.get("TotalJobsCount", 0):
                break
        out = []
        for r in reqs:
            location = r.get("PrimaryLocation") or ""
            try:
                posted = datetime.strptime(r.get("PostedDate", ""), "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                posted = None
            if eligibility.evaluate(r.get("Title", ""), location, with_department("", r.get("JobFamily"), r.get("JobFunction")),
                                    posted, prefs, None, r.get("PrimaryLocationCountry", "")).status == "rejected":
                continue
            desc = ""
            try:
                d = (get_json(client, f"{base}/recruitingCEJobRequisitionDetails", attempts=2,
                              params={"onlyData": "true", "finder": f'ById;Id="{r["Id"]}",siteNumber={site}'}).get("items") or [{}])[0]
                desc = with_department("", d.get("Category"), r.get("JobFamily"), r.get("JobFunction")) + "\n\n".join(h + html_to_text(d.get(k) or "") for h, k in (
                    ("", "ExternalDescriptionStr"), ("Responsibilities:\n", "ExternalResponsibilitiesStr"),
                    ("Qualifications:\n", "ExternalQualificationsStr")) if (d.get(k) or "").strip())
            except Exception:  # noqa: BLE001  detail is best-effort; the posting is still listed with its title
                pass
            out.append(RawJob(source=self.name, external_id=str(r["Id"]), title=r.get("Title", ""), company=company,
                              url=f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{r['Id']}", location=location,
                              description_text=desc, posted_at=posted, country=r.get("PrimaryLocationCountry", "") or ""))
        return out
