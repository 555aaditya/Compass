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


def test_irrelevant_titles_from_the_public_page_are_rejected():
    for t in ("Associate - Creative Technologist", "Clinical Genomics Scientist, Prenatal (Part-Time Contractor)",
              "Android Mobile Software Engineer (Milan)", "Developer Engagement Team  (Contract)",
              "Software Engineer (Contract)", "Backend Developer - Freelance"):
        assert ev(t, "fresher").status == "rejected", t
    for t in ("Data Scientist", "Applied Scientist I", "Software Engineer (Bengaluru)", "Backend Engineer (Remote, India)"):
        assert ev(t, "fresher").status == "eligible", t


def test_employer_department_label_decides_ambiguous_titles():
    from app.services.job_discovery.base import with_department
    assert ev("Associate", with_department("fresher", "Marketing")).status == "rejected"
    assert ev("Technology Analyst", with_department("fresher", "Sales Enablement")).status == "rejected"
    assert ev("Software Engineer", with_department("fresher", "Engineering")).status == "eligible"
    assert ev("Software Engineer", with_department("fresher", "Data & Analytics", "Customer Experience")).status == "eligible"  # has a tech word
    assert with_department("x", None, "") == "x"


def test_remote_flag_with_foreign_location_and_india_only_in_office_list():
    desc = "We have offices in Sunnyvale, Toronto and Bangalore. This role is hybrid."
    assert evaluate("Software Engineer", "Sunnyvale, CA", desc, NOW, P, remote_flag=True, country="United States").status == "rejected"
    assert evaluate("Software Engineer", "Remote", "Fully remote, open to candidates in India.", NOW, P, remote_flag=True).status != "rejected"
    assert evaluate("Software Engineer", "United States; Canada; India", "fresher", NOW, P, remote_flag=True).location_ok == "yes"


def test_more_level_and_hardware_titles():
    for t in ("Software Engineer 3 - Enterprise Architecture", "Intermediate Backend Engineer, India", "Software Engineer 2, Managed Gateways",
              "Optical Network Development Engineer", "SoC Validation Engineer", "Design Verification Engineer", "DCEO Engineer, DCEO",
              "Controls Engineer, Controls Deployment and Service", "Wireless Network Development Engineer"):
        assert ev(t, "fresher").status == "rejected", t
    assert ev("Software Engineer I", "fresher").status == "eligible"


def test_location_field_outranks_anywhere_in_description():
    desc = "Work from anywhere in North America. Remote-first."
    assert evaluate("Product Engineer", "North America", desc, NOW, P, remote_flag=True).status == "rejected"
    assert evaluate("Security Engineer", "U.S. Remote", "fresher", NOW, P, remote_flag=True).status == "rejected"
    assert evaluate("Backend Engineer", "Remote - Worldwide", "fresher", NOW, P, remote_flag=True).status == "eligible"
    assert ev("Systems Engineer, APAC Controls Deployment and Service Team", "fresher").status == "rejected"


def test_thin_snippets_and_services_firms_rank_lower():
    from app.services.job_matching.candidate_index import CandidateIndex
    from app.services.job_matching.eligibility import Eligibility
    from app.services.job_matching.requirements import Requirement
    from app.services.job_matching.scoring import score_job
    idx = CandidateIndex.from_profile({"programming_languages": [{"name": "Python", "level": "deep", "source_path": "s", "verification": "verified"}]})
    e = Eligibility(); e.experience_min = 0; e.experience_basis = "stated"; e.location_ok = "yes"
    reqs = [Requirement("Python", "language", "required")]
    long_desc = "Build Python services. " * 60
    full = score_job(title="Software Engineer", description=long_desc, posted_at=None, reqs=reqs, elig=e, idx=idx, prefs=P)
    thin = score_job(title="Software Engineer", description="Python developer needed.", posted_at=None, reqs=reqs, elig=e, idx=idx, prefs=P)
    svc = score_job(title="Software Engineer", description=long_desc, posted_at=None, reqs=reqs, elig=e, idx=idx, prefs=P, company="Accenture")
    assert full["score"] > 69 and thin["score"] <= 69 and "short snippet" in " ".join(thin["analysis"]["weaknesses"])
    assert svc["score"] == round(full["score"] - 15, 1) or svc["score"] == full["score"] - 15


def test_misspelled_senior_admin_and_recruiter_titles():
    for t in ("Principle Engineer for TRS", "Executive | Control-M Administrator / Developer",
              "Hiring For Leading Companies / Backend Developer Bengaluru", "Backend Developer Jobs in Pune"):
        assert ev(t, "fresher").status == "rejected", t


SENTRY = """- Available to start in 2027 and able to relocate to Vienna, Austria (we'll help get you there and cover housing)
- Python, Django, PostgreSQL. New grads welcome."""


def test_relocation_mode_accepts_roles_abroad_that_offer_relocation():
    from app.services.job_matching.eligibility import relocation_offered
    on = Preferences(allow_relocation_outside_india=True)
    e = evaluate("Software Engineer, New Grad (2027)", "Vienna, Austria", SENTRY, NOW, on, country="Austria")
    assert e.status == "eligible" and e.location_ok == "abroad"
    assert evaluate("Software Engineer, New Grad (2027)", "Vienna, Austria", SENTRY, NOW, P).status == "rejected"   # mode off
    assert relocation_offered("Relocation assistance is provided.") and relocation_offered("Visa sponsorship available.")
    assert not relocation_offered("Candidates must be able to relocate to Berlin.")                  # no support offered
    assert not relocation_offered("We offer relocation for some roles. We do not provide visa sponsorship.")
    assert not relocation_offered("You must be authorized to work in the US without sponsorship.")
    # remote roles restricted to another country are not relocation offers
    assert evaluate("Backend Engineer", "Remote - US", "Relocation assistance available. fresher", NOW, on, remote_flag=True).status == "rejected"
    only_de = Preferences(allow_relocation_outside_india=True, relocation_countries=["Germany"])
    assert evaluate("Software Engineer", "Vienna, Austria", SENTRY, NOW, only_de, country="Austria").status == "rejected"


def test_relocation_preferences_from_yaml(tmp_path):
    f = tmp_path / "p.yml"
    f.write_text("relocation:\n  enabled: true\n  countries: [Germany]\n")
    p = Preferences.from_yaml(f)
    assert p.allow_relocation_outside_india is True and p.relocation_countries == ["Germany"]


def test_years_and_levels_written_in_titles():
    assert parse("Software Engineer (Backend| Python| Docker| Kubernetes| 3-6 Years)", "").min_required == 3
    assert parse("Backend Developer - 0-2 Years", "").min_required == 0
    for t in ("Software Engineering Technical Leader (Backend| Python| 8 Years)", "Software Engineering PMTS (NodeJs, Javascript)",
              "Urgent Job Opening For Mean Stack Developer",
              "Opening for Python Developer"):
        assert ev(t, "fresher").status == "rejected", t
    assert ev("Software Engineer (Backend| Python| Docker| Kubernetes| 3-6 Years)", "").status == "rejected"
    assert ev("Python Developer (0-1 Years)", "").status == "eligible"


def test_company_tiers_and_agencies():
    from app.services.job_matching.tiers import agency, tier_of
    assert tier_of("Amazon Development Centre (India) Pvt. Ltd.") == 1
    assert tier_of("12542 Citicorp Services India Private Limited") == 2
    assert tier_of("CRED") == 2 and tier_of("D. E. Shaw & Co") == 1 and tier_of("Razorpay Software Private Limited") == 2
    assert tier_of("Target Recruitment Solutions") == 3        # short names only match at the start of the name
    assert tier_of("Navi Mumbai Infotech") == 3 and tier_of("Navi Technologies Ltd") == 2 and tier_of("Visa Inc.") == 2
    assert tier_of("Some Small Startup") == 3 and tier_of("") == 3
    for a in ("YO HR Consultancy", "GK HR Consulting India", "Prajakta Jobs", "Happiest Resume", "Hiring for Startup", "PrimeTalentBridge Placement"):
        assert agency(a), a
    for c in ("Amazon", "Razorpay", "Jobicy (remote jobs)" if False else "Stripe"):
        assert not agency(c), c
