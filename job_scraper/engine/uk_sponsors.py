"""UK licensed-sponsor register lookup → "employer can sponsor" evidence.

The official CSV is published on GOV.UK under the Open Government Licence
v3.0 ("Contains public sector information licensed under the Open Government
Licence v3.0"). ``ensure_register()`` finds the current CSV through the GOV.UK
content API and caches it in job_scraper/cache/uk_sponsors.csv, refreshing it
weekly.

This never claims a vacancy offers sponsorship. It only says the employer is
on the Worker / Temporary Worker register, so it is used as supporting
evidence and a small score bonus, never as the reason an onsite role passes.
"""

from __future__ import annotations

import csv
import re
import time
import urllib.request
from functools import lru_cache
from pathlib import Path
from typing import Optional

CACHE = Path(__file__).resolve().parent.parent / "cache" / "uk_sponsors.csv"
CONTENT_API = "https://www.gov.uk/api/content/government/publications/register-of-licensed-sponsors-workers"
MAX_AGE_DAYS = 7

_SUFFIX = re.compile(
    r"\b(limited|ltd|plc|llp|llc|inc|incorporated|uk|u\.k\.|group|holdings|t/a.*|trading as.*)\b\.?", re.I
)


def _fold(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


def _core(name: str) -> str:
    """Company name with legal suffixes removed, folded: 'Monzo Bank Limited' → 'monzobank'."""
    return _fold(_SUFFIX.sub(" ", name or ""))


def ensure_register(*, max_age_days: int = MAX_AGE_DAYS, timeout: int = 60) -> Optional[Path]:
    """Download the register when missing or older than ``max_age_days``. Never raises."""
    try:
        if CACHE.is_file() and (time.time() - CACHE.stat().st_mtime) < max_age_days * 86400:
            return CACHE
        from .http import fetch_json

        data = fetch_json(CONTENT_API, timeout=30, max_retries=2)
        url = ""
        for att in (data or {}).get("details", {}).get("attachments") or []:
            u = str(att.get("url") or "")
            if u.lower().endswith(".csv"):
                url = u
                break
        if not url.startswith("https://assets.publishing.service.gov.uk/"):
            return CACHE if CACHE.is_file() else None
        req = urllib.request.Request(url, headers={"User-Agent": "job-scraper/1.0 (sponsor register cache)"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
        if b"Organisation Name" not in raw[:500]:
            return CACHE if CACHE.is_file() else None
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_suffix(".tmp")
        tmp.write_bytes(raw)
        tmp.replace(CACHE)
        load_sponsor_names.cache_clear()
        return CACHE
    except Exception:  # noqa: BLE001 - evidence source; absence is fine
        return CACHE if CACHE.is_file() else None


@lru_cache(maxsize=1)
def load_sponsor_names(path: Path | None = None) -> frozenset[str]:
    p = path or CACHE
    if not p.exists():
        return frozenset()
    names: set[str] = set()
    with p.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh)
        # GOV.UK columns: Organisation Name, Town/City, County, Type & Rating, Route
        for row in reader:
            name = (row.get("Organisation Name") or row.get("organisation_name") or "").strip()
            if name:
                names.add(_fold(name))
                core = _core(name)
                if len(core) >= 4:
                    names.add(core)
    return frozenset(names)


def company_on_uk_register(company: str, names: Optional[frozenset[str] | set[str]] = None) -> bool:
    """Exact match on the folded name or on its suffix-stripped core (no fuzzy guessing)."""
    registry = names if names is not None else load_sponsor_names()
    if not registry or not company:
        return False
    folded = _fold(company)
    core = _core(company)
    return folded in registry or (len(core) >= 4 and core in registry)
