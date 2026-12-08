#!/usr/bin/env python3
"""Run AI listing assist once (needs OPENAI_API_KEY or ANTHROPIC_API_KEY)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--format", choices=("json", "summary"), default="summary")
    args = parser.parse_args()

    from agent.discovery.jobs.ai_listings import ai_enabled, run_ai_listing_assist
    from agent.profile.loader import get_active_profile

    if not ai_enabled():
        print(
            "AI listings disabled — set OPENAI_API_KEY or ANTHROPIC_API_KEY in .env",
            file=sys.stderr,
        )
        return 2

    res = run_ai_listing_assist(get_active_profile(refresh=True), limit=args.limit)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.format == "summary":
        print(f"AI listings: {res.get('count', 0)} hits · queries={len(res.get('queries') or [])}")
        for q in (res.get("queries") or [])[:5]:
            print(f"  q: {q}")
        for h in (res.get("hits") or [])[:8]:
            print(f"  - {h.get('title')} | {h.get('company')} | {str(h.get('url'))[:70]}")
    else:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
