"""Profile-driven screening for job listings (zero LLM, rules only).

Ported ideas from career-ops (MIT, github.com/career-ops-hq/career-ops):

- title filter keyword language (title-keywords.mjs): plain substring,
  ``word:`` whole word, ``stem:`` word start, ``"a + b"`` all terms; 2-3 letter
  keywords match on word boundaries automatically
- filter audit (filter-audit.mjs): which keyword kept / dropped how many
- seniority tier (classify-tier.mjs)
- years of experience the JD asks for (jd-years.mjs)
- employment type / salary floor (scan.mjs employment_type_filter, salary_filter)
- staffing agency flag (lib/staffing-agency-filter.mjs)
- repost detection (detect-reposts.mjs)
- warm contact reuse (contact-lookup.mjs)

Everything reads the active UserProfile, so it works for any profession.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Optional

from agent.models.opportunity import OpportunityRecord, norm_key

# --------------------------------------------------------------------------
# Title keyword language
# --------------------------------------------------------------------------

_B = r"(?<![A-Za-z0-9])"
_E = r"(?![A-Za-z0-9])"


@dataclass(frozen=True)
class Keyword:
    raw: str
    parts: tuple[re.Pattern[str], ...]
    soft: bool = False  # negative only: rescued when the title also names the core stack

    def matches(self, text: str) -> bool:
        return all(p.search(text) for p in self.parts)


def _compile_term(term: str) -> re.Pattern[str]:
    t = term.strip()
    if t.lower().startswith("word:"):
        body = re.escape(t[5:].strip())
        return re.compile(_B + body + _E, re.I)
    if t.lower().startswith("stem:"):
        body = re.escape(t[5:].strip())
        return re.compile(_B + body, re.I)
    if len(t) <= 3 and re.fullmatch(r"[A-Za-z0-9#+.]+", t):
        return re.compile(_B + re.escape(t) + _E, re.I)
    # Spelling-tolerant: "Node.js" ~ "NodeJS", "Back-end" ~ "Backend" ~ "Back End"
    body = "".join(
        r"\.?" if ch == "." else (r"[\s-]?" if ch in " -" else re.escape(ch)) for ch in t
    )
    return re.compile(body, re.I)


def compile_keywords(entries: Iterable[str]) -> list[Keyword]:
    out: list[Keyword] = []
    seen: set[str] = set()
    for e in entries:
        raw = str(e or "").strip()
        if not raw or raw.casefold() in seen:
            continue
        seen.add(raw.casefold())
        soft = raw.lower().startswith("soft:")
        body = raw[5:].strip() if soft else raw
        terms = [x for x in re.split(r"\s+\+\s+", body) if x.strip()]
        out.append(Keyword(raw=raw, parts=tuple(_compile_term(x) for x in terms), soft=soft))
    return out


# Core-stack words that rescue a title from a ``soft:`` negative
# ("Senior Java React Engineer" stays, "Senior Java Engineer" goes).
_CORE_STACK = re.compile(
    r"(?<![A-Za-z0-9])(react(?:\.?js)?|next\.?js|typescript|javascript|node(?:\.?js)?|mern|react\s+native)(?![A-Za-z0-9])",
    re.I,
)


# Role words every software title carries; used as a positive fallback only
# when the profile is a software profile (has a stack skill in target titles/skills).
_ROLE_WORDS = (
    "Software Engineer", "Software Developer", "Web Developer", "Web Engineer", "UI Developer",
    "UI Engineer", "Full Stack", "Front End", "Back End Developer", "Back End Engineer",
    "Product Engineer", "Founding Engineer", "Application Developer", "Application Engineer",
    "word:SWE", "word:FE Developer", "word:FE Engineer", "MEAN Stack", "MERN", "NodeJS",
    "Ecommerce Developer", "E-commerce Developer", "AI Engineer", "Generalist Engineer",
)

# Titles that come from social posts are often a sentence; read a bit of the body.
_POST_SOURCES = ("hiring_posts", "linkedin_posts", "telegram", "mastodon", "bluesky", "reddit", "hackernews", "hn_")


@dataclass
class TitleFilter:
    positive: list[Keyword]
    negative: list[Keyword]

    @classmethod
    def from_profile(cls, prof: Any) -> "TitleFilter":
        pos: list[str] = []
        pos += list(getattr(prof, "target_titles", []) or [])
        pos += list(getattr(prof, "keywords", []) or [])
        pos += list(getattr(prof, "skills", []) or [])
        blob = " ".join(pos).casefold()
        if any(k in blob for k in ("react", "software", "developer", "engineer", "typescript", "javascript")):
            pos += list(_ROLE_WORDS)
        neg = list(getattr(prof, "title_exclude", []) or [])
        neg += list(getattr(prof, "exclude_keywords", []) or [])
        return cls(positive=compile_keywords(pos), negative=compile_keywords(neg))

    def verdict(self, title: str) -> tuple[bool, str, list[str]]:
        """(keep, reason, matched positive keywords)."""
        t = title or ""
        mixed: list[str] = []
        for kw in self.negative:
            if kw.matches(t):
                if kw.soft and _CORE_STACK.search(t):
                    mixed.append(kw.raw[5:].strip())
                    continue
                return False, f"title_negative:{kw.raw}", []
        if not self.positive:
            return True, "no_positive_list", []
        hits = [kw.raw for kw in self.positive if kw.matches(t)]
        if hits:
            if mixed:
                return True, f"title_mixed_stack:{','.join(mixed)}", hits
            return True, "title_positive", hits
        return False, "title_no_positive_match", []


def title_text(rec: OpportunityRecord) -> str:
    src = (rec.source_name or "").casefold()
    title = rec.role_or_title or ""
    if any(s in src for s in _POST_SOURCES):
        return f"{title} {(rec.description or '')[:240]}"
    return title


# --------------------------------------------------------------------------
# Filter audit (what the title filter is actually doing)
# --------------------------------------------------------------------------


class FilterAudit:
    def __init__(self) -> None:
        self.kept_by: Counter[str] = Counter()
        self.dropped_by: Counter[str] = Counter()
        self.dropped_examples: dict[str, list[str]] = {}
        self.reasons: Counter[str] = Counter()
        # titles nothing in the profile matched: raw material for title suggestions
        self.unmatched: Counter[str] = Counter()

    def keep(self, hits: list[str]) -> None:
        for h in hits:
            self.kept_by[h] += 1

    def drop(self, reason: str, title: str) -> None:
        self.reasons[reason.split(":")[0]] += 1
        self.dropped_by[reason] += 1
        if reason.startswith("title_no_positive_match"):
            self.unmatched[" ".join(title.lower().split())[:90]] += 1
        ex = self.dropped_examples.setdefault(reason, [])
        if len(ex) < 5 and title not in ex:
            ex.append(title[:90])

    def save(self, path: Path) -> None:
        old: dict[str, Any] = {}
        if path.is_file():
            try:
                old = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                old = {}
        kept = Counter(old.get("kept_by") or {}) + self.kept_by
        dropped = Counter(old.get("dropped_by") or {}) + self.dropped_by
        reasons = Counter(old.get("reasons") or {}) + self.reasons
        examples = dict(old.get("dropped_examples") or {})
        for k, v in self.dropped_examples.items():
            cur = list(examples.get(k) or [])
            for t in v:
                if t not in cur:
                    cur.append(t)
            examples[k] = cur[-5:]
        payload = {
            "updated": datetime.now().isoformat(timespec="seconds"),
            "kept_by": dict(kept.most_common()),
            "dropped_by": dict(dropped.most_common()),
            "reasons": dict(reasons.most_common()),
            "dropped_examples": examples,
            "unmatched_titles": dict(
                (Counter(old.get("unmatched_titles") or {}) + self.unmatched).most_common(300)
            ),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def audit_path() -> Path:
    from agent.profile.workspace import workspace_dir

    return workspace_dir() / "tmp" / "filter_audit.json"


# --------------------------------------------------------------------------
# Seniority tier
# --------------------------------------------------------------------------

_TIERS: list[tuple[str, re.Pattern[str]]] = [
    ("intern", re.compile(r"\b(intern|interns|internship|trainee|apprentice(?:ship)?|working\s+student|werkstudent|praktikum)\b", re.I)),
    ("lead", re.compile(r"\b(staff|principal|distinguished|director|head\s+of|vp|vice\s+president|chief|cto)\b", re.I)),
    ("entry", re.compile(r"\b(junior|jr\.?|entry[\s-]level|graduate|new\s+grad|associate\s+(?:software|developer|engineer)|engineer\s+i|developer\s+i)\b(?!\s*i)", re.I)),
    ("senior", re.compile(r"\b(senior|sr\.?|lead|iii|iv|expert)\b", re.I)),
]


def classify_tier(title: str) -> str:
    """intern | entry | mid | senior | lead (title only; unknown → mid)."""
    t = title or ""
    for tier, rx in _TIERS:
        if rx.search(t):
            return tier
    return "mid"


# --------------------------------------------------------------------------
# Stack check: a generic title ("Software Engineer") must show the stack in the JD
# --------------------------------------------------------------------------

# One of these anywhere is enough: they name the profile's own frontend stack.
_STACK_STRONG = re.compile(
    r"(?<![A-Za-z0-9])(react(?:\.?js)?|next\.?js|react\s+native|mern|shopify)(?![A-Za-z0-9])",
    re.I,
)
# Two different ones of these are needed: each alone is too common to prove a fit.
_STACK_WEAK = re.compile(
    r"(?<![A-Za-z0-9])(typescript|javascript|node(?:\.?js)?|express(?:\.js)?|vue(?:\.?js)?|angular|"
    r"full[\s-]?stack|front[\s-]?end)(?![A-Za-z0-9])",
    re.I,
)
# Below this many characters of JD there is too little to judge: keep and label.
STACK_MIN_BODY = 200


def _weak_key(term: str) -> str:
    t = re.sub(r"[\s.-]", "", term.lower())
    return t[:-2] if t.endswith("js") and t not in ("js",) else t


def stack_verdict(rec: OpportunityRecord) -> str:
    """'title' | 'body' | 'unverified' | 'missing' for the profile's web stack.

    A title that names the stack passes. Otherwise the JD (and the skills
    column) must name React / Next.js / React Native / MERN / Shopify, or two
    different web-stack terms (TypeScript, Node, full-stack, ...). A JD too
    short to read is 'unverified', never a drop.
    """
    title = rec.role_or_title or ""
    if _STACK_STRONG.search(title):
        return "title"
    body = f"{rec.description or ''} {rec.required_skills or ''}"
    if len(body.strip()) < STACK_MIN_BODY:
        return "unverified"
    if _STACK_STRONG.search(body):
        return "body"
    weak = {_weak_key(m.group(1)) for m in _STACK_WEAK.finditer(f"{title} {body}")}
    return "body" if len(weak) >= 2 else "missing"


def profile_is_web_stack(prof: Any) -> bool:
    """True when the profile's skills / titles name the web stack the check looks for."""
    blob = " ".join(
        list(getattr(prof, "skills", []) or [])
        + list(getattr(prof, "target_titles", []) or [])
        + list(getattr(prof, "keywords", []) or [])
    )
    return bool(_STACK_STRONG.search(blob))


# --------------------------------------------------------------------------
# Years of experience the JD asks for
# --------------------------------------------------------------------------

_WORDNUM = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15,
}
_NUM = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen)"
_YEARS_RE = re.compile(
    rf"\b{_NUM}\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*{_NUM}\s*)?\+?\s*(?:years?|yrs?)(?:'|’)?\s*"
    r"(?:of\s+)?(?:(?:professional|relevant|industry|hands[\s-]on|commercial|work|working|proven|solid|software|engineering|development|production)\s+)*"
    r"(?:experience|exp\b)",
    re.I,
)
_PREFERRED_CTX = re.compile(r"\b(prefer|preferred|nice\s+to\s+have|bonus|plus\s+if|ideally)\b", re.I)


def _num(tok: str) -> int:
    tok = tok.lower()
    return int(tok) if tok.isdigit() else _WORDNUM.get(tok, 0)


def required_years(text: str) -> Optional[int]:
    """Lowest overall years figure the JD requires (None when it states none).

    Preferred / nice-to-have figures are ignored; ranges count by their low end.
    """
    mins: list[int] = []
    for m in _YEARS_RE.finditer(text or ""):
        ctx = (text or "")[max(0, m.start() - 60) : m.start()]
        if _PREFERRED_CTX.search(ctx):
            continue
        n = _num(m.group(1))
        if 0 < n <= 20:
            mins.append(n)
    return min(mins) if mins else None


# --------------------------------------------------------------------------
# Employment type + salary
# --------------------------------------------------------------------------

_ETYPES: list[tuple[str, re.Pattern[str]]] = [
    ("internship", re.compile(r"\b(internship|intern\b|working\s+student|praktikum)", re.I)),
    ("part_time", re.compile(r"\bpart[\s-]?time\b", re.I)),
    ("contract", re.compile(r"\b(contract(?:or)?|freelance|fixed[\s-]term|b2b|temporary|temp\b)", re.I)),
    ("full_time", re.compile(r"\b(full[\s-]?time|permanent|fte)\b", re.I)),
]


def employment_types(rec: OpportunityRecord) -> set[str]:
    text = f"{rec.role_or_title or ''} {(rec.description or '')[:700]}"
    return {name for name, rx in _ETYPES if rx.search(text)}


_CUR_SYMBOL = {"$": "USD", "€": "EUR", "£": "GBP", "₨": "PKR", "AED": "AED", "SAR": "SAR"}
_SAL_RE = re.compile(r"([$€£₨])?\s*(\d[\d,.]*)\s*(k|K)?")


def annual_salary_max(rec: OpportunityRecord) -> tuple[Optional[float], str]:
    """(highest annual figure, currency) parsed from salary_or_budget."""
    raw = f"{rec.salary_or_budget or ''} {rec.currency or ''}".strip()
    if not raw:
        return None, ""
    cur = ""
    m = re.search(r"\b(USD|EUR|GBP|CAD|AUD|NZD|CHF|SEK|NOK|PLN|AED|SAR|QAR|SGD|PKR)\b", raw, re.I)
    if m:
        cur = m.group(1).upper()
    nums: list[float] = []
    for sm in _SAL_RE.finditer(raw):
        sym, n, k = sm.groups()
        if sym and not cur:
            cur = _CUR_SYMBOL.get(sym, "")
        try:
            v = float(n.replace(",", ""))
        except ValueError:
            continue
        if k:
            v *= 1000
        if v > 0:
            nums.append(v)
    if not nums:
        return None, cur
    top = max(nums)
    low = raw.lower()
    if re.search(r"/\s*h(?:ou)?r|per\s+hour|hourly", low):
        top *= 2080
    elif re.search(r"/\s*mo(?:nth)?|per\s+month|monthly", low):
        top *= 12
    elif top < 1000:  # "120-150" with no k: assume thousands per year
        top *= 1000
    return top, cur


# --------------------------------------------------------------------------
# Staffing agencies
# --------------------------------------------------------------------------

DEFAULT_AGENCIES = (
    "Robert Half", "Hays", "Michael Page", "Page Group", "Randstad", "Adecco", "Manpower",
    "Kforce", "TEKsystems", "Insight Global", "Harnham", "Hunter Bond", "Jefferson Frank",
    "Nigel Frank", "Frank Recruitment", "Tenth Revolution", "Oho Group", "Burns Sheehan",
    "Understanding Recruitment", "Jobot", "CyberCoders", "Motion Recruitment", "Mondo",
    "Experis", "Huxley", "Computer Futures", "Progressive Recruitment", "Akkodis", "Modis",
    "Haystack", "Crossover", "Lemon.io", "Turing", "Andela", "Toptal", "Arc.dev", "Proxify",
    "Gun.io", "Hired", "Jobgether", "Rise Technical", "La Fosse", "Morgan McKinley",
)
_AGENCY_PHRASES = re.compile(
    r"\b(on\s+behalf\s+of\s+(?:our|a|my)\s+client|our\s+client\s+(?:is|are)|my\s+client\s+(?:is|are)|"
    r"a\s+client\s+of\s+ours|confidential\s+client|recruitment\s+agency|staffing\s+agency|"
    r"we\s+are\s+recruiting\s+(?:for|on\s+behalf))\b",
    re.I,
)


def agency_signal(rec: OpportunityRecord, agencies: Iterable[str] = DEFAULT_AGENCIES) -> str:
    comp = norm_key(rec.company or "")
    for a in agencies:
        if comp and comp == norm_key(a):
            return f"agency:{a}"
    m = _AGENCY_PHRASES.search(rec.description or "")
    if m:
        return f"agency_phrase:{m.group(0)[:40]}"
    return ""


# --------------------------------------------------------------------------
# Reposts + warm contacts (from rows already in the sheet)
# --------------------------------------------------------------------------

_TITLE_NOISE = re.compile(
    r"\s*[\(\[][^)\]]*[\)\]]|\s*[-–—|,]\s*(remote|hybrid|on[\s-]?site|worldwide|anywhere|[A-Z][a-z]+(?:,\s*[A-Z]{2})?)\s*$",
    re.I,
)


def title_identity(title: str) -> str:
    t = _TITLE_NOISE.sub("", title or "")
    t = re.sub(r"\b(sr|snr)\.?\b", "senior", t, flags=re.I)
    return norm_key(t)


def _parse_day(s: str) -> Optional[date]:
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(s or ""))
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d").date()
    except ValueError:
        return None


class HistoryIndex:
    """Repost + warm-contact lookups over rows already stored."""

    def __init__(self, rows: Iterable[OpportunityRecord]) -> None:
        self.by_role: dict[tuple[str, str], list[tuple[str, Optional[date]]]] = {}
        self.contacts: dict[str, OpportunityRecord] = {}
        for r in rows:
            comp = norm_key(r.company or "")
            if not comp:
                continue
            key = (comp, title_identity(r.role_or_title or ""))
            self.by_role.setdefault(key, []).append(
                ((r.source_url or "").rstrip("/"), _parse_day(r.posted_date) or _parse_day(r.discovered_date))
            )
            if (r.contact_email and (r.email_status or "") != "INFERRED") or (
                r.linkedin_url and "linkedin.com/in/" in (r.linkedin_url or "").lower()
            ):
                self.contacts.setdefault(comp, r)

    def repost_count(self, rec: OpportunityRecord, window_days: int = 90) -> int:
        """How many OTHER URLs posted the same company+role within the window."""
        key = (norm_key(rec.company or ""), title_identity(rec.role_or_title or ""))
        seen = self.by_role.get(key) or []
        if not seen:
            return 0
        url = (rec.source_url or "").rstrip("/")
        today = _parse_day(rec.posted_date) or date.today()
        cutoff = today - timedelta(days=window_days)
        urls = {u for u, d in seen if u and u != url and (d is None or d >= cutoff)}
        days = {d for u, d in seen if u != url and d}
        if len(urls) >= 1 and (len(days) >= 1):
            return len(urls)
        return 0

    def warm_contact(self, rec: OpportunityRecord) -> Optional[OpportunityRecord]:
        return self.contacts.get(norm_key(rec.company or ""))


def apply_warm_contact(rec: OpportunityRecord, src: OpportunityRecord) -> bool:
    """Copy a saved contact at the same company onto ``rec`` when it has none."""
    if rec.contact_email or (rec.linkedin_url and "linkedin.com/in/" in (rec.linkedin_url or "").lower()):
        return False
    changed = False
    if src.contact_email and (src.email_status or "") != "INFERRED":
        rec.contact_email = src.contact_email
        rec.email_status = src.email_status or "PUBLIC_UNVERIFIED"
        changed = True
    if src.linkedin_url and "linkedin.com/in/" in src.linkedin_url.lower():
        rec.linkedin_url = src.linkedin_url
        changed = True
    if changed:
        if src.contact_name and not rec.contact_name:
            rec.contact_name = src.contact_name
            rec.contact_position = src.contact_position
        note = "warm_contact=saved contact at this company"
        rec.notes = f"{rec.notes} | {note}".strip(" |") if rec.notes else note
    return changed


def add_note(rec: OpportunityRecord, note: str) -> None:
    if not note:
        return
    cur = rec.notes or ""
    if note in cur:
        return
    rec.notes = f"{cur} | {note}".strip(" |")[:1000]
