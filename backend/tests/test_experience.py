import pytest

from app.services.job_matching.eligibility import evaluate
from app.services.job_matching.experience import parse
from app.services.job_matching.preferences import Preferences
from datetime import datetime, timezone

AMAZON_ASA = """Build things.

Basic qualifications:
- 3+ years of non-internship professional software development experience
- 2+ years of non-internship design or architecture (design patterns, reliability and scaling) of new and existing systems experience
- Experience programming with at least one software programming language

Preferred qualifications:
- 3+ years of full software development life cycle, including coding standards, code reviews experience
- Bachelor's degree in computer science or equivalent"""

AMAZON_L4 = """Basic qualifications:
- Bachelor's degree in Computer Science or Engineering
- Experience of 1 to 3 years as an SDE

Preferred qualifications:
- Exposure to AWS, Full stack development experience"""

NO_YEARS = """Requirements:
- Bachelor's degree in Computer Science
- Experience programming with at least one software programming language
Preferred qualifications:
- 5+ years of experience with distributed systems"""


@pytest.mark.parametrize("text,lo,hi", [
    ("3+ years of non-internship professional software development experience", 3, 3),
    ("Experience of 1 to 3 years as an SDE", 1, 3),
    ("Minimum of 4 years' experience in backend", 4, 4),
    ("at least 2 years of relevant experience", 2, 2),
    ("5-8 years of professional experience", 5, 8),
    ("0-2 years of experience", 0, 2),
    ("We have been building software for over 20 years and love it", None, None),
    ("Must be 18 years of age", None, None),
    ("In the last 5 years we grew 10x", None, None),
])
def test_experience_phrases(text, lo, hi):
    e = parse("Software Engineer", text)
    assert (e.min_required, e.max_required) == (lo, hi)


def test_preferred_years_never_reject():
    e = parse("Software Engineer", AMAZON_L4 + "\nPreferred: 6+ years of experience")
    assert e.min_required == 1 and e.preferred_min == 6


def test_amazon_sections_separate_required_from_preferred():
    e = parse("Software Development Engineer, ASA", AMAZON_ASA)
    assert e.min_required == 3 and e.preferred_min == 3 and e.basis == "stated"


def test_basis_levels():
    assert parse("Software Dev Engineer I", "Build things.").basis == "level"
    assert parse("Backend Engineer", "New grads welcome").basis == "fresher"
    assert parse("Software Engineer", NO_YEARS).basis == "inferred"
    assert parse("Software Engineer", "Build things.").basis == "unknown"
    assert parse("Software Engineer", "Bachelor's or graduate degree required.").basis == "unknown"  # 'graduate degree' is not a fresher cue


P = Preferences()
NOW = datetime.now(timezone.utc)


def ev(title, desc, loc="Bengaluru, India"):
    return evaluate(title, loc, desc, NOW, P)


def test_real_amazon_cases():
    assert ev("Software Development Engineer, ASA", AMAZON_ASA).status == "rejected"      # 3+ years required
    l4 = ev("Software Dev Engineer I, L4", AMAZON_L4)
    assert l4.status == "eligible" and l4.experience_min == 1                              # 1 to 3 years: min 1 fits
    inf = ev("Software Development Engineer", NO_YEARS)
    assert inf.status == "eligible" and inf.experience_basis == "inferred"                 # preferred 5+ ignored
    assert ev("Software Engineer", "Build backend services.").status == "uncertain"


def test_title_level_rules():
    assert ev("Site Reliability Engineer- II", "fresher").status == "rejected"
    assert ev("Software Development Engineer III", "fresher").status == "rejected"
    for t in ("Data Centre Linux & HW Engineer, India", "Developer Relations Engineer", "Demo Engineering Developer",
              "Associate, ML Data Operations, GO-AI Operations", "ICQA Research Analyst, ICQA", "Business Analyst"):
        assert ev(t, "fresher").status == "rejected", t


def test_internships_are_opt_in():
    assert ev("Data Scientist I 6M Intern", "fresher").status == "rejected"
    p = Preferences(include_internships=True)
    assert evaluate("Software Engineer Intern", "Pune", "fresher", NOW, p).status == "eligible"


from app.services.job_matching.requirements import extract_requirements
from app.services.job_matching.vocab import find_terms, load_extra


def test_requirements_sections_and_boilerplate():
    desc = """About us
We love Kubernetes and Rust at our company.

Responsibilities:
- Build services in Go

Basic qualifications:
- Python and SQL
- No experience with Java required

Preferred qualifications:
- Docker, AWS Lambda
"""
    r = {x.term: x.priority for x in extract_requirements("Backend Engineer", desc)}
    assert r["Python"] == "required" and r["SQL"] == "required"
    assert r["Docker"] == "preferred" and r["AWS"] == "preferred"
    assert "Kubernetes" not in r and "Rust" not in r      # company boilerplate is ignored
    assert "Java" not in r                                 # negated mention is ignored


def test_broad_terms_no_longer_match_marketing_words():
    assert "System Design" not in find_terms("We build scalable growth for customers")
    assert "Low latency" not in find_terms("high-performance team culture")
    assert "AWS" not in find_terms("lambda functions in Python")


def test_user_vocab_file(tmp_path):
    f = tmp_path / "skills.yml"
    f.write_text("terms:\n  Svelte: {category: framework, patterns: ['svelte(?:kit)?']}\n")
    assert load_extra(f) == 1 and "Svelte" in find_terms("We use SvelteKit")
    assert load_extra(tmp_path / "missing.yml") == 0


def test_preferences_yaml_declared_target_avoid(tmp_path):
    from app.services.job_matching.candidate_index import CandidateIndex
    from app.services.job_matching.eligibility import Eligibility
    from app.services.job_matching.preferences import Preferences
    from app.services.job_matching.requirements import Requirement
    from app.services.job_matching.scoring import score_job
    f = tmp_path / "preferences.yml"
    f.write_text("experience: {max_years: 1}\nskills:\n  declared: [Kubernetes]\n  target: [Python]\n  avoid: [PHP]\nmax_jobs_per_company: 3\n")
    p = Preferences.from_yaml(f)
    assert (p.max_experience_years, p.declared_skills, p.avoid_skills, p.max_jobs_per_company) == (1, ["Kubernetes"], ["PHP"], 3)
    assert Preferences.from_yaml(tmp_path / "none.yml").max_experience_years == 2.0   # missing file: defaults
    idx = CandidateIndex.from_profile({}); idx.add_declared(["kubernetes", "NotASkill"])
    assert idx.status("Kubernetes") == "declared" and idx.status("NotASkill") == "missing"
    e = Eligibility(); e.experience_min = 0; e.experience_basis = "stated"; e.location_ok = "yes"
    reqs = [Requirement("Python", "language", "required"), Requirement("PHP", "language", "required")]
    base = score_job(title="Backend Engineer", description="", posted_at=None, reqs=reqs, elig=e, idx=idx, prefs=Preferences())
    mine = score_job(title="Backend Engineer", description="", posted_at=None, reqs=reqs, elig=e, idx=idx, prefs=p)
    assert mine["score"] == base["score"] - 10 and any("avoid list" in w for w in mine["analysis"]["weaknesses"])
    off = score_job(title="Backend Engineer", description="", posted_at=None, reqs=[Requirement("Java", "language", "required")],
                    elig=e, idx=idx, prefs=p)
    assert off["score"] <= 54 and "Names none of your target skills" in off["analysis"]["weaknesses"]
    assert score_job(title="x", description="", posted_at=None, reqs=[Requirement("Kubernetes", "devtool", "required")],
                     elig=e, idx=idx, prefs=Preferences())["analysis"]["matching_skills"][0]["status"] == "declared"


def test_bank_style_titles():
    for t in ("SRE III - VMware VCF", "Applied AI AM Associate", "Reference Data Analyst",
              "Data Management Financial Controller-Analyst", "Lead Software Engineer", "Software Engineer III - Python"):
        assert ev(t, "fresher").status == "rejected", t
    assert ev("Software Engineer I - Java", "fresher").status == "eligible"
