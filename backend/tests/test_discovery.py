from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.models import Company, Job, JobSource, ScanHistory
from app.services.candidate_profile.sync import sync_wiki
from app.services.job_discovery.ashby import AshbyAdapter
from app.services.job_discovery.base import SourceError, get_json
from app.services.job_discovery.greenhouse import GreenhouseAdapter
from app.services.job_discovery.lever import LeverAdapter
from app.services.job_discovery.scan import run_scan
from app.services.job_discovery.store import dedup_key, seed_companies

RECENT = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()

GH = {"jobs": [
    {"id": 1, "title": "Software Engineer, New Grad", "absolute_url": "https://x/1", "first_published": RECENT,
     "location": {"name": "Bengaluru, India"},
     "content": "&lt;h3&gt;Requirements&lt;/h3&gt;&lt;ul&gt;&lt;li&gt;Python and FastAPI&lt;/li&gt;&lt;li&gt;SQL&lt;/li&gt;&lt;/ul&gt;&lt;h3&gt;Nice to have&lt;/h3&gt;&lt;ul&gt;&lt;li&gt;Kubernetes&lt;/li&gt;&lt;li&gt;Redis&lt;/li&gt;&lt;/ul&gt; 0-2 years of experience"},
    {"id": 2, "title": "Senior Backend Engineer", "absolute_url": "https://x/2", "first_published": RECENT,
     "location": {"name": "Bengaluru, India"}, "content": "5+ years"},
    {"id": 3, "title": "Software Engineer", "absolute_url": "https://x/3", "first_published": RECENT,
     "location": {"name": "San Francisco, CA"}, "content": "new grad"},
    {"id": 4, "title": "", "absolute_url": "", "location": {"name": "Pune"}, "content": ""},
]}
LEVER = [{"id": "a1", "text": "Backend Engineer", "hostedUrl": "https://l/a1", "createdAt": 1_900_000_000_000,
          "categories": {"location": "Gurugram"}, "descriptionPlain": "Entry level. Python.", "workplaceType": "hybrid"}]
ASHBY = {"jobs": [{"id": "z", "title": "Software Engineer", "jobUrl": "https://a/z", "isListed": True,
                   "location": "Remote - India", "isRemote": True, "publishedAt": RECENT,
                   "descriptionPlain": "Fresher friendly. Python.", "address": {"postalAddress": {"addressCountry": "India"}}},
                  {"id": "h", "title": "Hidden", "jobUrl": "https://a/h", "isListed": False}]}


def transport(handler_map):
    def handler(req: httpx.Request):
        for frag, (code, body) in handler_map.items():
            if frag in str(req.url):
                return httpx.Response(code, json=body)
        return httpx.Response(404, json={})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_greenhouse_adapter_unescapes_html_and_parses_dates():
    jobs = GreenhouseAdapter().fetch("Acme", "acme", transport({"greenhouse": (200, GH)}))
    assert jobs[0].location == "Bengaluru, India" and "- Python and FastAPI" in jobs[0].description_text
    assert "<" not in jobs[0].description_text and jobs[0].posted_at is not None


def test_lever_and_ashby_adapters():
    lj = LeverAdapter().fetch("L", "l", transport({"lever": (200, LEVER)}))
    assert lj[0].posted_at.year >= 2030 - 1 and lj[0].location == "Gurugram"
    aj = AshbyAdapter().fetch("A", "a", transport({"ashbyhq": (200, ASHBY)}))
    assert len(aj) == 1 and aj[0].remote_flag and aj[0].country == "India"  # unlisted posting skipped


def test_get_json_retries_then_raises(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    calls = []
    def h(req):
        calls.append(1)
        return httpx.Response(503)
    with pytest.raises(SourceError):
        get_json(httpx.Client(transport=httpx.MockTransport(h)), "https://x/y", attempts=3)
    assert len(calls) == 3


def test_get_json_404_is_not_retried():
    calls = []
    def h(req):
        calls.append(1)
        return httpx.Response(404)
    with pytest.raises(SourceError):
        get_json(httpx.Client(transport=httpx.MockTransport(h)), "https://x/y")
    assert len(calls) == 1


def test_dedup_key_ignores_case_and_secondary_locations():
    a = dedup_key("acme", "Software Engineer (Backend)", "Pune; Mumbai")
    assert a == dedup_key("acme", "software engineer", "pune")
    assert a != dedup_key("acme", "software engineer", "delhi")


def test_seed_marks_manual_companies_disabled(db):
    seed_companies(db)
    assert seed_companies(db) == 0  # idempotent
    g = db.scalar(select(Company).where(Company.name == "Google"))
    assert g.ats == "manual" and not g.enabled
    assert db.scalar(select(Company).where(Company.name == "Stripe")).enabled


def test_end_to_end_scan_filters_scores_and_dedups(db, wiki):
    sync_wiki(db, wiki, {"projects/compass.md"})
    seed_companies(db)
    for c in db.scalars(select(Company)):
        c.enabled = c.name in ("Stripe", "CRED")
    db.commit()
    client = transport({"boards-api.greenhouse.io": (200, GH), "api.lever.co": (200, LEVER)})
    scan = run_scan(db, client=client)
    assert scan.status == "ok" and scan.fetched == 5
    jobs = {j.title: j for j in db.scalars(select(Job))}
    assert set(jobs) == {"Software Engineer, New Grad", "Backend Engineer"}  # senior, US-based and blank skipped
    j = jobs["Software Engineer, New Grad"]
    assert j.eligibility == "eligible" and j.score > 50
    terms = {m["term"]: m["status"] for m in j.analysis["matching_skills"]}
    assert terms["Python"] == "demonstrated" and terms["FastAPI"] == "demonstrated"
    gaps = {m["term"] for m in j.analysis["missing_skills"]}
    assert "Kubernetes" in gaps
    assert {b["term"] for b in j.analysis["blocked_skills"]} == {"Redis"}  # on the do-not-claim list
    assert db.scalar(select(JobSource).where(JobSource.job_id == j.id))

    # rescan: no duplicates, jobs stay active
    run_scan(db, client=client)
    assert len(db.scalars(select(Job)).all()) == 2

    # a posting that disappears from a healthy board is expired
    GH["jobs"].pop(0)
    run_scan(db, client=client)
    assert db.scalar(select(Job).where(Job.title == "Software Engineer, New Grad")).status == "expired"


def test_source_failure_is_isolated_and_tracked(db, wiki, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    sync_wiki(db, wiki)
    seed_companies(db)
    for c in db.scalars(select(Company)):
        c.enabled = c.name in ("Stripe", "CRED")
    db.commit()
    client = transport({"boards-api.greenhouse.io": (500, {}), "api.lever.co": (200, LEVER)})
    scan = run_scan(db, client=client)
    assert scan.source_results["Stripe"]["error"] and scan.source_results["CRED"]["kept"] == 1
    assert db.scalar(select(Company).where(Company.name == "Stripe")).consecutive_failures == 1
    assert scan.status == "ok"


def test_smartrecruiters_prefilters_before_fetching_details():
    from app.services.job_discovery.smartrecruiters import SmartRecruitersAdapter
    lst = {"totalFound": 3, "content": [
        {"id": "1", "name": "Software Engineer", "releasedDate": RECENT, "location": {"city": "Bengaluru", "country": "in"}},
        {"id": "2", "name": "Senior Software Engineer", "releasedDate": RECENT, "location": {"city": "Bengaluru", "country": "in"}},
        {"id": "3", "name": "Software Engineer", "releasedDate": RECENT, "location": {"city": "Austin", "country": "us"}}]}
    detail = {"postingUrl": "https://jobs.smartrecruiters.com/acme/1", "jobAd": {"sections": {"jobDescription": {"text": "<p>Python, fresher</p>"}}}}
    seen = []
    def h(req):
        seen.append(req.url.path)
        return httpx.Response(200, json=detail if req.url.path.endswith("/1") else lst)
    out = SmartRecruitersAdapter().fetch("Acme", "acme", httpx.Client(transport=httpx.MockTransport(h)))
    assert [j.external_id for j in out] == ["1"] and "Python" in out[0].description_text
    assert not any(p.endswith(("/2", "/3")) for p in seen)  # rejected postings never cost a detail request


def test_seed_upgrades_previously_unsupported_company(db):
    from app.models import Company
    db.add(Company(name="Swiggy", slug="swiggy", ats="manual", board_token="", enabled=False)); db.commit()
    seed_companies(db)
    c = db.scalar(select(Company).where(Company.name == "Swiggy"))
    assert (c.ats, c.board_token, c.enabled) == ("smartrecruiters", "swiggy", True)


def test_amazon_and_atlassian_adapters():
    from app.services.job_discovery.careers import AmazonAdapter, AtlassianAdapter
    am = {"hits": 1, "jobs": [{"id_icims": "99", "title": "SDE I", "job_path": "/en/jobs/99/sde-i", "normalized_location": "Bengaluru, Karnataka, IND",
                               "description": "<p>Build</p>", "basic_qualifications": "- Python", "posted_date": "November 20, 2026", "country_code": "IND"}]}
    seen = {}
    def h(req):
        seen["q"] = str(req.url)
        return httpx.Response(200, json=am)
    j = AmazonAdapter().fetch("Amazon", "IND", httpx.Client(transport=httpx.MockTransport(h)))[0]
    assert "normalized_country_code" in seen["q"] and j.url == "https://www.amazon.jobs/en/jobs/99/sde-i" and j.posted_at.year == 2026
    at = [{"id": 5, "title": "Backend Engineer", "locations": ["Remote - India - Remote"], "overview": "<p>fresher</p>",
           "portalJobPost": {"portalUrl": "https://careers/5", "updatedDate": "2026-11-20 07:14 AM"}}]
    a = AtlassianAdapter().fetch("Atlassian", "", httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=at))))[0]
    assert a.remote_flag and a.url == "https://careers/5" and "India" in a.location


def test_aggregator_jobs_get_their_own_employer_and_stay_off_the_public_page(db, wiki, tmp_path):
    from app.models import Company, Job
    from app.snapshot.export import export_snapshot
    sync_wiki(db, wiki, {"projects/compass.md"})
    seed_companies(db)
    for c in db.scalars(select(Company)):
        c.enabled = c.name == "Remotive (remote jobs)"
    db.commit()
    feed = {"jobs": [{"id": 7, "title": "Backend Engineer", "company_name": "Globex", "url": "https://remotive.com/j/7",
                      "candidate_required_location": "Worldwide", "publication_date": RECENT[:19],
                      "description": "<p>Python. Entry level welcome. 0-2 years of experience</p>"},
                     {"id": 8, "title": "Backend Engineer", "company_name": "Initech", "url": "https://remotive.com/j/8",
                      "candidate_required_location": "USA Only", "publication_date": RECENT[:19], "description": "Python"}]}
    scan = run_scan(db, client=transport({"remotive.com/api": (200, feed)}))
    assert scan.status == "ok"
    j = db.scalar(select(Job).where(Job.title == "Backend Engineer"))
    assert j.company.name == "Globex" and j.eligibility == "eligible" and j.work_mode == "remote"
    assert db.scalar(select(Company).where(Company.name == "Globex")).enabled is False   # never scanned directly
    assert export_snapshot(db, tmp_path / "s", min_score=0) == 0                          # Remotive's terms: not republished


def test_oracle_hcm_adapter_prefilters_and_builds_apply_url():
    from app.services.job_discovery.careers import OracleHcmAdapter
    lst = {"items": [{"TotalJobsCount": 3, "requisitionList": [
        {"Id": "1", "Title": "Software Engineer I", "PrimaryLocation": "Bengaluru, Karnataka, India", "PostedDate": RECENT[:10]},
        {"Id": "2", "Title": "Lead Software Engineer", "PrimaryLocation": "Hyderabad, India", "PostedDate": RECENT[:10]},
        {"Id": "3", "Title": "Relationship Banker", "PrimaryLocation": "Mumbai, India", "PostedDate": RECENT[:10]}]}]}
    det = {"items": [{"ExternalDescriptionStr": "<p>Build</p>", "ExternalQualificationsStr": "<ul><li>Python</li></ul>"}]}
    asked = []
    def h(req):
        asked.append(str(req.url))
        return httpx.Response(200, json=det if "Details" in req.url.path else lst)
    out = OracleHcmAdapter().fetch("JPMorgan Chase", "x.fa.oraclecloud.com|CX_1|99", httpx.Client(transport=httpx.MockTransport(h)))
    assert [j.external_id for j in out] == ["1"] and "Qualifications:" in out[0].description_text
    assert out[0].url == "https://x.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/1"
    assert sum("Details" in a for a in asked) == 1 and "locationId%3D99" in asked[0]


def test_workday_adapter_filters_country_and_prefilters_titles(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    from app.services.job_discovery.workday import WorkdayAdapter
    facets = {"total": 3, "facets": [{"facetParameter": "locationCountry", "values": [{"descriptor": "India", "id": "IND1"}]}], "jobPostings": []}
    listing = {"total": 2, "jobPostings": [
        {"title": "Software Engineer I", "externalPath": "/job/Pune/SWE-I_R1", "locationsText": "Pune, India", "postedOn": "Posted Today", "bulletFields": ["R1"]},
        {"title": "Senior Software Engineer", "externalPath": "/job/Pune/SR_R2", "locationsText": "Pune, India", "postedOn": "Posted Today", "bulletFields": ["R2"]}]}
    detail = {"jobPostingInfo": {"jobDescription": "<p>Python. 0-2 years of experience</p>", "externalUrl": "https://x/job/R1",
                                 "startDate": RECENT[:10], "location": "Pune, India"}}
    bodies = []
    def h(req):
        if req.method == "POST":
            import json as _j
            body = _j.loads(req.content); bodies.append(body)
            return httpx.Response(200, json=facets if body["limit"] == 1 else listing)
        return httpx.Response(200, json=detail)
    out = WorkdayAdapter().fetch("Acme", "x.wd5.myworkdayjobs.com|acme|Ext", httpx.Client(transport=httpx.MockTransport(h)))
    assert [j.external_id for j in out] == ["R1"] and "Python" in out[0].description_text
    assert bodies[1]["appliedFacets"] == {"locationCountry": ["IND1"]}


def test_workday_is_incremental_and_resumes_after_rate_limit(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    from app.services.job_discovery.workday import WorkdayAdapter
    jobs = [{"title": f"Software Engineer I {i}", "externalPath": f"/job/P/J{i}", "locationsText": "Pune, India",
             "postedOn": "Posted Today", "bulletFields": [f"R{i}"]} for i in range(5)]
    listing = {"total": 5, "facets": [], "jobPostings": jobs}
    detail = {"jobPostingInfo": {"jobDescription": "<p>Python 0-2 years of experience</p>", "location": "Pune, India"}}
    calls = {"detail": 0, "limit_after": None}
    def h(req):
        if req.method == "POST":
            return httpx.Response(200, json=listing)
        calls["detail"] += 1
        if calls["limit_after"] and calls["detail"] > calls["limit_after"]:
            return httpx.Response(429)
        return httpx.Response(200, json=detail)
    a = WorkdayAdapter()
    a.cooldown = 0
    a.max_details = 2
    a.stored_ids, a.seen_ids = {"R0"}, {"R1"}
    out = a.fetch("Acme", "x.wd5.myworkdayjobs.com|acme|Ext", httpx.Client(transport=httpx.MockTransport(h)))
    # R0 kept alive with no detail request, R1 skipped, R2 and R3 fetched (cap 2), R4 left for the next scan
    assert sorted(j.external_id for j in out) == ["R0", "R2", "R3"] and calls["detail"] == 2 and a.partial
    assert a.processed_ids == {"R2", "R3"} and out[0].description_text == ""
    # next scan resumes with the rest
    a2 = WorkdayAdapter(); a2.max_details = 5; a2.stored_ids, a2.seen_ids = {"R0", "R2", "R3"}, {"R1"}
    calls["detail"] = 0
    out2 = a2.fetch("Acme", "x.wd5.myworkdayjobs.com|acme|Ext", httpx.Client(transport=httpx.MockTransport(h)))
    assert calls["detail"] == 1 and not a2.partial and "R4" in {j.external_id for j in out2}
    # a 429 on details stops quietly and marks the run partial
    a3 = WorkdayAdapter(); a3.cooldown = 0; calls.update(detail=0, limit_after=1)
    out3 = a3.fetch("Acme", "x.wd5.myworkdayjobs.com|acme|Ext", httpx.Client(transport=httpx.MockTransport(h)))
    assert a3.partial and len(out3) == 1 and a3._cooldowns == a3.max_cooldowns   # waited and retried, then gave up


def test_host_limiter_spaces_requests_and_backs_off_on_429(monkeypatch):
    from app.services.job_discovery.base import HostLimiter
    clock = {"t": 100.0}; slept = []
    monkeypatch.setattr("time.monotonic", lambda: clock["t"])
    monkeypatch.setattr("time.sleep", lambda s: (slept.append(round(s, 2)), clock.__setitem__("t", clock["t"] + s)))
    lim = HostLimiter()
    req = httpx.Request("GET", "https://api.lever.co/v0/postings/x")
    lim.before(req); lim.before(req); lim.before(req)
    assert slept == [0.25, 0.25]                                    # first free, then one gap each
    lim.after(httpx.Response(429, request=req, headers={"retry-after": "7"}))
    assert lim._gap["api.lever.co"] == 7.0                          # Retry-After wins over doubling
    lim.before(req)
    assert slept[-1] >= 6.9
    for _ in range(40):
        lim.after(httpx.Response(200, request=req))
    assert lim._gap["api.lever.co"] == 0.25                          # eases back to the base gap
    wd = httpx.Request("POST", "https://nvidia.wd5.myworkdayjobs.com/x")
    adobe = httpx.Request("POST", "https://adobe.wd5.myworkdayjobs.com/x")
    assert lim._group(wd.url.host) == lim._group(adobe.url.host) == "workday"   # one throttle for every Workday tenant


def test_dead_board_is_disabled_after_three_404s_but_rate_limits_are_not_counted(db, wiki, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    from app.models import Company
    sync_wiki(db, wiki, set())
    db.add(Company(name="Gone", slug="gone", ats="greenhouse", board_token="gone", enabled=True, priority=1))
    db.add(Company(name="Busy", slug="busy", ats="lever", board_token="busy", enabled=True, priority=1))
    db.commit()
    client = transport({"greenhouse": (404, {}), "lever": (429, {})})
    for _ in range(3):
        run_scan(db, client=client)
    gone, busy = (db.scalar(select(Company).where(Company.name == n)) for n in ("Gone", "Busy"))
    assert gone.enabled is False and "disabled after" in gone.last_error
    assert busy.enabled is True and busy.consecutive_failures == 0


def test_many_boards_fetched_in_parallel_all_processed(db, wiki):
    from app.models import Company
    sync_wiki(db, wiki, set())
    for i in range(12):
        db.add(Company(name=f"Co{i}", slug=f"co{i}", ats="lever", board_token=f"co{i}", enabled=True, priority=3))
    db.commit()
    lever = [{"id": "a", "text": "Backend Engineer", "hostedUrl": "https://l/a", "createdAt": 1_900_000_000_000,
              "categories": {"location": "Pune"}, "descriptionPlain": "Entry level. Python."}]
    scan = run_scan(db, client=transport({"api.lever.co": (200, lever)}))
    assert scan.status == "ok" and len(scan.source_results) == 12 and all(v["kept"] == 1 for v in scan.source_results.values())


def test_workday_circuit_breaker_skips_the_rest_and_never_blocks_other_boards(db, wiki, monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", lambda s: slept.append(s))
    from app.models import Company
    sync_wiki(db, wiki, set())
    for i in range(6):
        db.add(Company(name=f"WD{i}", slug=f"wd{i}", ats="workday", board_token=f"h{i}.wd5.myworkdayjobs.com|t{i}|Site",
                       enabled=True, priority=3))
    db.add(Company(name="Lever Co", slug="lever-co", ats="lever", board_token="lc", enabled=True, priority=2))
    db.commit()
    lever = [{"id": "a", "text": "Backend Engineer", "hostedUrl": "https://l/a", "createdAt": 1_900_000_000_000,
              "categories": {"location": "Pune"}, "descriptionPlain": "Entry level. Python."}]
    scan = run_scan(db, client=transport({"myworkdayjobs.com": (429, {}), "api.lever.co": (200, lever)}))
    res = scan.source_results
    assert res["Lever Co"]["kept"] == 1                                              # processed regardless of Workday
    refused = [k for k, v in res.items() if k.startswith("WD") and v["error"]]
    skipped = [k for k, v in res.items() if k.startswith("WD") and v.get("skipped")]
    assert len(refused) == 3 and len(skipped) == 3                                   # gave up after 3 in a row
    assert not any(x >= 60 for x in slept)                                           # no 75 s cooldowns on a first-request 429


def test_seed_syncs_curated_priority_and_moves_dead_boards(db):
    from app.models import Company
    from app.services.job_discovery.watchlist import VERIFIED
    prio = {v[0]: v for v in VERIFIED}
    db.add(Company(name="Groww", slug="groww", ats="manual", board_token="", priority=5, enabled=False))
    db.add(Company(name="NVIDIA", slug="nvidia", ats="workday", board_token="x|y|z", priority=1, enabled=True))
    db.add(Company(name="Thoughtworks", slug="thoughtworks", ats="greenhouse", board_token="thoughtworks", priority=2,
                   enabled=False, last_error="disabled after 3 failures: HTTP 404"))
    db.commit()
    seed_companies(db)
    gw = db.scalar(select(Company).where(Company.name == "Groww"))
    assert (gw.ats, gw.enabled, gw.priority) == (prio["Groww"][1], True, prio["Groww"][4])   # placeholder upgraded, priority synced
    nv = db.scalar(select(Company).where(Company.name == "NVIDIA"))
    assert nv.enabled is False and "bot challenge" in nv.last_error                            # Workday tenants switched off
    tw = db.scalar(select(Company).where(Company.name == "Thoughtworks"))
    assert (tw.ats, tw.enabled) == (prio["Thoughtworks"][1], True)           # moved to its working board and re-enabled



def test_bot_challenge_is_detected_and_stops_workday_at_once(db, wiki, monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", lambda s: slept.append(s))
    from app.models import Company
    from app.services.job_discovery.base import BotChallengeError, get_json
    challenge = lambda req: httpx.Response(429, headers={"cf-mitigated": "challenge"}, text="<html>")  # noqa: E731
    with pytest.raises(BotChallengeError):
        get_json(httpx.Client(transport=httpx.MockTransport(challenge)), "https://x/y")
    assert slept == []                                                     # never retried
    sync_wiki(db, wiki, set())
    for i in range(5):
        db.add(Company(name=f"WD{i}", slug=f"wd{i}", ats="workday", board_token=f"h{i}.wd5.myworkdayjobs.com|t|S",
                       enabled=True, priority=3))
    db.commit()
    scan = run_scan(db, client=httpx.Client(transport=httpx.MockTransport(challenge)))
    errors = [k for k, v in scan.source_results.items() if v["error"]]
    skipped = [k for k, v in scan.source_results.items() if v.get("skipped")]
    assert len(errors) == 1 and len(skipped) == 4                          # one challenge, the rest are not even tried


def test_relisted_job_is_rejudged_under_current_rules(db, wiki):
    from app.models import Company, Job
    sync_wiki(db, wiki, set())
    db.add(Company(name="Acme", slug="acme", ats="lever", board_token="acme", enabled=True, priority=1)); db.commit()
    posting = [{"id": "x1", "text": "Software Development Engineer 3", "hostedUrl": "https://l/x1", "createdAt": 1_900_000_000_000,
                "categories": {"location": "Pune"}, "descriptionPlain": "fresher. Python."}]
    client = transport({"api.lever.co": (200, posting)})
    run_scan(db, client=client)
    # simulate a job stored by an older rule set that let it through
    db.add(Job(dedup_key="old", company_id=db.scalar(select(Company).where(Company.name == "Acme")).id,
               title="Software Development Engineer 3", title_norm="software development engineer 3", location="Pune",
               apply_url="https://l/x1", eligibility="eligible", score=84))
    db.flush()
    from app.models import JobSource
    j = db.scalar(select(Job).where(Job.dedup_key == "old"))
    db.add(JobSource(job_id=j.id, source="lever", external_id="x1", url="https://l/x1")); db.commit()
    scan = run_scan(db, client=client)
    assert db.get(Job, j.id).eligibility == "rejected" and scan.source_results["Acme"].get("rejudged") == 1


def test_every_scan_rechecks_stored_jobs_that_no_source_lists_again(db, wiki):
    from datetime import datetime, timedelta, timezone
    from app.models import Company, Job
    sync_wiki(db, wiki, set())
    c = Company(name="Old", slug="old", ats="aggregator", board_token="", enabled=False); db.add(c); db.flush()
    now = datetime.now(timezone.utc)
    stale = Job(dedup_key="a", company_id=c.id, title="Software Development Engineer 3", title_norm="x", location="Noida",
                apply_url="https://a", eligibility="uncertain", score=84, posted_at=now)
    expired = Job(dedup_key="b", company_id=c.id, title="Software Engineer", title_norm="y", location="Pune",
                  apply_url="https://b", description="fresher", eligibility="eligible", score=80, posted_at=now - timedelta(days=400))
    good = Job(dedup_key="c", company_id=c.id, title="Software Engineer", title_norm="z", location="Pune",
               apply_url="https://c", description="fresher", eligibility="eligible", score=80, posted_at=now)
    db.add_all([stale, expired, good]); db.commit()
    run_scan(db, client=transport({}))
    assert db.get(Job, stale.id).eligibility == "rejected"      # newer level rule
    assert db.get(Job, expired.id).eligibility == "rejected"    # past the freshness window
    assert db.get(Job, good.id).eligibility == "eligible"       # untouched: the re-check never promotes or demotes good jobs


def test_removed_source_is_disabled_and_its_jobs_retired(db, wiki):
    from app.models import Company, Job, JobSource
    sync_wiki(db, wiki, set())
    c = Company(name="Careerjet (job search)", slug="cj", ats="careerjet", board_token="", enabled=True, priority=3)
    emp = Company(name="Globex", slug="globex", ats="aggregator", board_token="", enabled=False)
    db.add_all([c, emp]); db.flush()
    only = Job(dedup_key="a", company_id=emp.id, title="Backend Engineer", title_norm="x", apply_url="https://a", eligibility="eligible", score=80)
    both = Job(dedup_key="b", company_id=emp.id, title="Data Engineer", title_norm="y", apply_url="https://b", eligibility="eligible", score=80)
    google = Job(dedup_key="g", company_id=emp.id, title="SDE", title_norm="g", apply_url="https://g", eligibility="eligible", score=80)
    db.add_all([only, both, google]); db.flush()
    db.add(JobSource(job_id=google.id, source="jobmail", external_id="google:1", url="https://g"))
    db.add_all([JobSource(job_id=only.id, source="careerjet", external_id="1", url="https://a"),
                JobSource(job_id=both.id, source="careerjet", external_id="2", url="https://b"),
                JobSource(job_id=both.id, source="adzuna", external_id="9", url="https://b")]); db.commit()
    run_scan(db, client=transport({}))
    assert db.get(Company, c.id).enabled is False
    assert db.get(Job, only.id).active is False and db.get(Job, only.id).status == "expired"   # only Careerjet found it
    assert db.get(Job, both.id).active is True                                                  # Adzuna found it too
    assert [x.source for x in db.get(Job, both.id).sources] == ["adzuna"]                      # no longer credited
    assert db.get(Job, google.id).active is False                                              # Google alerts are off
