"""Workplace / mobility filter — profile-aware (any profession)."""

from __future__ import annotations

from typing import Optional

from agent.models.opportunity import OpportunityRecord
from job_scraper.engine.model import NormalizedJob, SponsorshipResult
from job_scraper.engine.path_filter import path_ab_verdict

try:
    from agent.profile.loader import get_active_profile
    from agent.profile.schema import (
        MOBILITY_FLEXIBLE,
        MOBILITY_LOCAL_ONLY,
        MOBILITY_REMOTE_INTERNATIONAL,
        UserProfile,
    )
except ImportError:  # pragma: no cover
    get_active_profile = None  # type: ignore
    UserProfile = None  # type: ignore
    MOBILITY_FLEXIBLE = "flexible"
    MOBILITY_LOCAL_ONLY = "local_only"
    MOBILITY_REMOTE_INTERNATIONAL = "remote_international"


def _workplace(rec: OpportunityRecord) -> str:
    w = (rec.remote_type or "").strip().lower()
    if w in ("remote", "hybrid", "onsite", "unknown"):
        return w
    blob = f"{rec.role_or_title} {rec.location} {rec.description}".casefold()
    if "hybrid" in blob:
        return "hybrid"
    if "onsite" in blob or "on-site" in blob or "in office" in blob:
        return "onsite"
    if "remote" in blob:
        return "remote"
    return "unknown"


def _to_normalized(rec: OpportunityRecord) -> NormalizedJob:
    sclass = (rec.sponsorship_class or "unknown").strip() or "unknown"
    if sclass not in (
        "verified_in_listing",
        "sponsor_company_only",
        "possible",
        "not_available",
        "unknown",
    ):
        sclass = "unknown"
    if sclass == "unknown":
        if (rec.visa_sponsorship or "").lower() in ("yes", "true", "1"):
            sclass = "verified_in_listing"
        elif (rec.path or "").upper() == "A" and "worldwide" in (
            rec.international_eligibility or rec.description or ""
        ).casefold():
            sclass = "possible"
    reloc: bool | None = None
    if (rec.relocation_support or "").lower() in ("yes", "true", "1"):
        reloc = True
    elif (rec.relocation_support or "").lower() in ("no", "false", "0"):
        reloc = False

    country = (rec.country or "").strip().upper() or None
    if country and len(country) != 2:
        country = None

    return NormalizedJob(
        title=rec.role_or_title or "",
        company=rec.company or "",
        url=rec.source_url or "",
        source=rec.source_name or "agent",
        location=rec.location or "",
        country=country,
        workplace=_workplace(rec),  # type: ignore[arg-type]
        description=rec.description or "",
        sponsorship=SponsorshipResult(
            classification=sclass,  # type: ignore[arg-type]
            confidence=0.5,
            relocation_support=reloc,
        ),
        raw={"path": rec.path},
    )


def _profile_gate(
    rec: OpportunityRecord,
    profile: UserProfile,
) -> tuple[bool, str, Optional[str]]:
    """Keep/drop using user work modes + mobility (not fixed React Path A/B)."""
    workplace = _workplace(rec)
    if not profile.allows_workplace(workplace):
        return False, f"workplace_{workplace}_not_in_profile_modes", None

    mobility = profile.mobility or MOBILITY_FLEXIBLE
    blob = f"{rec.country} {rec.location} {rec.description} {rec.role_or_title}".casefold()

    # Exclude markets from profile
    for ex in profile.exclude_markets or []:
        ex_l = str(ex).casefold().strip()
        if ex_l and ex_l in blob:
            # India already handled in geo_gate; other excludes here
            if ex_l == "india":
                continue
            return False, f"exclude_market:{ex}", None

    if mobility == MOBILITY_REMOTE_INTERNATIONAL or profile.require_visa_sponsorship:
        # Strict Path A/B for users who need visa / remote-international
        job = _to_normalized(rec)
        path, reason = path_ab_verdict(job)
        if path:
            rec.path = path
            if path == "A":
                rec.international_eligibility = (
                    rec.international_eligibility or "remote-international"
                )
            return True, reason, path
        return False, reason, None

    if mobility == MOBILITY_LOCAL_ONLY:
        loc = (profile.location or "").casefold()
        if loc:
            city = loc.split(",")[0].strip()
            country_bits = [x.strip() for x in loc.split(",") if x.strip()]
            hit = False
            if city and city in blob:
                hit = True
            for bit in country_bits:
                if len(bit) > 3 and bit in blob:
                    hit = True
            # Also allow if listing country matches a profile market
            for m in profile.markets:
                if str(m).casefold() in blob:
                    hit = True
            if not hit and workplace == "remote" and "remote" in profile.work_modes:
                # local-only seekers may still take remote into their markets
                hit = True
            if not hit:
                return False, "outside_local_markets", None
        rec.path = rec.path or "LOCAL"
        return True, "local_or_allowed_mode", rec.path

    # flexible: work mode already checked; keep
    rec.path = rec.path or "FLEX"
    return True, "flexible_profile_keep", rec.path


def path_gate(
    rec: OpportunityRecord,
    *,
    profile: UserProfile | None = None,
) -> tuple[bool, str, Optional[str]]:
    """Return (keep, reason, path).

    Uses active UserProfile mobility when available. Falls back to Path A/B
    only when profile requires remote-international / visa sponsorship.
    """
    otype = (rec.opportunity_type or "").lower()

    prof = profile
    if prof is None and get_active_profile is not None:
        try:
            prof = get_active_profile()
        except Exception:  # noqa: BLE001
            prof = None

    if prof is not None:
        # Soft keep for contact-led types under flexible/local
        if otype in ("founder", "client", "recruiter", "agency", "company"):
            if prof.mobility in (MOBILITY_FLEXIBLE, MOBILITY_LOCAL_ONLY) and not prof.require_visa_sponsorship:
                return True, "soft_keep_contact_type", rec.path or None
            job = _to_normalized(rec)
            path, reason = path_ab_verdict(job)
            if path:
                rec.path = path
                return True, reason, path
            if "fake-remote" in reason or "country-only" in reason:
                return False, reason, None
            if "without verified sponsorship" in reason:
                return False, reason, None
            return True, f"soft_keep_contact_type:{reason}", rec.path or None
        return _profile_gate(rec, prof)

    # Legacy fallback (no profile module)
    if otype in ("founder", "client", "recruiter", "agency", "company"):
        job = _to_normalized(rec)
        path, reason = path_ab_verdict(job)
        if path:
            rec.path = path
            return True, reason, path
        if "fake-remote" in reason or "country-only" in reason:
            return False, reason, None
        if "without verified sponsorship" in reason:
            return False, reason, None
        return True, f"soft_keep_contact_type:{reason}", rec.path or None

    job = _to_normalized(rec)
    path, reason = path_ab_verdict(job)
    if path:
        rec.path = path
        if path == "A":
            rec.international_eligibility = rec.international_eligibility or "remote-international"
        return True, reason, path
    return False, reason, None
