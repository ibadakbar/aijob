"""Jobs a company cannot fill: open 45+ days, or posted again (reposted).

Both mean the hire is hard for them, which is the best moment to offer contract help
("while you keep searching, I can ship X as a contractor"). Rows are flagged, not
dropped: Next Action becomes ``contract_pitch`` and the reason goes into Evidence/Notes.
Runs on the stored job rows; no network.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from typing import Any, Iterable

from agent.models.opportunity import OpportunityRecord
from agent.quality.freshness import infer_posted_date, listing_age_days

OPEN_LONG_DAYS = 45
REPOST_GAP_DAYS = 14
MARKER = "contract_pitch:"
_CLOSED = {"expired", "closed", "rejected", "withdrawn", "applied", "interview", "offer", "skipped"}
_JOB_TYPES = {"job", "contract"}


def _title_key(title: str) -> str:
    t = re.sub(r"(?i)\b(senior|sr\.?|junior|jr\.?|lead|staff|principal|remote|hybrid|\(.*?\)|-.*$)", " ", title or "")
    return re.sub(r"[^a-z0-9]+", " ", t.casefold()).strip()


def _company_key(company: str) -> str:
    c = re.sub(r"(?i)\b(inc|llc|ltd|gmbh|b\.?v\.?|limited|corp|co)\b\.?", " ", company or "")
    return re.sub(r"[^a-z0-9]+", "", c.casefold())


def find_stale(rows: Iterable[OpportunityRecord], *, today: date | None = None) -> dict[str, str]:
    """{row id: reason} for open job rows that are 45+ days old or reposted."""
    today = today or date.today()
    live = [
        r
        for r in rows
        if (r.opportunity_type or "").lower() in _JOB_TYPES
        and (r.status or "").lower() not in _CLOSED
        and not (r.company or "").lower().startswith(("client (", "unknown"))
    ]
    out: dict[str, str] = {}
    for r in live:
        age = listing_age_days(r, today=today)
        if age is not None and age >= OPEN_LONG_DAYS:
            out[r.id] = f"posted {age} days ago ({infer_posted_date(r, today=today)}) - if still open, hard to fill"
    groups: dict[tuple[str, str], list[OpportunityRecord]] = defaultdict(list)
    for r in live:
        ck, tk = _company_key(r.company), _title_key(r.role_or_title)
        if ck and tk:
            groups[(ck, tk)].append(r)
    for group in groups.values():
        if len(group) < 2:
            continue
        dated = sorted(
            ((infer_posted_date(r, today=today), r) for r in group),
            key=lambda t: t[0] or date.min,
        )
        days = [d for d, _ in dated if d]
        urls = {(r.source_url or "").rstrip("/").casefold() for r in group}
        if len(days) >= 2 and (days[-1] - days[0]).days >= REPOST_GAP_DAYS and len(urls) >= 2:
            newest = dated[-1][1]
            reason = f"reposted: same role first posted {days[0]}, again {days[-1]} - first hire likely failed"
            out[newest.id] = reason if newest.id not in out else f"{out[newest.id]}; {reason}"
    return out


def flag_stale_jobs(store: Any, *, today: date | None = None) -> dict[str, Any]:
    """Mark stale/reposted job rows for a contract pitch (each row once)."""
    rows = store.load_all_opportunities()
    stale = find_stale(rows, today=today)
    by_id = {r.id: r for r in rows}
    flagged = 0
    for rid, reason in stale.items():
        rec = by_id.get(rid)
        if rec is None or MARKER in (rec.notes or ""):
            continue
        if store.update_opportunity_fields(
            rid,
            notes_append=f"{MARKER} {reason}. Offer contract help while they keep searching.",
            next_action="contract_pitch",
        ):
            flagged += 1
    return {"ok": True, "candidates": len(stale), "flagged": flagged}
