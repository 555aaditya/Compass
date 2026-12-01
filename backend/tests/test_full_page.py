import json

from sqlalchemy import select

from app.models import Application, Company, Job, JobSource
from app.snapshot.crypto import decrypt_json, encrypt_json
from app.snapshot.export import export_full
from app.snapshot.feedback import apply_feedback, load_feedback_file


def seed(db):
    c = Company(name="Acme", slug="acme", ats="greenhouse", board_token="a"); db.add(c); db.flush()
    rows = []
    for i, (score, status, src) in enumerate([(90, "discovered", "careerjet"), (80, "discovered", "jobmail"),
                                              (75, "not_interested", "greenhouse"), (50, "discovered", "adzuna")]
                                             + [(70, "discovered", "greenhouse")] * 8):
        j = Job(dedup_key=f"k{i}", company_id=c.id, title=f"Engineer {i}", title_norm=f"e{i}", location="Pune",
                apply_url=f"https://x/{i}", eligibility="eligible", score=score, category="strong", status=status,
                analysis={"why_matches": ["Matches Python"]})
        db.add(j); db.flush()
        db.add(JobSource(job_id=j.id, source=src, external_id=("linkedin:1" if src == "jobmail" else str(i)), url="https://x"))
        rows.append(j)
    db.commit()
    return rows


def test_full_page_lists_every_source_no_company_cap_and_is_encrypted(db, tmp_path):
    seed(db)
    n = export_full(db, tmp_path, "pw", "me/repo")
    blob = json.loads((tmp_path / "jobs.enc.json").read_text())
    assert "Engineer" not in json.dumps(blob)                                    # nothing readable without the password
    data = decrypt_json(blob, "pw")
    keys = {j["key"] for j in data["jobs"]}
    assert n == 10 and "k2" not in keys and "k3" not in keys                   # removed (not_interested) and <55 left out
    assert sum(1 for j in data["jobs"] if j["company"] == "Acme") == 10        # no 6-per-company cap
    assert {"Careerjet", "Alert email (Linkedin)", "Greenhouse"} <= {j["source"] for j in data["jobs"]}
    html = (tmp_path / "index.html").read_text()
    assert 'const REPO="me/repo"' in html and "Remove" in html and "Applied" in html and not (tmp_path / "jobs.json").exists()


def test_page_feedback_marks_applied_removed_and_undo(db, tmp_path):
    rows = seed(db)
    f = tmp_path / "feedback.enc.json"
    f.write_text(json.dumps(encrypt_json({"items": {"k0": {"applied": True}, "k1": {"removed": True}, "nope": {"applied": True}}}, "pw")))
    marks = load_feedback_file(f, "pw")
    assert apply_feedback(db, marks) == {"applied": 1, "removed": 1, "reopened": 0, "unknown": 1}
    assert db.get(Job, rows[0].id).status == "applied" and db.get(Job, rows[1].id).status == "not_interested"
    assert apply_feedback(db, marks)["applied"] == 0                           # idempotent across scans
    assert apply_feedback(db, {"k0": {"applied": False}})["reopened"] == 1      # unticking undoes only what the page did
    assert db.get(Job, rows[0].id).status == "discovered"
    assert load_feedback_file(f, "wrong") == {} and load_feedback_file(tmp_path / "missing", "pw") == {}
    assert db.scalars(select(Application)).all()                               # history recorded
