"""How old is a public post? Read from its link or from the search-result text.

"Someone needs a developer" posts go stale within days, so the agent keeps only posts it
can date to the last couple of days. X and LinkedIn post IDs carry their creation time;
for other sites (Facebook groups and the rest) the search snippet usually starts with
"15 hours ago" or a date. A post that cannot be dated is treated as old.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

DEFAULT_MAX_AGE_DAYS = 2

# Sources whose rows are individual "I need a developer" posts (not job boards).
POST_SOURCES = (
    "web_posts",
    "reddit_forhire",
    "hackernews_freelancer",
    "shopify_community",
    "craigslist_gigs",
)

_X_EPOCH_MS = 1288834974657
_X_ID = re.compile(r"(?i)(?:x|twitter)\.com/[^/]+/status(?:es)?/(\d{15,20})")
_LI_ID = re.compile(r"(?i)linkedin\.com/.*?(?:activity[-:]|ugcpost[-:]|share[-:])(\d{18,20})")

_MONTHS = {
    m: i + 1
    for i, names in enumerate(
        (
            ("jan", "januar", "janvier", "enero"),
            ("feb", "februar", "fevrier", "février", "febrero"),
            ("mar", "märz", "maerz", "mars", "marzo"),
            ("apr", "april", "avril", "abril"),
            ("may", "mai", "mayo"),
            ("jun", "juni", "juin", "junio"),
            ("jul", "juli", "juillet", "julio"),
            ("aug", "august", "août", "aout", "agosto"),
            ("sep", "sept", "september", "septembre", "septiembre"),
            ("oct", "okt", "oktober", "octobre", "octubre"),
            ("nov", "november", "novembre", "noviembre"),
            ("dec", "dez", "dezember", "décembre", "decembre", "diciembre"),
        )
    )
    for m in names
}
_MONTH_RE = r"([a-zäéû]{3,9})\.?"
_AGO = re.compile(
    r"(?i)\b(\d{1,3}|an?|one)\s*(min(?:ute)?s?|h(?:ou)?rs?|hours?|h|days?|d|weeks?|w|months?|mo|years?|y)\s+ago\b"
)
_DE_AGO = re.compile(r"(?i)\bvor\s+(\d{1,3}|einer?|einem)\s+(minuten?|stunden?|tag(?:en)?|wochen?|monat(?:en)?|jahr(?:en)?)\b")
_DATE_PATTERNS = (
    re.compile(r"(?i)\b" + _MONTH_RE + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)\b"),  # Nov 17, 2026
    re.compile(r"(?i)\b(\d{1,2})(?:st|nd|rd|th)?\.?\s+" + _MONTH_RE + r",?\s+(20\d\d)\b"),  # 17 Nov 2026 / 17. Nov. 2026
)
_ISO = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")


def max_age_days() -> int:
    """engines.clients.max_post_age_days from agent/config/default.yaml (default 2)."""
    try:
        import yaml

        cfg = Path(__file__).resolve().parents[3] / "agent" / "config" / "default.yaml"
        data = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
        value = ((data.get("engines") or {}).get("clients") or {}).get("max_post_age_days")
        return max(1, int(value)) if value is not None else DEFAULT_MAX_AGE_DAYS
    except Exception:  # noqa: BLE001
        return DEFAULT_MAX_AGE_DAYS


def is_post_source(source: str) -> bool:
    return (source or "").casefold().startswith(POST_SOURCES)


def date_from_url(url: str) -> date | None:
    """Creation date encoded in an X status ID or a LinkedIn activity/share ID."""
    m = _X_ID.search(url or "")
    if m:
        ms = (int(m.group(1)) >> 22) + _X_EPOCH_MS
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()
    m = _LI_ID.search(url or "")
    if m:
        ms = int(m.group(1)) >> 22  # first 41 of the 63 bits are epoch milliseconds
        if 1_300_000_000_000 < ms < 4_000_000_000_000:
            return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()
    return None


def _num(word: str) -> int:
    return int(word) if word.isdigit() else 1


def _month(name: str) -> int | None:
    return _MONTHS.get(name.casefold().rstrip("."))


def date_from_text(text: str, today: date | None = None) -> date | None:
    """First date found in a search snippet ("15 hours ago", "Nov 17, 2026", "vor 2 Tagen")."""
    today = today or date.today()
    head = (text or "")[:400]
    low = head.casefold()
    if re.search(r"\b(?:just now|today|heute)\b", low):
        return today
    if re.search(r"\b(?:yesterday|gestern)\b", low):
        return today - timedelta(days=1)
    m = _AGO.search(head)
    if m:
        n, unit = _num(m.group(1).lower()), m.group(2).lower()
        if unit.startswith("min") or unit.startswith("h"):
            return today if n < 24 else today - timedelta(days=n // 24)
        if unit.startswith("d"):
            return today - timedelta(days=n)
        if unit.startswith("w"):
            return today - timedelta(weeks=n)
        if unit.startswith("mo"):
            return today - timedelta(days=30 * n)
        return today - timedelta(days=365 * n)
    m = _DE_AGO.search(head)
    if m:
        n, unit = _num(m.group(1).lower()), m.group(2).lower()
        if unit.startswith("mon"):
            days = 30
        else:
            days = {"m": 0, "s": 0, "t": 1, "w": 7}.get(unit[0], 365)
        return today - timedelta(days=n * days)
    found: list[date] = []
    for pat in _DATE_PATTERNS:
        for g in pat.findall(head):
            mon_name, day_s = (g[0], g[1]) if not g[0].isdigit() else (g[1], g[0])
            mon = _month(mon_name)
            try:
                if mon:
                    found.append(date(int(g[2]), mon, int(day_s)))
            except ValueError:
                continue
    for y, mo, d in _ISO.findall(head):
        try:
            found.append(date(int(y), int(mo), int(d)))
        except ValueError:
            continue
    found = [d for d in found if d <= today + timedelta(days=1)]
    return found[0] if found else None


def post_date(url: str, text: str = "", today: date | None = None) -> date | None:
    return date_from_url(url) or date_from_text(text, today)


def is_fresh(published: str | date | None, *, days: int | None = None, today: date | None = None) -> bool:
    """True when the post date is within the last `days` days. Undated counts as old."""
    if not published:
        return False
    if isinstance(published, str):
        try:
            published = date.fromisoformat(published[:10])
        except ValueError:
            return False
    today = today or date.today()
    limit = max_age_days() if days is None else days
    return today - timedelta(days=limit) <= published <= today + timedelta(days=1)
