"""Per-source yield: which sources earn their run time.

Two halves:

- ``record_gate_run`` (called by the quality gate): per source, how many
  listings came in, how many were kept and why the rest were dropped.
  Cumulative counts live in the workspace (``tmp/source_yield.json``).
- ``source_yield_report`` joins that with the workbook: rows still open, rows
  later expired (rescreen / recheck / closed), Strong apply + Apply rows,
  rows with a contact, rows you acted on, and the newest find.

Source names are grouped by family ("freehire:visa_sponsor_react" → "freehire").
"""

from __future__ import annotations

import json
import threading
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

_LOCK = threading.Lock()
_ACTED = {"applied", "interview", "interviewing", "offer", "hired", "drafted", "contacted", "replied", "call", "won"}
_OPEN = {"", "new", "qualified", "needs_review"}


def family(source_name: str) -> str:
    s = (source_name or "unknown").strip().lower()
    for sep in (":", "/"):
        s = s.split(sep)[0]
    if s.startswith("visa-"):
        s = s[5:]
    if s.startswith("registry-"):
        return "registry"
    return s or "unknown"


def _path() -> Path:
    from agent.profile.workspace import workspace_dir

    return workspace_dir() / "tmp" / "source_yield.json"


def _load(p: Path) -> dict[str, Any]:
    try:
        return dict(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def record_gate_run(records: list[Any], result: Any) -> None:
    import os

    if os.environ.get("PYTEST_CURRENT_TEST"):
        return  # test fixtures are not traffic
    by_url: dict[str, str] = {}
    seen: Counter[str] = Counter()
    for r in records:
        if (r.source_name or "") == "coverage_check":
            return  # a probe, not traffic
        fam = family(r.source_name)
        seen[fam] += 1
        if r.source_url:
            by_url[r.source_url] = fam
    kept: Counter[str] = Counter(family(r.source_name) for r in result.kept)
    drops: dict[str, Counter[str]] = defaultdict(Counter)
    for d in result.dropped:
        fam = by_url.get(str(d.get("url") or ""), "unknown")
        reason = str(d.get("reason") or "other").split(":")[0][:40]
        drops[fam][reason] += 1

    p = _path()
    with _LOCK:
        data = _load(p)
        for fam, n in seen.items():
            row = data.setdefault(fam, {"seen": 0, "kept": 0, "dropped": {}})
            row["seen"] += n
            row["kept"] += kept.get(fam, 0)
            dd = Counter(row.get("dropped") or {})
            dd.update(drops.get(fam, {}))
            row["dropped"] = dict(dd.most_common(12))
            row["last_run"] = datetime.now().isoformat(timespec="seconds")
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data, indent=1), encoding="utf-8")
        except OSError:
            pass


def source_yield_report(store: Any) -> list[dict[str, Any]]:
    gate = _load(_path())
    rows = store.load_all_opportunities()
    agg: dict[str, Counter[str]] = defaultdict(Counter)
    newest: dict[str, str] = {}
    for r in rows:
        if (r.opportunity_type or "").lower() not in ("job", "contract"):
            continue
        fam = family(r.source_name)
        c = agg[fam]
        st = (r.status or "").strip().lower()
        c["in_workbook"] += 1
        if st in _OPEN:
            c["open"] += 1
            if r.grade in ("A", "B"):
                c["apply_or_better"] += 1
            if r.contact_email or r.linkedin_url:
                c["with_contact"] += 1
        elif st == "expired":
            c["expired_later"] += 1
        if st in _ACTED:
            c["acted_on"] += 1
        d = str(r.discovered_date or "")[:10]
        if d > newest.get(fam, ""):
            newest[fam] = d

    out: list[dict[str, Any]] = []
    for fam in sorted(set(agg) | set(gate)):
        c = agg.get(fam, Counter())
        g = gate.get(fam) or {}
        seen = int(g.get("seen") or 0)
        kept = int(g.get("kept") or 0)
        top_drop = sorted((g.get("dropped") or {}).items(), key=lambda kv: -kv[1])[:3]
        out.append(
            {
                "source": fam,
                "gate_seen": seen,
                "gate_kept": kept,
                "gate_keep_rate": round(kept / seen, 2) if seen else None,
                "top_drop_reasons": ", ".join(f"{k} {v}" for k, v in top_drop),
                "in_workbook": c["in_workbook"],
                "open": c["open"],
                "apply_or_better": c["apply_or_better"],
                "expired_later": c["expired_later"],
                "with_contact": c["with_contact"],
                "acted_on": c["acted_on"],
                "newest_find": newest.get(fam, ""),
                "last_gate_run": str(g.get("last_run") or "")[:16],
            }
        )
    out.sort(key=lambda d: (-d["apply_or_better"], -d["open"], d["source"]))
    return out
