"""Path A/B + fake-remote hard filter for OpportunityRecord before Excel."""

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
    # Infer from path / visa fields when class missing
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


def _authorized_in() -> list[str]:
    """Countries the candidate can work in without a visa (profile, else home country)."""
    try:
        from agent.profile.loader import get_active_profile

        prof = get_active_profile()
        auth = list(getattr(prof, "authorized_in", None) or [])
        if auth:
            return auth
        home = detect_country(getattr(prof, "location", "") or "")
        return [home] if home else []
    except Exception:  # noqa: BLE001
        return []


def _eligibility_check(rec: OpportunityRecord) -> str:
    """Drop reason from the JD body, or '' to continue.

    - remote listing whose body demands office days → relabelled hybrid
    - JD locks the role to a country/region the candidate is not authorised in
    - JD explicitly refuses visa sponsorship (outside the candidate's countries)
    Pakistan-local (home market) listings skip the visa/country checks.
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

    auth = _authorized_in()
    home_isos = {country_code(a) or a.upper() for a in auth}
    rec_iso = country_code(rec.country or "") or detect_country(rec.location or "") or ""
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


def path_gate(rec: OpportunityRecord) -> tuple[bool, str, Optional[str]]:
    """Return (keep, reason, path A|B|PK|None).

    Non-job types (founder/client/recruiter/agency) get a softer gate:
    drop fake-remote / unsponsored onsite language; keep otherwise.
    """
    otype = (rec.opportunity_type or "").lower()
    if otype in ("founder", "client", "recruiter", "agency", "company"):
        job = _to_normalized(rec)
        path, reason = path_ab_verdict(job)
        # Soft: if workplace unknown and no remote/onsite cue, keep for contact hunting
        if path:
            rec.path = path
            return True, reason, path
        if "fake-remote" in reason or "country-only" in reason:
            return False, reason, None
        if "without verified sponsorship" in reason:
            return False, reason, None
        # contact-led rows without clear workplace stay
        return True, f"soft_keep_contact_type:{reason}", rec.path or None

    # Read the JD body for who may really apply (career-ops eligibility rules)
    elig_drop = _eligibility_check(rec)
    if elig_drop:
        return False, elig_drop, None

    job = _to_normalized(rec)
    path, reason = path_ab_verdict(job)
    if path:
        rec.path = path
        if path == "A":
            rec.international_eligibility = rec.international_eligibility or "remote-international"
        return True, reason, path
    # Relaxed keep ("C" = maybe): no geo-lock found, just no explicit visa /
    # worldwide wording. Real fake-remote / US-only rows are still dropped.
    if "fake-remote" not in reason and "outside targets" not in reason:
        wp = _workplace(rec)
        if reason.startswith("remote without sponsorship"):
            rec.path = "C"
            return True, f"relaxed_keep:{reason}", "C"
        # Onsite / hybrid is never relaxed: it needs visa sponsorship or
        # relocation (Path B), or Pakistan (Path PK, any mode).
        if wp == "unknown" and "remote" in f"{rec.role_or_title} {rec.location}".casefold():
            rec.path = "C"
            return True, f"relaxed_keep:{reason}", "C"
    return False, reason, None
