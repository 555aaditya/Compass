"""Experience requirement extraction. Works per sentence so the strictest *required* figure wins and
'preferred' figures never reject a job. Returns how the answer was reached (basis) so the UI can show confidence."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

SENTENCE_SPLIT = re.compile(r"\n+|(?<=[.;!?])\s+(?=[A-Z0-9•\-*])")
NUM = r"(\d{1,2}(?:\.\d)?)"
RANGE_RE = re.compile(rf"{NUM}\s*\+?\s*(?:-|–|—|to)\s*{NUM}\s*\+?\s*(?:years?|yrs?)\b", re.I)
SINGLE_RE = re.compile(rf"{NUM}\s*(\+|plus|or more|and above|and up|and over)?\s*[-\s]?\s*(?:years?|yrs?)\b", re.I)
# a number of years only counts when the sentence is about experience, not company history or age
EXP_CUE = re.compile(r"\b(experience|exp\b|expertise|background|professional|industry|track record|hands[\s-]on|"
                     r"worked|working|developing|development|engineering|building|designing|operating|managing|"
                     r"proficien\w*|knowledge|familiar\w*)\b", re.I)
COMPANY_HISTORY = re.compile(r"\b(we|our|us|company|founded|since|established|history)\b.*\b(?:for|over|more than|than)\s+\d+\+?\s*years|"
                             r"\b(?:over|more than)\s+\d+\+?\s*years\s+(?:of\s+)?(?:\w+\s+){0,2}(?:history|heritage|excellence|innovation)", re.I)
NOT_EXPERIENCE = re.compile(r"\b(years? old|years? of age|last \d+ years|past \d+ years|next \d+ years|year-over-year|"
                            r"\d+\s*-?\s*year (?:plan|contract|term|warranty|vesting)|within \d+ years)\b", re.I)
PREFERRED_CUE = re.compile(r"\b(preferred|nice[\s-]to[\s-]have|good to have|a plus|bonus|desired|ideally|"
                           r"extra credit|would be (?:great|a plus)|is a plus|are a plus)\b", re.I)
PREFERRED_HEAD = re.compile(r"^\W*(preferred|nice[\s-]to[\s-]have|bonus|good to have|desired|extra credit|plus)\b[^\d]{0,40}$", re.I)
REQ_HEAD = re.compile(r"^\W*(basic qualifications?|minimum qualifications?|requirements?|qualifications?|"
                      r"what you['’]?ll (?:need|bring)|must[\s-]have|you have|who you are|about you|"
                      r"what we['’]?re looking for|skills|your profile|you will need)\b.{0,40}$", re.I)
FRESHER_RE = re.compile(r"\b(fresher|freshers|new[\s-]?grads?|new graduates?|recent graduates?|entry[\s-]?level|"
                        r"graduate (?:program|engineer|trainee|role|hire|software)|university (?:graduate|hire|talent)|"
                        r"campus|early[\s-]career|no (?:prior |previous )?experience (?:required|needed)|"
                        r"0\s*(?:-|–|to)\s*[12]\s*(?:years?|yrs?)|class of 20\d\d)\b", re.I)
ENTRY_TITLE = re.compile(r"\b(?:(?:software|dev(?:eloper)?|development|data|backend|frontend|full[\s-]?stack|systems?|site reliability|"
                         r"security|cloud|platform|support)\s+engineer|sde|sdet|swe|developer|engineer|analyst)\W*(?:i|1|l3|l4)\b|"
                         r"\b(associate|junior|jr\.?|graduate|trainee|apprentice|fresher|entry[\s-]level|new grad|university|campus)\b", re.I)


@dataclass
class Experience:
    min_required: float | None = None
    max_required: float | None = None
    preferred_min: float | None = None
    basis: str = "unknown"          # stated | fresher | level | inferred | alert | unknown
    evidence: list[str] = field(default_factory=list)
    fresher_friendly: bool = False


def _units(text: str):
    """Yield (sentence, in_preferred_section)."""
    in_pref = False
    for raw in SENTENCE_SPLIT.split(text):
        s = raw.strip(" \t•-*")
        if not s:
            continue
        if len(s) < 90 and PREFERRED_HEAD.match(s):
            in_pref = True
            continue
        if len(s) < 90 and REQ_HEAD.match(s):
            in_pref = False
            continue
        yield s, in_pref


def has_requirements_section(text: str) -> bool:
    return any(len(l.strip()) < 90 and REQ_HEAD.match(l.strip()) for l in text.splitlines())


def parse(title: str, description: str) -> Experience:
    ex = Experience()
    mins, maxs, prefs = [], [], []
    for sent, in_pref in _units(description):
        if NOT_EXPERIENCE.search(sent) or COMPANY_HISTORY.search(sent) or not EXP_CUE.search(sent):
            continue
        found = None
        m = RANGE_RE.search(sent)
        if m:
            found = (float(m.group(1)), float(m.group(2)))
        else:
            s = SINGLE_RE.search(sent)
            if s and float(s.group(1)) <= 30:
                found = (float(s.group(1)), float(s.group(1)))
        if not found:
            continue
        if in_pref or PREFERRED_CUE.search(sent):
            prefs.append(found[0])
        else:
            mins.append(found[0])
            maxs.append(found[1])
            ex.evidence.append(sent[:160])
    # years written in the title ("Backend Engineer | 3-6 Years") are a requirement even without the word "experience"
    tm = RANGE_RE.search(title) or SINGLE_RE.search(title)
    if tm:
        lo = float(tm.group(1))
        hi = float(tm.group(2)) if tm.re is RANGE_RE and tm.group(2) else lo
        mins.append(lo)
        maxs.append(hi)
        ex.evidence.append(f"title: {title[:120]}")
    ex.fresher_friendly = bool(FRESHER_RE.search(description) or FRESHER_RE.search(title))
    if prefs:
        ex.preferred_min = max(prefs)
    if mins:
        ex.min_required, ex.max_required, ex.basis = max(mins), max(maxs), "stated"
    elif ex.fresher_friendly:
        ex.min_required, ex.basis = 0.0, "fresher"
    elif ENTRY_TITLE.search(title):
        ex.min_required, ex.basis = 0.0, "level"
        ex.evidence.append(f"entry-level cue in title: {title}")
    elif "Source: job alert email" in description:
        ex.basis = "alert"         # from a saved search you set up; the email carries no requirements
    elif has_requirements_section(description):
        ex.basis = "inferred"      # a requirements list exists and names no years
        ex.evidence.append("requirements list names no years of experience")
    return ex
