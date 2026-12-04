"""Shared "someone needs a developer" detection for public client sources.

Used by Reddit, Freelancer.com, Craigslist and web-search post sources so the rules
stay in one place. Text from the web is untrusted: callers sanitize it first.
"""

from __future__ import annotations

import re
import urllib.request

STACK_RE = re.compile(
    r"(?i)\b(react(?:\.?js)?|next\.?js|typescript|javascript|node\.?js|full[-\s]?stack|"
    r"front[-\s]?end|saas|mern|web\s*(?:app|application|dev\w*|site)|mobile\s*app|"
    r"react\s*native|shopify|supabase|mvp)\b"
)

DEMAND_RE = re.compile(
    r"(?i)("
    r"\[\s*hiring\s*\]|\[\s*task\s*\]|"
    r"(?:looking|searching)\s+for\s+(?:a|an|some|our|the)?\s*(?:[\w.+#]+[\s-]){0,3}"
    r"(?:developer|engineer|freelancer|contractor|dev|programmer|agency|team|cto|co-?founder)|"
    r"(?:need|needs|needed|want|wanted|require|seeking)\s+(?:a|an|some|our|the)?\s*(?:[\w.+#]+[\s-]){0,3}"
    r"(?:developer|engineer|freelancer|contractor|dev|programmer|agency|help)|"
    r"hiring\s+(?:a|an|our)?\s*(?:[\w.+#]+[\s-]){0,3}(?:developer|engineer|freelancer|contractor|dev)|"
    r"(?:who|anyone)\s+can\s+build|"
    r"(?:can\s+anyone|does\s+anyone)\s+(?:recommend|know)\s+(?:a|an)\s*(?:[\w.+#]+[\s-]){0,2}"
    r"(?:developer|freelancer|agency)|"
    r"budget\s*[:\-]?\s*[$€£]?\s*\d|"
    r"pay(?:ing)?\s+(?:up to\s+)?[$€£]\s*\d"
    r")"
)

# Developers/agencies advertising themselves, job seekers, and meta posts
SUPPLY_RE = re.compile(
    r"(?i)("
    r"\[\s*for\s*hire\s*\]|for\s+hire\b|available\s+for\s+(?:hire|freelance|work|new)|"
    r"open\s+to\s+(?:work|freelance|opportunities)|seeking\s+(?:work|a\s+job|employment)|"
    r"looking\s+for\s+(?:work|a\s+job|clients?|gigs?|projects?|opportunities)|"
    r"i(?:'| a)?m\s+a\s+(?:freelance\s+)?(?:\w+\s+){0,2}(?:developer|engineer)\b|"
    r"my\s+(?:portfolio|services|rates)|dm\s+me\s+for\s+(?:web|app|dev)|"
    r"hire\s+me\b|we\s+(?:offer|provide|build)\s+(?:custom|web|app)"
    r")"
)


def is_client_post(text: str, *, require_stack: bool = True) -> bool:
    """True when the text reads like a buyer asking for development help."""
    blob = text or ""
    if SUPPLY_RE.search(blob[:600]):
        return False
    if not DEMAND_RE.search(blob):
        return False
    if require_stack and not STACK_RE.search(blob):
        return False
    return True


def fetch_text(url: str, *, timeout: float = 25.0, accept: str = "text/html,application/xml,*/*") -> str:
    """Polite single GET with an honest User-Agent. Raises on HTTP/network errors."""
    from job_scraper.engine.http import UA

    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (public https URLs only)
        return resp.read(1_500_000).decode("utf-8", errors="replace")
