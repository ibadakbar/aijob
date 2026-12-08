"""Re-run today's quality rules over rows already in the workbook.

New gates only see NEW listings. ``rescreen`` brings older rows up to the same
standard in one pass:

- country label normalised ("AD" → Multiple, "US" → United States)
- rows the current rules reject (title, level, years, country lock, visa
  refusal, Brazil/India block, language) are set to ``expired`` with the reason
- kept rows get the current 1-5 fit, band and path

Rows a human has moved on (applied, interview, offer, drafted, ...) are never
touched. Dry run by default; ``apply=True`` writes once, after a backup.
"""

from __future__ import annotations

import copy
from collections import Counter
from typing import Any

from agent.models.opportunity import OpportunityRecord
from agent.quality.geo_gate import geo_drop_reason
from agent.quality.path_gate import path_gate
from agent.quality.pipeline import _language_drop, _Screen
from agent.scoring.scores import score_opportunity
from job_scraper.engine.location import canonical_country

# Only rows still waiting for a decision are re-judged
_OPEN_STATUSES = {"", "new", "qualified", "needs_review"}


def rescreen(store: Any, *, apply: bool = False, include_non_jobs: bool = False) -> dict[str, Any]:
    rows = store.load_all_opportunities()
    screen = _Screen.load()
    screen.save_audit = lambda: None  # type: ignore[method-assign]  # keep audit for live scans
    updates: dict[str, dict[str, Any]] = {}
    reasons: Counter[str] = Counter()
    kept = 0
    bands: Counter[str] = Counter()
    examples: dict[str, list[str]] = {}

    for row in rows:
        if (row.status or "").strip().lower() not in _OPEN_STATUSES:
            continue
        otype = (row.opportunity_type or "").lower()
        is_job = otype in ("job", "contract")
        if not is_job and not include_non_jobs:
            continue
        rec: OpportunityRecord = copy.deepcopy(row)
        canon = canonical_country(rec.country or "", rec.location or "")
        if canon:
            rec.country = canon

        why = geo_drop_reason(rec) or _language_drop(rec)
        if not why and is_job and screen.enabled:
            why = screen.check(rec)
        if not why and is_job:
            keep, reason, _path = path_gate(rec)
            if not keep:
                why = reason
        if why:
            key = why.split(":")[0]
            reasons[key] += 1
            ex = examples.setdefault(key, [])
            if len(ex) < 4:
                ex.append(f"{(rec.role_or_title or '')[:50]} — {why[:110]}")
            updates[rec.id] = {"Status": "expired", "Notes": f"[rescreen {why[:160]}]"}
            continue

        score_opportunity(rec)
        kept += 1
        bands[(rec.next_action or "").split(" (")[0] or rec.grade or "-"] += 1
        fields: dict[str, Any] = {
            "Country": rec.country,
            "Remote Type": rec.remote_type,
            "Path": rec.path,
            "Opportunity Score": rec.opportunity_score,
            "Grade": rec.grade,
            "Skill Score": rec.skill_score,
        }
        cur_next = (row.next_action or "").strip()
        if not cur_next or "(fit " in cur_next or cur_next.startswith("contact_tier_"):
            fields["Next Action"] = rec.next_action
        new_notes = (rec.notes or "").replace(row.notes or "", "").strip(" |")
        if new_notes:
            fields["Notes"] = new_notes
        if rec.contact_email and not row.contact_email:
            fields["Contact Email"] = rec.contact_email
            fields["Email Status"] = rec.email_status
        if rec.linkedin_url and not row.linkedin_url:
            fields["LinkedIn URL"] = rec.linkedin_url
        updates[rec.id] = fields

    changed = 0
    if apply and updates:
        changed = store.bulk_update_fields(updates, history_summary="rescreen with current rules")
    return {
        "applied": bool(apply),
        "rows_checked": kept + sum(reasons.values()),
        "kept": kept,
        "expired": sum(reasons.values()),
        "expired_by_reason": dict(reasons.most_common()),
        "bands": dict(bands.most_common()),
        "examples": examples,
        "rows_written": changed,
    }
