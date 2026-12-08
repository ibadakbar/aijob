"""Fast freehire.me search — pure Python HTTP (Cloud-safe) + optional bun CLI."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from agent.activity_log import scrape_done, scrape_start
from agent.discovery.jobs.query_packs import QueryPack
from job_scraper.engine.markets import NON_TARGET_NAMES, SUPPORTED_COUNTRIES

ROOT = Path(__file__).resolve().parents[3]
CLI = ROOT / ".agents" / "skills" / "freehire-search" / "cli" / "src" / "cli.ts"
log = logging.getLogger("opportunity_agent")

DEFAULT_BASE = "https://freehire.me"
AGENT_SEARCH = "/api/v1/agent/jobs/search"
LEAN_SEARCH = "/api/v1/jobs/search"
UA = "ai-job-search/1.0 (freehire-python; +https://github.com/ibadakbar/aijob)"

# ISO → display (for Excel country column) — targets + known non-targets.
_ISO_NAME = {
    **{k.lower(): v for k, v in NON_TARGET_NAMES.items()},
    **{m.iso.lower(): m.name for m in SUPPORTED_COUNTRIES},
}


def _base_url() -> str:
    raw = (os.environ.get("FREEHIRE_API_URL") or "").strip()
    return (raw or DEFAULT_BASE).rstrip("/")


def _bun() -> str | None:
    found = shutil.which("bun")
    if found:
        return found
    for candidate in (
        Path.home() / ".bun" / "bin" / "bun.exe",
        Path(r"C:\Users") / Path.home().name / ".bun" / "bin" / "bun.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def _http_search(pack: QueryPack, *, timeout: int, with_description: bool, page: int = 1) -> dict[str, Any]:
    """Call freehire public JSON API via httpx (works on Streamlit Cloud)."""
    try:
        import httpx
    except ImportError:
        return {"ok": False, "jobs": [], "hits": 0, "error": "httpx not installed", "query": pack.freehire_q}

    extra = dict(pack.freehire_extra or {})
    # wider page + walk deeper each cycle = more NEW ads instead of the same top 18
    limit = max(30, min(int(extra.pop("limit", 30) or 30), 40))
    jobage = int(extra.pop("jobage", 21) or 21)
    offset = max(0, (int(page or 1) - 1) * limit)
    params: list[tuple[str, str]] = [
        ("q", pack.freehire_q or "job"),
        ("limit", str(limit)),
        ("offset", str(offset)),
    ]
    if jobage > 0 and jobage < 9999:
        params.append(("posted_within_days", str(jobage)))
    if with_description:
        params.append(("description_format", "text"))
    remote = extra.pop("remote", None)
    if remote:
        params.append(("work_mode", str(remote)))
    country = extra.pop("country", None)
    if country:
        for c in str(country).split(","):
            c = c.strip()
            if c:
                params.append(("countries", c))
    region = extra.pop("region", None)
    _REGION_MAP = {
        "global": "global",
        "north_america": "north_america",
        "europe": "europe",
        "eu": "europe",
        "uk": "europe",  # freehire has no uk bucket — fold into europe
        "mena": "mena",
        "apac": "apac",
        "latam": "latam",
        "africa": "africa",
        "none": "none",
    }
    if region:
        seen_r: set[str] = set()
        for r in str(region).split(","):
            mapped = _REGION_MAP.get(r.strip().casefold())
            if mapped and mapped not in seen_r:
                seen_r.add(mapped)
                params.append(("regions", mapped))
    seniority = extra.pop("seniority", None)
    if seniority:
        for s in str(seniority).split(","):
            s = s.strip()
            if s:
                params.append(("seniority", s))
    category = extra.pop("category", None)
    if category:
        for c in str(category).split(","):
            c = c.strip()
            if c:
                params.append(("category", c))
    skill = extra.pop("skill", None)
    if skill:
        for s in str(skill).split(","):
            s = s.strip()
            if s:
                params.append(("skills", s))

    path = AGENT_SEARCH if with_description else LEAN_SEARCH
    url = f"{_base_url()}{path}?{urlencode(params)}"
    try:
        with httpx.Client(timeout=max(10.0, float(timeout)), follow_redirects=True) as client:
            resp = client.get(url, headers={"User-Agent": UA, "Accept": "application/json"})
            if resp.status_code == 404 and path == AGENT_SEARCH:
                lean = f"{_base_url()}{LEAN_SEARCH}?{urlencode(params)}"
                resp = client.get(lean, headers={"User-Agent": UA, "Accept": "application/json"})
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "jobs": [],
            "hits": 0,
            "error": f"freehire http: {exc}",
            "query": pack.freehire_q,
            "pack_id": pack.id,
        }

    # Envelope {data, meta} or raw list
    results: list[Any] = []
    total = 0
    if isinstance(data, dict):
        raw = data.get("data")
        if isinstance(raw, list):
            results = raw
        elif isinstance(data.get("results"), list):
            results = data["results"]
        meta = data.get("meta") or {}
        total = int(meta.get("total") or len(results))
    elif isinstance(data, list):
        results = data
        total = len(results)

    jobs = [_normalize_hit(r, pack) for r in results if isinstance(r, dict)]
    jobs = [j for j in jobs if j.get("url") and j.get("company") and j.get("title")]
    return {
        "ok": True,
        "jobs": jobs,
        "hits": len(jobs),
        "total_available": total,
        "query": pack.freehire_q,
        "pack_id": pack.id,
        "label": pack.label,
        "approach": pack.approach,
        "via": "httpx",
    }


def _cli_search(pack: QueryPack, *, timeout: int, with_description: bool, page: int = 1) -> dict[str, Any]:
    bun = _bun()
    if not bun or not CLI.is_file():
        return {
            "ok": False,
            "jobs": [],
            "hits": 0,
            "error": "freehire CLI/bun missing",
            "query": pack.freehire_q,
        }

    cmd = [
        bun,
        "run",
        str(CLI),
        "search",
        "-q",
        pack.freehire_q,
        "--format",
        "json",
    ]
    extra = dict(pack.freehire_extra or {})
    if "limit" in extra:
        cmd.extend(["--limit", str(max(30, int(extra.pop("limit"))))])  # wider page = more new ads
    if "jobage" in extra:
        cmd.extend(["--jobage", str(extra.pop("jobage"))])
    if "remote" in extra:
        cmd.extend(["--remote", str(extra.pop("remote"))])
    if "country" in extra:
        cmd.extend(["--country", str(extra.pop("country"))])
    if "region" in extra:
        cmd.extend(["--region", str(extra.pop("region"))])
    if "seniority" in extra:
        cmd.extend(["--seniority", str(extra.pop("seniority"))])
    if "category" in extra:
        cmd.extend(["--category", str(extra.pop("category"))])
    if "skill" in extra:
        cmd.extend(["--skill", str(extra.pop("skill"))])
    if not with_description:
        cmd.append("--no-description")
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
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {
            "ok": False,
            "jobs": [],
            "hits": 0,
            "error": str(exc),
            "query": pack.freehire_q,
            "pack_id": pack.id,
        }

    raw = (proc.stdout or "").strip()
    if not raw:
        err = (proc.stderr or "")[-800:]
        return {
            "ok": False,
            "jobs": [],
            "hits": 0,
            "error": err or f"empty stdout exit={proc.returncode}",
            "query": pack.freehire_q,
            "pack_id": pack.id,
        }

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {
            "ok": False,
            "jobs": [],
            "hits": 0,
            "error": "invalid JSON from freehire CLI",
            "query": pack.freehire_q,
            "pack_id": pack.id,
        }

    results = data.get("results") if isinstance(data, dict) else data
    if not isinstance(results, list):
        results = []
    jobs = [_normalize_hit(r, pack) for r in results if isinstance(r, dict)]
    jobs = [j for j in jobs if j.get("url") and j.get("company") and j.get("title")]
    total = 0
    if isinstance(data, dict):
        total = int((data.get("meta") or {}).get("total") or len(results))
    return {
        "ok": True,
        "jobs": jobs,
        "hits": len(jobs),
        "total_available": total,
        "query": pack.freehire_q,
        "pack_id": pack.id,
        "label": pack.label,
        "approach": pack.approach,
        "via": "bun",
    }


def run_freehire_pack(
    pack: QueryPack,
    *,
    timeout: int = 90,
    with_description: bool = True,
    page: int = 1,
) -> dict[str, Any]:
    """Run one freehire search pack. Prefer HTTP (Cloud); fall back to bun CLI."""
    scrape_start(
        f"freehire:{pack.id}",
        query=pack.freehire_q,
        note=f"{pack.label} | approach={pack.approach}",
    )
    http = _http_search(pack, timeout=timeout, with_description=with_description, page=page)
    if http.get("ok") and (http.get("jobs") or http.get("hits", 0) >= 0):
        # Prefer HTTP even on empty hits if request succeeded
        if http.get("ok"):
            scrape_done(f"freehire:{pack.id}", hits=len(http.get("jobs") or []), samples=http.get("jobs") or [])
            return http

    cli = _cli_search(pack, timeout=timeout, with_description=with_description, page=page)
    if cli.get("ok"):
        scrape_done(f"freehire:{pack.id}", hits=len(cli.get("jobs") or []), samples=cli.get("jobs") or [])
        return cli

    err = http.get("error") or cli.get("error") or "freehire failed"
    scrape_done(f"freehire:{pack.id}", error=str(err))
    return {
        "ok": False,
        "jobs": [],
        "hits": 0,
        "error": err,
        "query": pack.freehire_q,
        "pack_id": pack.id,
    }


def _normalize_hit(hit: dict[str, Any], pack: QueryPack) -> dict[str, Any]:
    slug = str(
        hit.get("public_slug")
        or hit.get("id")
        or hit.get("slug")
        or ""
    ).strip()
    url = str(
        hit.get("apply_url")
        or hit.get("url")
        or hit.get("external_url")
        or ""
    ).strip()
    if not url and slug:
        url = f"https://freehire.me/jobs/{slug}"
    countries = hit.get("countries") or []
    country = ""
    if isinstance(countries, list) and countries:
        from job_scraper.engine.location import canonical_country

        codes = [str(c).strip() for c in countries if str(c).strip()]
        if len(codes) > 1:
            # Several countries: one canonical label ("Multiple", a region, or
            # the one non-India country), never just the first code in the list
            non_in = [c for c in codes if c.lower() != "in"]
            if len(non_in) == 1:
                country = _ISO_NAME.get(non_in[0].lower(), non_in[0].upper())
            else:
                country = canonical_country(",".join(non_in or codes), str(hit.get("location") or "")) or "Multiple"
        elif codes:
            country = _ISO_NAME.get(codes[0].lower(), codes[0].upper())
    company = hit.get("company")
    if isinstance(company, dict):
        company = company.get("name") or company.get("slug") or ""
    skills = hit.get("skills") or []
    if isinstance(skills, list):
        skills_s = ", ".join(str(s) for s in skills[:20])
    else:
        skills_s = str(skills)
    desc = str(hit.get("description") or hit.get("preview") or "")
    work = str(hit.get("work_mode") or "remote").lower()
    return {
        "title": str(hit.get("title") or ""),
        "company": str(company or ""),
        "url": url,
        "location": str(hit.get("location") or ""),
        "country": country,
        "workplace": work if work in ("remote", "hybrid", "onsite") else "remote",
        "description": desc[:4000],
        "skills": skills if isinstance(skills, list) else [],
        "skills_str": skills_s,
        "published_date": str(hit.get("date") or hit.get("published_at") or "")[:10],
        "source": f"freehire:{pack.id}",
        "portal": "freehire",
        "path": "",
        "sponsorship": {"classification": "unknown", "evidence": []},
        "rank": {"overall": 0.55, "skill_score": 0.6},
        "query_pack": pack.id,
        "approach": pack.approach,
    }
