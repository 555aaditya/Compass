"""Public remote-job feeds. Each job names its real employer. Terms of use: link back to the source, send people to
the original posting, and do not republish the jobs elsewhere (so these are kept off the public Pages snapshot)."""
from datetime import datetime, timezone

import httpx

from app.services.job_discovery.base import RawJob, get_json
from app.services.job_discovery.greenhouse import parse_dt
from app.services.job_discovery.text import html_to_text

AGGREGATOR_SOURCES = {"remotive", "remoteok", "jobicy", "jobmail", "adzuna", "jooble", "careerjet", "jsearch"}


class RemotiveAdapter:
    """https://remotive.com/api/remote-jobs (asks for at most a few calls a day; we make one per scan)."""
    name = "remotive"

    def fetch(self, company: str, board_token: str, client: httpx.Client) -> list[RawJob]:
        data = get_json(client, "https://remotive.com/api/remote-jobs", params={"category": board_token or "software-dev"})
        return [RawJob(source=self.name, external_id=str(j["id"]), title=j.get("title", ""), company=j.get("company_name", "").strip(),
                       url=j.get("url", ""), location=f"Remote - {j.get('candidate_required_location', '')}".strip(" -"),
                       description_html=j.get("description", ""), description_text=html_to_text(j.get("description", "")),
                       posted_at=parse_dt(j.get("publication_date")).replace(tzinfo=timezone.utc) if parse_dt(j.get("publication_date")) else None,
                       remote_flag=True) for j in data.get("jobs", [])]


class RemoteOkAdapter:
    """https://remoteok.com/api. Remote OK must be credited and linked."""
    name = "remoteok"

    def fetch(self, company: str, board_token: str, client: httpx.Client) -> list[RawJob]:
        out = []
        for j in get_json(client, "https://remoteok.com/api"):
            if not isinstance(j, dict) or not j.get("position"):
                continue
            location = (j.get("location") or "").strip()
            out.append(RawJob(source=self.name, external_id=str(j.get("id", "")), title=j["position"], company=j.get("company", ""),
                              url=j.get("url") or j.get("apply_url", ""), location=f"Remote - {location}" if location else "Remote",
                              description_html=j.get("description", ""), description_text=html_to_text(j.get("description", "")),
                              posted_at=parse_dt(j.get("date")), remote_flag=True))
        return out


class JobicyAdapter:
    """https://jobicy.com/api/v2/remote-jobs, filtered to India-eligible roles. Credit Jobicy; keep the original link."""
    name = "jobicy"

    def fetch(self, company: str, board_token: str, client: httpx.Client) -> list[RawJob]:
        data = get_json(client, "https://jobicy.com/api/v2/remote-jobs", params={"count": 100, "geo": "india", "industry": board_token or "dev"})
        out = []
        for j in data.get("jobs", []):
            geo = j.get("jobGeo", "")
            out.append(RawJob(source=self.name, external_id=str(j.get("id", "")), title=j.get("jobTitle", ""), company=j.get("companyName", ""),
                              url=j.get("url", ""), location=f"Remote - {geo}".strip(" -"),
                              description_html=j.get("jobDescription", ""), description_text=html_to_text(j.get("jobDescription", "")),
                              posted_at=parse_dt(j.get("pubDate", "").replace(" ", "T")) if j.get("pubDate") else None, remote_flag=True))
        return out
