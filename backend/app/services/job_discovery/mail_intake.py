"""Job-alert email intake. You subscribe a dedicated mailbox to job alerts (LinkedIn, Naukri, Indeed, Workday career
sites, Wellfound, Instahyre, Glassdoor, Cutshort...). Each scan reads new emails over IMAP, read-only (nothing is
deleted or marked), and turns every job link into a posting. Alert emails rarely carry a full description, so these
jobs are judged on title, company, location and whatever the email says; your saved searches did the first filtering."""
from __future__ import annotations

import email
import hashlib
import email.policy
import imaplib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import httpx
from bs4 import BeautifulSoup

from app.services.job_discovery.base import RawJob, SourceError

log = logging.getLogger(__name__)
ALERT_MARK = "Source: job alert email"
# bumped when the parser improves, so emails read by an older parser are read again (jobs keep stable ids: no duplicates)
SEEN_KEY = "jobmail_seen:v3"

# (site, pattern, canonical URL builder). The first group is the stable id.
JOB_LINKS = [
    ("linkedin", re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?\s\"']*?-)?(\d{6,})", re.I),
     lambda m: f"https://www.linkedin.com/jobs/view/{m.group(1)}"),
    ("naukri", re.compile(r"naukri\.com/(?:jd/)?(job-listings-[^?\s\"'#]+)", re.I), lambda m: f"https://www.naukri.com/{m.group(1)}"),
    ("indeed", re.compile(r"indeed\.(?:com|co\.in)/[^\s\"']*?[?&]jk=([0-9a-f]{10,})", re.I),
     lambda m: f"https://in.indeed.com/viewjob?jk={m.group(1)}"),
    ("workday", re.compile(r"([a-z0-9-]+\.wd\d+\.myworkdayjobs\.com/[^?\s\"'#]*?/job/[^?\s\"'#]+)", re.I), lambda m: f"https://{m.group(1)}"),
    ("wellfound", re.compile(r"(?:wellfound\.com|angel\.co)/(?:company/[^/\s\"']+/)?jobs/(\d+)[^?\s\"'#]*", re.I),
     lambda m: f"https://wellfound.com/jobs/{m.group(1)}"),
    ("instahyre", re.compile(r"instahyre\.com/(job-\d+[^?\s\"'#]*)", re.I), lambda m: f"https://www.instahyre.com/{m.group(1)}"),
    ("glassdoor", re.compile(r"glassdoor\.(?:co\.in|com)/(job-listing/[^?\s\"'#]+)", re.I), lambda m: f"https://www.glassdoor.co.in/{m.group(1)}"),
    ("cutshort", re.compile(r"cutshort\.io/(job/[^?\s\"'#]+)", re.I), lambda m: f"https://cutshort.io/{m.group(1)}"),
    ("greenhouse", re.compile(r"((?:job-)?boards\.greenhouse\.io/[^/\s\"']+/jobs/\d+)", re.I), lambda m: f"https://{m.group(1)}"),
    ("lever", re.compile(r"(jobs\.lever\.co/[^/\s\"']+/[0-9a-f-]{36})", re.I), lambda m: f"https://{m.group(1)}"),
    ("ashby", re.compile(r"(jobs\.ashbyhq\.com/[^/\s\"']+/[0-9a-f-]{36})", re.I), lambda m: f"https://{m.group(1)}"),
    # Google job alerts link every card through an opaque redirect; the card itself holds title, company, location
    # the whole link is kept: Google signs it (&s=...) and rejects a shortened one with HTTP 400
    ("google", re.compile(r"(notifications\.googleapis\.com/email/redirect\?t=[\w-]+)(?:[&;]|&amp;)?[^\s\"'<>]*", re.I),
     lambda m: "https://" + m.group(0).replace("&amp;", "&")),
]
GOOGLE_HEADER = re.compile(r"\bjobs (?:at|in|near)\b|\bOR\b")
SEP = re.compile(r"\s*[·•|]\s*|\s+-\s+")
NOISE = re.compile(r"^(apply|view job|view|see (?:all )?jobs?|explore jobs|manage alerts|easy apply|new|promoted|actively recruiting|\d+ applicants?|"
                   r"be an early applicant|save|unsubscribe|manage alerts?|.*connections? work here.*|"
                   r"\d+\s*(?:hours?|days?|weeks?) ago|just now|today|reposted.*|via .*|posted .*)$", re.I)
LOCATION_HINT = re.compile(r"\b(india|bengaluru|bangalore|hyderabad|pune|mumbai|gurgaon|gurugram|noida|delhi|chennai|kolkata|"
                           r"ahmedabad|remote|hybrid|on-?site|karnataka|maharashtra|telangana|tamil nadu|haryana|uttar pradesh)\b", re.I)


@dataclass
class AlertJob:
    site: str
    job_id: str
    url: str
    title: str
    company: str
    location: str
    snippet: str


def _match_link(href: str):
    for site, rx, canon in JOB_LINKS:
        m = rx.search(href)
        if m:
            return site, m.group(1), canon(m)
    return None


def _lines(node) -> list[str]:
    text = node.get_text("\n")
    return [l.strip() for l in text.splitlines() if l.strip()]


def parse_alert_html(html: str) -> list[AlertJob]:
    """Find job links, then read title, company and location from the smallest block that holds only that job."""
    soup = BeautifulSoup(html, "html.parser")
    anchors = [(a, _match_link(a.get("href", ""))) for a in soup.find_all("a", href=True)]
    anchors = [(a, m) for a, m in anchors if m]
    by_job: dict[str, list] = {}
    for a, m in anchors:
        by_job.setdefault(m[2], []).append((a, m))
    out = []
    for url, group in by_job.items():
        site, job_id, _ = group[0][1]
        if site == "google":
            card = _lines(group[0][0])
            if len(card) < 3 or NOISE.match(card[0]) or GOOGLE_HEADER.search(card[0]) or card[0].lower() in ("explore jobs", "manage alerts", "unsubscribe"):
                continue   # the alert's own header link, "Explore jobs", "Manage alerts", "Unsubscribe"
            title, company, location = card[0], card[1], card[2]
            stable = hashlib.sha1(f"{title}|{company}|{location}".lower().encode()).hexdigest()[:16]
            out.append(AlertJob("google", stable, url, title, company[:200], location[:200], "\n".join(card)[:1500]))
            continue
        # the block: climb while the ancestor still links to this job only
        block = group[0][0]
        while block.parent is not None and block.parent.name not in ("body", "[document]"):
            links = {mm[2] for mm in (_match_link(x.get("href", "")) for x in block.parent.find_all("a", href=True)) if mm}
            if links - {url}:
                break
            block = block.parent
        lines = [l for l in _lines(block) if not NOISE.match(l) and len(l) < 160]
        card = next((c for c in (_lines(a) for a, _ in group) if len(c) >= 2), None)
        if card:   # the link wraps the whole card (Naukri recommendations): title, company, rating, duration...
            card = [l for l in card if not NOISE.match(l) and not re.fullmatch(r"[\d.,()]+(?:\s*reviews?)?", l, re.I)]
            title, rest = card[0], card[1:] + [l for l in lines if l not in card]
        else:
            anchor_texts = [a.get_text(" ", strip=True) for a, _ in group]
            title = next((t for t in anchor_texts if 3 <= len(t) <= 140 and not NOISE.match(t)), lines[0] if lines else "")
            rest = [l for l in lines if l != title]
        company, location = "", ""
        for l in rest[:4]:
            parts = [p for p in SEP.split(l) if p]
            if len(parts) >= 2 and not company:
                company, location = parts[0], ", ".join(parts[1:])
                break
        if not company and rest:
            company = rest[0]
            location = next((l for l in rest[1:4] if LOCATION_HINT.search(l)), "")
        if not location:
            location = next((l for l in rest if LOCATION_HINT.search(l)), "")
        if title and company:
            out.append(AlertJob(site, job_id, url, title, company[:200], location[:200], "\n".join(lines)[:1500]))
    return out


NAUKRI_INVITE = re.compile(r"^\W*Job\s*\|\s*(?P<title>.+?)(?:\s+in\s+(?P<loc>[^|]+?))?\s*$", re.I)


def parse_naukri_invite(subject: str, sender: str, html: str) -> list[AlertJob]:
    """A recruiter's "Job | <title> in <place>" email. It links only an auto-login apply URL, which is never stored:
    the job points at your Naukri recruiter inbox instead."""
    m = NAUKRI_INVITE.match(subject or "")
    if not m:
        return []
    lines = _lines(BeautifulSoup(html, "html.parser"))
    company = re.sub(r"\s+via\s+.*$|<.*$", "", sender or "").strip().strip('"')
    try:
        i = next(k for k, l in enumerate(lines) if "invited to apply" in l.lower())
        company = lines[i + 1] if company.lower() in ("", "undisclosed recruiter") and i + 1 < len(lines) else company
    except StopIteration:
        pass
    title, location = m.group("title").strip(), (m.group("loc") or "").strip()
    stable = hashlib.sha1(f"{title}|{company}|{location}".lower().encode()).hexdigest()[:16]
    return [AlertJob("naukri", f"invite-{stable}", f"https://www.naukri.com/mnjuser/inbox#invite-{stable}", title, company[:200],
                     location[:200], "\n".join(lines)[:6000])]


def message_jobs(raw: bytes) -> tuple[str, datetime | None, list[AlertJob]]:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    mid = str(msg.get("Message-ID") or msg.get("Date") or "")
    try:
        when = parsedate_to_datetime(msg.get("Date")) if msg.get("Date") else None
    except (TypeError, ValueError):
        when = None
    body = msg.get_body(preferencelist=("html", "plain"))
    content = body.get_content() if body else ""
    sender = str(msg.get("From") or "")
    if "naukri.com" in sender.lower():
        invite = parse_naukri_invite(str(msg.get("Subject") or ""), sender, content)
        if invite:
            return mid, when, invite
    if body is not None and body.get_content_type() == "text/plain":
        return mid, when, parse_alert_text(content)
    return mid, when, parse_alert_html(content)


def parse_alert_text(text: str) -> list[AlertJob]:
    """Plain-text alerts: a job link with its title and 'Company - Location' on the lines just above it."""
    lines = [l.strip() for l in text.splitlines()]
    out, seen = [], set()
    for i, line in enumerate(lines):
        for url_m in re.finditer(r"https?://\S+", line):
            m = _match_link(url_m.group(0))
            if not m or m[2] in seen:
                continue
            seen.add(m[2])
            above = [l for l in lines[max(0, i - 4):i] if l and not NOISE.match(l) and not l.startswith("http")]
            if not above:
                continue
            title = re.sub(r"^(new job|job|role|position)\s*:\s*", "", above[-2] if len(above) >= 2 else above[-1], flags=re.I)
            meta = above[-1] if len(above) >= 2 else ""
            parts = [p for p in SEP.split(meta) if p]
            company, location = (parts[0], ", ".join(parts[1:])) if parts else ("", "")
            if title and company:
                out.append(AlertJob(m[0], m[1], m[2], title, company, location, "\n".join(above)))
    return out


class JobMailAdapter:
    name = "jobmail"

    def __init__(self, imap_factory=None) -> None:
        self.imap_factory = imap_factory or imaplib.IMAP4_SSL
        self.cfg: dict = {}
        self.seen: set[str] = set()
        self.new_seen: set[str] = set()

    def load_state(self, db, settings, prefs) -> None:
        from app.models import UserSetting
        self.cfg = {k: getattr(settings, f"jobmail_{k}") for k in ("imap_host", "imap_port", "user", "password", "folder", "days")}
        row = db.get(UserSetting, SEEN_KEY)
        self.seen = set(row.value.get("ids", [])) if row else set()

    def save_state(self, db) -> None:
        from app.models import UserSetting
        ids = sorted(self.seen | self.new_seen)[-5000:]
        row = db.get(UserSetting, SEEN_KEY)
        if row is None:
            db.add(UserSetting(key=SEEN_KEY, value={"ids": ids}))
        else:
            row.value = {"ids": ids}

    def fetch(self, company: str, board_token: str, client: httpx.Client) -> list[RawJob]:
        c = self.cfg
        if not (c.get("imap_host") and c.get("user") and c.get("password")):
            log.info("jobmail: no mailbox configured, skipped")
            return []
        since = (datetime.now(timezone.utc) - timedelta(days=int(c.get("days") or 14))).strftime("%d-%b-%Y")
        out: dict[str, RawJob] = {}
        try:
            box = self.imap_factory(c["imap_host"], int(c.get("imap_port") or 993))
            box.login(c["user"], c["password"])
            try:
                box.select(c.get("folder") or "INBOX", readonly=True)   # read-only: never changes the mailbox
                typ, data = box.search(None, "SINCE", since)
                for num in (data[0].split() if typ == "OK" and data and data[0] else []):
                    typ, parts = box.fetch(num, "(RFC822)")
                    if typ != "OK" or not parts or not isinstance(parts[0], tuple):
                        continue
                    mid, when, jobs = message_jobs(parts[0][1])
                    if mid in self.seen:
                        continue
                    if jobs:   # an email that yields nothing is tried again, so a parser fix also reaches older emails
                        self.new_seen.add(mid)
                    for j in jobs:
                        out.setdefault(j.url, RawJob(
                            source=self.name, external_id=f"{j.site}:{j.job_id}", title=j.title, company=j.company,
                            url=j.url, location=j.location, posted_at=when,
                            description_text=f"{ALERT_MARK} ({j.site}).\n{j.snippet}"))
            finally:
                try:
                    box.logout()
                except Exception:  # noqa: BLE001
                    pass
        except (imaplib.IMAP4.error, OSError) as exc:
            raise SourceError(f"mailbox: {type(exc).__name__}: {str(exc)[:120]}") from None
        log.info("jobmail: %d new emails, %d jobs", len(self.new_seen), len(out))
        return list(out.values())
