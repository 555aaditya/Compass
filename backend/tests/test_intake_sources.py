from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import httpx
import pytest
from sqlalchemy import select

from app.models import Company, Job, Notification
from app.services.candidate_profile.sync import sync_wiki
from app.services.job_discovery.mail_intake import JobMailAdapter, message_jobs, parse_alert_html
from app.services.job_discovery.scan import run_scan
from app.services.job_discovery.search_apis import AdzunaAdapter, CareerjetAdapter, JoobleAdapter, JSearchAdapter
from app.services.job_discovery.store import canonical_company, company_key
from app.services.job_matching.preferences import Preferences

LINKEDIN_HTML = """<html><body><table>
<tr><td><a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc&refId=x">Software Engineer I</a>
  <p>Acme Labs · Bengaluru, Karnataka, India (Hybrid)</p><p>Actively recruiting</p><p>2 days ago</p></td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/view/4012345679/?trackingId=def"><img src="logo.png"></a>
  <a href="https://www.linkedin.com/comm/jobs/view/4012345679/?trackingId=def">Backend Developer</a>
  <p>Globex India</p><p>Pune, Maharashtra, India</p><p>Be an early applicant</p></td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/search?keywords=x">See all jobs</a>
  <a href="https://www.linkedin.com/settings/unsubscribe">Unsubscribe</a></td></tr>
</table></body></html>"""

NAUKRI_HTML = """<div><div class="job"><a href="https://www.naukri.com/job-listings-associate-software-engineer-initech-hyderabad-0-to-2-years-151124001234?src=alert">
Associate Software Engineer</a><span>Initech</span><span>0-2 Yrs</span><span>Hyderabad</span></div></div>"""


def mail(html: str, subject="Your job alert", mid="<m1@x>", when=None, plain=None) -> bytes:
    m = EmailMessage()
    m["Subject"], m["From"], m["To"], m["Message-ID"] = subject, "jobalerts-noreply@linkedin.com", "me@x", mid
    m["Date"] = (when or datetime.now(timezone.utc)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    if plain is not None:
        m.set_content(plain)
    else:
        m.set_content("html only")
        m.add_alternative(html, subtype="html")
    return bytes(m)


def test_linkedin_alert_parsing_dedups_and_reads_company_and_location():
    jobs = {j.job_id: j for j in parse_alert_html(LINKEDIN_HTML)}
    assert set(jobs) == {"4012345678", "4012345679"}                     # search/unsubscribe links ignored, logo link merged
    a, b = jobs["4012345678"], jobs["4012345679"]
    assert (a.title, a.company) == ("Software Engineer I", "Acme Labs") and "Bengaluru" in a.location
    assert a.url == "https://www.linkedin.com/jobs/view/4012345678"       # tracking stripped
    assert (b.title, b.company, b.location) == ("Backend Developer", "Globex India", "Pune, Maharashtra, India")


def test_naukri_and_plain_text_alerts():
    j = parse_alert_html(NAUKRI_HTML)[0]
    assert j.site == "naukri" and j.title == "Associate Software Engineer" and j.company == "Initech"
    assert "0-2 Yrs" in j.snippet and j.url.startswith("https://www.naukri.com/job-listings-associate")
    plain = "New job: Data Engineer\nWave Corp - Bengaluru\nhttps://wave.wd5.myworkdayjobs.com/External/job/Bengaluru/Data-Engineer_R123?src=mail\n"
    _, when, jobs = message_jobs(mail("", plain=plain))
    assert jobs and jobs[0].site == "workday" and when is not None


class FakeIMAP:
    def __init__(self, messages):
        self.messages, self.readonly, self.logged_out = messages, None, False

    def __call__(self, host, port):
        return self

    def login(self, u, p):
        if p == "bad":
            import imaplib
            raise imaplib.IMAP4.error("auth failed")

    def select(self, folder, readonly=False):
        self.readonly = readonly
        return "OK", [b"2"]

    def search(self, charset, *criteria):
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.messages)))]

    def fetch(self, num, what):
        return "OK", [(b"1 (RFC822)", self.messages[int(num) - 1])]

    def logout(self):
        self.logged_out = True


def cfg(adapter, password="pw"):
    adapter.cfg = {"imap_host": "imap.x", "imap_port": 993, "user": "u", "password": password, "folder": "INBOX", "days": 14}


def test_mailbox_is_read_only_and_each_email_is_read_once():
    box = FakeIMAP([mail(LINKEDIN_HTML, mid="<a@x>"), mail(NAUKRI_HTML, mid="<b@x>")])
    a = JobMailAdapter(imap_factory=box); cfg(a)
    jobs = a.fetch("Job alert emails", "", None)
    assert box.readonly is True and box.logged_out
    assert {j.external_id for j in jobs} == {"linkedin:4012345678", "linkedin:4012345679", "naukri:job-listings-associate-software-engineer-initech-hyderabad-0-to-2-years-151124001234"}
    assert all("Source: job alert email" in j.description_text for j in jobs)
    a2 = JobMailAdapter(imap_factory=box); cfg(a2); a2.seen = a.new_seen
    assert a2.fetch("x", "", None) == []                                  # already-read emails are skipped


def test_mailbox_unconfigured_or_bad_login():
    a = JobMailAdapter(imap_factory=FakeIMAP([]))
    assert a.fetch("x", "", None) == []                                   # no mailbox yet: quietly nothing
    cfg(a, password="bad")
    from app.services.job_discovery.base import SourceError
    with pytest.raises(SourceError, match="mailbox"):
        a.fetch("x", "", None)


def client_for(routes):
    def h(req):
        for frag, body in routes.items():
            if frag in str(req.url):
                return httpx.Response(200, json=body)
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(h))


def ready(adapter, **keys):
    adapter.keys = keys
    adapter.queries, adapter.budget, adapter.freshness_days = ["software engineer", "data engineer"], 3, 14
    return adapter


RECENT = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_adzuna_and_budget():
    page = {"results": [{"id": "1", "title": "<strong>Software</strong> Engineer", "company": {"display_name": "Acme"},
                         "location": {"display_name": "Bengaluru, Karnataka"}, "redirect_url": "https://adzuna/1",
                         "description": "Python, fresher", "created": RECENT}] * 50}
    calls = []
    def h(req):
        calls.append(str(req.url))
        return httpx.Response(200, json=page)
    a = ready(AdzunaAdapter(), adzuna_app_id="i", adzuna_app_key="k")
    jobs = a.fetch("Adzuna", "", httpx.Client(transport=httpx.MockTransport(h)))
    assert len(calls) == 3 and "/jobs/in/search/1" in calls[0] and "max_days_old=14" in calls[0]   # budget of 3 requests
    assert jobs[0].title == "Software Engineer" and jobs[0].company == "Acme"
    assert AdzunaAdapter().fetch("Adzuna", "", None) == []               # no key: skipped


def test_jooble_careerjet_jsearch():
    j = ready(JoobleAdapter(), jooble_api_key="k").fetch("J", "", client_for({"jooble.org/api/k": {"totalCount": 1, "jobs": [
        {"id": 7, "title": "Backend Developer", "company": "Globex", "link": "https://jooble/7", "location": "Pune",
         "snippet": "0-2 years", "updated": RECENT[:19]}]}}))
    assert j[0].company == "Globex" and j[0].posted_at is not None
    seen = {}
    def cj_handler(req):
        seen["referer"] = req.headers.get("referer")
        return httpx.Response(200, json={"type": "JOBS", "pages": 1, "jobs": [
            {"title": "SDE", "company": "Initech", "url": "https://cj/1", "locations": "Hyderabad", "description": "Java",
             "date": "Sat, 28 Nov 2026 10:00:00 GMT"}]})
    cj = ready(CareerjetAdapter(), careerjet_affid="a").fetch("C", "", httpx.Client(transport=httpx.MockTransport(cj_handler)))
    assert seen["referer"]                                                # Careerjet refuses calls without a Referer
    assert cj[0].title == "SDE" and cj[0].posted_at.year == 2026
    js = ready(JSearchAdapter(), jsearch_api_key="r").fetch("G", "", client_for({"jsearch.p.rapidapi.com/search-v2": {"data": {"cursor": "x", "jobs": [
        {"job_id": "g1", "job_title": "Software Engineer", "employer_name": "Hooli", "job_apply_link": "https://hooli/1",
         "job_city": "Bengaluru", "job_country": "IN", "job_description": "Build APIs in Python",
         "job_required_experience": {"no_experience_required": True}, "job_posted_at_datetime_utc": RECENT}]}}}))
    assert js[0].company == "Hooli" and "Freshers welcome" in js[0].description_text


def test_company_names_from_feeds_match_tracked_companies(db):
    db.add(Company(name="Amazon", slug="amazon", ats="amazon", board_token="IND")); db.commit()
    assert company_key("Amazon Development Centre (India) Pvt. Ltd.") == company_key("Amazon")
    assert canonical_company(db, "Amazon Development Centre (India) Pvt. Ltd.").name == "Amazon"
    new = canonical_company(db, "Brand New Startup")
    assert new.ats == "aggregator" and new.enabled is False


def test_alert_jobs_flow_through_scan_and_notify(db, wiki, monkeypatch):
    from app.services.notifications.service import notify_new_matches
    from app.services.job_discovery import registry
    sync_wiki(db, wiki, set())
    db.add(Company(name="Job alert emails", slug="job-alert-emails", ats="jobmail", board_token="", enabled=True, priority=1))
    db.commit()
    box = FakeIMAP([mail(LINKEDIN_HTML, mid="<a@x>")])
    def load(self, db_, settings, prefs):
        cfg(self); self.imap_factory = box; self.seen = set()
    monkeypatch.setattr(JobMailAdapter, "load_state", load)
    scan = run_scan(db, client=client_for({}))
    assert scan.source_results["Job alert emails"]["kept"] == 2
    j = db.scalar(select(Job).where(Job.title == "Software Engineer I"))
    assert j.company.name == "Acme Labs" and j.eligibility == "eligible" and j.analysis["from_alert"]
    assert j.analysis["experience_compatibility"]["basis"] == "level"            # "Engineer I" in the title
    b = db.scalar(select(Job).where(Job.title == "Backend Developer"))
    assert b.analysis["experience_compatibility"]["basis"] == "alert" and b.eligibility == "eligible"  # not "uncertain"
    sent = []
    class Tg:
        name = "telegram"
        def configured(self): return True
        def send(self, s, b): sent.append(s)
    assert notify_new_matches(db, {"telegram": Tg()}, Preferences()) == 2      # your saved alerts' role matches are sent
    # an alert job is not expired just because the next scan's emails do not mention it
    scan2 = run_scan(db, client=client_for({}))
    assert db.scalar(select(Job).where(Job.title == "Software Engineer I")).active


GOOGLE_ALERT = """<table><tr><td><a href="https://notifications.googleapis.com/email/redirect?t=HEADER1">
Software engineer OR backend developer jobs at Adobe in India</a><div>India</div></td></tr>
<tr><td><a href="https://notifications.googleapis.com/email/redirect?t=CARD1">
<div>Backend Engineer</div><div>Globex</div><div>Pune, Maharashtra, India</div><div>via Shine</div><div>22 Oct</div><div>Full-time</div></a></td></tr>
<tr><td><a href="https://notifications.googleapis.com/email/redirect?t=CARD2">
<div>Platform Engineer</div><div>Initech</div><div>Bengaluru, Karnataka, India</div><div>via LinkedIn</div></a></td></tr>
<tr><td><a href="https://notifications.googleapis.com/email/redirect?t=EXPLORE">Explore jobs</a>
<a href="https://notifications.googleapis.com/email/redirect?t=MANAGE">Manage alerts</a>
<a href="https://notifications.googleapis.com/email/redirect?t=UNSUB">Unsubscribe</a></td></tr></table>"""


def test_google_job_alert_cards_are_read_and_its_own_links_ignored():
    jobs = parse_alert_html(GOOGLE_ALERT)
    assert [(j.site, j.title, j.company, j.location) for j in jobs] == [
        ("google", "Backend Engineer", "Globex", "Pune, Maharashtra, India"),
        ("google", "Platform Engineer", "Initech", "Bengaluru, Karnataka, India")]
    again = parse_alert_html(GOOGLE_ALERT.replace("CARD1", "OTHERTOKEN"))
    assert again[0].job_id == jobs[0].job_id          # same job in a later email keeps its id despite a new redirect token


NAUKRI_RECO = """<table><tr><td><a href="https://www.naukri.com/jd/job-listings-python-data-science-intern-blazop-remote-0-to-5-years-261126500733?xp=1&uid=1">
<div>Python &amp; Data Science Intern</div><div>Blazop</div><div>3.8</div><div>No fixed duration</div><div>Internship</div></a></td></tr>
<tr><td><a href="https://www.naukri.com/mnjuser/recommendedjobs">View All Recommendations</a></td></tr></table>"""

NAUKRI_INVITE_HTML = """<div>Aaditya Sinha, you're invited to apply to this job</div><div>Blubridge</div><div>AI ML / Data Science Engineer</div>
<div>Chennai</div><div>0 - 1 years</div><div>6.0 lacs - 10.0 lacs</div><a href="http://my.naukri.com/AL/ResdexRMJMail/alid/x?token=SECRET">Apply now</a>
<div>Python, Machine Learning</div>"""


def test_naukri_recommendation_and_recruiter_invite():
    reco = parse_alert_html(NAUKRI_RECO)
    assert [(j.site, j.title, j.company) for j in reco] == [("naukri", "Python & Data Science Intern", "Blazop")]
    assert "uid=" not in reco[0].url and reco[0].url.endswith("261126500733")      # personal tracking dropped
    m = EmailMessage()
    m["Subject"], m["From"], m["Message-ID"] = "✉️ Job | AI ML / Data Science Engineer in Chennai", "Blubridge <x@naukri.com>", "<n1@x>"
    m["Date"] = "Mon, 30 Nov 2026 10:00:00 +0000"
    m.set_content("x"); m.add_alternative(NAUKRI_INVITE_HTML, subtype="html")
    _, _, jobs = message_jobs(bytes(m))
    j = jobs[0]
    assert (j.title, j.company, j.location) == ("AI ML / Data Science Engineer", "Blubridge", "Chennai")
    assert "SECRET" not in j.url and "my.naukri.com" not in j.url                   # the auto-login link is never kept
    assert "0 - 1 years" in j.snippet


def test_emails_without_jobs_are_retried_later():
    box = FakeIMAP([mail("<p>Prince just messaged you</p>", mid="<msg@x>"), mail(LINKEDIN_HTML, mid="<alert@x>")])
    a = JobMailAdapter(imap_factory=box); cfg(a)
    a.fetch("x", "", None)
    assert a.new_seen == {"<alert@x>"}                                              # the message email is not marked read


def test_google_alert_links_keep_their_signature():
    html = ('<a href="https://notifications.googleapis.com/email/redirect?t=AbC-1_x&amp;r=9&amp;s=SIG_99-z">'
            '<div>Backend Engineer</div><div>Globex</div><div>Pune, India</div></a>')
    j = parse_alert_html(html)[0]
    assert j.url == "https://notifications.googleapis.com/email/redirect?t=AbC-1_x&r=9&s=SIG_99-z"   # was cut at "&": HTTP 400


def test_relisted_job_updates_its_link(db):
    from app.services.job_discovery.base import RawJob
    from app.services.job_discovery.store import upsert_job
    c = Company(name="Globex", slug="globex", ats="aggregator", board_token="", enabled=False); db.add(c); db.flush()
    raw = RawJob(source="jobmail", external_id="google:1", title="Backend Engineer", company="Globex", url="https://short", location="Pune")
    job, _ = upsert_job(db, c, raw); db.flush()
    raw.url = "https://short&s=SIG"
    job2, created = upsert_job(db, c, raw)
    assert not created and job2.apply_url == "https://short&s=SIG"
