"""Build freehire/search query packs from active UserProfile (any profession)."""

from __future__ import annotations

import re
from typing import Any

from agent.discovery.jobs.query_packs import QueryPack
from job_scraper.engine.markets import country_code
from agent.profile.loader import get_active_profile
from agent.profile.schema import (
    MOBILITY_LOCAL_ONLY,
    MOBILITY_REMOTE_INTERNATIONAL,
    UserProfile,
)

# Rough ISO map for freehire --country
_MARKET_ISO: dict[str, str] = {
    "germany": "de",
    "netherlands": "nl",
    "united kingdom": "gb",
    "uk": "gb",
    "ireland": "ie",
    "united states": "us",
    "usa": "us",
    "canada": "ca",
    "australia": "au",
    "new zealand": "nz",
    "sweden": "se",
    "denmark": "dk",
    "finland": "fi",
    "norway": "no",
    "belgium": "be",
    "switzerland": "ch",
    "czechia": "cz",
    "czech republic": "cz",
    "uae": "ae",
    "united arab emirates": "ae",
    "saudi arabia": "sa",
    "qatar": "qa",
    "pakistan": "pk",
    "singapore": "sg",
}


def _country_csv(profile: UserProfile) -> str:
    codes: list[str] = []
    for m in profile.markets:
        key = str(m).strip().casefold()
        if "worldwide" in key or "remote" == key:
            continue
        code = _MARKET_ISO.get(key) or (country_code(key) or "").lower()
        if code and code not in codes:
            codes.append(code)
    return ",".join(codes) if codes else ""


def _remote_flag(profile: UserProfile) -> str | None:
    modes = {m.lower() for m in profile.work_modes}
    if modes == {"remote"} or (
        "remote" in modes and profile.mobility == MOBILITY_REMOTE_INTERNATIONAL
    ):
        return "remote"
    if modes & {"hybrid", "onsite"} and "remote" not in modes:
        return None
    if "remote" in modes:
        return "remote"
    return None


def _or_query(terms: list[str], *, limit: int = 5) -> str:
    """Build freehire-safe OR query (API rejects more than 5 alternatives)."""
    parts: list[str] = []
    seen: set[str] = set()
    for t in terms:
        if len(parts) >= max(1, min(limit, 5)):
            break
        t = re.sub(r"\s+", " ", str(t)).strip()
        t = t.strip("|·•,").strip()
        if not t or len(t) < 2:
            continue
        # Split headline-style "A | B | C" into separate terms
        if "|" in t:
            for piece in t.split("|"):
                if len(parts) >= max(1, min(limit, 5)):
                    break
                piece = re.sub(r"\s+", " ", piece).strip()
                if not piece:
                    continue
                key = piece.casefold()
                if key in seen:
                    continue
                seen.add(key)
                if " " in piece or any(c in piece for c in ".-/&"):
                    parts.append(f'"{piece}"')
                else:
                    parts.append(piece)
            continue
        key = t.casefold()
        if key in seen:
            continue
        seen.add(key)
        if " " in t or any(c in t for c in ".-/&"):
            parts.append(f'"{t}"')
        else:
            parts.append(t)
    return " OR ".join(parts) if parts else "job"


def _freehire_looking(looking: str, titles: list[str], terms: list[str]) -> str:
    """Sanitize Looking-for for freehire (no essay / pipe salad, ≤5 OR alts)."""
    try:
        from agent.profile.normalize import is_essay_looking_for, normalize_looking_for

        if is_essay_looking_for(looking) or "|" in (looking or "") or len((looking or "").split()) > 12:
            return normalize_looking_for(
                looking,
                titles=titles,
                skills=terms,
                limit=5,
            )[:200]
    except Exception:  # noqa: BLE001
        pass
    raw = (looking or "").strip()
    if raw and "|" in raw:
        # Prefer first headline segment, else titles
        first = raw.split("|")[0].strip()
        if first and len(first.split()) >= 2:
            return first[:200]
        return _or_query(titles or terms, limit=5)
    if raw and raw.upper().count(" OR ") >= 5:
        return _or_query(re.split(r"\s+OR\s+", raw, flags=re.I), limit=5)
    if raw:
        return raw[:200]
    return _or_query(titles or terms, limit=5)


def packs_from_profile(profile: UserProfile | None = None) -> list[QueryPack]:
    """Profession-agnostic packs driven only by looking_for / titles / skills / markets."""
    profile = profile or get_active_profile()
    # Hunt from Looking-for + titles first (skills alone do not start packs)
    if not ((profile.looking_for or "").strip() or profile.target_titles):
        return []
    terms = profile.search_terms()
    if not terms:
        return []
    titles = [t for t in (profile.target_titles or []) if str(t).strip()] or terms[:3]
    _skill_skip = {
        "name", "what", "both", "build", "building", "across", "address",
        "birth", "achieved", "curiosity", "skype", "software",
        "scalable", "architecture", "performance", "products", "product",
        "scale", "startups", "applications", "apps", "design", "systems",
        "users", "agencies", "because", "personal", "residents", "patients",
    }
    skills = [
        s
        for s in (profile.skills or [])
        if str(s).strip() and str(s).casefold() not in _skill_skip and len(str(s)) >= 2
    ][:8]
    looking = _freehire_looking(
        (profile.looking_for or "").strip(),
        list(titles),
        terms,
    )
    countries = _country_csv(profile)
    remote = _remote_flag(profile)

    base_extra: dict[str, Any] = {"jobage": 21, "limit": 18}
    if remote:
        base_extra["remote"] = remote
    if countries:
        base_extra["country"] = countries
    else:
        base_extra["region"] = "global,eu,uk,north_america,mena,apac"

    from agent.profile.seniority import freehire_seniority_param, jobspy_level_hints

    fh_seniority = freehire_seniority_param(getattr(profile, "experience_levels", None))
    if fh_seniority:
        base_extra["seniority"] = fh_seniority
    level_hint = jobspy_level_hints(getattr(profile, "experience_levels", None))

    def _with_level(q: str) -> str:
        q = (q or "").strip()
        if not level_hint:
            return q[:200]
        return f"{q} {level_hint}".strip()[:220]

    packs: list[QueryPack] = [
        QueryPack(
            id="profile_looking_for",
            label="Looking-for primary",
            approach="title",
            freehire_q=looking[:200],
            freehire_extra={**base_extra, "limit": 20},
            jobspy_query=_with_level(looking),
            notes="From profile.looking_for",
        ),
        QueryPack(
            id="profile_titles",
            label="Target titles",
            approach="title",
            freehire_q=_or_query(titles, limit=5),
            freehire_extra={**base_extra},
            jobspy_query=_with_level(_or_query(titles, limit=5)),
            notes="From profile.target_titles",
        ),
    ]
    if skills:
        packs.append(
            QueryPack(
                id="profile_skills",
                label="Skills / keywords",
                approach="domain",
                freehire_q=_or_query(skills, limit=5),
                freehire_extra={**base_extra, "limit": 15},
                jobspy_query=_with_level(_or_query(skills, limit=5)),
                notes="From profile.skills",
            )
        )

    # Market-focused pack (markets go in --country filter; keep q short)
    if profile.markets:
        packs.append(
            QueryPack(
                id="profile_markets",
                label="Target markets",
                approach="market",
                freehire_q=_or_query(titles[:3] or terms[:3], limit=3),
                freehire_extra={**base_extra},
                jobspy_query=_or_query(titles[:3] or terms[:3], limit=3),
                notes="Titles with market country filter",
            )
        )

    # Mobility / sponsorship language when required (keep ≤5 OR alternatives total)
    if profile.require_visa_sponsorship or profile.mobility == MOBILITY_REMOTE_INTERNATIONAL:
        role_bit = _or_query(titles[:2] or terms[:2], limit=2)
        packs.append(
            QueryPack(
                id="profile_visa_or_worldwide",
                label="Visa / worldwide remote",
                approach="sponsorship",
                freehire_q=(
                    f"{role_bit} "
                    f'("visa sponsorship" OR worldwide OR relocation)'
                ),
                freehire_extra={
                    **base_extra,
                    "remote": "remote",
                    "limit": 20,
                    "jobage": 30,
                },
                jobspy_query=(
                    f"{role_bit} "
                    f'("visa sponsorship" OR worldwide OR relocation)'
                ),
                notes="Mobility preferences",
            )
        )

    if profile.mobility == MOBILITY_LOCAL_ONLY and profile.location:
        loc = profile.location.split(",")[0].strip()
        packs.append(
            QueryPack(
                id="profile_local",
                label="Local / onsite near me",
                approach="market",
                freehire_q=f"{_or_query(titles[:3], limit=3)} {loc}",
                freehire_extra={**{k: v for k, v in base_extra.items() if k != "remote"}, "limit": 20},
                jobspy_query=f"{_or_query(titles[:3], limit=3)} {loc}",
                notes="Local mobility",
            )
        )

    # The user's current country: every work mode they picked there (onsite / hybrid / remote)
    home_iso = profile.home_iso() if hasattr(profile, "home_iso") else ""
    home_modes = {m.lower() for m in (getattr(profile, "home_modes", None) or [])}
    if home_iso and home_modes:
        home_extra = {k: v for k, v in base_extra.items() if k not in ("remote", "country", "region")}
        home_extra.update({"country": home_iso.lower(), "limit": 20})
        if home_modes == {"remote"}:
            home_extra["remote"] = "remote"
        packs.insert(
            1,
            QueryPack(
                id="profile_home_country",
                label=f"My country ({home_iso}) — {', '.join(sorted(home_modes))}",
                approach="market",
                freehire_q=looking[:200],
                freehire_extra=home_extra,
                jobspy_query=_with_level(looking),
                notes="Home country, modes from My Agent Setup",
            ),
        )

    # Emergency wideners (still profile terms)
    packs.append(
        QueryPack(
            id="emergency_profile_wide",
            label="EMERGENCY: widen looking-for",
            approach="sponsorship",
            freehire_q=_or_query(terms, limit=5),
            freehire_extra={**base_extra, "jobage": 45, "limit": 25},
            jobspy_query=_or_query(terms, limit=5),
            notes="Dry-streak widener",
        )
    )

    return packs


def pick_profile_packs(
    cursor: int,
    *,
    dry_streak: int = 0,
    base_n: int = 3,
    profile: UserProfile | None = None,
) -> tuple[list[QueryPack], int, str]:
    packs = packs_from_profile(profile)
    if not packs:
        return [], 0, "empty"
    n = min(len(packs), base_n + (min(dry_streak, 3) if dry_streak else 0))
    if dry_streak >= 2:
        # Prefer last packs (wideners / visa) + first
        preferred = []
        seen = set()
        for p in packs:
            if p.id.startswith("emergency") or p.approach == "sponsorship":
                preferred.append(p)
                seen.add(p.id)
        for p in packs:
            if p.id not in seen:
                preferred.append(p)
                seen.add(p.id)
            if len(preferred) >= n:
                break
        return preferred[:n], (cursor + n) % len(packs), f"dry_escalate_{dry_streak}"

    out: list[QueryPack] = []
    i = cursor % len(packs)
    for _ in range(n):
        out.append(packs[i])
        i = (i + 1) % len(packs)
    return out, i, "rotate"
