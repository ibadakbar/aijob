#!/usr/bin/env python3
"""Refresh the vendored employer registry from a career-ops checkout.

The registry (employer -> ATS -> board pointers, no job postings) is by the
career-ops contributors, CC BY 4.0: https://github.com/career-ops-hq/career-ops

Usage:
    python tools/vendor_employer_registry.py --from <path to career-ops checkout>
    python tools/vendor_employer_registry.py --clone      # shallow, sparse git clone (GET only)
    add --dry-run to print counts without writing

Writes job_scraper/data/employers/<ats>.ndjson with two fields per row:
``t`` (the token the adapter expects) and ``c`` (the employer name), plus the
licence file. Only ATS this repo has adapters for are kept.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "job_scraper" / "data" / "employers"
REPO_URL = "https://github.com/career-ops-hq/career-ops.git"

# ATS -> how the adapter wants the token
SUPPORTED = (
    "greenhouse",
    "ashby",
    "lever",
    "workable",
    "smartrecruiters",
    "personio",
    "recruitee",
    "teamtailor",
    "pinpoint",
    "homerun",
)
_HOST_TOKEN = {"personio": ("jobs.personio.de", "jobs.personio.com"), "teamtailor": ("teamtailor.com",)}


def token_for(row: dict) -> str:
    """The adapter token for one registry row, or '' when the row cannot be read."""
    ats = row.get("ats") or ""
    board = str(row.get("board") or "").strip()
    if ats in _HOST_TOKEN:
        host = (urlparse(str(row.get("careers_url") or "")).hostname or "").lower()
        return host if host.endswith(_HOST_TOKEN[ats]) else ""
    if not board or "/" in board or " " in board:
        return ""
    if ats == "lever" and row.get("region") == "eu":
        return f"eu:{board}"  # read through api.eu.lever.co
    # Greenhouse EU boards answer on the main boards-api host, so no prefix
    return board


def convert(boards_dir: Path) -> dict[str, list[dict[str, str]]]:
    out: dict[str, list[dict[str, str]]] = {}
    for ats in SUPPORTED:
        rows: dict[str, dict[str, str]] = {}
        for f in sorted((boards_dir / ats).glob("*.ndjson")):
            for line in f.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("ats") != ats:
                    continue
                tok = token_for(row)
                if tok and tok.lower() not in rows:
                    rows[tok.lower()] = {"t": tok, "c": str(row.get("name") or tok).strip()}
        out[ats] = sorted(rows.values(), key=lambda r: r["t"].lower())
    return out


def _clone(dest: Path) -> Path:
    subprocess.run(
        ["git", "clone", "--depth", "1", "--filter=blob:none", "--sparse", "-q", REPO_URL, str(dest)],
        check=True,
    )
    subprocess.run(["git", "-C", str(dest), "sparse-checkout", "set", "employers"], check=True)
    return dest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--from", dest="src", type=Path, help="path to a career-ops checkout")
    src.add_argument("--clone", action="store_true", help="shallow sparse clone of career-ops")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    tmp = None
    try:
        if args.clone:
            tmp = Path(tempfile.mkdtemp(prefix="career-ops-"))
            repo = _clone(tmp / "repo")
        else:
            repo = args.src
        boards_dir = repo / "employers" / "boards"
        if not boards_dir.is_dir():
            print(f"no employers/boards in {repo}", file=sys.stderr)
            return 2
        data = convert(boards_dir)
        total = 0
        for ats, rows in data.items():
            old = OUT_DIR / f"{ats}.ndjson"
            before = len(old.read_text(encoding="utf-8").splitlines()) if old.is_file() else 0
            print(f"{ats:16} {before:6} -> {len(rows):6}")
            total += len(rows)
        print(f"{'total':16} {total:6}")
        if args.dry_run:
            return 0
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        for ats, rows in data.items():
            if not rows:
                continue  # never wipe a list because one upstream folder was missing
            body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
            (OUT_DIR / f"{ats}.ndjson").write_text(body, encoding="utf-8")
        lic = repo / "employers" / "LICENSE"
        if lic.is_file():
            shutil.copyfile(lic, OUT_DIR / "LICENSE")
        return 0
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
