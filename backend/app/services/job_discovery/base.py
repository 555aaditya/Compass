"""Common job-source adapter interface plus a retrying HTTP helper."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import httpx

log = logging.getLogger(__name__)
USER_AGENT = "compass-job-finder/1.0 (personal use; public job board APIs)"


@dataclass
class RawJob:
    """A posting exactly as a source reports it, before normalisation."""
    source: str
    external_id: str
    title: str
    company: str
    url: str
    location: str = ""
    description_html: str = ""
    description_text: str = ""
    posted_at: datetime | None = None
    remote_flag: bool | None = None
    country: str = ""


def with_department(description: str, *labels) -> str:
    """Put the employer's own department or category label on the first line, where the eligibility rules read it
    (a Marketing or Sales posting is rejected even when its title sounds technical)."""
    names = [str(x).strip() for x in labels if x and str(x).strip()]
    return (f"Department: {' / '.join(dict.fromkeys(names))}\n\n" if names else "") + (description or "")


class SourceError(Exception):
    pass


class BotChallengeError(SourceError):
    """The site answered with a bot challenge (Cloudflare `cf-mitigated: challenge`). Passing it needs a real browser
    running the site's JavaScript, so we never retry: slowing down cannot help, and solving it would be evasion."""


def challenged(r: httpx.Response) -> bool:
    return r.headers.get("cf-mitigated", "").lower() == "challenge"


class JobSourceAdapter(Protocol):
    name: str

    def fetch(self, company: str, board_token: str, client: httpx.Client) -> list[RawJob]: ...


class HostLimiter:
    """Shared, thread-safe throttle: a minimum gap between requests per host group, doubled when a host answers
    429/503 (and any Retry-After honoured), then eased back toward the base gap after successes. Every adapter
    shares it, so scanning many boards in parallel never bursts against one host."""
    BASE = {"boards-api.greenhouse.io": 0.12, "api.lever.co": 0.25, "api.ashbyhq.com": 0.25, "api.smartrecruiters.com": 0.3,
            "www.amazon.jobs": 1.0, "www.atlassian.com": 1.0, "remotive.com": 3.0, "remoteok.com": 3.0, "jobicy.com": 3.0}
    DEFAULT_GAP, MAX_GAP = 0.5, 120.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next: dict[str, float] = {}
        self._gap: dict[str, float] = {}

    def _group(self, host: str) -> str:
        return "workday" if host.endswith("myworkdayjobs.com") else host

    def _base(self, group: str) -> float:
        return self.BASE.get(group, self.DEFAULT_GAP)

    def before(self, request: httpx.Request) -> None:
        g = self._group(request.url.host)
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next.get(g, 0.0))
            self._next[g] = slot + self._gap.get(g, self._base(g))
        if slot > now:
            time.sleep(slot - now)

    def after(self, response: httpx.Response) -> None:
        g = self._group(response.request.url.host)
        with self._lock:
            gap = self._gap.get(g, self._base(g))
            if challenged(response):
                pass   # a bot challenge is not a rate limit: no back-off, the caller stops instead
            elif response.status_code in (429, 503):
                ra = response.headers.get("retry-after", "")
                gap = min(max(gap * 2, float(ra) if ra.isdigit() else 0.0), self.MAX_GAP)
                self._next[g] = max(self._next.get(g, 0.0), time.monotonic() + gap)
                log.info("rate limited by %s: gap now %.1fs", g, gap)
            elif response.status_code < 400:
                gap = max(self._base(g), gap * 0.9)
            self._gap[g] = gap


LIMITER = HostLimiter()


def make_client(limiter: HostLimiter | None = LIMITER) -> httpx.Client:
    hooks = {"request": [limiter.before], "response": [limiter.after]} if limiter else {}
    return httpx.Client(headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                        timeout=httpx.Timeout(20.0), follow_redirects=True, event_hooks=hooks)


def get_json(client: httpx.Client, url: str, *, attempts: int = 3, backoff: float = 1.0, **kw):
    """GET JSON with exponential backoff on network errors, 429 and 5xx. 404 raises immediately."""
    last: Exception | None = None
    for i in range(attempts):
        try:
            r = client.get(url, **kw)
            if challenged(r):
                raise BotChallengeError(f"bot challenge (cf-mitigated) from {url}")
            if r.status_code == 429 or r.status_code >= 500:
                retry_after = r.headers.get("retry-after", "")
                delay = float(retry_after) if retry_after.isdigit() else backoff * 2 ** i
                last = SourceError(f"HTTP {r.status_code} from {url}")
                if i < attempts - 1:
                    time.sleep(min(delay, 30))
                continue
            if r.status_code >= 400:
                raise SourceError(f"HTTP {r.status_code} from {url}")
            return r.json()
        except (httpx.TransportError, ValueError) as exc:
            last = SourceError(f"{type(exc).__name__}: {exc}")
            if i < attempts - 1:
                time.sleep(backoff * 2 ** i)
    raise last or SourceError("request failed")


def post_json(client: httpx.Client, url: str, body: dict, *, attempts: int = 3, backoff: float = 3.0):
    """POST JSON with the same polite retry rules as get_json: honour Retry-After, back off on 429 and 5xx."""
    last: Exception | None = None
    for i in range(attempts):
        try:
            r = client.post(url, json=body)
            if challenged(r):
                raise BotChallengeError(f"bot challenge (cf-mitigated) from {url}")
            if r.status_code == 429 or r.status_code >= 500:
                ra = r.headers.get("retry-after", "")
                last = SourceError(f"HTTP {r.status_code} from {url}")
                if i < attempts - 1:
                    time.sleep(min(float(ra) if ra.isdigit() else backoff * 2 ** i, 60))
                continue
            if r.status_code >= 400:
                raise SourceError(f"HTTP {r.status_code} from {url}")
            return r.json()
        except (httpx.TransportError, ValueError) as exc:
            last = SourceError(f"{type(exc).__name__}: {exc}")
            if i < attempts - 1:
                time.sleep(backoff * 2 ** i)
    raise last or SourceError("request failed")
