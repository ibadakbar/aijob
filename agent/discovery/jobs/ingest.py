"""Multi-strategy intelligent job discovery → Excel.

Approaches (rotated each cycle):
  1. freehire — Looking-for / title packs (any profession)
  2. JobSpy Indeed+LinkedIn — same queries (Job-API style; any profession)
  3. Google dorks (site: LinkedIn/Indeed/ATS) — any profession
  4. visa_discover ATS+Arbeitnow+RemoteOK — software profiles only
  5. visa_discover --volume / board_scrape — software volume only
  6. LinkedIn depth (Path A remote + Path B sponsor hubs) — queries from the profile
  7. employer-registry sweep, country boards, hiring posts — every cycle

Never blocks the agent loop on a single 15-minute legacy scrape.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

from agent.activity_log import engine_done, engine_start, note, save_summary, scrape_done, scrape_start
from agent.discovery.jobs.freehire_source import run_freehire_pack
from agent.profile.packs import pick_profile_packs
from agent.profile.loader import get_active_profile, store_for_active
from agent.models.opportunity import (
    OpportunityRecord,
    make_opportunity_id,
    now_discovered,
)
from agent.quality.pipeline import apply_quality_gates
from agent.scoring.scores import score_job
from agent.storage.excel_store import ExcelStore

ROOT = Path(__file__).resolve().parents[3]
def _search_state_path() -> Path:
    """Per-workspace search cursor (finance vs software must not share dry-streak)."""
    try:
        from agent.profile.workspace import workspace_dir

        return workspace_dir() / "agent_search_state.json"
    except Exception:  # noqa: BLE001
        return ROOT / "logs" / "agent_search_state.json"


STATE_PATH = ROOT / "logs" / "agent_search_state.json"  # legacy fallback path
log = logging.getLogger("opportunity_agent")


def _load_search_state() -> dict[str, Any]:
    path = _search_state_path()
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    if STATE_PATH.is_file() and path != STATE_PATH:
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {
        "pack_cursor": 0,
        "cycle": 0,
        "pack_stats": {},
        "last_strategies": [],
    }


def _ws_tmp(name: str) -> Path:
    """Per-user scratch file so two users hunting at once never read each other's results."""
    try:
        from agent.profile.workspace import workspace_dir

        d = workspace_dir() / "tmp"
        d.mkdir(parents=True, exist_ok=True)
        return d / name
    except Exception:  # noqa: BLE001
        return ROOT / "logs" / name


def _save_search_state(state: dict[str, Any]) -> None:
    path = _search_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(path)


def _run_cmd(
    cmd: list[str],
    *,
    out_path: Path,
    timeout: int,
) -> list[dict[str, Any]]:
    out_path.parent.mkdir(parents=True, exist_ok=True)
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
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"timeout after {timeout}s: {' '.join(cmd[:6])}…") from exc

    if out_path.is_file():
        try:
            data = json.loads(out_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
            if isinstance(data, dict):
                return data.get("results") or data.get("jobs") or data.get("scrape_hits") or []
        except json.JSONDecodeError:
            pass
    raw = (proc.stdout or "").strip()
    if raw.startswith("{") or raw.startswith("["):
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data.get("results") or data.get("scrape_hits") or []
            if isinstance(data, list):
                return data
        except json.JSONDecodeError:
            pass
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or "")[-1500:] or f"exit {proc.returncode}")
    return []


def _visa_discover(
    *,
    limit: int,
    since: str,
    volume: bool,
    timeout: int,
    tag: str,
    sources: str | None = None,
) -> list[dict[str, Any]]:
    out_path = _ws_tmp(f"agent_visa_{tag}.json")
    scrape_start(
        f"visa_{tag}",
        query=f"since={since} volume={volume} sources={sources or 'default'}",
        note=f"timeout={timeout}s limit={limit}",
    )
    cmd = [
        sys.executable,
        str(ROOT / "tools" / "visa_discover.py"),
        "--path-ab",
        "--new-only",
        "--since",
        since,
        "--limit",
        str(limit),
        "--format",
        "json",
        "--scrape-hits",
        str(out_path),
        "--max-jobs-per-source",
        "60" if volume else "80",
        "--arbeitnow-pages",
        "2" if volume else "3",
    ]
    if sources:
        cmd.extend(["--sources", sources])
    if volume:
        cmd.append("--volume")
    from agent.net_health import breaker

    name = f"visa_{tag}"
    if not breaker.allow(name):
        scrape_done(name, error="paused after repeated failures (cool-down)")
        return []
    try:
        rows = _run_cmd(cmd, out_path=out_path, timeout=timeout)
        breaker.ok(name)
        scrape_done(name, hits=len(rows), samples=rows)
        return rows
    except Exception as exc:  # noqa: BLE001
        breaker.fail(name, exc)
        scrape_done(name, error=str(exc))
        raise


def _board_scrape(*, limit: int, since: str, timeout: int) -> list[dict[str, Any]]:
    out_path = _ws_tmp("agent_board_light.json")
    scrape_start(
        "board_scrape",
        query=f"since={since} limit={limit}",
        url="tools/board_scrape.py",
        note=f"timeout={timeout}s",
    )
    cmd = [
        sys.executable,
        str(ROOT / "tools" / "board_scrape.py"),
        "--limit",
        str(limit),
        "--since",
        since,
        "--format",
        "json",
        "--scrape-hits",
        str(out_path),
    ]
    from agent.net_health import breaker

    if not breaker.allow("board_scrape"):
        scrape_done("board_scrape", error="paused after repeated failures (cool-down)")
        return []
    try:
        rows = _run_cmd(cmd, out_path=out_path, timeout=timeout)
        breaker.ok("board_scrape")
        scrape_done("board_scrape", hits=len(rows), samples=rows)
        return rows
    except Exception as exc:  # noqa: BLE001
        breaker.fail("board_scrape", exc)
        scrape_done("board_scrape", error=str(exc))
        raise


def _jobspy_profile_search(
    *,
    queries: list[str],
    limit: int,
    timeout: int,
    hours_old: int = 336,
    sites: str = "indeed,linkedin",
    countries: str = "USA,UK,Canada,Germany,UAE,Australia",
    remote: bool = True,
    location: str = "Remote",
    country_indeed: str = "USA",
    pakistan: bool = False,
    tag: str = "jobspy_profile",
) -> list[dict[str, Any]]:
    """JobSpy Indeed/LinkedIn with Looking-for queries — any profession (Job-API style)."""
    qs = [q.strip() for q in queries if q and str(q).strip()][:5]
    if not qs:
        return []
    out_path = _ws_tmp(f"agent_{tag}.json")
    scrape_start(
        tag,
        query=" | ".join(qs)[:180],
        url="tools/jobspy_search.py",
        note=f"sites={sites} timeout={timeout}s",
    )
    cmd = [
        sys.executable,
        str(ROOT / "tools" / "jobspy_search.py"),
        "--sites",
        sites,
        "--countries",
        countries,
        "--location",
        location,
        "--country-indeed",
        country_indeed,
        "--pakistan" if pakistan else "--no-pakistan",
        "--limit",
        str(limit),
        "--hours-old",
        str(hours_old),
        "--results-wanted",
        "40",
        "--scrape-hits",
        str(out_path),
        "--format",
        "summary",
    ]
    for q in qs:
        cmd.extend(["--query", q])
    if remote:
        cmd.append("--remote")
    else:
        cmd.append("--no-remote")
    try:
        rows = _run_cmd(cmd, out_path=out_path, timeout=timeout)
        scrape_done(tag, hits=len(rows), samples=rows)
        return rows
    except Exception as exc:  # noqa: BLE001
        scrape_done(tag, error=str(exc))
        raise


def _google_dork_search(
    *,
    looking_for: str = "",
    titles: list[str] | None = None,
    markets: list[str] | None = None,
    limit: int = 30,
    timeout: int = 120,
) -> list[dict[str, Any]]:
    """Google-dork listing search (site: LinkedIn / Indeed / ATS) via CLI."""
    out_path = _ws_tmp("agent_google_dork.json")
    scrape_start(
        "google_dork",
        query=(looking_for or " | ".join(titles or []))[:180],
        url="tools/google_dork_search.py",
        note=f"timeout={timeout}s",
    )
    cmd = [
        sys.executable,
        str(ROOT / "tools" / "google_dork_search.py"),
        "--limit",
        str(limit),
        "--max-dorks",
        "10",
        "--per-dork",
        "10",
        "--scrape-hits",
        str(out_path),
        "--format",
        "summary",
    ]
    if looking_for.strip():
        cmd.extend(["--query", looking_for.strip()[:200]])
    for t in (titles or [])[:4]:
        if str(t).strip():
            cmd.extend(["--title", str(t).strip()[:120]])
    for m in (markets or [])[:5]:
        if str(m).strip():
            cmd.extend(["--market", str(m).strip()[:80]])
    try:
        rows = _run_cmd(cmd, out_path=out_path, timeout=timeout)
        scrape_done("google_dork", hits=len(rows), samples=rows)
        return rows
    except Exception as exc:  # noqa: BLE001
        scrape_done("google_dork", error=str(exc))
        raise


def _enrich_path_hints(job: dict[str, Any]) -> dict[str, Any]:
    """Infer Path A sponsorship hints from description before quality gates."""
    try:
        from job_scraper.engine.path_filter import remote_international, fake_remote
    except ImportError:
        return job
    blob = " ".join(
        str(job.get(k) or "")
        for k in ("title", "description", "location", "workplace")
    )
    if fake_remote(blob):
        return job
    if remote_international(blob):
        sp = job.get("sponsorship") if isinstance(job.get("sponsorship"), dict) else {}
        sp = dict(sp or {})
        if not sp.get("classification") or sp.get("classification") == "unknown":
            sp["classification"] = "possible"
            sp.setdefault("evidence", []).append(
                {"excerpt": "remote-international language in listing", "field": "description"}
            )
        job["sponsorship"] = sp
        job["path"] = job.get("path") or "A"
        job["workplace"] = job.get("workplace") or "remote"
    # Pakistan-local keep path (any workplace mode)
    from job_scraper.engine.markets import LOCAL_ANY_MODE_COUNTRIES

    country = str(job.get("country") or "").casefold()
    loc = str(job.get("location") or "").casefold()
    if "PK" in LOCAL_ANY_MODE_COUNTRIES and (
        country in ("pakistan", "pk") or "karachi" in loc or "pakistan" in loc
    ):
        job["path"] = job.get("path") or "PK"
        job["country"] = job.get("country") or "Pakistan"
    return job


def job_dict_to_record(job: dict[str, Any]) -> OpportunityRecord:
    job = _enrich_path_hints(job)
    title = str(job.get("title") or "")
    company = str(job.get("company") or "")
    url = str(job.get("url") or "")
    sponsorship = job.get("sponsorship") or {}
    if isinstance(sponsorship, dict):
        sclass = str(sponsorship.get("classification") or "")
        reloc = sponsorship.get("relocation_support")
    else:
        sclass = ""
        reloc = None
    rank = job.get("rank") or {}
    overall = 0.0
    skill = 0.0
    if isinstance(rank, dict):
        overall = float(rank.get("overall") or job.get("rank_overall") or 0) * 100
        skill = float(rank.get("skill_score") or job.get("skill_score") or 0) * 100
    path = str(job.get("path") or "")
    visa = "yes" if sclass == "verified_in_listing" or path in ("A", "B") and sclass else "unknown"
    if sclass == "not_available":
        visa = "no"
    reloc_s = "unknown"
    if reloc is True:
        reloc_s = "yes"
    elif reloc is False:
        reloc_s = "no"
    evidence = ""
    if isinstance(sponsorship, dict):
        ev = sponsorship.get("evidence") or []
        if ev and isinstance(ev, list) and isinstance(ev[0], dict):
            evidence = str(ev[0].get("excerpt") or "")[:500]
    approach = str(job.get("approach") or job.get("query_pack") or "")
    if approach and not evidence:
        evidence = f"query_pack={approach}"
    skills_val = job.get("skills")
    if isinstance(skills_val, list):
        skills_s = ", ".join(str(s) for s in skills_val)
    else:
        skills_s = str(job.get("skills_str") or skills_val or "")
    rec = OpportunityRecord(
        id=make_opportunity_id("job", company, title, url),
        opportunity_type="job",
        company=company,
        role_or_title=title,
        description=str(job.get("description") or "")[:6000],
        required_skills=skills_s,
        country=str(job.get("country") or ""),
        location=str(job.get("location") or ""),
        remote_type=str(job.get("workplace") or "unknown"),
        international_eligibility=path,
        visa_sponsorship=visa,
        relocation_support=reloc_s,
        salary_or_budget=str(job.get("salary") or ""),
        posted_date=str(job.get("published_date") or "")[:10],
        # Found-at = this agent run (unique per record). Posted stays listing date.
        discovered_date=now_discovered(),
        last_verified=date.today().isoformat(),
        source_name=str(job.get("source") or job.get("portal") or "visa_discover"),
        source_url=url,
        evidence=evidence,
        opportunity_score=overall or 0,
        path=path,
        sponsorship_class=sclass,
        skill_score=skill,
    )
    # Contacts printed in the listing itself (hiring posts: "send your CV to x@gmail.com")
    if job.get("contact_email"):
        rec.contact_email = str(job["contact_email"])
        rec.email_status = "PUBLIC_UNVERIFIED"
    for key in ("contact_phone", "contact_whatsapp", "contact_name", "company_website"):
        if job.get(key) and hasattr(rec, key):
            setattr(rec, key, str(job[key]))
    return score_job(rec)


def _hiring_posts_config() -> dict[str, Any]:
    """engines.jobs.hiring_posts from agent/config/default.yaml (defaults: all on)."""
    try:
        import yaml

        cfg = yaml.safe_load((ROOT / "agent" / "config" / "default.yaml").read_text(encoding="utf-8")) or {}
        hp = ((cfg.get("engines") or {}).get("jobs") or {}).get("hiring_posts")
        return hp if isinstance(hp, dict) else {"enabled": bool(hp) if hp is not None else True}
    except Exception:  # noqa: BLE001
        return {"enabled": True}


def _quality_config(key: str) -> dict[str, Any]:
    """quality.<key> from agent/config/default.yaml ({} when missing)."""
    try:
        import yaml

        cfg = yaml.safe_load((ROOT / "agent" / "config" / "default.yaml").read_text(encoding="utf-8")) or {}
        val = (cfg.get("quality") or {}).get(key)
        return dict(val) if isinstance(val, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _registry_sweep(cfg: dict[str, Any]) -> dict[str, Any]:
    """Read the next slice of the employer registry (career-ops boards, CC BY 4.0)."""
    from agent.profile.loader import get_active_profile
    from agent.profile.workspace import workspace_dir
    from agent.quality.screening import TitleFilter
    from job_scraper.engine.pipeline import load_boards
    from job_scraper.engine.registry import sweep

    tf = TitleFilter.from_profile(get_active_profile())

    def title_ok(title: str) -> bool:
        return tf.verdict(title)[0]

    return sweep(
        state_path=workspace_dir() / "tmp" / "registry_state.json",
        boards_per_cycle=int(cfg.get("boards_per_cycle", 250)),
        workers=int(cfg.get("workers", 8)),
        dead_recheck_days=int(cfg.get("dead_recheck_days", 30)),
        empty_recheck_days=int(cfg.get("empty_recheck_days", 7)),
        title_ok=title_ok,
        curated=load_boards(),
    )


def _dedupe_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for j in jobs:
        url = str(j.get("url") or "").rstrip("/").casefold()
        key = url or f"{j.get('company','')}|{j.get('title','')}".casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(j)
    return out


def _run_freehire_packs(
    store: ExcelStore,
    packs: list,
    *,
    timeout: int,
    strategies_run: list[str],
    strategy_results: dict[str, Any],
    all_jobs: list[dict[str, Any]],
    pack_pages: dict[str, int] | None = None,
) -> None:
    pack_pages = pack_pages if pack_pages is not None else {}
    for pack in packs:
        strategies_run.append(f"freehire:{pack.id}")
        # Walk deeper into each pack's results every run instead of re-reading page 1
        page = int(pack_pages.get(pack.id) or 1)
        try:
            fr = run_freehire_pack(pack, timeout=timeout, with_description=True, page=page)
            if fr.get("ok"):
                pack_pages[pack.id] = 1 if (not fr.get("hits") or page >= 8) else page + 1
            strategy_results[pack.id] = {
                "page": page,
                "ok": fr.get("ok"),
                "hits": fr.get("hits", 0),
                "total": fr.get("total_available", 0),
                "error": fr.get("error"),
                "approach": pack.approach,
                "page": page,
            }
            if fr.get("ok"):
                all_jobs.extend(fr.get("jobs") or [])
                store.record_search_query(
                    query_id=pack.id,
                    engine="freehire",
                    query_text=pack.freehire_q,
                    hits=int(fr.get("hits") or 0),
                    new_hits=0,
                    notes=f"{pack.label} | {pack.approach}",
                )
                log.info(
                    "freehire pack %s → %s hits (pool %s)",
                    pack.id,
                    fr.get("hits"),
                    fr.get("total_available"),
                )
            else:
                log.warning("freehire pack %s failed: %s", pack.id, fr.get("error"))
                store.record_source_run(
                    f"freehire:{pack.id}", success=False, error=str(fr.get("error") or "")
                )
        except Exception as exc:  # noqa: BLE001
            log.exception("freehire pack %s crashed: %s", pack.id, exc)
            strategy_results[pack.id] = {"ok": False, "error": str(exc)}


def _gate_and_upsert(
    store: ExcelStore,
    all_jobs: list[dict[str, Any]],
    *,
    history_summary: str,
    profile: Any | None = None,
) -> tuple[list[dict[str, Any]], Any, dict[str, Any]]:
    jobs = _dedupe_jobs(all_jobs)
    prof = profile or get_active_profile(refresh=True)
    tokens = _profile_relevance_tokens(prof)
    if tokens:
        before = len(jobs)
        jobs = [j for j in jobs if _job_matches_profile(j, tokens, profile=prof)]
        dropped_irrel = before - len(jobs)
        if dropped_irrel:
            note(f"dropped {dropped_irrel} jobs not matching profile keywords")
    records = [
        job_dict_to_record(j)
        for j in jobs
        if j.get("url") and j.get("company") and j.get("title")
    ]
    existing = store.load_all_opportunities()
    gated = apply_quality_gates(
        records,
        existing_rows=existing,
        kill_days=14,
        enforce_path=True,
    )
    result = store.upsert_opportunities(gated.kept, history_summary=history_summary)
    return jobs, gated, result


def _profile_ready(profile: Any) -> bool:
    from agent.profile.match import profile_is_ready

    return profile_is_ready(profile)


def _profile_relevance_tokens(profile: Any) -> set[str]:
    from agent.profile.match import relevance_tokens

    return relevance_tokens(profile)


def _job_matches_profile(
    job: dict[str, Any],
    tokens: set[str],
    *,
    profile: Any | None = None,
) -> bool:
    from agent.profile.match import text_matches_profile

    return text_matches_profile(
        title=str(job.get("title") or ""),
        description=str(job.get("description") or ""),
        skills=str(job.get("skills") or job.get("tags") or ""),
        tokens=tokens,
        profile=profile,
    )


def run_job_discovery(
    store: ExcelStore | None = None,
    *,
    limit: int = 25,
    since: str = "2d",
    volume: bool = True,
    packs_per_cycle: int = 3,
    freehire_timeout: int = 90,
    jobspy_timeout: int = 240,
    google_dork_timeout: int = 120,
    google_dork: bool = True,
    visa_fast_timeout: int = 240,
    visa_volume_timeout: int = 420,
    board_timeout: int = 300,
    force_volume: bool | None = None,
    linkedin_depth: bool = True,
    linkedin_max_queries: int = 6,
    linkedin_timeout: int = 60,
) -> dict[str, Any]:
    """Intelligent multi-approach discovery with auto-improve when finds dry up.

    Sources (aligned with JobSpy / Job-API / Google-dork patterns):
      1. freehire packs from Looking-for / titles
      2. JobSpy Indeed+LinkedIn with the same queries (every ready profile)
      3. Google dorks (site: LinkedIn/Indeed/ATS) — every ready profile
      4. visa/RemoteOK/ATS firehose — software profiles only
    """
    store = store or store_for_active()
    store.ensure_workbook()
    state = _load_search_state()
    cycle = int(state.get("cycle") or 0) + 1
    cursor = int(state.get("pack_cursor") or 0)
    dry_streak = int(state.get("dry_streak") or 0)

    profile = get_active_profile(refresh=True)
    if not _profile_ready(profile):
        engine_start("jobs", "skipped — fill Looking-for / titles / skills in My Agent Setup")
        engine_done("jobs", "skipped_empty_profile")
        note("No profile hunt terms — not scraping generic worldwide jobs")
        return {
            "ok": True,
            "skipped": True,
            "reason": "empty_profile",
            "added": 0,
            "kept": 0,
            "message": "Upload/fill Looking-for on My Agent Setup before hunting",
        }

    packs, new_cursor, pack_mode = pick_profile_packs(
        cursor,
        dry_streak=dry_streak,
        base_n=packs_per_cycle,
        profile=profile,
    )
    if not packs:
        engine_start("jobs", "skipped — no search packs from profile")
        engine_done("jobs", "skipped_no_packs")
        return {"ok": True, "skipped": True, "reason": "no_packs", "added": 0, "kept": 0}

    engine_start(
        "jobs",
        f"cycle={cycle} dry_streak={dry_streak} mode={pack_mode} "
        f"looking_for={(profile.looking_for or '')[:60]!r} packs={[p.id for p in packs]}",
    )

    # Widen freshness + force volume when dry
    effective_since = since
    if dry_streak >= 1:
        effective_since = "7d" if dry_streak == 1 else "14d"
    do_volume = (
        force_volume
        if force_volume is not None
        else (volume and (cycle % 3 == 0 or dry_streak >= 1))
    )

    strategies_run: list[str] = []
    strategy_results: dict[str, Any] = {}
    all_jobs: list[dict[str, Any]] = []
    improvements: list[str] = []

    if dry_streak > 0:
        improvements.append(
            f"dry_streak={dry_streak} → mode={pack_mode} packs={len(packs)} since={effective_since}"
        )
        log.info(
            "Auto-improve: dry_streak=%s mode=%s packs=%s since=%s volume=%s",
            dry_streak,
            pack_mode,
            [p.id for p in packs],
            effective_since,
            do_volume,
        )

    from agent.profile.match import profile_is_software

    # Arbeitnow/RemoteOK/visa boards are software-heavy firehoses.
    # Only run them when the dashboard profile is actually a software hunt.
    is_software_profile = profile_is_software(profile)
    if not is_software_profile:
        note(
            "Non-software profile — skipping visa/RemoteOK/ATS software firehose; "
            "using Looking-for packs + JobSpy + Google dorks"
        )
        improvements.append("skip_software_firehose")

    # --- Strategy 1: freehire packs ---
    _run_freehire_packs(
        store,
        packs,
        timeout=freehire_timeout,
        strategies_run=strategies_run,
        strategy_results=strategy_results,
        all_jobs=all_jobs,
        pack_pages=state.setdefault("pack_pages", {}),
    )

    # --- Strategy 1b: JobSpy Indeed/LinkedIn (any profession — Job-API style) ---
    jobspy_queries = []
    for p in packs:
        q = (getattr(p, "jobspy_query", None) or getattr(p, "freehire_q", None) or "").strip()
        if q and q not in jobspy_queries:
            jobspy_queries.append(q)
    if not jobspy_queries and (profile.looking_for or "").strip():
        jobspy_queries = [(profile.looking_for or "").strip()[:200]]
    abroad_modes = {m.lower() for m in (getattr(profile, "abroad_modes", None) or [])}
    if jobspy_queries and abroad_modes:
        strategies_run.append("jobspy_profile")
        try:
            # Hours from since like "3d" → 72h (fallback 14d)
            hours = 336
            try:
                if str(effective_since).endswith("d"):
                    hours = max(24, int(str(effective_since)[:-1]) * 24)
            except ValueError:
                pass
            js_jobs = _jobspy_profile_search(
                queries=jobspy_queries,
                limit=max(limit, 40),
                timeout=jobspy_timeout,
                hours_old=hours,
            )
            for j in js_jobs:
                j.setdefault("source", j.get("source") or "jobspy")
                j["approach"] = "jobspy_profile"
            all_jobs.extend(js_jobs)
            strategy_results["jobspy_profile"] = {"ok": True, "hits": len(js_jobs)}
            store.record_search_query(
                query_id="jobspy_profile",
                engine="jobspy",
                query_text=" | ".join(jobspy_queries)[:240],
                hits=len(js_jobs),
                new_hits=0,
                notes="indeed+linkedin profile search",
            )
            log.info("jobspy_profile → %s jobs", len(js_jobs))
            note(f"JobSpy (Indeed/LinkedIn) → {len(js_jobs)} hits")
        except Exception as exc:  # noqa: BLE001
            log.warning("jobspy_profile failed: %s", exc)
            strategy_results["jobspy_profile"] = {"ok": False, "error": str(exc)}
            store.record_source_run("jobspy_profile", success=False, error=str(exc))

    # --- Strategy 1b2: the user's current country, every work mode they picked ---
    home_iso = profile.home_iso() if hasattr(profile, "home_iso") else ""
    home_modes = {m.lower() for m in (getattr(profile, "home_modes", None) or [])}
    if home_iso and home_modes and jobspy_queries:
        from job_scraper.engine.markets import country_name, indeed_country
        from job_scraper.engine.normalize import detect_country

        indeed_name = indeed_country(home_iso)
        home_name = country_name(home_iso)
        loc = (profile.location or "").strip()
        where = loc if loc and detect_country(loc) == home_iso else home_name
        strategies_run.append("jobspy_home")
        try:
            home_jobs = _jobspy_profile_search(
                queries=jobspy_queries,
                limit=max(limit, 40),
                timeout=jobspy_timeout,
                sites="indeed,linkedin" if indeed_name else "linkedin",
                countries=indeed_name or "none",
                country_indeed=indeed_name or "USA",
                location=where,
                remote=home_modes == {"remote"},
                tag="jobspy_home",
            )
            for j in home_jobs:
                j.setdefault("source", "jobspy_home")
                j["approach"] = "jobspy_home"
                j.setdefault("country", home_name)
            all_jobs.extend(home_jobs)
            strategy_results["jobspy_home"] = {
                "ok": True, "hits": len(home_jobs), "country": home_name, "location": where,
                "modes": sorted(home_modes),
            }
            store.record_search_query(
                query_id="jobspy_home",
                engine="jobspy",
                query_text=f"{' | '.join(jobspy_queries)[:160]} @ {where}",
                hits=len(home_jobs),
                new_hits=0,
                notes=f"home country {home_name}, modes {','.join(sorted(home_modes))}",
            )
            note(f"Home country ({home_name}) → {len(home_jobs)} hits")
        except Exception as exc:  # noqa: BLE001
            log.warning("jobspy_home failed: %s", exc)
            strategy_results["jobspy_home"] = {"ok": False, "error": str(exc)}

    # --- Strategy 1c: Google dorks (site: LinkedIn / Indeed / ATS) — any profession ---
    if google_dork:
        strategies_run.append("google_dork")
        try:
            gd_jobs = _google_dork_search(
                looking_for=str(getattr(profile, "looking_for", "") or ""),
                titles=list(getattr(profile, "target_titles", None) or []),
                markets=list(getattr(profile, "markets", None) or []),
                limit=max(limit, 30),
                timeout=google_dork_timeout,
            )
            for j in gd_jobs:
                j.setdefault("source", j.get("source") or "google_dork")
                j["approach"] = "google_dork"
            all_jobs.extend(gd_jobs)
            strategy_results["google_dork"] = {"ok": True, "hits": len(gd_jobs)}
            store.record_search_query(
                query_id="google_dork",
                engine="google_dork",
                query_text=str(getattr(profile, "looking_for", "") or "")[:240],
                hits=len(gd_jobs),
                new_hits=0,
                notes="site: linkedin/indeed/ats dorks",
            )
            log.info("google_dork → %s jobs", len(gd_jobs))
            note(f"Google dorks → {len(gd_jobs)} hits")
        except Exception as exc:  # noqa: BLE001
            log.warning("google_dork failed: %s", exc)
            strategy_results["google_dork"] = {"ok": False, "error": str(exc)}
            store.record_source_run("google_dork", success=False, error=str(exc))

    # --- Strategy 1d: LinkedIn depth (Path A remote + Path B hubs; queries from the profile) ---
    if linkedin_depth:
        strategies_run.append("linkedin_depth")
        try:
            from agent.discovery.jobs.linkedin_depth import run_linkedin_depth

            li_res = run_linkedin_depth(
                cycle=cycle,
                dry_streak=dry_streak,
                max_queries=linkedin_max_queries
                + (2 if dry_streak >= 1 else 0)
                + (2 if dry_streak >= 2 else 0),
                path_a_n=3 if dry_streak == 0 else 4,
                path_b_n=3 if dry_streak == 0 else 4,
                timeout=linkedin_timeout,
                profile=profile,
            )
            li_jobs = list(li_res.get("jobs") or [])
            for j in li_jobs:
                j.setdefault("source", j.get("source") or "linkedin")
                j["approach"] = j.get("approach") or "linkedin_depth"
            all_jobs.extend(li_jobs)
            strategy_results["linkedin_depth"] = {
                "ok": bool(li_res.get("ok")),
                "hits": len(li_jobs),
                "queries": li_res.get("queries") or [],
                "skipped": li_res.get("skipped"),
                "per_query": li_res.get("per_query") or {},
            }
            store.record_search_query(
                query_id="linkedin_depth",
                engine="linkedin",
                query_text=" | ".join(str(q) for q in (li_res.get("queries") or [])[:4])[:240],
                hits=len(li_jobs),
                new_hits=0,
                notes=f"path A+B depth dry={dry_streak}",
            )
            note(f"LinkedIn depth → {len(li_jobs)} jobs")
            log.info("linkedin_depth → %s jobs", len(li_jobs))
        except Exception as exc:  # noqa: BLE001
            note(f"LinkedIn depth failed: {str(exc)[:200]}")
            log.warning("linkedin_depth failed: %s", exc)
            strategy_results["linkedin_depth"] = {"ok": False, "error": str(exc)}
    else:
        strategy_results["linkedin_depth"] = {"ok": True, "skipped": True, "reason": "disabled"}

    # --- Strategy 1e: optional AI listing assist (needs API key) ---
    # AI suggests queries + filters real search hits; never invents URLs.
    try:
        from agent.discovery.jobs.ai_listings import ai_enabled, run_ai_listing_assist

        if ai_enabled():
            strategies_run.append("ai_listings")
            try:
                from agent.discovery.jobs.ai_listings import ai_provider_label

                note(f"AI listings starting ({ai_provider_label()}) — watch Logs for Gemini steps")
                ai_res = run_ai_listing_assist(
                    get_active_profile(refresh=True),
                    limit=max(limit, 20),
                    max_queries=8,
                )
                ai_jobs = list(ai_res.get("hits") or [])
                for j in ai_jobs:
                    j.setdefault("source", "ai_listings")
                    j["approach"] = "ai_listings"
                all_jobs.extend(ai_jobs)
                strategy_results["ai_listings"] = {
                    "ok": bool(ai_res.get("ok")),
                    "hits": len(ai_jobs),
                    "queries": ai_res.get("queries") or [],
                    "provider": ai_res.get("provider"),
                }
                note(
                    f"AI listings → {len(ai_jobs)} hits via {ai_res.get('provider') or 'AI'} "
                    f"(queries={len(ai_res.get('queries') or [])}, "
                    f"raw_search={ai_res.get('raw_search_hits', 0)})"
                )
                log.info("ai_listings → %s jobs", len(ai_jobs))
                store.record_search_query(
                    query_id="ai_listings",
                    engine="ai_assist",
                    query_text=" | ".join(str(q) for q in (ai_res.get("queries") or [])[:3])[:240],
                    hits=len(ai_jobs),
                    new_hits=0,
                    notes=f"provider={ai_res.get('provider')}; real URLs only",
                )
            except Exception as exc:  # noqa: BLE001
                note(f"AI listings failed: {str(exc)[:200]}")
                log.warning("ai_listings failed: %s", exc)
                strategy_results["ai_listings"] = {"ok": False, "error": str(exc)}
        else:
            note("AI listings skipped — no GEMINI_API_KEY / OPENAI_API_KEY in .env")
            strategy_results["ai_listings"] = {
                "ok": True,
                "skipped": True,
                "reason": "no_api_key",
            }
    except Exception as exc:  # noqa: BLE001
        log.debug("ai_listings unavailable: %s", exc)

    # --- Strategy 2: visa_discover fast (software profiles only) ---
    if is_software_profile:
        strategies_run.append("visa_fast")
        try:
            fast_jobs = _visa_discover(
                limit=limit + (10 if dry_streak else 0),
                since=effective_since,
                volume=False,
                timeout=visa_fast_timeout,
                tag="fast",
                sources="arbeitnow,landingjobs,remoteok,himalayas,jobicy",
            )
            for j in fast_jobs:
                j.setdefault("source", j.get("source") or "visa_fast")
                j["approach"] = "visa_ats"
            all_jobs.extend(fast_jobs)
            strategy_results["visa_fast"] = {"ok": True, "hits": len(fast_jobs)}
            store.record_search_query(
                query_id="visa_fast",
                engine="visa_discover",
                query_text=f"fast path-ab since={effective_since}",
                hits=len(fast_jobs),
                new_hits=0,
                notes="fast Path A/B",
            )
            log.info("visa_fast → %s jobs", len(fast_jobs))
        except Exception as exc:  # noqa: BLE001
            log.warning("visa_fast failed: %s", exc)
            strategy_results["visa_fast"] = {"ok": False, "error": str(exc)}
            store.record_source_run("visa_fast", success=False, error=str(exc))

    # --- Strategy 3: volume ---
    if is_software_profile and do_volume:
        strategies_run.append("visa_volume")
        try:
            # When dry, prefer lighter boards (avoid JobSpy 420s hang)
            vol_sources = None
            vol_timeout = visa_volume_timeout
            use_full_volume = True
            if dry_streak >= 1:
                vol_sources = (
                    "arbeitnow,remoteok,weworkremotely,landingjobs,"
                    "himalayas,jobicy,workingnomads,hackernews_whoishiring"
                )
                vol_timeout = min(visa_volume_timeout, 300)
                use_full_volume = False
            vol_jobs = _visa_discover(
                limit=max(limit, 30) + (dry_streak * 5),
                since=effective_since,
                volume=use_full_volume,
                timeout=vol_timeout,
                tag="volume",
                sources=vol_sources,
            )
            for j in vol_jobs:
                j.setdefault("source", j.get("source") or "visa_volume")
                j["approach"] = "visa_volume"
            all_jobs.extend(vol_jobs)
            strategy_results["visa_volume"] = {"ok": True, "hits": len(vol_jobs)}
            log.info("visa_volume → %s jobs", len(vol_jobs))
        except Exception as exc:  # noqa: BLE001
            log.warning("visa_volume failed: %s", exc)
            strategy_results["visa_volume"] = {"ok": False, "error": str(exc)}
            store.record_source_run("visa_volume", success=False, error=str(exc))

    # --- Strategy 4: board scrape if thin raw pool (software profiles only) ---
    if is_software_profile and (len(_dedupe_jobs(all_jobs)) < 8 or dry_streak >= 2):
        strategies_run.append("board_light")
        try:
            board_jobs = _board_scrape(
                limit=min(30, limit + 10),
                since="14d" if dry_streak >= 2 else "7d",
                timeout=board_timeout,
            )
            for j in board_jobs:
                j.setdefault("source", j.get("source") or "board_scrape")
                j["approach"] = "board_light"
            all_jobs.extend(board_jobs)
            strategy_results["board_light"] = {"ok": True, "hits": len(board_jobs)}
            log.info("board_light → %s jobs", len(board_jobs))
        except Exception as exc:  # noqa: BLE001
            log.warning("board_light failed: %s", exc)
            strategy_results["board_light"] = {"ok": False, "error": str(exc)}

    # --- Strategy: employer-registry sweep (rotating slice of ~29k ATS boards) ---
    reg_cfg = _quality_config("registry_sweep")
    if is_software_profile and reg_cfg.get("enabled", True):
        strategies_run.append("registry_sweep")
        scrape_start("registry_sweep", note=f"boards_per_cycle={reg_cfg.get('boards_per_cycle', 250)}")
        try:
            reg = _registry_sweep(reg_cfg)
            reg_jobs = list(reg.get("jobs") or [])
            for j in reg_jobs:
                j.setdefault("source", "registry_sweep")
                j["approach"] = "registry_sweep"
            all_jobs.extend(reg_jobs)
            strategy_results["registry_sweep"] = {"ok": True, "hits": len(reg_jobs), **(reg.get("meta") or {})}
            scrape_done("registry_sweep", hits=len(reg_jobs), samples=reg_jobs)
            note(f"Registry sweep → {len(reg_jobs)} jobs {reg.get('meta') or ''}")
        except Exception as exc:  # noqa: BLE001
            log.warning("registry_sweep failed: %s", exc)
            scrape_done("registry_sweep", error=str(exc))
            strategy_results["registry_sweep"] = {"ok": False, "error": str(exc)}

    # --- Strategy: 'We are hiring' social posts with a published email/phone ---
    # LinkedIn posts via free search (no login), Telegram channels, Mastodon, Bluesky
    hp_cfg = _hiring_posts_config()
    if hp_cfg.get("enabled", True):
        strategies_run.append("hiring_posts")
        scrape_start("hiring_posts", note="LinkedIn posts (search) + Telegram + Mastodon + Bluesky")
        try:
            from agent.discovery.jobs.hiring_posts import find_hiring_posts

            hp = find_hiring_posts(config=hp_cfg, cursor=cycle)
            hp_jobs = list(hp.get("jobs") or [])
            all_jobs.extend(hp_jobs)
            strategy_results["hiring_posts"] = {"ok": True, "hits": len(hp_jobs), "per_source": hp.get("per_source")}
            scrape_done("hiring_posts", hits=len(hp_jobs), samples=hp_jobs)
            note(f"Hiring posts → {len(hp_jobs)} with email/phone {hp.get('per_source') or ''}")
        except Exception as exc:  # noqa: BLE001
            scrape_done("hiring_posts", error=str(exc))
            strategy_results["hiring_posts"] = {"ok": False, "error": str(exc)}

    note(f"jobs raw pool={len(all_jobs)} before gate (strategies={strategies_run})")
    jobs, gated, result = _gate_and_upsert(
        store,
        all_jobs,
        history_summary=(
            f"intelligent cycle={cycle} dry={dry_streak} mode={pack_mode} "
            f"packs={[p.id for p in packs]}"
        ),
        profile=profile,
    )
    added = int(result.get("added") or 0)

    # --- Self-heal: if still 0 NEW, escalate once more in this cycle ---
    if added == 0:
        improvements.append("same_cycle_escalation")
        log.info("Auto-improve: 0 new — same-cycle escalation")
        extra_packs, _, _ = pick_profile_packs(
            new_cursor,
            dry_streak=max(dry_streak, 2),
            base_n=4,
            profile=profile,
        )
        extra_packs = [p for p in extra_packs if p.id not in {x.id for x in packs}]
        if extra_packs:
            _run_freehire_packs(
                store,
                extra_packs[:3],
                timeout=freehire_timeout,
                strategies_run=strategies_run,
                strategy_results=strategy_results,
                all_jobs=all_jobs,
                pack_pages=state.setdefault("pack_pages", {}),
            )
        # Wider JobSpy sweep for any profession when still dry
        if jobspy_queries:
            strategies_run.append("jobspy_escalate")
            try:
                more_js = _jobspy_profile_search(
                    queries=jobspy_queries,
                    limit=50,
                    timeout=jobspy_timeout,
                    hours_old=14 * 24,
                    countries="USA,UK,Canada,Germany,Netherlands,UAE,Australia,Ireland",
                )
                for j in more_js:
                    j.setdefault("source", j.get("source") or "jobspy")
                    j["approach"] = "jobspy_escalate"
                all_jobs.extend(more_js)
                strategy_results["jobspy_escalate"] = {"ok": True, "hits": len(more_js)}
                log.info("jobspy_escalate → %s jobs", len(more_js))
            except Exception as exc:  # noqa: BLE001
                log.warning("jobspy_escalate failed: %s", exc)
                strategy_results["jobspy_escalate"] = {"ok": False, "error": str(exc)}

        # Wider API sweep (software profiles only — otherwise more SE noise)
        if is_software_profile:
            strategies_run.append("visa_fast_escalate")
            try:
                more = _visa_discover(
                    limit=40,
                    since="14d",
                    volume=False,
                    timeout=visa_fast_timeout,
                    tag="fast_esc",
                    sources=(
                        "arbeitnow,landingjobs,remoteok,weworkremotely,"
                        "himalayas,jobicy,workingnomads,hackernews_whoishiring"
                    ),
                )
                for j in more:
                    j.setdefault("source", j.get("source") or "visa_fast_escalate")
                    j["approach"] = "visa_escalate"
                all_jobs.extend(more)
                strategy_results["visa_fast_escalate"] = {"ok": True, "hits": len(more)}
                log.info("visa_fast_escalate → %s jobs", len(more))
            except Exception as exc:  # noqa: BLE001
                log.warning("visa_fast_escalate failed: %s", exc)
                strategy_results["visa_fast_escalate"] = {"ok": False, "error": str(exc)}

        # LinkedIn deeper slice on same-cycle 0-NEW escalation
        if linkedin_depth:
            strategies_run.append("linkedin_depth_escalate")
            try:
                from agent.discovery.jobs.linkedin_depth import run_linkedin_depth

                li_more = run_linkedin_depth(
                    cycle=cycle + 17,
                    dry_streak=max(dry_streak, 2),
                    max_queries=min(10, linkedin_max_queries + 4),
                    path_a_n=4,
                    path_b_n=5,
                    timeout=linkedin_timeout,
                    profile=profile,
                )
                for j in li_more.get("jobs") or []:
                    j.setdefault("source", j.get("source") or "linkedin")
                    j["approach"] = "linkedin_escalate"
                all_jobs.extend(li_more.get("jobs") or [])
                strategy_results["linkedin_depth_escalate"] = {
                    "ok": True,
                    "hits": len(li_more.get("jobs") or []),
                    "queries": li_more.get("queries") or [],
                }
                log.info(
                    "linkedin_depth_escalate → %s jobs",
                    len(li_more.get("jobs") or []),
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("linkedin_depth_escalate failed: %s", exc)
                strategy_results["linkedin_depth_escalate"] = {
                    "ok": False,
                    "error": str(exc),
                }

        jobs, gated, result = _gate_and_upsert(
            store,
            all_jobs,
            history_summary=f"intelligent cycle={cycle} ESCALATED dry={dry_streak}",
            profile=profile,
        )
        added = int(result.get("added") or 0)
        if added > 0:
            improvements.append(f"escalation_recovered_added={added}")
            log.info("Auto-improve recovered %s new listings", added)

    store.record_source_run(
        "intelligent_jobs",
        success=True,
        new_records=added,
        duplicates=int(result.get("updated") or 0),
    )

    # Pack stats + kept attribution
    pack_stats = state.setdefault("pack_stats", {})
    kept_by_pack: dict[str, int] = {}
    for rec in gated.kept:
        src = str(rec.source_name or "")
        if src.startswith("freehire:"):
            pid = src.split(":", 1)[1]
            kept_by_pack[pid] = kept_by_pack.get(pid, 0) + 1
    for pack in packs:
        st = pack_stats.setdefault(pack.id, {"runs": 0, "hits": 0, "kept": 0})
        st["runs"] = int(st.get("runs") or 0) + 1
        pack_hits = int((strategy_results.get(pack.id) or {}).get("hits") or 0)
        st["hits"] = int(st.get("hits") or 0) + pack_hits
        st["kept"] = int(st.get("kept") or 0) + int(kept_by_pack.get(pack.id) or 0)

    new_dry = 0 if added > 0 else dry_streak + 1
    state["pack_cursor"] = new_cursor
    state["cycle"] = cycle
    state["dry_streak"] = new_dry
    state["last_strategies"] = strategies_run
    state["last_improvements"] = improvements
    state["last_run"] = datetime.now().isoformat()
    state["last_fetched"] = len(jobs)
    state["last_kept"] = len(gated.kept)
    state["last_added"] = added
    state["pack_mode"] = pack_mode
    _save_search_state(state)

    save_summary(
        added=added,
        updated=int(result.get("updated") or 0),
        kept=len(gated.kept),
        dropped=len(gated.dropped),
    )
    engine_done(
        "jobs",
        f"cycle={cycle} added={added} kept={len(gated.kept)} dry_streak={new_dry}",
    )

    return {
        "ok": True,
        "mode": "intelligent_multi_strategy",
        "cycle": cycle,
        "dry_streak": new_dry,
        "pack_mode": pack_mode,
        "auto_improve": improvements,
        "packs": [p.id for p in packs],
        "strategies": strategies_run,
        "strategy_results": strategy_results,
        "fetched": len(jobs),
        "kept": len(gated.kept),
        "dropped": len(gated.dropped),
        "gate": gated.stats,
        "volume_this_cycle": do_volume,
        "since": effective_since,
        **result,
    }
