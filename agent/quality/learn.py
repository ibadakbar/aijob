"""Learning loop: see whether the filters and scores are right, and adjust.

Ported ideas from career-ops (MIT): ``calibrate`` (does the score predict what
you act on?), ``coverage-check`` (why was a given job missed or dropped?),
``discover-companies`` (grow the curated board list from employers that have
already produced good rows), ``follow-ups`` (applications waiting too long)
and ``title-suggestions`` (titles the filter keeps rejecting that may deserve
a place in the profile).

Everything here reads data and prints a report. The only writer is
``discover_companies(write=True)``, which appends boards to boards.json.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from agent.models.opportunity import OpportunityRecord

_POSITIVE = {"applied", "interview", "interviewing", "offer", "hired", "drafted", "contacted", "replied", "call", "won"}
_NEGATIVE = {"skipped", "rejected", "not_interested", "ignored", "archived"}


def _band(rec: OpportunityRecord) -> str:
    nxt = (rec.next_action or "").split(" (")[0].strip()
    if nxt in ("Strong apply", "Apply", "Maybe", "Skip"):
        return nxt
    return {"A": "Strong apply", "B": "Apply", "C": "Maybe", "Low": "Skip"}.get(rec.grade or "", "unscored")


# --------------------------------------------------------------------------
# calibrate
# --------------------------------------------------------------------------


def calibrate(store: Any) -> dict[str, Any]:
    """Per band: how many rows, how many you acted on, how many you threw out.

    A healthy score has a falling 'acted on' rate from Strong apply down to
    Skip. If Maybe rows get acted on as often as Strong apply rows, the
    weights are wrong.
    """
    rows = [r for r in store.load_all_opportunities() if (r.opportunity_type or "").lower() in ("job", "contract")]
    table: dict[str, Counter[str]] = defaultdict(Counter)
    for r in rows:
        st = (r.status or "new").strip().lower()
        b = _band(r)
        table[b]["total"] += 1
        if st in _POSITIVE:
            table[b]["acted_on"] += 1
        elif st in _NEGATIVE:
            table[b]["thrown_out"] += 1
        elif st == "expired":
            table[b]["expired"] += 1
        else:
            table[b]["open"] += 1
    order = ["Strong apply", "Apply", "Maybe", "Skip", "unscored"]
    out: dict[str, Any] = {}
    for b in order:
        c = table.get(b)
        if not c:
            continue
        decided = c["acted_on"] + c["thrown_out"]
        out[b] = {
            **dict(c),
            "acted_on_rate": round(c["acted_on"] / decided, 2) if decided else None,
        }
    rates = [out[b]["acted_on_rate"] for b in order[:4] if b in out and out[b]["acted_on_rate"] is not None]
    verdict = "not enough decisions yet (act on or skip at least ~20 rows)"
    if len(rates) >= 2:
        verdict = (
            "score ranks well (acted-on rate falls band by band)"
            if all(a >= b for a, b in zip(rates, rates[1:]))
            else "score order and your choices disagree: review weights in agent/scoring/fit.py"
        )
    return {"bands": out, "verdict": verdict, "rows": len(rows)}


# --------------------------------------------------------------------------
# coverage-check
# --------------------------------------------------------------------------


def coverage_check(
    store: Any,
    *,
    title: str,
    company: str = "Example Co",
    url: str = "",
    location: str = "",
    description: str = "",
    remote_type: str = "",
) -> dict[str, Any]:
    """Run one listing through today's gates without saving it, and say why."""
    from agent.quality.pipeline import apply_quality_gates, _Screen

    rec = OpportunityRecord(
        id="coverage-check",
        opportunity_type="job",
        company=company,
        role_or_title=title,
        description=description,
        location=location,
        remote_type=remote_type,
        source_url=url or "https://example.invalid/coverage-check",
        source_name="coverage_check",
        posted_date=datetime.now().strftime("%Y-%m-%d"),
    )
    existing = store.load_all_opportunities()
    in_store = [
        {"id": r.id, "status": r.status, "grade": r.grade}
        for r in existing
        if url and (r.source_url or "").rstrip("/") == url.rstrip("/")
    ]
    orig_save = _Screen.save_audit
    _Screen.save_audit = lambda self: None  # type: ignore[method-assign]  # a probe is not traffic
    try:
        gated = apply_quality_gates([rec], existing_rows=[], kill_days=14, enforce_path=True)
    finally:
        _Screen.save_audit = orig_save  # type: ignore[method-assign]
    if gated.kept:
        k = gated.kept[0]
        verdict: dict[str, Any] = {
            "kept": True,
            "path": k.path,
            "country": k.country,
            "remote_type": k.remote_type,
            "grade": k.grade,
            "next_action": k.next_action,
            "notes": k.notes,
        }
    else:
        verdict = {"kept": False, "reason": (gated.dropped[0] if gated.dropped else {}).get("reason", "unknown")}
    return {"already_in_store": in_store, "verdict": verdict}


# --------------------------------------------------------------------------
# discover-companies
# --------------------------------------------------------------------------


def _norm_company(name: str) -> str:
    s = (name or "").lower()
    s = re.sub(r"\b(gmbh|inc|ltd|llc|limited|ag|bv|b\.v\.|sa|s\.a\.|plc|corp|co|oy|ab|as|aps|se)\b\.?", " ", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def discover_companies(store: Any, *, write: bool = False, min_grade: str = "B") -> dict[str, Any]:
    """Employers with good rows → their ATS board from the registry → boards.json.

    Curated boards are read every cycle; registry boards only once per
    rotation. Promoting employers that already produced Strong apply / Apply
    rows means their next posting is seen within a cycle.
    """
    from job_scraper.engine.pipeline import BOARDS_PATH, load_boards
    from job_scraper.engine.registry import load_registry

    good = {"A"} if min_grade == "A" else {"A", "B"}
    rows = store.load_all_opportunities()
    wanted: dict[str, str] = {}
    for r in rows:
        st = (r.status or "").lower()
        if (r.grade in good or st in _POSITIVE) and r.company:
            wanted.setdefault(_norm_company(r.company), r.company)

    curated = load_boards()
    curated_keys = {f"{ats}:{(b.get('token') or '').lower()}" for ats, lst in curated.items() for b in lst}
    by_name: dict[str, list[Any]] = defaultdict(list)
    for b in load_registry():
        by_name[_norm_company(b.company)].append(b)

    found: list[dict[str, str]] = []
    unmatched: list[str] = []
    for key, name in sorted(wanted.items()):
        boards = [b for b in by_name.get(key, []) if b.key not in curated_keys]
        if not boards:
            if not any(f":{key}" in k for k in curated_keys):
                unmatched.append(name)
            continue
        for b in boards:
            found.append({"ats": b.ats, "token": b.token, "company": name})

    written = 0
    if write and found:
        data = json.loads(Path(BOARDS_PATH).read_text(encoding="utf-8"))
        for f in found:
            data.setdefault(f["ats"], []).append(
                {"token": f["token"], "company": f["company"], "notes": "learn: employer produced A/B rows"}
            )
            written += 1
        Path(BOARDS_PATH).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {
        "good_employers": len(wanted),
        "new_boards": found,
        "written": written,
        "no_known_board": unmatched[:60],
        "hint": "probe unmatched names with: python tools/discover_company_ats.py \"<name>\" --write",
    }


# --------------------------------------------------------------------------
# follow-ups
# --------------------------------------------------------------------------


def _status_dates(store: Any) -> dict[str, datetime]:
    """Opportunity id → when it was last set to 'applied' (Discovery History)."""
    from openpyxl import load_workbook

    out: dict[str, datetime] = {}
    try:
        wb = load_workbook(store.path, read_only=True)
    except Exception:  # noqa: BLE001
        return out
    try:
        if "Discovery History" not in wb.sheetnames:
            return out
        ws = wb["Discovery History"]
        it = ws.iter_rows(values_only=True)
        headers = [str(h or "") for h in next(it, [])]
        try:
            ts_i, id_i, ch_i = (headers.index(h) for h in ("Timestamp", "Opportunity ID", "Change Type"))
        except ValueError:
            return out
        for row in it:
            if str(row[ch_i] or "").strip().lower() != "applied":
                continue
            ts = row[ts_i]
            if isinstance(ts, str):
                try:
                    ts = datetime.fromisoformat(ts.replace("Z", ""))
                except ValueError:
                    continue
            if isinstance(ts, datetime):
                out[str(row[id_i])] = ts.replace(tzinfo=None)
    finally:
        wb.close()
    return out


def follow_ups(store: Any, *, first_after_days: int = 7, second_after_days: int = 14) -> dict[str, Any]:
    """Applications with no reply after 7 days (first nudge) and 14 days (last nudge)."""
    applied_at = _status_dates(store)
    now = datetime.now()
    due: list[dict[str, Any]] = []
    for r in store.load_all_opportunities():
        if (r.status or "").lower() != "applied":
            continue
        when = applied_at.get(r.id)
        if not when:
            continue
        days = (now - when).days
        if days < first_after_days:
            continue
        stage = "last follow-up, then move on" if days >= second_after_days else "first follow-up"
        due.append(
            {
                "company": r.company,
                "title": r.role_or_title,
                "days_since_applied": days,
                "action": stage,
                "contact": r.contact_email or r.linkedin_url or "",
                "url": r.source_url,
            }
        )
    due.sort(key=lambda d: -d["days_since_applied"])
    return {"due": due, "count": len(due)}


# --------------------------------------------------------------------------
# title-suggestions
# --------------------------------------------------------------------------

_STOP = {
    "senior", "sr", "junior", "jr", "lead", "staff", "principal", "mid", "level", "remote", "hybrid",
    "m/f/d", "f/m/d", "m/w/d", "w/m/d", "all", "genders", "the", "and", "of", "for", "with", "in", "-", "&",
    "i", "ii", "iii", "iv", "engineer", "developer", "(m/f/d)", "(f/m/d)", "(m/w/d)", "(all",
}


def title_suggestions(*, top: int = 25) -> dict[str, Any]:
    """Words and pairs that keep showing up in titles nothing in the profile matched.

    Read it as: "these rejected titles share 'platform engineer' 40 times;
    add it to target_titles if that is a role you want."
    """
    from agent.quality.screening import audit_path

    p = audit_path()
    if not p.is_file():
        return {"ok": False, "error": "no filter audit yet: run a jobs cycle first"}
    data = json.loads(p.read_text(encoding="utf-8"))
    titles: dict[str, int] = data.get("unmatched_titles") or {}
    words: Counter[str] = Counter()
    pairs: Counter[str] = Counter()
    for t, n in titles.items():
        toks = [w.strip("(),|/:") for w in t.split()]
        toks = [w for w in toks if w and w not in _STOP and not w.isdigit()]
        for w in set(toks):
            words[w] += n
        for a, b in set(zip(toks, toks[1:])):
            pairs[f"{a} {b}"] += n
    return {
        "unmatched_titles_seen": sum(titles.values()),
        "top_pairs": pairs.most_common(top),
        "top_words": words.most_common(top),
        "sample": list(titles)[:15],
    }


# --------------------------------------------------------------------------
# registry stats (for the dashboard / CLI)
# --------------------------------------------------------------------------


def registry_status() -> dict[str, Any]:
    from agent.profile.workspace import workspace_dir
    from job_scraper.engine.registry import load_registry

    p = workspace_dir() / "tmp" / "registry_state.json"
    total = len(load_registry())
    try:
        state = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    mem = state.get("boards") or {}
    kinds = Counter(v.get("s") for v in mem.values())
    cursor = int(state.get("cursor") or 0)
    return {
        "boards_total": total,
        "boards_seen": len(mem),
        "by_result": dict(kinds),
        "cursor": cursor,
        "rotation_done_pct": round(100 * len(mem) / total, 1) if total else 0,
        "last_run": state.get("last_run"),
    }

