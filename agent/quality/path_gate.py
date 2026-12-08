"""Workplace / mobility filter — profile-aware (any profession)."""

from __future__ import annotations

from typing import Optional

from agent.models.opportunity import OpportunityRecord
from job_scraper.engine.model import NormalizedJob, SponsorshipResult
from job_scraper.engine.eligibility import (
    attendance_requirement,
    country_restriction,
    has_widening_phrase,
    nontarget_region_only,
    visa_refusal,
)
from job_scraper.engine.markets import country_code
from job_scraper.engine.normalize import detect_country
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

    raw_country = (rec.country or "").strip()
    country = country_code(raw_country) if raw_country else None
    if not country:
        country = detect_country(rec.location or "") or None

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


def _authorized_in(profile: UserProfile | None = None) -> list[str]:
    """Countries the candidate can work in without a visa (profile, else home country)."""
    try:
        prof = profile
        if prof is None and get_active_profile is not None:
            prof = get_active_profile()
        if prof is None:
            return []
        auth = list(getattr(prof, "authorized_in", None) or [])
        home = prof.home_iso() if hasattr(prof, "home_iso") else detect_country(getattr(prof, "location", "") or "")
        if home and home not in {country_code(a) or str(a).upper() for a in auth}:
            auth.append(home)
        return auth
    except Exception:  # noqa: BLE001
        return []


def _home_isos(profile: UserProfile | None = None) -> set[str]:
    return {country_code(a) or str(a).upper() for a in _authorized_in(profile)}


def _rec_iso(rec: OpportunityRecord) -> str:
    return country_code(rec.country or "") or detect_country(rec.location or "") or ""


def _eligibility_check(rec: OpportunityRecord, profile: UserProfile | None = None) -> str:
    """Drop reason from the JD body, or '' to continue.

    - remote listing whose body demands office days -> relabelled hybrid
    - JD locks the role to a country/region the candidate is not authorised in
    - JD explicitly refuses visa sponsorship (outside the candidate's countries)
    Home-market listings (e.g. Pakistan for a Pakistan-based user) skip these checks.
    """
    text = f"{rec.description or ''}\n{rec.evidence or ''}"
    if not text.strip():
        return ""
    from agent.quality.screening import add_note

    if _workplace(rec) == "remote":
        office = attendance_requirement(text)
        if office:
            rec.remote_type = "hybrid"
            add_note(rec, f'geo_mismatch: listed remote but JD says "{office[:90]}"')

    auth = _authorized_in(profile)
    home_isos = {country_code(a) or str(a).upper() for a in auth}
    rec_iso = _rec_iso(rec)
    if rec_iso and rec_iso in home_isos:
        return ""  # home market: any mode, no visa needed

    region = nontarget_region_only(rec.location or "")
    if region:
        return f"region_locked: listed for {region} only"

    lock = country_restriction(text, authorized_in=auth)
    if lock:
        where = lock.place or "a specific country"
        return f'country_locked: JD limits applicants to {where} — "{lock.phrase[:110]}"'

    refusal = visa_refusal(text)
    if refusal and not has_widening_phrase(text):
        # A remote role with no country lock needs no visa: a refusal only binds
        # when the job sits in one specific foreign country (onsite/hybrid, or a
        # remote listing pinned to a single country).
        pinned = bool(rec_iso) and (rec.country or "") not in ("Worldwide", "Multiple")
        if _workplace(rec) in ("onsite", "hybrid") or pinned:
            return f'no_sponsorship: "{refusal[:110]}"'
        add_note(rec, "visa_note: JD refuses sponsorship (remote, no country lock)")
    return ""


def _modes(profile: UserProfile | None, attr: str, default: list[str]) -> set[str]:
    vals = getattr(profile, attr, None) if profile is not None else None
    return {str(v).lower() for v in (default if vals is None else vals)}


def _remote_or_visa_gate(
    rec: OpportunityRecord, profile: UserProfile | None = None
) -> tuple[bool, str, Optional[str]]:
    """Keep by the user's choices in My Agent Setup.

    In the user's current country: the work modes they picked (onsite / hybrid / remote),
    no visa needed -> path PK (Pakistan) or HOME.
    Abroad: remote jobs open to the user's country / worldwide when they picked "remote"
    (Path A, or C while unverified), onsite / hybrid only with visa sponsorship or
    relocation when they picked "visa" (Path B).
    """
    home_modes = _modes(profile, "home_modes", ["remote", "hybrid", "onsite"])
    abroad = _modes(profile, "abroad_modes", ["remote", "visa"])
    wp = _workplace(rec)

    rec_iso = _rec_iso(rec)
    if rec_iso and rec_iso in _home_isos(profile):
        if wp != "unknown" and wp not in home_modes:
            return False, f"home_country_{wp}_not_wanted", None
        rec.path = "PK" if rec_iso == "PK" else "HOME"
        return True, f"home country — {wp if wp != 'unknown' else 'any'} mode wanted", rec.path

    elig_drop = _eligibility_check(rec, profile)
    if elig_drop:
        return False, elig_drop, None

    job = _to_normalized(rec)
    path, reason = path_ab_verdict(job)
    if path == "PK":
        # Pakistan-local listing, but the user does not live in Pakistan
        return False, "local_to_pakistan_not_home_country", None
    if path == "A":
        if "remote" not in abroad:
            return False, "remote_abroad_not_wanted", None
        rec.path = path
        rec.international_eligibility = rec.international_eligibility or "remote-international"
        return True, reason, path
    if path == "B":
        if "visa" not in abroad:
            return False, "onsite_abroad_not_wanted", None
        rec.path = path
        return True, reason, path
    # Relaxed keep ("C" = maybe): remote with no geo-lock found, just no explicit
    # visa / worldwide wording yet (rechecked against the job page later).
    if "remote" in abroad and "fake-remote" not in reason and "outside targets" not in reason:
        if reason.startswith("remote without sponsorship") or (
            wp == "unknown" and "remote" in f"{rec.role_or_title} {rec.location}".casefold()
        ):
            rec.path = "C"
            return True, f"relaxed_keep:{reason}", "C"
    return False, reason, None


def _profile_gate(
    rec: OpportunityRecord,
    profile: UserProfile,
) -> tuple[bool, str, Optional[str]]:
    """Keep/drop using the user's mobility.

    Default (flexible / remote-international / needs visa): only remote roles open to
    the user's country, or onsite/hybrid with visa sponsorship or relocation; any
    mode in the user's home country. ``local_only`` keeps the old local-market rule.
    """
    workplace = _workplace(rec)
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

    if mobility == MOBILITY_LOCAL_ONLY and not getattr(profile, "home_country", ""):
        if not profile.allows_workplace(workplace):
            return False, f"workplace_{workplace}_not_in_profile_modes", None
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

    return _remote_or_visa_gate(rec, profile)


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

    return _remote_or_visa_gate(rec, None)
