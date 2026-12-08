"""Recheck "Maybe" (Path C) and thin rows against the full job page.

Path C means "remote, but no visa or work-from-anywhere wording found". Feeds
often carry a cut or placeholder description, so each cycle the oldest
unchecked C rows (and rows with a too-short description) get their job page
fetched (job_scraper.engine.jd_fetch) and judged again:

- page gone (404/410)                              → expired
- JSON-LD lists the countries applicants may live in:
    the candidate's country is on it, or it is
    effectively worldwide (≥150 countries)         → Path A (verified)
    the candidate's country is not on it           → expired (country_locked)
- otherwise the full text goes back through the normal path gate:
    now Path A/B/PK                                → upgraded
    dropped (country lock, fake remote, ...)       → expired
    still C                                        → kept, checked date noted

Never touches rows a human moved on (applied, interview, ...).
"""

from __future__ import annotations

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from agent.models.opportunity import OpportunityRecord
from agent.quality.path_gate import _authorized_in, path_gate
from agent.quality.screening import add_note
from agent.scoring.scores import score_opportunity
from job_scraper.engine.jd_fetch import Posting, fetch_posting
from job_scraper.engine.markets import country_code

_OPEN = {"", "new", "qualified", "needs_review"}
_PLACEHOLDER = ("Active job listing with public application", "text contains an explicit hiring")
_WORLDWIDE_WORDS = ("worldwide", "anywhere", "global", "earth")
WORLDWIDE_MIN = 150


def _state_path() -> Path:
    from agent.profile.workspace import workspace_dir

    return workspace_dir() / "tmp" / "recheck_state.json"


def _needs_check(r: OpportunityRecord) -> bool:
    desc = r.description or ""
    thin = len(desc) < 300 or any(p in desc for p in _PLACEHOLDER)
    return (r.path or "").upper() == "C" or thin


def judge_countries(allowed: list[str], home_isos: set[str]) -> str:
    """'open' (candidate may apply) | 'locked' | '' (no list)."""
    if not allowed:
        return ""
    low = " ".join(allowed).casefold()
    if len(allowed) >= WORLDWIDE_MIN or any(w in low for w in _WORLDWIDE_WORDS):
        return "open"
    isos = {country_code(a) or "" for a in allowed}
    if isos & home_isos:
        return "open"
    return "locked"


def _judge(row: OpportunityRecord, post: Posting, home_isos: set[str]) -> tuple[str, dict[str, Any], str]:
    """(action expire|update|noted, fields, reason)."""
    if post.expired:
        return "expire", {"Status": "expired", "Notes": f"[recheck closed: {post.error or 'gone'}]"}, "closed"

    rec: OpportunityRecord = copy.deepcopy(row)
    if post.description and len(post.description) > len(rec.description or "") - 50:
        rec.description = post.description[:6000]
    if post.date_posted and not rec.posted_date:
        rec.posted_date = post.date_posted
    if post.remote and (rec.remote_type or "") in ("", "unknown"):
        rec.remote_type = "remote"

    verdict = judge_countries(post.allowed_countries, home_isos)
    if verdict == "locked":
        from job_scraper.engine.sponsorship import classify_sponsorship

        sp = classify_sponsorship(rec.description or "", source_url=rec.source_url or "")
        if sp.classification == "verified_in_listing" or sp.relocation_support:
            verdict = ""  # the country list is where the job is; the JD offers a visa
    if verdict == "locked":
        n = len(post.allowed_countries)
        sample = ", ".join(post.allowed_countries[:4]) + ("…" if n > 4 else "")
        why = f"country_locked: page allows applicants from {n} countries ({sample}), not yours"
        return "expire", {"Status": "expired", "Notes": f"[recheck {why}]"}, "country_locked"
    if verdict == "open":
        rec.path = "A"
        rec.international_eligibility = "remote-international (verified on job page)"
        add_note(rec, f"recheck: page allows your country ({len(post.allowed_countries)} countries listed)")
        reason = "verified_open"
    else:
        rec.path = ""
        keep, why, path = path_gate(rec)
        if not keep:
            return "expire", {"Status": "expired", "Notes": f"[recheck {why[:150]}]"}, why.split(":")[0]
        rec.path = path or "C"
        reason = "upgraded" if rec.path in ("A", "B", "PK", "HOME") else "still_maybe"
        add_note(rec, f"recheck {datetime.now():%Y-%m-%d}: {reason} via {post.via}")

    score_opportunity(rec)
    fields: dict[str, Any] = {
        "Path": rec.path,
        "Remote Type": rec.remote_type,
        "International Eligibility": rec.international_eligibility,
        "Opportunity Score": rec.opportunity_score,
        "Grade": rec.grade,
        "Skill Score": rec.skill_score,
        "Notes": (rec.notes or "").replace(row.notes or "", "").strip(" |"),
    }
    if rec.description != row.description:
        fields["Description"] = rec.description
    if rec.posted_date != row.posted_date:
        fields["Posted Date"] = rec.posted_date
    cur_next = (row.next_action or "").strip()
    if not cur_next or "(fit " in cur_next or cur_next.startswith("contact_tier_"):
        fields["Next Action"] = rec.next_action
    return "update", fields, reason


def recheck_maybe(
    store: Any,
    *,
    per_cycle: int = 40,
    recheck_days: int = 7,
    workers: int = 6,
    apply: bool = True,
) -> dict[str, Any]:
    rows = store.load_all_opportunities()
    state_path = _state_path()
    try:
        state: dict[str, str] = dict(json.loads(state_path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        state = {}
    cutoff = (datetime.now() - timedelta(days=recheck_days)).isoformat()

    cands = [
        r
        for r in rows
        if (r.status or "").strip().lower() in _OPEN
        and (r.opportunity_type or "").lower() in ("job", "contract")
        and (r.source_url or "").startswith("http")
        and _needs_check(r)
        and state.get(r.id, "") < cutoff
    ]
    # Best-looking first: a verified upgrade there matters most
    cands.sort(key=lambda r: -(r.opportunity_score or 0))
    batch = cands[: max(0, per_cycle)]
    if not batch:
        return {"checked": 0, "pending": 0}

    home_isos = {country_code(a) or a.upper() for a in _authorized_in()}
    # At most 2 requests in flight per site, with a short gap: most rows share
    # one host (freehire), and a throttled site answers with errors.
    import threading
    import time
    from urllib.parse import urlparse

    host_locks: dict[str, threading.Semaphore] = {}
    guard = threading.Lock()

    def fetch(r: OpportunityRecord) -> Posting:
        host = urlparse(r.source_url).netloc.lower()
        with guard:
            sem = host_locks.setdefault(host, threading.Semaphore(2))
        with sem:
            p = fetch_posting(r.source_url)
            time.sleep(0.4)
            return p

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        posts = list(pool.map(fetch, batch))

    updates: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    examples: list[str] = []
    fail_reasons: dict[str, int] = {}
    now = datetime.now().isoformat(timespec="seconds")
    for row, post in zip(batch, posts):
        if not post.ok:
            counts["fetch_failed"] = counts.get("fetch_failed", 0) + 1
            why = (post.error or f"http {post.http_status}")[:60]
            fail_reasons[why] = fail_reasons.get(why, 0) + 1
            continue  # try again next cycle
        action, fields, reason = _judge(row, post, home_isos)
        counts[reason] = counts.get(reason, 0) + 1
        state[row.id] = now
        updates[row.id] = fields
        if len(examples) < 8:
            examples.append(f"{reason}: {(row.role_or_title or '')[:50]} @ {row.company}")

    written = 0
    if apply and updates:
        written = store.bulk_update_fields(updates, backup=False, history_summary="recheck maybe rows")
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state, indent=1), encoding="utf-8")
    return {
        "checked": len(batch),
        "pending": max(0, len(cands) - len(batch)),
        "results": counts,
        "rows_written": written,
        "fetch_fail_reasons": dict(sorted(fail_reasons.items(), key=lambda kv: -kv[1])[:5]),
        "examples": examples,
    }
