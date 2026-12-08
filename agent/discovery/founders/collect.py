"""Founder hunter — leads_store + live YC hiring (public founder LinkedIn)."""

from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from typing import Any

from agent.activity_log import note
from agent.models.opportunity import OpportunityRecord, make_opportunity_id, now_discovered
from agent.quality.contact_ladder import apply_contact_ladder_to_record
from agent.quality.pipeline import apply_quality_gates
from agent.scoring.scores import score_client
from agent.storage.excel_store import ExcelStore
from agent.profile.loader import store_for_active

ROOT = Path(__file__).resolve().parents[3]
LEADS_STORE = ROOT / "leads" / "store" / "leads_store.json"
log = logging.getLogger("opportunity_agent")


def _founder_records_from_lead(lead: dict[str, Any]) -> list[OpportunityRecord]:
    raw = lead.get("raw") or {}
    founders = raw.get("founders") if isinstance(raw, dict) else None
    if not isinstance(founders, list) or not founders:
        # Prefer contact path labeled founder
        contacts = lead.get("contacts") or []
        founders = []
        for ch in contacts if isinstance(contacts, list) else []:
            if not isinstance(ch, dict):
                continue
            title = str(ch.get("title") or "").lower()
            if any(k in title for k in ("founder", "co-founder", "ceo", "cto")):
                founders.append(
                    {
                        "name": ch.get("name"),
                        "title": ch.get("title"),
                        "linkedin_url": ch.get("value")
                        if "linkedin" in str(ch.get("value") or "").lower()
                        else "",
                        "email": ch.get("value") if ch.get("channel_type") == "email" else "",
                    }
                )
        if not founders and (lead.get("source") or "").lower() not in ("ycombinator", "yc"):
            return []

    company = str(lead.get("company") or "")
    title = str(lead.get("title") or "Founder outreach")
    url = str(lead.get("url") or "")
    intent = str(lead.get("intent") or "")
    if raw.get("isHiring") and not intent:
        intent = "EXPLICIT_DEMAND"

    out: list[OpportunityRecord] = []
    contacts = lead.get("contacts") if isinstance(lead.get("contacts"), list) else []

    if founders:
        for f in founders:
            if not isinstance(f, dict):
                continue
            name = str(f.get("name") or "Founder")
            li = str(f.get("linkedin_url") or f.get("linkedin") or "")
            email = str(f.get("email") or "")
            role = f"{name} — {f.get('title') or 'Founder'}"
            rec = OpportunityRecord(
                id=make_opportunity_id("founder", company, role, li or url),
                opportunity_type="founder",
                company=company,
                role_or_title=role[:200],
                description=str(lead.get("intent_explanation") or title)[:2000],
                location=str(lead.get("location") or ""),
                remote_type=str(lead.get("workplace") or "unknown"),
                posted_date=str(lead.get("published_date") or "")[:10],
                discovered_date=now_discovered(),
                last_verified=date.today().isoformat(),
                source_name=str(lead.get("source") or "leads_store_founders"),
                source_url=url,
                contact_name=name,
                contact_position=str(f.get("title") or "Founder"),
                contact_email=email,
                linkedin_url=li,
                intent_classification=intent or "STRONG_SIGNAL",
                evidence=f"founder_signal; isHiring={bool(raw.get('isHiring'))}",
                status="new",
            )
            apply_contact_ladder_to_record(rec, contacts=contacts, founders=[f])
            out.append(score_client(rec))
    else:
        # YC hiring shell without founder enrich yet
        if raw.get("isHiring"):
            rec = OpportunityRecord(
                id=make_opportunity_id("founder", company, title, url),
                opportunity_type="founder",
                company=company,
                role_or_title=title[:200],
                description="YC/isHiring signal — enrich founder LinkedIn before outreach",
                source_name=str(lead.get("source") or "yc"),
                source_url=url,
                intent_classification="EXPLICIT_DEMAND",
                discovered_date=now_discovered(),
                last_verified=date.today().isoformat(),
                remote_type=str(lead.get("workplace") or "unknown"),
            )
            apply_contact_ladder_to_record(rec, contacts=contacts)
            out.append(score_client(rec))
    return out


def _lead_obj_to_dict(lead: Any) -> dict[str, Any]:
    if isinstance(lead, dict):
        return lead
    if hasattr(lead, "to_dict"):
        return lead.to_dict()  # type: ignore[no-any-return]
    # Best-effort from Lead dataclass-style objects
    raw = getattr(lead, "raw", None) or {}
    contacts = []
    for ch in getattr(lead, "contacts", None) or []:
        if hasattr(ch, "to_dict"):
            contacts.append(ch.to_dict())
        elif isinstance(ch, dict):
            contacts.append(ch)
    return {
        "company": getattr(lead, "company", ""),
        "title": getattr(lead, "title", ""),
        "url": getattr(lead, "url", ""),
        "intent": getattr(lead, "intent", ""),
        "intent_explanation": getattr(lead, "intent_explanation", ""),
        "location": getattr(lead, "location", ""),
        "workplace": getattr(lead, "workplace", ""),
        "published_date": getattr(lead, "published_date", ""),
        "source": getattr(lead, "source", "ycombinator"),
        "contacts": contacts,
        "raw": raw if isinstance(raw, dict) else {"founders": raw},
    }


def fetch_live_yc_founders(*, limit: int = 30) -> list[OpportunityRecord]:
    """Public YC hiring companies → founder LinkedIn (never invent emails)."""
    try:
        from leads.engine.model import SearchCriteria
        from leads.engine.sources.yc_companies import YCCompaniesSource
    except Exception as exc:  # noqa: BLE001
        log.warning("YC source unavailable: %s", exc)
        return []

    techs: list[str] = []
    try:
        from agent.profile.loader import get_active_profile
        from agent.profile.terms import role_terms, skill_terms

        prof = get_active_profile(refresh=True)
        techs = skill_terms(prof, n=5) or role_terms(prof, n=3)
    except Exception:  # noqa: BLE001
        techs = []
    if not techs:
        note("founders → skipped YC pull (profile has no skills / job titles)")
        return []
    criteria = SearchCriteria(
        lead_types=["client", "freelance", "full_time"],
        technologies=techs,
        limit=max(limit, 20),
        freshness_days=30,
        query_text="hiring " + " OR ".join(techs),
        discovery_modes=["radar"],
    )
    note("founders → live YC hiring pull…")
    try:
        result = YCCompaniesSource().fetch(criteria)
    except Exception as exc:  # noqa: BLE001
        log.warning("YC fetch failed: %s", exc)
        note(f"YC live fetch error: {exc}")
        return []

    out: list[OpportunityRecord] = []
    for lead in result.leads or []:
        d = _lead_obj_to_dict(lead)
        # Prefer hiring / demand
        raw = d.get("raw") if isinstance(d.get("raw"), dict) else {}
        if not raw.get("isHiring") and str(d.get("intent") or "") not in (
            "EXPLICIT_DEMAND",
            "STRONG_SIGNAL",
        ):
            # Still keep if founders present
            founders = raw.get("founders") if isinstance(raw.get("founders"), list) else []
            if not founders:
                continue
        out.extend(_founder_records_from_lead(d))
        if len(out) >= limit:
            break
    note(f"founders → YC live {len(out)} founder rows")
    return out


def run_founder_discovery(
    store: ExcelStore | None = None,
    *,
    limit: int = 40,
    live_yc: bool = True,
) -> dict[str, Any]:
    store = store or store_for_active()
    store.ensure_workbook()
    records: list[OpportunityRecord] = []
    yc_hits = 0
    try:
        if live_yc:
            yc_recs = fetch_live_yc_founders(limit=limit)
            yc_hits = len(yc_recs)
            records.extend(yc_recs)

        if LEADS_STORE.is_file():
            data = json.loads(LEADS_STORE.read_text(encoding="utf-8"))
            leads = list((data.get("leads") or {}).values())
            seen = {r.id for r in records}
            for lead in leads:
                if not isinstance(lead, dict):
                    continue
                for rec in _founder_records_from_lead(lead):
                    if rec.id in seen:
                        continue
                    seen.add(rec.id)
                    records.append(rec)
                if len(records) >= limit * 3:
                    break
        elif not records:
            return {"ok": True, "fetched": 0, "note": "no leads_store and YC empty"}

        existing = store.load_all_opportunities()
        gated = apply_quality_gates(records[: limit * 2], existing_rows=existing, enforce_path=True)
        result = store.upsert_opportunities(
            gated.kept[:limit],
            history_summary="founder collector: live YC + leads_store",
        )
        store.record_source_run(
            "founders",
            success=True,
            new_records=result.get("added", 0),
            duplicates=result.get("updated", 0),
        )
        return {
            "ok": True,
            "fetched": len(records),
            "yc_live": yc_hits,
            "kept": len(gated.kept),
            "dropped": len(gated.dropped),
            "gate": gated.stats,
            **result,
        }
    except Exception as exc:  # noqa: BLE001
        store.record_source_run("founders", success=False, error=str(exc))
        return {"ok": False, "error": str(exc)}
