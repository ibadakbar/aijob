#!/usr/bin/env python3
"""Google-dork job listing search from Looking-for / titles.

Backends (auto): Google CSE → SerpAPI → ddgs (Bing/DDG).
Env: SERPAPI_KEY (optional, monthly budget SERPAPI_MONTHLY_LIMIT) | DDGS_BACKEND=bing

Usage:
  python tools/google_dork_search.py --query "CFO OR Finance Manager" --limit 20
  python tools/google_dork_search.py --from-profile --scrape-hits logs/dork_hits.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_dotenv() -> None:
    env_path = ROOT / ".env"
    if not env_path.is_file():
        return
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except OSError:
        pass


import os  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()
    parser = argparse.ArgumentParser(description="Google-dork listing search")
    parser.add_argument("--query", action="append", dest="queries", help="Role query (repeatable)")
    parser.add_argument("--title", action="append", dest="titles", help="Target title (repeatable)")
    parser.add_argument("--market", action="append", dest="markets", help="Market/geo (repeatable)")
    parser.add_argument("--from-profile", action="store_true", help="Build dorks from active workspace profile")
    parser.add_argument("--dork", action="append", dest="dorks", help="Raw dork string (repeatable)")
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--per-dork", type=int, default=8)
    parser.add_argument("--max-dorks", type=int, default=6)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--scrape-hits", type=Path)
    parser.add_argument("--format", choices=("json", "summary"), default="json")
    args = parser.parse_args(argv)

    from agent.discovery.jobs.google_dorks import (
        build_dorks,
        build_dorks_from_profile,
        run_google_dork_search,
    )

    dorks = list(args.dorks or [])
    profile = None
    if args.from_profile:
        from agent.profile.loader import get_active_profile

        profile = get_active_profile(refresh=True)
        dorks = build_dorks_from_profile(profile)
    elif not dorks:
        looking = " OR ".join(args.queries or []) if args.queries else ""
        dorks = build_dorks(
            looking_for=looking,
            titles=list(args.titles or []),
            markets=list(args.markets or []),
        )

    result = run_google_dork_search(
        dorks=dorks,
        profile=profile,
        limit=int(args.limit),
        per_dork=int(args.per_dork),
        max_dorks=int(args.max_dorks),
    )
    hits = result.get("hits") or []

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.scrape_hits:
        args.scrape_hits.parent.mkdir(parents=True, exist_ok=True)
        args.scrape_hits.write_text(json.dumps(hits, indent=2, ensure_ascii=False), encoding="utf-8")

    if args.format == "summary":
        print(
            f"Google dorks: {len(hits)} hits · backends={result.get('backends')} · "
            f"dorks={len(result.get('dorks') or [])}"
        )
        for d in (result.get("dorks") or [])[:4]:
            print(f"  dork: {d[:100]}")
        for h in hits[:5]:
            print(f"  - {h.get('title')} | {h.get('company')} | {str(h.get('url'))[:70]}")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))

    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
