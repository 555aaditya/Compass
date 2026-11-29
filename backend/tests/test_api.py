import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import get_db, get_settings
from app.api.routes import router
from app.core.config import Settings
from app.models import Company, Job, JobSkill, ResumeVersion


@pytest.fixture
def client(db, tmp_path):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None, generated_resumes_path=tmp_path, master_resume_path=tmp_path / "nomaster" / "main.tex")
    return TestClient(app)


@pytest.fixture
def jobs(db):
    a = Company(name="Alpha", slug="alpha", ats="greenhouse", board_token="a")
    b = Company(name="Beta", slug="beta", ats="lever", board_token="b")
    db.add_all([a, b]); db.flush()
    rows = [(a, "Backend Engineer", 88, "excellent", "onsite", 0), (a, "Data Engineer", 72, "strong", "hybrid", 1),
            (b, "Software Engineer", 55, "moderate", "remote", None)]
    for i, (c, t, sc, cat, wm, exp) in enumerate(rows):
        j = Job(dedup_key=f"k{i}", company_id=c.id, title=t, title_norm=t.lower(), location="Pune", apply_url=f"https://x/{i}",
                eligibility="eligible", score=sc, category=cat, work_mode=wm, experience_min=exp, analysis={"why_matches": ["x"]})
        j.skills = [JobSkill(term="Python", category="language", priority="required")]
        db.add(j)
    db.commit()


def test_overview_counts(client, jobs):
    o = client.get("/api/overview").json()
    assert o["total_jobs"] == 3 and o["excellent"] == 1 and o["strong"] == 1


def test_filters_and_sorting(client, jobs):
    r = client.get("/api/jobs", params={"min_score": 70}).json()
    assert [j["title"] for j in r["items"]] == ["Backend Engineer", "Data Engineer"]
    assert client.get("/api/jobs", params={"company": "Beta"}).json()["total"] == 1
    assert client.get("/api/jobs", params={"work_mode": "hybrid"}).json()["items"][0]["title"] == "Data Engineer"
    assert client.get("/api/jobs", params={"sort": "company"}).json()["items"][-1]["company"] == "Beta"
    assert client.get("/api/jobs", params={"q": "data"}).json()["total"] == 1
    assert client.get("/api/jobs", params={"max_experience": 0}).json()["total"] == 2  # unknown experience stays visible


def test_status_update_and_history(client, jobs, db):
    jid = client.get("/api/jobs").json()["items"][0]["id"]
    r = client.post(f"/api/jobs/{jid}/status", json={"status": "applied", "note": "via referral"}).json()
    assert r["status"] == "applied" and "referral" in r["notes"]
    assert client.post(f"/api/jobs/{jid}/status", json={"status": "bogus"}).status_code == 422
    assert client.get(f"/api/jobs/{jid}").json()["skills"][0]["term"] == "Python"
    assert client.get("/api/jobs/9999").status_code == 404


def test_settings_persist(client):
    assert client.get("/api/settings").json()["preferences"]["min_match_score"] != 80  # base comes from config/preferences.yml
    client.put("/api/settings", json={"min_match_score": 80, "freshness_days": 30, "bogus": 1})
    p = client.get("/api/settings").json()["preferences"]
    assert p["min_match_score"] == 80 and p["freshness_days"] == 30 and "bogus" not in p


def test_settings_never_expose_secrets(client):
    env = client.get("/api/settings").json()["environment"]
    assert env["telegram_bot_token"] in ("", "***") and env["email_password"] in ("", "***")


def test_company_crud(client, db):
    assert client.post("/api/companies", json={"name": "Zed", "ats": "ashby", "board_token": "zed"}).status_code == 200
    assert client.post("/api/companies", json={"name": "Zed", "ats": "ashby"}).status_code == 409
    assert client.post("/api/companies", json={"name": "Bad", "ats": "taleo"}).status_code == 422
    cid = next(c["id"] for c in client.get("/api/companies").json() if c["name"] == "Zed")
    client.patch(f"/api/companies/{cid}", json={"enabled": False, "priority": 1})
    assert client.delete(f"/api/companies/{cid}").json() == {"deleted": True}


def test_resume_file_whitelist_blocks_traversal(client, jobs, db, tmp_path):
    j = db.query(Job).first()
    (tmp_path / "resume.tex").write_text("x")
    secret = tmp_path.parent / "secret.txt"; secret.write_text("s")
    rv = ResumeVersion(job_id=j.id, directory=str(tmp_path), state="prepared"); db.add(rv); db.commit()
    assert client.get(f"/api/resumes/{rv.id}/files/resume.tex").status_code == 200
    assert client.get(f"/api/resumes/{rv.id}/files/..%2Fsecret.txt").status_code == 404
    assert client.get(f"/api/resumes/{rv.id}/files/resume.pdf").status_code == 404
    assert client.post(f"/api/resumes/{rv.id}/approve", json={}).status_code == 409  # not compiled


def test_generate_resume_without_master_gives_actionable_error(client, jobs):
    jid = client.get("/api/jobs").json()["items"][0]["id"]
    r = client.post(f"/api/jobs/{jid}/resume")
    assert r.status_code == 409 and "import_master" in r.json()["detail"]


def test_manual_lead_is_scored_and_rejected_when_ineligible(client, db):
    r = client.post("/api/jobs/manual", json={"company": "Startup", "title": "Software Engineer", "apply_url": "https://x.io/j",
                                              "location": "Bengaluru", "description": "Python. Freshers welcome."})
    assert r.status_code == 200 and r.json()["eligibility"] == "eligible" and r.json()["source"] == "manual"
    bad = client.post("/api/jobs/manual", json={"company": "Startup", "title": "Senior Engineer", "apply_url": "https://x.io/k",
                                                "location": "Bengaluru"}).json()
    assert bad["eligibility"] == "rejected" and bad["score"] is None
    assert client.post("/api/jobs/manual", json={"company": "S", "title": "t", "apply_url": "javascript:1"}).status_code == 422


def test_snapshot_contains_jobs_only(client, jobs, db, tmp_path):
    from app.snapshot.export import export_snapshot
    n = export_snapshot(db, tmp_path / "site", min_score=50)
    data = (tmp_path / "site" / "jobs.json").read_text()
    assert n == 3 and "Backend Engineer" in data
    for forbidden in ("notes", "description", "resume", "profile", "analysis", "why", "matches"):
        assert forbidden not in data.lower()
    assert "noindex" in (tmp_path / "site" / "index.html").read_text()


def test_snapshot_has_a_source_column(client, jobs, db, tmp_path):
    from app.models import Job, JobSource
    from app.snapshot.export import export_snapshot
    j = db.query(Job).first()
    db.add(JobSource(job_id=j.id, source="greenhouse", external_id="1", url="https://x")); db.commit()
    export_snapshot(db, tmp_path / "s", min_score=50)
    import json
    rows = json.loads((tmp_path / "s" / "jobs.json").read_text())["jobs"]
    assert any(r["source"] == "Greenhouse" for r in rows)
    html = (tmp_path / "s" / "index.html").read_text()
    assert ">Source</th>" in html and "cache:\"no-store\"" in html


def test_source_report_counts(db, jobs):
    from app.models import Job, JobSource
    from app.services.job_discovery.report import format_report, source_report
    from app.services.job_matching.preferences import Preferences
    for j in db.query(Job).all():
        db.add(JobSource(job_id=j.id, source="careerjet", external_id=str(j.id), url="https://x"))
    db.add(JobSource(job_id=db.query(Job).first().id, source="jobmail", external_id="linkedin:9", url="https://y"))
    db.commit()
    rows = {r["source"]: r for r in source_report(db, Preferences())}
    assert rows["Careerjet"]["kept"] == 3 and rows["Alert email (Linkedin)"]["unique"] == 0
    assert "Careerjet" in format_report(list(rows.values()))
