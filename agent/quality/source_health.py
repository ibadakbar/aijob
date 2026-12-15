"""Source health: one red / amber / green verdict per source.

Two inputs:
- every scrape run (``record_run``, called from ``activity_log.scrape_done``): hits,
  errors, and how many runs in a row came back empty or failed. Kept in the workspace
  at ``tmp/source_runs.json``.
- the quality-gate yield (``source_yield.json``): listings seen vs kept.

A source that keeps failing (e.g. Reddit answering 403) or keeps returning nothing
used to fail silently; this makes it visible on the dashboard.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from agent.quality.source_yield import family

_LOCK = threading.Lock()

FAIL_RED_RUNS = 2        # failed this many runs in a row -> red
EMPTY_AMBER_RUNS = 3     # returned 0 results this many runs in a row -> amber
ZERO_KEEP_MIN_SEEN = 100  # sent this many listings and none passed the filters -> amber

RED, AMBER, GREEN = "🔴 Failing", "🟠 Finding nothing", "🟢 OK"


def _path() -> Path:
    from agent.profile.workspace import workspace_dir

    return workspace_dir() / "tmp" / "source_runs.json"


def _load(p: Path) -> dict[str, Any]:
    try:
        return dict(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def record_run(source: str, *, hits: int = 0, error: str = "") -> None:
    """Remember one run of a source. Never raises (logging must not break a hunt)."""
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("UJFA_HEALTH_IN_TESTS"):
        return
    try:
        # "public_boards:reddit_forhire" -> "reddit_forhire": one row per client source
        fam = family(source.split(":", 1)[1] if source.startswith("public_boards:") else source)
        p = _path()
        with _LOCK:
            data = _load(p)
            row = data.setdefault(fam, {"runs": 0, "fail_streak": 0, "empty_streak": 0})
            row["runs"] = int(row.get("runs") or 0) + 1
            row["last_run"] = datetime.now().isoformat(timespec="seconds")
            if error:
                row["fail_streak"] = int(row.get("fail_streak") or 0) + 1
                row["last_error"] = str(error)[:300]
                row["last_error_at"] = row["last_run"]
            else:
                row["fail_streak"] = 0
                row["last_hits"] = int(hits)
                if hits:
                    row["empty_streak"] = 0
                    row["last_ok"] = row["last_run"]
                else:
                    row["empty_streak"] = int(row.get("empty_streak") or 0) + 1
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data, indent=1), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def verdict(run: dict[str, Any], gate: dict[str, Any]) -> tuple[str, str]:
    """(status, why) for one source."""
    fails = int(run.get("fail_streak") or 0)
    empty = int(run.get("empty_streak") or 0)
    seen = int(gate.get("seen") or 0)
    kept = int(gate.get("kept") or 0)
    if fails >= FAIL_RED_RUNS:
        return RED, f"failed {fails} runs in a row: {run.get('last_error', '')[:160]}"
    if empty >= EMPTY_AMBER_RUNS:
        return AMBER, f"returned 0 results {empty} runs in a row"
    if seen >= ZERO_KEEP_MIN_SEEN and kept == 0:
        top = sorted((gate.get("dropped") or {}).items(), key=lambda kv: -kv[1])[:2]
        why = ", ".join(f"{k} {v}" for k, v in top)
        return AMBER, f"sent {seen} listings, 0 passed your filters ({why})"
    if fails:
        return GREEN, f"last run failed: {run.get('last_error', '')[:120]}"
    return GREEN, ""


def health_report() -> list[dict[str, Any]]:
    """One row per source, worst first."""
    from agent.quality.source_yield import _load as load_yield
    from agent.quality.source_yield import _path as yield_path

    runs = _load(_path())
    gate = load_yield(yield_path())
    out: list[dict[str, Any]] = []
    for fam in sorted(set(runs) | set(gate)):
        r = runs.get(fam) or {}
        g = gate.get(fam) or {}
        status, why = verdict(r, g)
        out.append(
            {
                "Status": status,
                "Source": fam,
                "Why": why,
                "Last run": str(r.get("last_run") or g.get("last_run") or "")[:16].replace("T", " "),
                "Last results": r.get("last_hits", ""),
                "Seen → kept": f"{int(g.get('seen') or 0)} → {int(g.get('kept') or 0)}" if g else "",
                "Last error": str(r.get("last_error") or "")[:160],
            }
        )
    order = {RED: 0, AMBER: 1, GREEN: 2}
    out.sort(key=lambda d: (order.get(d["Status"], 3), d["Source"]))
    return out


def problem_count() -> tuple[int, int]:
    """(red, amber) counts, for a dashboard banner."""
    rows = health_report()
    return (
        sum(1 for r in rows if r["Status"] == RED),
        sum(1 for r in rows if r["Status"] == AMBER),
    )
