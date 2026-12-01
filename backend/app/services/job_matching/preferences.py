"""Job preferences: defaults here, overridable from the dashboard (stored in user_settings)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields

DEFAULT_WEIGHTS = {"skills": 30, "role": 20, "experience": 20, "projects": 15, "location": 10, "freshness": 5}

INDIA_CITIES = ["india", "bangalore", "bengaluru", "hyderabad", "pune", "mumbai", "gurgaon", "gurugram",
                "noida", "delhi", "new delhi", "ncr", "chennai", "kolkata", "ahmedabad", "kochi", "jaipur",
                "chandigarh", "indore", "coimbatore", "trivandrum", "thiruvananthapuram", "mohali"]


@dataclass
class Preferences:
    max_experience_years: float = 2.0
    freshness_days: int = 14
    min_match_score: int = 70
    weights: dict = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    # skills (names as in vocab.py or config/skills.yml)
    declared_skills: list = field(default_factory=list)  # skills you have that the wiki lacks: MATCHING only, never put on a resume
    target_skills: list = field(default_factory=list)    # if set, a job naming none of these is capped at 'low'
    avoid_skills: list = field(default_factory=list)     # a job that requires one of these loses 10 points each
    min_experience_years: float = 0.0                    # ignore roles that ask for less (e.g. 0 keeps all)
    min_company_tier: int = 3   # 1 = Tier-1 only, 2 = Tier-1 and Tier-2, 3 = every company (config/company_tiers.yml)
    include_internships: bool = False
    max_jobs_per_company: int = 6   # alerts and the public page, so one big board cannot fill the list
    allow_unpaid: bool = False
    allow_relocation_outside_india: bool = False   # relocation mode: roles abroad that offer relocation or visa support
    relocation_countries: list = field(default_factory=list)   # empty = any country
    include_uncertain: bool = True   # keep uncertain jobs visible (flagged), never notify on them
    india_locations: list = field(default_factory=lambda: list(INDIA_CITIES))
    target_roles: list = field(default_factory=lambda: [
        "software development engineer", "sde", "software engineer", "backend engineer", "backend developer", "full stack",
        "fullstack", "python developer", "java developer", "data engineer", "platform engineer",
        "developer tools", "devtools", "developer experience", "ai engineer", "ml engineer",
        "machine learning engineer", "research engineer", "member of technical staff", "software developer",
        "application developer", "associate software", "data developer", "etl developer", "graduate engineer trainee", "site reliability", "devops engineer",
    ])
    # keyword searches for the job-search APIs (Adzuna, Jooble, Careerjet, JSearch); location is always India
    search_queries: list = field(default_factory=lambda: [
        "software engineer", "software developer", "backend developer", "full stack developer", "data engineer",
        "python developer", "java developer", "sde", "graduate engineer trainee", "machine learning engineer",
    ])
    # title regexes that count as relevant even though they are not "engineer" titles (analyst, FDE, people tech ...)
    allow_titles: list = field(default_factory=list)
    # title regexes that are rejected outright (for example frontend-only roles)
    avoid_titles: list = field(default_factory=list)
    # IT-services and consulting firms: still listed, but ranked below product companies (your brief prefers product)
    deprioritize_companies: list = field(default_factory=lambda: [
        "accenture", "tcs", "tata consultancy", "infosys", "wipro", "hcl", "tech mahindra", "cognizant", "capgemini",
        "ltimindtree", "mphasis", "hexaware", "zensar", "cyient", "yash technologies", "quest global", "persistent systems",
        "coforge", "birlasoft", "sonata software", "virtusa", "ust", "nagarro", "endava", "luxoft", "ey", "deloitte", "kpmg",
        "pwc", "genpact", "ntt data", "dxc", "ibm consulting", "atos", "sopra steria", "mastech", "ciber", "igate",
    ])
    notification_channels: dict = field(default_factory=lambda: {"telegram": True, "email": False, "whatsapp": False})
    daily_notification_limit: int = 10

    @classmethod
    def from_yaml(cls, path) -> "Preferences":
        """config/preferences.yml is the base; values saved in the dashboard override it key by key."""
        from pathlib import Path

        import yaml
        p = Path(path)
        raw = (yaml.safe_load(p.read_text()) or {}) if p.is_file() else {}
        exp, sk, ro = raw.get("experience") or {}, raw.get("skills") or {}, raw.get("roles") or {}
        data = {"max_experience_years": exp.get("max_years"), "min_experience_years": exp.get("min_years"),
                "declared_skills": sk.get("declared"), "target_skills": sk.get("target"), "avoid_skills": sk.get("avoid"),
                "freshness_days": raw.get("freshness_days"), "min_match_score": raw.get("min_match_score"),
                "include_internships": raw.get("include_internships"), "search_queries": raw.get("search_queries"), "max_jobs_per_company": raw.get("max_jobs_per_company"),
                "target_roles": [r.lower() for r in ro["target"]] if ro.get("target") else None,
                "allow_titles": ro.get("allow_titles"), "avoid_titles": ro.get("avoid_titles"),
                "deprioritize_companies": raw.get("deprioritize_companies"), "min_company_tier": raw.get("min_company_tier"),
                "allow_relocation_outside_india": (raw.get("relocation") or {}).get("enabled"),
                "relocation_countries": (raw.get("relocation") or {}).get("countries")}
        return cls.from_dict({k: v for k, v in data.items() if v is not None})

    @classmethod
    def from_dict(cls, data: dict | None) -> "Preferences":
        base = cls()
        valid = {f.name for f in fields(cls)}
        for k, v in (data or {}).items():
            if k in valid:
                setattr(base, k, v)
        return base

    def to_dict(self) -> dict:
        return asdict(self)
