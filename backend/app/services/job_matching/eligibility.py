"""Deterministic hard filters. An LLM never overrides these."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.services.job_matching import experience as exp_mod
from app.services.job_matching.experience import FRESHER_RE
from app.services.job_matching.preferences import Preferences

SENIOR_RE = re.compile(
    r"\b(senior|sr\.?|(?<!technical )staff|principal|principle|leader|leadership|pmts|smts|lmts|lead|manager|director|head of|vp|vice president|architect|"
    r"distinguished|fellow|sde[\s-]*(?:iii|3|iv|4)|sde[\s-]*ii\b|sde[\s-]*2|(?:engineer|engineering|developer|scientist|analyst)\W*(?:iii|iv|ii)\b|\bl[5-9]\b|level\s*[3-9]|intermediate|mid[\s-]level|(?:engineer|developer)\s+[2-9]\b|\s(?:iii|iv)\b|\b(?:am|avp|vp|svp|evp)\b)\b", re.I)
NON_TECH_RE = re.compile(
    r"\b(sales|marketing|recruit\w*|talent|account (?:executive|manager)|customer success|support specialist|"
    r"legal|counsel|finance|accountant|payroll|hr |human resources|people partner|designer|writer|"
    r"business development|executive|user research|\bux\b|researcher|operations manager|office|executive assistant|content|seo|social media|"
    r"product manager|program manager|analyst relations|solutions? consultant)\b", re.I)
NON_SWE_RE = re.compile(
    r"\b(customer success|customer support|technical support|support services|cloud support|support (?:engineer|specialist|analyst)|"
    r"sales engineer|solutions? (?:engineer|architect|consultant)|professional services|technical account|"
    r"implementation (?:engineer|consultant|specialist)|field engineer|pre[\s-]?sales|forward deployed account)\b", re.I)
TECH_TERMS_RE = re.compile(r"\b(engineer|engineering|developer|sde|sdet|swe|software|programmer|devops|sre|"
                           r"(?:data|research|applied|ml|ai|machine learning|computer)\s+scientist|"
                           r"member of technical staff|mts|technologist|full[\s-]?stack|backend|front[\s-]?end)\b", re.I)
NON_SWE2_RE = re.compile(
    r"\b(data cent(?:er|re)|hardware|\bhw\b|firmware|mechanical|electrical|facilit\w*|logistics|warehouse|supply chain|"
    r"operations (?:associate|analyst|specialist|executive)|ml data operations|data operations|icqa|"
    r"developer (?:relations|advocate|evangelist)|devrel|demo engineer\w*|technical writer|solutions? (?:engineer|architect)|"
    r"customer engineer|sales|pre[\s-]?sales|research analyst|business analyst|program(?:me)? manager|"
    r"creative|developer (?:engagement|community)|optical|silicon|\bsoc\b|design verification|validation engineer|"
    r"controls (?:engineer|deployment)|ict design|manufacturing|pcba|administrator|hiring for|jobs in|walk[\s-]?in|"
    r"urgent(?:ly)?|job opening|opening for|vacancy|"
    r"dceo|wireless|network development|\brf\b|asic|fpga|vlsi|pcb|community (?:manager|engineer)|clinical|genomics?|biolog\w*|chemist\w*)\b", re.I)
CONTRACT_RE = re.compile(r"\b(part[\s-]?time|contract(?:or|ual)?|freelanc\w*|temporary|temp\b|fixed[\s-]term|gig)\b", re.I)
DEPARTMENT_RE = re.compile(r"^Department:\s*(.+)$", re.M)
NON_TECH_DEPT = re.compile(r"\b(marketing|sales|finance|financial|accounting|tax|treasury|audit|legal|compliance|"
                           r"human resources|\bhr\b|people|talent|recruit\w*|communications|public relations|design|creative|"
                           r"customer (?:success|support|service|experience)|client (?:services|success|management)|"
                           r"business development|partnerships|account management|procurement|facilities|administration|"
                           r"operations management|fulfillment|relationship bank\w*|advertising|brand|content|editorial)\b", re.I)
TECH_DEPT = re.compile(r"\b(engineering|technology|software|data|it|security|platform|infrastructure|research|ai|ml|"
                       r"machine learning|developer|devops|sre|cloud|product development|r&d|tech)\b", re.I)
INTERN_RE = re.compile(r"\b(intern|internship|apprentice)\b", re.I)
# relocation mode: a role abroad counts only when the employer offers to move you or sponsor your visa
RELOCATION_OFFER_RE = re.compile(
    r"relocation (?:support|assistance|package|bonus|benefits?|allowance|is (?:provided|offered|available|supported)|provided|offered|available)|"
    r"(?:we|we'll|we will|company will)\s+(?:help|assist|support|cover|pay)[^.\n]{0,80}(?:relocat|get you there|move|visa|housing)|"
    r"(?:help|support|assist)(?:ing)? (?:you )?(?:with )?(?:your )?relocat\w*|"
    r"visa sponsorship (?:is )?(?:available|provided|offered|possible)|(?:we|will) sponsor (?:your |a |the )?(?:work )?visa|"
    r"(?:offer|provide|including|includes|with) (?:full |a )?(?:visa (?:and|&) )?relocation|sponsorship (?:is )?available", re.I)
NO_RELOCATION_RE = re.compile(
    r"(?:no|not|without|unable to (?:provide|offer)|cannot (?:provide|offer)|do(?:es)? not (?:provide|offer))\s+(?:\w+\s+){0,3}"
    r"(?:relocation|visa sponsorship|sponsor(?:ship)?)|must (?:already )?(?:be authori[sz]ed|have (?:the )?(?:right|authori[sz]ation) to work)|"
    r"without (?:the need for )?(?:visa )?sponsorship|not (?:able|eligible) to sponsor", re.I)


def relocation_offered(description: str) -> bool:
    return bool(RELOCATION_OFFER_RE.search(description or "")) and not NO_RELOCATION_RE.search(description or "")


UNPAID_RE = re.compile(r"\b(unpaid|volunteer|no stipend|without (?:pay|compensation))\b", re.I)
FOREIGN_RE = re.compile(
    r"\b(united states|usa|us|u\.s|u\.k|us only|us-based|canada|united kingdom|uk|london|germany|berlin|france|paris|"
    r"ireland|dublin|poland|warsaw|singapore|hong kong|australia|sydney|new zealand|brazil|mexico|japan|tokyo|"
    r"china|israel|netherlands|amsterdam|spain|portugal|dubai|uae|emea|latam|nyc|new york|san francisco|seattle|"
    r"austin|boston|toronto|vancouver|bay area|europe|north america|washington|d\.c\.|chicago|atlanta|denver|texas|"
    r"california|colorado|virginia|massachusetts|egypt|cairo|saudi|ksa|riyadh|kenya|nigeria|south africa|turkey|"
    r"philippines|manila|indonesia|jakarta|vietnam|thailand|bangkok|korea|seoul|taiwan|malaysia|kuala lumpur|"
    r"italy|milan|rome|switzerland|zurich|geneva|sweden|stockholm|norway|oslo|denmark|copenhagen|finland|helsinki|"
    r"belgium|brussels|austria|vienna|czech|prague|hungary|budapest|romania|bucharest|greece|athens|estonia|tallinn|"
    r"lithuania|latvia|ukraine|kyiv|serbia|belgrade|croatia|munich|hamburg|frankfurt|madrid|barcelona|lisbon|"
    r"edinburgh|manchester|cambridge|oxford|montreal|ottawa|calgary|melbourne|brisbane|perth|auckland|"
    r"argentina|buenos aires|chile|santiago|colombia|bogota|peru|lima|sao paulo|rio de janeiro|"
    r"qatar|doha|bahrain|kuwait|oman|jordan|lebanon|pakistan|karachi|lahore|bangladesh|dhaka|sri lanka|colombo|nepal|"
    r"kathmandu|shanghai|beijing|shenzhen|hangzhou|osaka|taipei|vancouver|seattle|portland|los angeles|chicago)\b", re.I)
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
    location_ok: str = "uncertain"  # yes | abroad (relocation mode) | uncertain | no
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
        # the location field outranks the description: "North America" stays foreign even if the text says "anywhere"
        if FOREIGN_RE.search(loc) and not ANYWHERE_RE.search(location):
            return "no", f"Remote restricted to another region: '{location}'"
        # India must be named next to "remote", not just anywhere (an office list mentioning Bangalore is not enough)
        if re.search(r"remote[^.\n]{0,60}\bindia\b|\bindia\b[^.\n]{0,60}\bremote", description[:3000], re.I):
            return "yes", "Remote; open to India"
        if ANYWHERE_RE.search(f"{location} {description[:3000]}"):
            return "yes", "Remote anywhere / worldwide"
        if FOREIGN_RE.search(loc):
            return "no", f"Remote restricted to another region: '{location}'"
        return "uncertain", "Remote but eligibility for India not stated"
    if not location.strip():
        return "uncertain", "No location given"
    return "no", f"Location outside India: '{location}'"


def _country_allowed(location: str, country: str, prefs: Preferences) -> bool:
    if not prefs.relocation_countries:
        return True
    blob = f"{location} {country}".lower()
    return any(c.lower() in blob for c in prefs.relocation_countries)


def evaluate(title: str, location: str, description: str, posted_at: datetime | None, prefs: Preferences,
             remote_flag: bool | None = None, country: str = "", now: datetime | None = None) -> Eligibility:
    now = now or datetime.now(timezone.utc)
    title = re.sub(r"[_]+", " ", title)   # "Engineering II_SUPPORT SERVICES" -> words the rules can see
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
    if CONTRACT_RE.search(title):
        e.reject("Contract, part-time or temporary role")
    dept = DEPARTMENT_RE.search(description[:400])
    if dept and NON_TECH_DEPT.search(dept.group(1)) and not TECH_DEPT.search(dept.group(1)) and not allowed:
        e.reject(f"Department is not engineering: {dept.group(1).strip()[:60]}")
    abroad_ok = prefs.allow_relocation_outside_india and relocation_offered(description)
    if re.search(r"\(([^)]*)\)", title) and FOREIGN_RE.search(" ".join(re.findall(r"\(([^)]*)\)", title))) and not abroad_ok:
        e.reject("Title names a city or country outside India")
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
    if e.location_ok == "no" and abroad_ok and e.work_mode != "remote" and _country_allowed(location, country, prefs):
        e.location_ok = "abroad"   # relocation mode: a role abroad whose posting offers relocation or visa sponsorship
    if e.location_ok == "abroad" and e.experience_basis not in ("stated", "fresher", "level"):
        # moving countries is only worth it for a role that clearly hires juniors; company-wide "we offer relocation"
        # boilerplate on roles with no stated level would otherwise flood the list
        e.reject("Abroad role without a stated junior-friendly requirement")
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
