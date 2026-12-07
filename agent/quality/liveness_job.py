"""Re-check the best open listings each cycle and retire the closed ones.

career-ops never spends evaluation time on a dead posting (check-liveness.mjs).
Here: each cycle, the top ``per_cycle`` open jobs (best grade first, not checked
in the last ``recheck_days``) are checked with job_scraper.engine.liveness.
``closed`` → status ``expired`` with the evidence; ``open`` → Last Verified = today.
``unknown`` changes nothing. State lives in the workspace so a URL is not
re-checked every cycle.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from job_scraper.engine.liveness import check

_OPEN = {"", "new", "qualified", "needs_review"}
_GRADE_ORDER = {"A": 0, "B": 1, "C": 2, "Low": 3}


def _state_path() -> Path:
    from agent.profile.workspace import workspace_dir

    return workspace_dir() / "tmp" / "liveness_state.json"


def _load(path: Path) -> dict[str, str]:
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def run_liveness(store: Any, *, per_cycle: int = 25, recheck_days: int = 5, workers: int = 6) -> dict[str, Any]:
    rows = store.load_all_opportunities()
    state_path = _state_path()
    state = _load(state_path)
    cutoff = datetime.now() - timedelta(days=recheck_days)

    def due(url: str) -> bool:
        last = state.get(url)
        if not last:
            return True
        try:
            return datetime.fromisoformat(last) < cutoff
        except ValueError:
            return True

    cands = [
        r
        for r in rows
        if (r.status or "").strip().lower() in _OPEN
        and (r.opportunity_type or "").lower() in ("job", "contract")
        and (r.source_url or "").startswith("http")
        and due(r.source_url)
    ]
    cands.sort(key=lambda r: (_GRADE_ORDER.get(r.grade or "", 4), -(r.opportunity_score or 0)))
    batch = cands[: max(0, per_cycle)]
    if not batch:
        return {"checked": 0, "closed": 0, "open": 0, "unknown": 0}

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        verdicts = list(pool.map(lambda r: (r, check(r.source_url)), batch))

    updates: dict[str, dict[str, Any]] = {}
    counts = {"checked": len(verdicts), "closed": 0, "open": 0, "unknown": 0}
    today = date.today().isoformat()
    for rec, v in verdicts:
        counts[v.status] = counts.get(v.status, 0) + 1
        if v.status == "unknown":
            continue
        state[rec.source_url] = datetime.now().isoformat(timespec="seconds")
        if v.status == "closed":
            updates[rec.id] = {"Status": "expired", "Notes": f"[liveness closed via {v.via}: {v.note}]"}
        else:
            updates[rec.id] = {"Last Verified": today}
    if updates:
        store.bulk_update_fields(updates, backup=False, history_summary="liveness check")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    # keep the state file small: forget URLs not seen for 60 days
    keep_after = datetime.now() - timedelta(days=60)
    state = {u: t for u, t in state.items() if t >= keep_after.isoformat()}
    state_path.write_text(json.dumps(state, indent=1), encoding="utf-8")
    return counts
