"""Profile relevance matching — shared by jobs + clients + recruiters + founders + agencies."""

from __future__ import annotations

import re
from typing import Any

_STOP = {
    "and", "or", "the", "for", "with", "remote", "worldwide", "senior", "junior",
    "lead", "staff", "principal", "full", "time", "part", "job", "jobs", "role",
    "from", "into", "over", "near", "any", "all", "sr", "office", "manager",
    "management", "personal", "residents", "patients", "medications", "medication",
    "aide", "developed", "improved", "increasing", "liquidity", "cash", "flow",
    "cheif", "chief", "founder", "ceo", "cto", "hiring", "recruiter", "agency",
    "officer",
}

# Role-shaped software signals only (bare python/aws alone must NOT flip software mode)
_TECH_ROLE_HINTS = {
    "react", "nextjs", "next.js", "nodejs", "node.js", "typescript", "javascript",
    "django", "flask", "kotlin", "golang", "rust",
    "frontend", "front-end", "backend", "back-end", "fullstack", "full-stack",
    "devops", "kubernetes", "software engineer", "software developer", "web developer",
    "mobile developer", "mern", "saas engineer", "full stack", "front end", "back end",
}

_SOFTWARE_TITLE_RE = re.compile(
    r"(?i)\b("
    r"software\s*engineer|software\s*developer|full[\s\-]?stack|front[\s\-]?end|"
    r"back[\s\-]?end|react|next\.?js|node\.?js|typescript|javascript|python\s*developer|"
    r"java\s*developer|devops|sre|mobile\s*developer|ios\s*developer|android\s*developer|"
    r"golang|kotlin|flutter|godot|wordpress\s*(theme|plugin)?\s*developer|"
    r"machine\s*learning\s*engineer|ml\s*engineer|data\s*engineer|platform\s*engineer|"
    r"site\s*reliability|security\s*engineer|firmware|embedded\s*software|"
    r"rtl\s*designer|soc\s*integration"
    r")\b"
)


def profile_is_ready(profile: Any | None) -> bool:
    """Hunt only when Looking-for or target titles exist (skills alone are not enough)."""
    if profile is None:
        return False
    if (getattr(profile, "looking_for", None) or "").strip():
        return True
    titles = getattr(profile, "target_titles", None) or []
    return bool([t for t in titles if str(t).strip()])


def profile_is_software(profile: Any | None) -> bool:
    """True when Looking-for / titles clearly target software engineering roles."""
    if profile is None:
        return False
    # Prefer titles + looking_for; skills alone with python/aws must not flip
    blob = " ".join(
        [
            str(getattr(profile, "looking_for", "") or ""),
            " ".join(str(x) for x in (getattr(profile, "target_titles", None) or [])),
        ]
    ).casefold()
    if _SOFTWARE_TITLE_RE.search(blob):
        return True
    blob_compact = blob.replace(" ", "")
    for h in _TECH_ROLE_HINTS:
        key = h.replace(" ", "").replace(".", "")
        if key and (key in blob_compact or h in blob):
            return True
    # Skills: only strong role markers, not bare languages
    skills_blob = " ".join(str(x) for x in (getattr(profile, "skills", None) or [])[:20]).casefold()
    strong = ("react", "next.js", "nextjs", "typescript", "nodejs", "full-stack", "fullstack", "mern")
    return any(s in skills_blob.replace(" ", "") for s in (x.replace(".", "").replace(" ", "") for x in strong))


def relevance_tokens(profile: Any | None) -> set[str]:
    """Strong tokens from Looking-for + titles (skills only if still thin)."""
    if profile is None:
        return set()
    out: set[str] = set()

    def _add_chunks(text: str) -> None:
        for tok in re.split(r"[\s|/·,]+", text or ""):
            t = re.sub(r"[^a-z0-9.+#\-]", "", tok.casefold())
            if len(t) < 3 or t in _STOP:
                continue
            out.add(t)

    lf = (getattr(profile, "looking_for", None) or "").strip()
    _add_chunks(lf)
    for t in getattr(profile, "target_titles", None) or []:
        _add_chunks(str(t))
        phrase = re.sub(r"\s+", " ", str(t)).strip().casefold()
        if len(phrase) >= 5 and phrase not in _STOP:
            out.add(phrase)

    if len(out) < 3:
        for s in list(getattr(profile, "skills", None) or [])[:12]:
            _add_chunks(str(s))

    if not out and lf:
        out.add(lf.casefold()[:40])
    return out


def exclude_tokens(profile: Any | None) -> set[str]:
    out: set[str] = set()
    if profile is None:
        return out
    for raw in getattr(profile, "exclude_keywords", None) or []:
        t = re.sub(r"[^a-z0-9.+#\- ]", "", str(raw).casefold()).strip()
        if len(t) >= 3:
            out.add(t)
    return out


def _token_in_text(token: str, text: str) -> bool:
    """Avoid short-token substring traps (e.g. cma inside random words)."""
    if not token or not text:
        return False
    if " " in token:
        return token in text
    if len(token) <= 5:
        return re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", text) is not None
    return token in text


def text_matches_profile(
    *,
    title: str = "",
    description: str = "",
    skills: str = "",
    extra: str = "",
    profile: Any | None = None,
    tokens: set[str] | None = None,
) -> bool:
    """True when the *title/role* aligns with Looking-for / target titles."""
    title_l = (title or "").casefold()
    blob_extra = f"{title_l} {(description or '').casefold()} {(skills or '').casefold()}"

    for ex in exclude_tokens(profile):
        if _token_in_text(ex, blob_extra) or ex in blob_extra:
            return False

    toks = tokens if tokens is not None else relevance_tokens(profile)
    if not toks:
        return False
    if not any(_token_in_text(t, title_l) for t in toks):
        return False
    # Non-software profiles must not keep software-engineer titles
    if profile is not None and not profile_is_software(profile):
        if _SOFTWARE_TITLE_RE.search(title_l):
            return False
    return True


def record_matches_profile(rec: Any, profile: Any | None = None) -> bool:
    return text_matches_profile(
        title=str(getattr(rec, "role_or_title", "") or ""),
        description=str(getattr(rec, "description", "") or ""),
        skills=str(getattr(rec, "required_skills", "") or ""),
        extra=str(getattr(rec, "evidence", "") or ""),
        profile=profile,
    )


def plan_engines(profile: Any | None) -> dict[str, bool]:
    """Which collectors may run for this profile (shared by loop + run_once)."""
    ready = profile_is_ready(profile)
    software = profile_is_software(profile) if ready else False
    return {
        "ready": ready,
        "software": software,
        "jobs": ready,
        "jobs_volume": software,
        "ats": software,
        "leads_bridge": ready and software,  # leads_store historically SE-heavy
        "leads_ingest": ready and software,
        "clients": software,
        "founders": software,
        "recruiters": software,
        "agencies": software,
        "enrichment": ready,
    }
