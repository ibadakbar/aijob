"""Daily summary + "today's best 10" (read-only, free, nothing is ever sent).

Reads data/opportunities.xlsx and writes data/today_best.md:
  - how many new jobs / clients / emails were found in the last 24 hours
  - the 10 best client/founder/recruiter leads (contact first, then fit and freshness)
  - the 10 best jobs
  - a short editable first message per lead (draft only, never sent)

Usage:  python tools/daily_best.py [--hours 24] [--top 10] [--out data/today_best.md]
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.models.opportunity import OpportunityRecord  # noqa: E402
from agent.storage.excel_store import ExcelStore  # noqa: E402

_CLIENT_TYPES = {"client", "contract", "founder", "recruiter", "agency"}
_DONE_STATUS = {"applied", "contacted", "rejected", "disqualified", "closed", "expired", "withdrawn"}
_INTENT_POINTS = {"EXPLICIT_DEMAND": 30, "STRONG_SIGNAL": 15, "POTENTIAL_FIT": 5}


def _parse_ts(value: str) -> datetime | None:
    s = (value or "").strip()
    for fmt in ("%Y-%m-%d %I:%M:%S %p", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:22] if "%p" in fmt else s[:19], fmt)
        except ValueError:
            continue
    return None


def contact_points(r: OpportunityRecord) -> int:
    pts = 0
    if r.contact_email:
        pts += 40
        if r.contact_name:
            pts += 10  # a named person beats a shared inbox
    if r.contact_phone or r.contact_whatsapp:
        pts += 20
    if r.linkedin_url:
        pts += 15
    return pts


def rank_key(r: OpportunityRecord, now: datetime) -> float:
    score = float(r.opportunity_score or 0) + contact_points(r)
    score += _INTENT_POINTS.get((r.intent_classification or "").upper(), 0)
    posted = _parse_ts(r.posted_date) or _parse_ts(r.discovered_date)
    if posted:
        age = max(0, (now - posted).days)
        score += max(0, 20 - age * 2)  # fresher is better
    return score


def draft_message(r: OpportunityRecord) -> str:
    who = (r.contact_name or "").split(" ")[0] or "there"
    what = r.role_or_title or "your project"
    return (
        f"Hi {who}, I saw \"{what[:90]}\" and I build React / Next.js / TypeScript products. "
        "Happy to share relevant work and give a quick estimate. Is it still open?"
    )


def build_report(rows: list[OpportunityRecord], *, hours: int = 24, top: int = 10, now: datetime | None = None) -> str:
    now = now or datetime.now()
    since = now - timedelta(hours=hours)
    recent = [r for r in rows if (_parse_ts(r.discovered_date) or datetime.min) >= since]
    open_rows = [r for r in rows if (r.status or "").lower() not in _DONE_STATUS]
    clients = sorted(
        (r for r in open_rows if (r.opportunity_type or "").lower() in _CLIENT_TYPES),
        key=lambda r: rank_key(r, now),
        reverse=True,
    )[:top]
    jobs = sorted(
        (r for r in open_rows if (r.opportunity_type or "").lower() == "job"),
        key=lambda r: rank_key(r, now),
        reverse=True,
    )[:top]

    lines = [f"# Today's best ({now:%Y-%m-%d %H:%M})", ""]
    lines.append(f"Last {hours}h: **{len(recent)}** new rows "
                 f"({sum(1 for r in recent if (r.opportunity_type or '').lower() == 'job')} jobs, "
                 f"{sum(1 for r in recent if (r.opportunity_type or '').lower() in _CLIENT_TYPES)} clients/founders/recruiters/agencies), "
                 f"**{sum(1 for r in recent if r.contact_email)}** with an email.")
    total_email = sum(1 for r in rows if r.contact_email)
    lines.append(f"Whole workbook: {len(rows)} rows, {total_email} with an email "
                 f"({(100 * total_email // len(rows)) if rows else 0}%).")
    lines += ["", f"## Best {len(clients)} clients / founders / recruiters", ""]
    for i, r in enumerate(clients, 1):
        contact = r.contact_email or r.contact_whatsapp or r.contact_phone or r.linkedin_url or r.source_url
        lines.append(f"{i}. **{r.company}** - {r.role_or_title[:80]} ({r.opportunity_type}, {r.country or 'n/a'})")
        lines.append(f"   - Contact: {contact}" + (f" ({r.contact_name})" if r.contact_name else ""))
        lines.append(f"   - Link: {r.source_url}")
        lines.append(f"   - Draft (edit, never auto-sent): {draft_message(r)}")
    lines += ["", f"## Best {len(jobs)} jobs", ""]
    for i, r in enumerate(jobs, 1):
        lines.append(f"{i}. **{r.company}** - {r.role_or_title[:80]} ({r.country or 'n/a'}, {r.remote_type or 'n/a'}, grade {r.grade or '-'})")
        lines.append(f"   - Apply: {r.source_url}" + (f" | Contact: {r.contact_email}" if r.contact_email else ""))
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--out", default=str(ROOT / "data" / "today_best.md"))
    args = ap.parse_args(argv)
    rows = ExcelStore().load_all_opportunities()
    report = build_report(rows, hours=args.hours, top=args.top)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    sys.stdout.buffer.write(report.encode("utf-8", errors="replace"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
