"""Company tiers (config/company_tiers.yml): which employers you want to see, and which postings come from recruiters."""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).split())


@lru_cache(maxsize=8)
def _load(path: str, mtime: float) -> tuple[list[tuple[str, int, bool]], list[re.Pattern]]:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    names = []
    for tier, key in ((1, "tier1"), (2, "tier2")):
        for line in raw.get(key) or []:
            for alias in str(line).split("|"):
                exact = alias.strip().startswith("=")        # "=Target": an everyday word, so the whole name must match
                a = _norm(alias.lstrip(" ="))
                if a:
                    names.append((a, tier, exact or len(a.replace(" ", "")) <= 5))
    names.sort(key=lambda x: -len(x[0]))
    pats = [re.compile(p, re.I) for p in raw.get("agency_patterns") or []]
    return names, pats


def _data():
    from app.core.config import get_settings
    p = get_settings().company_tiers_path
    if not p.is_file():
        return [], []
    return _load(str(p), p.stat().st_mtime)


_SUFFIX = {"private", "limited", "pvt", "ltd", "inc", "llc", "llp", "india", "corporation", "corp", "co", "company",
           "technologies", "technology", "tech", "services", "solutions", "labs", "global", "group", "the", "and",
           "systems", "software", "digital", "research", "development", "centre", "center", "international", "financial"}


def _core(n: str) -> str:
    return " ".join(w for w in n.split() if w not in _SUFFIX)


def tier_of(company: str) -> int:
    """1 or 2 for a listed company, 3 for anything else."""
    n = _norm(company)
    if not n:
        return 3
    names, _ = _data()
    for alias, tier, short in names:
        # short names ("Jar", "Navi", "Visa") must be the whole name once legal suffixes are dropped
        if n == alias or (_core(n) == alias if short else f" {alias} " in f" {n} "):
            return tier
    return 3


def agency(company: str) -> bool:
    _, pats = _data()
    return any(p.search(company or "") for p in pats)
