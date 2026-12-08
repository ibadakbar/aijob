#!/usr/bin/env python3
"""Profile-driven JobSpy search (Indeed / LinkedIn / …) — any profession.

Mirrors how public scrapers (speedyapply/JobSpy, sankeer28/Job-API) work:
pass a ``search_term`` + sites + remote/country — not hardcoded React queries.

Usage:
  python tools/jobspy_search.py --query "CFO OR Finance Manager" --sites indeed,linkedin \\
      --remote --out logs/jobspy_hits.json --limit 40
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Universal JobSpy search (title-driven)")
    parser.add_argument(
        "--query",
        action="append",
        dest="queries",
        required=True,
        help="Search term (repeatable). From Looking-for / titles.",
    )
    parser.add_argument(
        "--sites",
        default="indeed,linkedin",
        help="Comma list: indeed,linkedin,glassdoor,zip_recruiter,…",
    )
    parser.add_argument("--location", default="Remote")
    parser.add_argument("--remote", action="store_true", default=True)
    parser.add_argument("--no-remote", action="store_false", dest="remote")
    parser.add_argument("--hours-old", type=int, default=336)
    parser.add_argument("--results-wanted", type=int, default=20)
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument(
        "--countries",
        default="USA,UK,Canada,Germany,UAE,Australia",
        help="Indeed country hosts to sweep (comma list)",
    )
    parser.add_argument(
        "--country-indeed",
        default="USA",
        help="Indeed country for the multi-site pass (home-country search sets this)",
    )
    parser.add_argument(
        "--pakistan",
        action="store_true",
        default=True,
        help="Also search Indeed Pakistan with the same queries (default on)",
    )
    parser.add_argument("--no-pakistan", action="store_false", dest="pakistan")
    parser.add_argument(
        "--role-filter",
        action="store_true",
        default=False,
        help="Drop non-software titles (default OFF — universal professions)",
    )
    parser.add_argument("--out", type=Path, help="Write full payload JSON")
    parser.add_argument(
        "--scrape-hits",
        type=Path,
        help="Write scrape-hit list JSON (agent ingest format)",
    )
    parser.add_argument("--format", choices=("json", "summary"), default="json")
    args = parser.parse_args(argv)

    from job_scraper.engine.sources.jobspy_boards import JobSpyBoardsSource

    sites = [s.strip() for s in args.sites.split(",") if s.strip()]
    countries = [c.strip() for c in args.countries.split(",") if c.strip() and c.strip().lower() != "none"]
    queries = [q.strip() for q in (args.queries or []) if q and q.strip()]
    if not queries:
        print(json.dumps({"error": "no queries", "code": "NO_QUERY"}), file=sys.stderr)
        return 2

    src = JobSpyBoardsSource()
    result = src.fetch(
        sites=sites,
        queries=queries,
        location=args.location,
        is_remote=bool(args.remote),
        country_indeed=args.country_indeed,
        hours_old=int(args.hours_old),
        results_wanted=int(args.results_wanted),
        role_filter=bool(args.role_filter),
        max_jobs=int(args.limit),
        worldwide_countries=countries,
        pakistan=bool(args.pakistan),
        profile_mode=True,
    )

    hits = [j.to_scrape_hit() for j in result.jobs[: args.limit]]
    # Ensure url key for agent ingest
    for h in hits:
        h.setdefault("url", h.get("job_url") or h.get("link") or "")
        h.setdefault("source", "jobspy")
        h.setdefault("approach", "jobspy_profile")

    payload = {
        "ok": True,
        "count": len(hits),
        "errors": result.errors,
        "meta": result.meta,
        "queries": queries,
        "sites": sites,
        "scrape_hits": hits,
    }

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.scrape_hits:
        args.scrape_hits.parent.mkdir(parents=True, exist_ok=True)
        args.scrape_hits.write_text(json.dumps(hits, indent=2, ensure_ascii=False), encoding="utf-8")

    if args.format == "summary":
        print(
            f"JobSpy profile search: {len(hits)} hits "
            f"(queries={len(queries)} sites={sites} errors={len(result.errors)})"
        )
        for err in result.errors[:5]:
            print(f"  ! {err}", file=sys.stderr)
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))

    return 0 if not (result.meta or {}).get("installed") is False else 3


if __name__ == "__main__":
    raise SystemExit(main())
