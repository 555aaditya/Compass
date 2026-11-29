"""Workday career sites, scanned slowly and incrementally.

Uses the public JSON feed the careers page itself loads (POST /wday/cxs/<tenant>/<site>/jobs). Workday sits behind
rate limiting, so this adapter is built to stay under it:
  * one request at a time with a pause (``pause``) between requests,
  * a cap on detail requests per scan (``max_details``) and on total run time (``max_seconds``),
  * jobs already stored are only *listed* again (cheap); jobs already judged are never re-fetched,
  * on HTTP 429 it stops and returns what it has (``partial``), and the next scan resumes where it left off.
The first scans therefore fill in over several runs; later scans only cost the list pages."""
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

from app.services.job_discovery.base import BotChallengeError, RawJob, SourceError, get_json, post_json
from app.services.job_discovery.text import html_to_text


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

    def __init__(self) -> None:
        self.pause, self.max_details, self.max_seconds = 10.0, 40, 720.0
        self.cooldown, self.max_cooldowns = 75.0, 4   # on HTTP 429: wait this long, retry; give up after this many
        self.stored_ids: set[str] = set()     # jobs already in the database for this company (set by the scan)
        self.seen_ids: set[str] = set()       # every posting already judged, accepted or not (set by the scan)
        self.processed_ids: set[str] = set()  # filled by fetch(): postings whose details were read this run
        self.partial = False

    def _wait(self) -> None:
        time.sleep(self.pause)

    def _call(self, fn):
        """Run a request; on a rate limit wait out the cooldown and retry. After too many cooldowns raise SourceError."""
        while True:
            try:
                result = fn()
                self._answered = True
                return result
            except BotChallengeError:
                raise
            except SourceError as exc:
                # Only wait and retry once Workday has answered us this run (a refilling burst limit). A refusal on the
                # very first request means this address is throttled right now, so give up at once.
                if ("429" not in str(exc) or self._cooldowns >= self.max_cooldowns or not self._answered
                        or time.monotonic() - self._started > self.max_seconds):
                    raise
                self._cooldowns += 1
                time.sleep(self.cooldown)

    def fetch(self, company: str, board_token: str, client: httpx.Client) -> list[RawJob]:
        from app.services.job_matching import eligibility
        from app.services.job_matching.preferences import Preferences
        self.partial, self.processed_ids, self._cooldowns, self._answered = False, set(), 0, False
        started = self._started = time.monotonic()
        host, tenant, site = (board_token.split("|") + ["", ""])[:3]
        root = f"https://{host}/wday/cxs/{tenant}/{site}"
        prefs, now = Preferences(), datetime.now(timezone.utc)
        post = lambda body: self._call(lambda: post_json(client, f"{root}/jobs", body, attempts=1))  # noqa: E731

        postings: list[dict] = []
        try:
            first = post({"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""})
            applied: dict = {}
            for f in first.get("facets", []):
                for v in (f.get("values") or []):
                    if f.get("facetParameter", "").lower().endswith("country") and (v.get("descriptor") or "").lower() == "india":
                        applied = {f["facetParameter"]: [v["id"]]}
            offset = 0
            while offset < self.MAX:
                if time.monotonic() - started > self.max_seconds:
                    self.partial = True      # out of time budget: what we listed so far is processed, the rest next scan
                    break
                self._wait()
                d = post({"appliedFacets": applied, "limit": self.PAGE, "offset": offset, "searchText": "" if applied else "India"})
                page = d.get("jobPostings", [])
                postings += page
                offset += self.PAGE
                if len(page) < self.PAGE or offset >= d.get("total", 0):
                    break
        except BotChallengeError:
            raise
        except SourceError:
            if not postings:
                raise                      # nothing at all: report the source as failed
            self.partial = True            # rate limited part-way: keep what we have

        out, details = [], 0
        for p in postings:
            pid = (p.get("bulletFields") or [p.get("externalPath", "")])[0]
            location, title = p.get("locationsText", ""), p.get("title", "")
            posted = _posted(p.get("postedOn", ""), now)
            base_url = f"https://{host}/en-US/{site}{p.get('externalPath', '')}"
            if eligibility.evaluate(title, location, "", posted, prefs).status == "rejected":
                continue
            if pid in self.stored_ids:     # already known: keep it alive with no extra request
                out.append(RawJob(source=self.name, external_id=pid, title=title, company=company, url=base_url,
                                  location=location, posted_at=posted))
                continue
            if pid in self.seen_ids:       # judged before and not kept: never ask again
                continue
            if details >= self.max_details or time.monotonic() - started > self.max_seconds or self.partial:
                self.partial = True        # more to do: the next scan continues
                continue
            desc, url, country = "", base_url, ""
            try:
                self._wait()
                info = self._call(lambda: get_json(client, f"{root}{p['externalPath']}", attempts=1)).get("jobPostingInfo", {})
                desc = html_to_text(info.get("jobDescription", ""))
                url = info.get("externalUrl") or url
                location = info.get("location") or location
                if info.get("startDate"):
                    posted = datetime.strptime(info["startDate"][:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
                if isinstance(info.get("country"), dict):
                    country = info["country"].get("descriptor", "")
                details += 1
                self.processed_ids.add(pid)
            except BotChallengeError:
                raise
            except SourceError:
                self.partial = True        # throttled: stop asking, resume next scan
                continue
            except (KeyError, ValueError):
                pass
            out.append(RawJob(source=self.name, external_id=pid, title=title, company=company, url=url, location=location,
                              description_text=desc, posted_at=posted, country=country))
        return out
