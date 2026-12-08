"""Agency partnership hunter — leads_store + optional radar discover."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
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

def agency_prompt(profile: Any = None) -> str:
    """Overflow-partner search prompt built from the user's own roles, skills and markets."""
    from agent.profile.terms import markets_phrase, role_terms, skill_terms

    if profile is None:
        try:
            from agent.profile.loader import get_active_profile

            profile = get_active_profile(refresh=True)
        except Exception:  # noqa: BLE001
            profile = None
    roles = role_terms(profile, n=3)
    skills = skill_terms(profile, n=4)
    if not roles and not skills:
        return ""
    need = " OR ".join(skills or roles)
    who = " / ".join(roles) or "specialist"
    return (
        f"Find agencies, studios and white-label partners in {markets_phrase(profile)} "
        f"that need overflow {need} capacity THIS WEEK ({who}; subcontract, partnership, "
        "white-label). Prefer published email. "
        "Exclude India. Skip Upwork/Fiverr login walls — public pages only."
    )


def _run_agency_discover(prompt: str) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "leads_cli.py"),
                "discover",
                "--prompt",
                prompt,
                "--mode",
                "radar",
                "--yes",
                "--format",
                "json",
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=480,
        )
        return {"ok": proc.returncode == 0, "returncode": proc.returncode}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def run_agency_discovery(
    store: ExcelStore | None = None,
    *,
    limit: int = 25,
    discover: bool = True,
) -> dict[str, Any]:
    store = store or store_for_active()
    store.ensure_workbook()
    disc: dict[str, Any] = {}
    if discover:
        prompt = agency_prompt()
        if prompt:
            note("agencies → leads_cli radar for overflow partners…")
            disc = _run_agency_discover(prompt)
        else:
            disc = {"ok": True, "skipped": True, "reason": "no_profile_roles"}

    if not LEADS_STORE.is_file():
        return {"ok": True, "fetched": 0, "note": "no leads_store", "discover": disc}
    try:
        data = json.loads(LEADS_STORE.read_text(encoding="utf-8"))
        leads = list((data.get("leads") or {}).values())
        records: list[OpportunityRecord] = []
        for lead in leads:
            if not isinstance(lead, dict):
                continue
            part = lead.get("partnership")
            if not isinstance(part, dict) or not part.get("is_agency"):
                continue
            if str(part.get("partnership_fit") or "none") == "none":
                continue
            company = str(lead.get("company") or "")
            title = str(lead.get("title") or "Agency partnership")
            url = str(lead.get("url") or "")
            pitch = str(part.get("pitch_angle") or "")
            rec = OpportunityRecord(
                id=make_opportunity_id("agency", company, title, url),
                opportunity_type="agency",
                company=company,
                role_or_title=title[:200],
                description=(pitch or str(lead.get("intent_explanation") or ""))[:2000],
                location=str(lead.get("location") or ""),
                remote_type=str(lead.get("workplace") or "unknown"),
                salary_or_budget=str(lead.get("budget_or_salary") or ""),
                posted_date=str(lead.get("published_date") or "")[:10],
                discovered_date=now_discovered(),
                last_verified=date.today().isoformat(),
                source_name=str(lead.get("source") or "leads_store_agencies"),
                source_url=url,
                intent_classification=str(lead.get("intent") or "STRONG_SIGNAL"),
                evidence=f"agency_fit={part.get('partnership_fit')}; {'; '.join(part.get('reasons') or [])}"[
                    :800
                ],
                status="new",
                next_action="partnership_pitch",
            )
            apply_contact_ladder_to_record(
                rec, contacts=lead.get("contacts") if isinstance(lead.get("contacts"), list) else []
            )
            records.append(score_client(rec))
            if len(records) >= limit * 2:
                break

        existing = store.load_all_opportunities()
        gated = apply_quality_gates(records, existing_rows=existing, enforce_path=False)
        # Agencies: still drop fake-remote via soft path inside path_gate when enforce True —
        # for partnership we allow enforce_path=False but strip inferred emails already done.
        result = store.upsert_opportunities(
            gated.kept[:limit],
            history_summary="agency partnership: radar + leads_store",
        )
        store.record_source_run(
            "agencies",
            success=True,
            new_records=result.get("added", 0),
            duplicates=result.get("updated", 0),
        )
        return {
            "ok": True,
            "discover": disc,
            "fetched": len(records),
            "kept": len(gated.kept),
            "dropped": len(gated.dropped),
            "gate": gated.stats,
            **result,
        }
    except Exception as exc:  # noqa: BLE001
        store.record_source_run("agencies", success=False, error=str(exc))
        return {"ok": False, "error": str(exc), "discover": disc}
