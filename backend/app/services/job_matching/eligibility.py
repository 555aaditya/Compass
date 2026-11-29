"""Deterministic hard filters. An LLM never overrides these."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.services.job_matching import experience as exp_mod
from app.services.job_matching.experience import FRESHER_RE
from app.services.job_matching.preferences import Preferences

SENIOR_RE = re.compile(
    r"\b(senior|sr\.?|(?<!technical )staff|principal|lead|manager|director|head of|vp|vice president|architect|"
    r"distinguished|fellow|sde[\s-]*(?:iii|3|iv|4)|sde[\s-]*ii\b|sde[\s-]*2|(?:engineer|developer|scientist|analyst)\W*(?:iii|iv|ii)\b|\bl[5-9]\b|level\s*[3-9]|\s(?:iii|iv)\b|\b(?:am|avp|vp|svp|evp)\b)\b", re.I)
NON_TECH_RE = re.compile(
    r"\b(sales|marketing|recruit\w*|talent|account (?:executive|manager)|customer success|support specialist|"
    r"legal|counsel|finance|accountant|payroll|hr |human resources|people partner|designer|writer|"
    r"business development|executive|user research|\bux\b|researcher|operations manager|office|executive assistant|content|seo|social media|"
    r"product manager|program manager|analyst relations|solutions? consultant)\b", re.I)
NON_SWE_RE = re.compile(
    r"\b(customer success|customer support|technical support|cloud support|support (?:engineer|specialist|analyst)|"
    r"sales engineer|solutions? (?:engineer|architect|consultant)|professional services|technical account|"
    r"implementation (?:engineer|consultant|specialist)|field engineer|pre[\s-]?sales|forward deployed account)\b", re.I)
TECH_TERMS_RE = re.compile(r"\b(engineer|engineering|developer|sde|sdet|swe|software|programmer|devops|sre|scientist|"
                           r"member of technical staff|mts|technologist|full[\s-]?stack|backend|front[\s-]?end)\b", re.I)
NON_SWE2_RE = re.compile(
    r"\b(data cent(?:er|re)|hardware|\bhw\b|firmware|mechanical|electrical|facilit\w*|logistics|warehouse|supply chain|"
    r"operations (?:associate|analyst|specialist|executive)|ml data operations|data operations|icqa|"
    r"developer (?:relations|advocate|evangelist)|devrel|demo engineer\w*|technical writer|solutions? (?:engineer|architect)|"
    r"customer engineer|sales|pre[\s-]?sales|research analyst|business analyst|program(?:me)? manager)\b", re.I)
INTERN_RE = re.compile(r"\b(intern|internship|apprentice)\b", re.I)
UNPAID_RE = re.compile(r"\b(unpaid|volunteer|no stipend|without (?:pay|compensation))\b", re.I)
FOREIGN_RE = re.compile(
    r"\b(united states|usa|us|u\.s\.|us only|us-based|canada|united kingdom|uk|london|germany|berlin|france|paris|"
    r"ireland|dublin|poland|warsaw|singapore|hong kong|australia|sydney|new zealand|brazil|mexico|japan|tokyo|"
    r"china|israel|netherlands|amsterdam|spain|portugal|dubai|uae|emea|latam|nyc|new york|san francisco|seattle|"
    r"austin|boston|toronto|vancouver|bay area|europe|north america|washington|d\.c\.|chicago|atlanta|denver|texas|"
    r"california|colorado|virginia|massachusetts|egypt|cairo|saudi|ksa|riyadh|kenya|nigeria|south africa|turkey|"
    r"philippines|manila|indonesia|jakarta|vietnam|thailand|bangkok|korea|seoul|taiwan|malaysia|kuala lumpur)\b", re.I)
REMOTE_RE = re.compile(r"\bremote\b|\bwork from (?:home|anywhere)\b|\banywhere\b", re.I)
ANYWHERE_RE = re.compile(r"\b(remote[\s,-]*(?:anywhere|worldwide|global|apac)|work from anywhere|"
                         r"anywhere in the world|worldwide)\b", re.I)
HYBRID_RE = re.compile(r"\bhybrid\b", re.I)


@dataclass
class Eligibility:
    status: str = "eligible"  # eligible | uncertain | rejected
    reasons: list[str] = field(default_factory=list)
    rejections: list[str] = field(default_factory=list)
    work_mode: str = "unknown"
    experience_min: float | None = None
    experience_max: float | None = None
    experience_basis: str = "unknown"  # stated | fresher | level | inferred | unknown
    experience_evidence: list[str] = field(default_factory=list)
    preferred_experience: float | None = None
    location_ok: str = "uncertain"  # yes | uncertain | no
    is_fresher_friendly: bool = False

    def reject(self, why: str) -> None:
        self.status = "rejected"
        self.reasons.append(why)
        self.rejections.append(why)

    def flag(self, why: str) -> None:
        if self.status == "eligible":
            self.status = "uncertain"
        self.reasons.append(why)


def parse_experience(text: str) -> tuple[float | None, float | None]:
    """Compatibility wrapper: (min_years, max_years) of the strictest required figure."""
    ex = exp_mod.parse("", text)
    return ex.min_required, ex.max_required


def detect_work_mode(location: str, description: str, remote_flag: bool | None) -> str:
    blob = f"{location} {description[:1500]}"
    if remote_flag or re.search(r"\(remote\)|\bremote\b", location, re.I):
        return "remote"
    if HYBRID_RE.search(blob):
        return "hybrid"
    if REMOTE_RE.search(location):
        return "remote"
    return "onsite" if location.strip() else "unknown"


def check_location(location: str, description: str, mode: str, prefs: Preferences, country: str = "") -> tuple[str, str]:
    loc = f"{location} {country}".lower()
    india_terms = prefs.india_locations
    in_india = any(re.search(rf"\b{re.escape(t)}\b", loc) for t in india_terms)
    if in_india:
        return "yes", "India location"
    if mode == "remote":
        m = re.search(r"remote\s*[-–—,:(/]\s*([a-z][a-z .&]+)", loc)
        if m and not re.search(r"india|anywhere|global|worldwide|apac|asia|any\b|all\b", m.group(1)):
            return "no", f"Remote restricted to another region: '{location}'"
        if FOREIGN_RE.search(loc) and not ANYWHERE_RE.search(f"{location} {description[:3000]}"):
            return "no", f"Remote restricted to another region: '{location}'"
        if re.search(r"\bindia\b", description[:3000], re.I) and re.search(r"remote", description[:3000], re.I):
            return "yes", "Remote; description mentions India"
        if ANYWHERE_RE.search(f"{location} {description[:3000]}"):
            return "yes", "Remote anywhere / worldwide"
        if FOREIGN_RE.search(loc):
            return "no", f"Remote restricted to another region: '{location}'"
        return "uncertain", "Remote but eligibility for India not stated"
    if not location.strip():
        return "uncertain", "No location given"
    return "no", f"Location outside India: '{location}'"


def evaluate(title: str, location: str, description: str, posted_at: datetime | None, prefs: Preferences,
             remote_flag: bool | None = None, country: str = "", now: datetime | None = None) -> Eligibility:
    now = now or datetime.now(timezone.utc)
    e = Eligibility()
    blob = f"{title}\n{description}"

    # seniority
    if SENIOR_RE.search(title):
        e.reject(f"Seniority in title: '{title}'")
    if any(re.search(p, title, re.I) for p in prefs.avoid_titles):
        e.reject(f"Excluded role type in title: '{title}'")
    # non-technical (titles you allowed in Settings / preferences.yml skip the title-shape checks, not the support-role one)
    allowed = any(re.search(p, title, re.I) for p in prefs.allow_titles)
    if NON_SWE_RE.search(title):
        e.reject("Customer-facing / support role, not software engineering")
    elif allowed:
        pass
    elif NON_TECH_RE.search(title) and not re.search(r"\b(engineer|developer|sde|software)\b", title, re.I):
        e.reject("Non-technical role")
    elif not TECH_TERMS_RE.search(title):
        e.reject("Title is not an engineering role")
    if NON_SWE2_RE.search(title) and not allowed:
        e.reject("Hardware, operations or developer-relations role")
    if INTERN_RE.search(title) and not prefs.include_internships:
        e.reject("Internship (enable in Settings to include)")
    if UNPAID_RE.search(blob) and not prefs.allow_unpaid:
        e.reject("Unpaid role")

    # experience
    ex = exp_mod.parse(title, description)
    lo = ex.min_required
    e.experience_min, e.experience_max = lo, ex.max_required
    e.experience_basis, e.experience_evidence, e.preferred_experience = ex.basis, ex.evidence, ex.preferred_min
    e.is_fresher_friendly = ex.fresher_friendly
    if lo is not None and lo > prefs.max_experience_years:
        if e.is_fresher_friendly and lo <= prefs.max_experience_years + 1:
            e.flag(f"Asks {lo:g}+ years but also mentions freshers/graduates")
        else:
            e.reject(f"Requires {lo:g}+ years of experience (limit {prefs.max_experience_years:g})")
    elif lo is not None and ex.basis == "stated" and lo < prefs.min_experience_years:
        e.reject(f"Asks for {lo:g} years, below your minimum of {prefs.min_experience_years:g}")
    elif ex.basis == "unknown":
        e.flag("Experience requirement not stated")
    # basis 'inferred' (a requirements list names no years) stays eligible; the UI shows the lower confidence

    # location
    e.work_mode = detect_work_mode(location, description, remote_flag)
    e.location_ok, why = check_location(location, description, e.work_mode, prefs, country)
    if e.location_ok == "no":
        e.reject(why)
    elif e.location_ok == "uncertain":
        e.flag(why)
    if re.search(r"\b(must|required to|willing to) relocate (?:to|outside)\b", blob, re.I) \
            and not prefs.allow_relocation_outside_india and e.location_ok != "yes":
        e.reject("Mandatory relocation outside India")

    # freshness
    if posted_at is not None:
        pa = posted_at if posted_at.tzinfo else posted_at.replace(tzinfo=timezone.utc)
        if (now - pa).days > prefs.freshness_days:
            e.reject(f"Older than {prefs.freshness_days}-day freshness window")
    return e
