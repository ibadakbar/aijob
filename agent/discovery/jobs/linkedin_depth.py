"""Deep LinkedIn Jobs search packs (Path A remote + Path B sponsor hubs), built from the profile.

Uses the local ``linkedin-search`` Bun CLI (public jobs-guest). Keep volume
low (LinkedIn ToS). Rotates queries/hubs so each cycle is a depth slice, not
a full firehose.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent.activity_log import note, scrape_done, scrape_start
from job_scraper.engine.markets import LINKEDIN_HUBS

ROOT = Path(__file__).resolve().parents[3]
CLI = ROOT / ".agents" / "skills" / "linkedin-search" / "cli" / "src" / "cli.ts"
log = logging.getLogger("opportunity_agent")


@dataclass(frozen=True)
class LinkedInQuery:
    id: str
    path: str  # A | B
    query: str
    location: str
    remote: str | None = "remote"  # Path A; Path B usually None
    jobage: int | None = 7
    jobage_minutes: int | None = None
    limit: int = 8
    notes: str = ""


# Path B — hub cities + sponsorship / relocation (no remote-only filter)
def _hub_id(loc: str) -> str:
    return "li_b_" + re.sub(r"[^a-z0-9]+", "_", loc.split(",")[0].strip().lower()).strip("_")


# Built from job_scraper/engine/markets.py (one or two hub cities per supported country).
PATH_B_HUBS: list[tuple[str, str]] = [(loc, _hub_id(loc)) for loc in LINKEDIN_HUBS]

_SPONSOR_WORDS = '("visa sponsorship" OR "will sponsor" OR relocation OR "work permit" OR "Blue Card")'


def _profile_or_active(profile: Any = None) -> Any:
    if profile is not None:
        return profile
    try:
        from agent.profile.loader import get_active_profile

        return get_active_profile(refresh=True)
    except Exception:  # noqa: BLE001
        return None


def path_a_queries(profile: Any = None) -> list[LinkedInQuery]:
    """Path A (remote-international) queries built from the user's titles + skills."""
    from agent.profile.terms import or_query, role_terms, skill_terms

    prof = _profile_or_active(profile)
    roles = role_terms(prof, n=3)
    if not roles:
        return []
    role_q = or_query(roles)
    out = [
        LinkedInQuery(
            id="li_a_worldwide", path="A", location="Remote", remote="remote",
            query=f'{role_q} (worldwide OR "from anywhere" OR "hire globally" OR EOR)',
            jobage_minutes=10080, jobage=None, limit=8, notes="Path A worldwide language",
        ),
        LinkedInQuery(
            id="li_a_visa", path="A", location="Remote", remote="remote",
            query=f'{role_q} ("visa sponsorship" OR "will sponsor" OR relocation)',
            jobage=7, limit=8, notes="Path A remote + visa/reloc",
        ),
        LinkedInQuery(
            id="li_a_remote", path="A", location="Remote", remote="remote",
            query=f"{role_q} remote", jobage=7, limit=8, notes="Path A remote",
        ),
        LinkedInQuery(
            id="li_a_international", path="A", location="Remote", remote="remote",
            query=f'{role_q} ("work from anywhere" OR worldwide OR international)',
            jobage=14, limit=8, notes="Path A international",
        ),
        LinkedInQuery(
            id="li_a_contract", path="A", location="Remote", remote="remote",
            query=f'{role_q} (contract OR freelance OR "part-time" OR "part time")',
            jobage=14, limit=6, notes="Path A contract/PT",
        ),
    ]
    skills = skill_terms(prof, n=3)
    if skills:
        out.append(
            LinkedInQuery(
                id="li_a_skills", path="A", location="Remote", remote="remote",
                query=f"{or_query(skills)} {or_query(roles[:1])}",
                jobage=14, limit=6, notes="Path A skills",
            )
        )
    return out


def _path_b_queries(profile: Any = None) -> list[LinkedInQuery]:
    from agent.profile.terms import or_query, role_terms

    roles = role_terms(_profile_or_active(profile), n=3)
    if not roles:
        return []
    query = f"{or_query(roles)} {_SPONSOR_WORDS}"
    return [
        LinkedInQuery(
            id=qid, path="B", query=query, location=loc, remote=None,
            jobage=14, limit=6, notes=f"Path B hub {loc}",
        )
        for loc, qid in PATH_B_HUBS
    ]


def _bun() -> str:
    found = shutil.which("bun")
    if found:
        return found
    for candidate in (
        Path.home() / ".bun" / "bin" / "bun.exe",
        Path(r"C:\Users") / Path.home().name / ".bun" / "bin" / "bun.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    return "bun"


def pick_linkedin_queries(
    *,
    cycle: int = 1,
    dry_streak: int = 0,
    max_queries: int = 6,
    path_a_n: int = 3,
    path_b_n: int = 3,
    profile: Any = None,
) -> list[LinkedInQuery]:
    """Rotate Path A + Path B slices built from the profile; widen when dry."""
    a_all = path_a_queries(profile)
    b_all = _path_b_queries(profile)
    if not a_all and not b_all:
        return []
    a_n = path_a_n + (1 if dry_streak >= 1 else 0) + (1 if dry_streak >= 2 else 0)
    b_n = path_b_n + (1 if dry_streak >= 1 else 0) + (2 if dry_streak >= 2 else 0)
    a_n = min(a_n, len(a_all), max_queries)
    b_n = min(b_n, len(b_all), max(0, max_queries - a_n))

    picked: list[LinkedInQuery] = []
    if a_all:
        a_start = (max(cycle, 1) - 1) % len(a_all)
        picked += [a_all[(a_start + i) % len(a_all)] for i in range(a_n)]
    if b_all:
        b_start = (max(cycle, 1) - 1) % len(b_all)
        picked += [b_all[(b_start + i) % len(b_all)] for i in range(b_n)]
    return picked[:max_queries]


def _card_to_job(card: dict[str, Any], q: LinkedInQuery) -> dict[str, Any] | None:
    title = str(card.get("title") or "").strip()
    company = str(card.get("company") or "").strip()
    url = str(card.get("url") or "").strip()
    if not title or not company or not url:
        return None
    loc = str(card.get("location") or q.location or "")
    date_s = str(card.get("date") or "")[:40]
    # Path hints for quality gates
    workplace = "remote" if q.path == "A" or (q.remote == "remote") else "unknown"
    job: dict[str, Any] = {
        "title": title,
        "company": company,
        "url": url,
        "location": loc,
        "published_date": date_s if len(date_s) >= 8 and date_s[0:4].isdigit() else "",
        "description": f"{title} at {company}. {loc}. LinkedIn depth {q.id}. {q.notes}",
        "source": f"linkedin:{q.id}",
        "portal": "linkedin",
        "approach": f"linkedin_depth_{q.path}",
        "path": q.path,
        "workplace": workplace,
        "query_pack": q.id,
    }
    if q.path == "B":
        job["sponsorship"] = {
            "classification": "possible",
            "evidence": [
                {
                    "excerpt": "Path B LinkedIn query includes visa/relocation keywords",
                    "field": "query",
                }
            ],
        }
    elif q.path == "A":
        job["sponsorship"] = {
            "classification": "possible",
            "evidence": [
                {
                    "excerpt": "Path A remote LinkedIn query (verify worldwide/visa in detail)",
                    "field": "query",
                }
            ],
        }
    return job


def run_one_linkedin_query(
    q: LinkedInQuery,
    *,
    timeout: int = 60,
    page: int = 1,
) -> dict[str, Any]:
    if not CLI.is_file():
        return {"ok": False, "jobs": [], "hits": 0, "error": "linkedin CLI missing", "id": q.id}

    scrape_start(f"linkedin:{q.id}", query=q.query, note=f"{q.location} path={q.path}")
    cmd = [
        _bun(),
        "run",
        str(CLI),
        "search",
        "-q",
        q.query,
        "-l",
        q.location,
        "--format",
        "json",
        "--limit",
        str(q.limit),
    ]
    if q.jobage_minutes is not None:
        cmd.extend(["--jobage-minutes", str(q.jobage_minutes)])
    elif q.jobage is not None:
        cmd.extend(["--jobage", str(q.jobage)])
    if q.remote:
        cmd.extend(["--remote", q.remote])
    if page and int(page) > 1:
        cmd.extend(["--page", str(int(page))])

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        scrape_done(f"linkedin:{q.id}", error=f"timeout {timeout}s")
        return {"ok": False, "jobs": [], "hits": 0, "error": "timeout", "id": q.id}
    except Exception as exc:  # noqa: BLE001
        scrape_done(f"linkedin:{q.id}", error=str(exc))
        return {"ok": False, "jobs": [], "hits": 0, "error": str(exc), "id": q.id}

    raw = (proc.stdout or "").strip()
    cards: list[dict[str, Any]] = []
    if raw.startswith("{") or raw.startswith("["):
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                cards = list(data.get("results") or [])
            elif isinstance(data, list):
                cards = data
        except json.JSONDecodeError:
            cards = []
    if proc.returncode != 0 and not cards:
        err = (proc.stderr or "")[-500:] or f"exit {proc.returncode}"
        scrape_done(f"linkedin:{q.id}", error=err)
        return {"ok": False, "jobs": [], "hits": 0, "error": err, "id": q.id}

    jobs: list[dict[str, Any]] = []
    for card in cards:
        if isinstance(card, dict):
            j = _card_to_job(card, q)
            if j:
                jobs.append(j)
    scrape_done(f"linkedin:{q.id}", hits=len(jobs), samples=jobs)
    return {"ok": True, "jobs": jobs, "hits": len(jobs), "id": q.id, "notes": q.notes}


def run_linkedin_depth(
    *,
    cycle: int = 1,
    dry_streak: int = 0,
    max_queries: int = 6,
    path_a_n: int = 3,
    path_b_n: int = 3,
    timeout: int = 60,
    pause_seconds: float = 1.5,
    profile: Any = None,
) -> dict[str, Any]:
    """Run a rotating depth slice of LinkedIn Path A + Path B queries (from the profile)."""
    bun_path = _bun()
    if bun_path == "bun" and shutil.which("bun") is None:
        note("LinkedIn depth skipped — bun not installed")
        return {
            "ok": True,
            "skipped": True,
            "reason": "bun_missing",
            "jobs": [],
            "hits": 0,
            "queries": [],
        }
    if bun_path != "bun" and not Path(bun_path).is_file():
        note("LinkedIn depth skipped — bun not installed")
        return {
            "ok": True,
            "skipped": True,
            "reason": "bun_missing",
            "jobs": [],
            "hits": 0,
            "queries": [],
        }

    queries = pick_linkedin_queries(
        cycle=cycle,
        dry_streak=dry_streak,
        max_queries=max_queries,
        path_a_n=path_a_n,
        path_b_n=path_b_n,
        profile=profile,
    )
    if not queries:
        note("LinkedIn depth skipped — profile has no job titles / Looking-for")
        return {"ok": True, "skipped": True, "reason": "no_profile_roles", "jobs": [], "hits": 0, "queries": []}
    note(
        f"LinkedIn depth → {len(queries)} queries "
        f"(A={sum(1 for q in queries if q.path=='A')} "
        f"B={sum(1 for q in queries if q.path=='B')} dry={dry_streak})"
    )
    all_jobs: list[dict[str, Any]] = []
    per: dict[str, Any] = {}
    seen: set[str] = set()

    for i, q in enumerate(queries):
        if i > 0 and pause_seconds > 0:
            time.sleep(pause_seconds)
        # same query returns different results on later cycles (pages 1-3)
        res = run_one_linkedin_query(q, timeout=timeout, page=1 + (cycle // 3) % 3)
        per[q.id] = {
            "ok": res.get("ok"),
            "hits": res.get("hits", 0),
            "error": res.get("error"),
            "path": q.path,
            "location": q.location,
        }
        for j in res.get("jobs") or []:
            key = str(j.get("url") or "").rstrip("/").casefold()
            if not key or key in seen:
                continue
            seen.add(key)
            all_jobs.append(j)

    log.info("linkedin_depth → %s unique jobs from %s queries", len(all_jobs), len(queries))
    return {
        "ok": True,
        "jobs": all_jobs,
        "hits": len(all_jobs),
        "queries": [q.id for q in queries],
        "per_query": per,
        "cycle": cycle,
        "dry_streak": dry_streak,
    }
