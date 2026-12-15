"""Netherlands IND public register of recognised sponsors → "employer can sponsor" evidence.

The IND (Immigration and Naturalisation Service) publishes every employer recognised
as a sponsor for highly skilled migrants and regular labour. Only recognised sponsors
can use the Dutch highly-skilled-migrant route, so a match is strong *supporting*
evidence. Like the UK register it never admits an onsite/hybrid row on its own:
the listing must still offer sponsorship or relocation.

Cached in job_scraper/cache/nl_sponsors.txt (one name per line), refreshed weekly.
"""

from __future__ import annotations

import html
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import Optional

CACHE = Path(__file__).resolve().parent.parent / "cache" / "nl_sponsors.txt"
URL = "https://ind.nl/en/public-register-recognised-sponsors/public-register-regular-labour-and-highly-skilled-migrants"
MAX_AGE_DAYS = 7
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"

_SUFFIX = re.compile(
    r"\b(b\.?v\.?|n\.?v\.?|v\.?o\.?f\.?|c\.?v\.?|holding|holdings|group|nederland|netherlands|the\s+netherlands|"
    r"europe|international|benelux|limited|ltd|inc)\b\.?",
    re.I,
)


def _fold(name: str) -> str:
    return "".join(ch for ch in (name or "").lower() if ch.isalnum())


def _core(name: str) -> str:
    """'Booking.com B.V.' -> 'bookingcom'; 'Adyen N.V.' -> 'adyen'."""
    return _fold(_SUFFIX.sub(" ", (name or "").replace('"', " ")))


def parse_register(page: str) -> list[str]:
    names = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        # Organisation is a <th> (row header), the KVK number a <td>
        cells = re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)
        if len(cells) < 2:
            continue
        name = html.unescape(re.sub(r"<[^>]+>|\s+", " ", cells[0])).strip()
        if name and not name.isdigit() and name.lower() != "organisation":
            names.append(name)
    return names


def ensure_register(*, max_age_days: int = MAX_AGE_DAYS, timeout: int = 90) -> Optional[Path]:
    """Download the register when missing or stale. Never raises."""
    try:
        if CACHE.is_file() and (time.time() - CACHE.stat().st_mtime) < max_age_days * 86400:
            return CACHE
        import requests  # certifi bundle: ind.nl's chain fails with the Windows store via urllib

        resp = requests.get(URL, headers={"User-Agent": _UA}, timeout=timeout)
        resp.raise_for_status()
        names = parse_register(resp.text)
        if len(names) < 1000:  # page layout changed or partial download: keep the old cache
            return CACHE if CACHE.is_file() else None
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_suffix(".tmp")
        tmp.write_text("\n".join(names), encoding="utf-8")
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
    out: set[str] = set()
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip():
            out.add(_fold(line))
            core = _core(line)
            if len(core) >= 4:
                out.add(core)
    return frozenset(out)


def company_on_nl_register(company: str, names: Optional[frozenset[str] | set[str]] = None) -> bool:
    """Exact folded-name or suffix-stripped match (no fuzzy guessing)."""
    registry = names if names is not None else load_sponsor_names()
    if not registry or not company:
        return False
    core = _core(company)
    return _fold(company) in registry or (len(core) >= 4 and core in registry)
