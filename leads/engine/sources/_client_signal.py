"""Shared "someone needs to hire help" detection for public client sources.

Works for ANY profession. The topic words come from the user's own profile
(target titles, skills, looking-for) via SearchCriteria, so a bookkeeper gets
bookkeeping requests and a React developer gets React requests.
Text from the web is untrusted: callers sanitize it first.
"""

from __future__ import annotations

import re
import urllib.request
from typing import Any, Iterable

# Fallback topic words when no profile terms are given (old developer setup).
STACK_RE = re.compile(
    r"(?i)\b(react(?:\.?js)?|next\.?js|typescript|javascript|node\.?js|full[-\s]?stack|"
    r"front[-\s]?end|saas|mern|web\s*(?:app|application|dev\w*|site)|mobile\s*app|"
    r"react\s*native|shopify|supabase|mvp)\b"
)

# Buyer asking for help: any role, any profession.
DEMAND_RE = re.compile(
    r"(?i)("
    r"\[\s*hiring\s*\]|\[\s*task\s*\]|\[\s*paid\s*\]|\[\s*job\s*\]|"
    r"(?:looking|searching)\s+for\s+(?:a|an|some|someone|our|the|experienced|freelance|skilled)?\s*"
    r"(?:[\w.+#/&-]+\s){0,4}?"
    r"(?:developer|engineer|freelancer|contractor|dev|programmer|agency|team|cto|co-?founder|"
    r"designer|writer|editor|copywriter|assistant|va|marketer|consultant|expert|specialist|"
    r"accountant|bookkeeper|tutor|teacher|coach|translator|photographer|videographer|"
    r"animator|illustrator|analyst|manager|someone|person|help|professional|partner)|"
    r"(?:need|needs|needed|want|wanted|require|requires|seeking|hiring)\s+"
    r"(?:a|an|some|someone|our|the|experienced|freelance|skilled)?\s*(?:[\w.+#/&-]+\s){0,4}?"
    r"(?:developer|engineer|freelancer|contractor|dev|programmer|agency|help|designer|writer|"
    r"editor|copywriter|assistant|va|marketer|consultant|expert|specialist|accountant|"
    r"bookkeeper|tutor|teacher|coach|translator|photographer|videographer|animator|"
    r"illustrator|analyst|manager|someone|person|professional)|"
    r"(?:who|anyone)\s+can\s+(?:build|make|design|write|help|do|create|fix|edit)|"
    r"(?:can\s+anyone|does\s+anyone)\s+(?:recommend|know)\s+(?:a|an|someone)|"
    r"will\s+pay|paying\s+for|budget\s*[:\-]?\s*[$€£]?\s*\d|"
    r"pay(?:ing)?\s+(?:up to\s+)?[$€£]\s*\d|\$\s*\d+\s*(?:/|per)\s*(?:hr|hour)"
    r")"
)

# Freelancers/agencies advertising themselves, job seekers, and meta posts.
SUPPLY_RE = re.compile(
    r"(?i)("
    r"\[\s*for\s*hire\s*\]|for\s+hire\b|available\s+for\s+(?:hire|freelance|work|new|projects?)|"
    r"open\s+to\s+(?:work|freelance|opportunities)|seeking\s+(?:work|a\s+job|employment)|"
    r"looking\s+for\s+(?:work|a\s+job|clients?|gigs?|projects?|opportunities)|"
    r"i(?:'| a)?m\s+a\s+(?:freelance\s+)?(?:\w+\s+){0,2}"
    r"(?:developer|engineer|designer|writer|editor|accountant|bookkeeper|marketer|assistant)\b|"
    r"my\s+(?:portfolio|services|rates)|dm\s+me\s+for\s+\w+|offering\s+(?:my\s+)?services|"
    r"hire\s+me\b|we\s+(?:offer|provide)\s+\w+"
    r")"
)

_SMALL = {"and", "or", "the", "for", "with", "of", "in", "to", "a", "an", "remote", "senior",
          "junior", "lead", "mid", "level", "freelance", "contract", "full", "time", "part"}


def clean_terms(values: Iterable[Any], *, max_terms: int = 30) -> list[str]:
    """Lower-case, de-duplicated profile terms (titles, skills, keywords)."""
    out: list[str] = []
    seen: set[str] = set()
    for v in values or []:
        for chunk in re.split(r"\s+OR\s+|[,;|/\n]", str(v or "")):
            t = re.sub(r"\s+", " ", chunk).strip().casefold()
            t = re.sub(r"^[^\w#+.]+|[^\w#+.]+$", "", t)
            if len(t) < 2 or t in _SMALL or t in seen:
                continue
            seen.add(t)
            out.append(t)
            if len(out) >= max_terms:
                return out
    return out


def criteria_terms(criteria: Any) -> list[str]:
    """Topic words for this user: roles + skills + looking-for (from SearchCriteria)."""
    if criteria is None:
        return []
    vals: list[Any] = []
    vals += list(getattr(criteria, "roles", None) or [])
    vals += list(getattr(criteria, "technologies", None) or [])
    vals += list(getattr(criteria, "industries", None) or [])
    q = str(getattr(criteria, "query_text", "") or "")
    if q and len(q) <= 160:
        vals.append(q)
    return [t for t in clean_terms(vals) if t not in ("remote", "worldwide")]


def criteria_roles(criteria: Any, *, max_roles: int = 6) -> list[str]:
    """Short role names to put into search queries (e.g. 'bookkeeper', 'react developer')."""
    roles = clean_terms(getattr(criteria, "roles", None) or [], max_terms=max_roles * 2)
    roles = [r for r in roles if 2 <= len(r.split()) <= 4 or len(r) >= 4]
    if not roles:
        q = str(getattr(criteria, "query_text", "") or "")
        roles = clean_terms([q], max_terms=max_roles)
    return roles[:max_roles]


def _term_pattern(term: str) -> re.Pattern[str]:
    words = [re.escape(w) for w in term.split()]
    body = r"[\s\-]*".join(words)
    return re.compile(rf"(?i)(?<![a-z0-9]){body}(?![a-z0-9])")


def topic_hits(text: str, terms: list[str]) -> list[str]:
    """Which profile terms appear in the text (word-boundary match)."""
    hits: list[str] = []
    for t in terms or []:
        try:
            if _term_pattern(t).search(text or ""):
                hits.append(t)
        except re.error:
            continue
    # also accept the last word of multi-word roles ("ux designer" -> "designer") only
    # when it is a specific job noun, so "bookkeeper" still matches "bookkeeping help"
    return hits


def matches_topic(text: str, terms: list[str] | None) -> bool:
    if terms:
        if topic_hits(text, terms):
            return True
        # stem match for single words: "bookkeeper" ~ "bookkeeping", "designer" ~ "design"
        low = (text or "").casefold()
        for t in terms:
            if " " in t or len(t) < 6:
                continue
            stem = re.sub(r"(ers?|ing|ist|ion|ant)$", "", t)
            if len(stem) >= 5 and re.search(rf"(?<![a-z0-9]){re.escape(stem)}", low):
                return True
        return False
    return bool(STACK_RE.search(text or ""))


def is_client_post(text: str, *, require_stack: bool = True, terms: list[str] | None = None) -> bool:
    """True when the text reads like a buyer asking for help in the user's field."""
    blob = text or ""
    if SUPPLY_RE.search(blob[:600]):
        return False
    if not DEMAND_RE.search(blob):
        return False
    if require_stack and not matches_topic(blob, terms):
        return False
    return True


def fetch_text(url: str, *, timeout: float = 25.0, accept: str = "text/html,application/xml,*/*") -> str:
    """Polite single GET with an honest User-Agent. Raises on HTTP/network errors."""
    from job_scraper.engine.http import UA

    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (public https URLs only)
        return resp.read(1_500_000).decode("utf-8", errors="replace")
