"""Multi-strategy intelligent job discovery → Excel.

Approaches (rotated each cycle):
  1. freehire — fast API + rotating keyword packs
  1b. LinkedIn depth — Path A remote + Path B sponsor hubs (rotated, low volume)
  2. visa_discover (ATS+Arbeitnow) — medium, Path A/B classified
  3. visa_discover --volume — JobSpy/RemoteOK/WWR (heavier, every Nth cycle)
  4. board_scrape — owned ATS deep crawl (optional light pass)

Never blocks the agent loop on a single 15-minute legacy scrape.
"""

from __future__ import annotations

import time

import json
import logging
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

from agent.activity_log import engine_done, engine_start, note, save_summary, scrape_done, scrape_start
from agent.discovery.jobs.freehire_source import run_freehire_pack
from agent.discovery.jobs.query_packs import pick_packs_for_dry_streak
from agent.models.opportunity import (
    OpportunityRecord,
    make_opportunity_id,
    now_discovered,
)
from agent.quality.pipeline import apply_quality_gates
from agent.scoring.scores import score_job
from agent.storage.excel_store import ExcelStore

ROOT = Path(__file__).resolve().parents[3]
STATE_PATH = ROOT / "logs" / "agent_search_state.json"
log = logging.getLogger("opportunity_agent")


def _load_search_state() -> dict[str, Any]:
    if STATE_PATH.is_file():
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


def _save_search_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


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
    out_path = ROOT / "logs" / f"agent_visa_{tag}.json"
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
    out_path = ROOT / "logs" / "agent_board_light.json"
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


# Hard time limits for slow strategies. They normally take 1–4 minutes; without a
# limit one stuck web search froze the whole agent and the cycle's jobs were never saved.
STRATEGY_MAX_SECONDS = {"registry_sweep": 600, "hiring_posts": 600}
_RUNNING: dict[str, Any] = {}


class StrategyTimeout(RuntimeError):
    pass


def _with_deadline(name: str, fn: Any, *args: Any, seconds: float | None = None, **kwargs: Any) -> Any:
    """Run ``fn`` but give up after ``seconds``; the agent moves on and saves what it has.

    Python cannot kill a thread, so a stuck call keeps running in the background
    (daemon) — and the strategy is skipped until it finishes, never run twice at once.
    """
    import threading

    limit = float(seconds or STRATEGY_MAX_SECONDS.get(name, 600))
    prev = _RUNNING.get(name)
    if prev is not None and prev.is_alive():
        raise StrategyTimeout(f"{name}: previous run still stuck — skipped this cycle")
    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["value"] = fn(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    t = threading.Thread(target=_target, name=f"strategy-{name}", daemon=True)
    _RUNNING[name] = t
    t.start()
    t.join(limit)
    if t.is_alive():
        raise StrategyTimeout(f"{name}: no result after {int(limit)}s — skipped (network stuck?)")
    if "error" in box:
        raise box["error"]
    return box.get("value")


HN_HIRING_EVERY_HOURS = 6


def _hn_hiring_due() -> bool:
    """The monthly threads change slowly; read them at most every few hours."""
    from agent.profile.workspace import workspace_dir

    stamp = workspace_dir() / "tmp" / ".last_hn_hiring"
    try:
        if time.time() - stamp.stat().st_mtime < HN_HIRING_EVERY_HOURS * 3600:
            return False
    except OSError:
        pass
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(str(int(time.time())), encoding="utf-8")
    except OSError:
        pass
    return True


def _hn_hiring_global() -> list[dict[str, Any]]:
    """All posts in the last two "Who is hiring?" threads open worldwide or with visa.
    No role filter here — the profile title filter in the quality gate decides."""
    from job_scraper.engine.sources.hackernews_whoishiring import HackerNewsWhoIsHiringSource

    res = HackerNewsWhoIsHiringSource().fetch(role_filter=False, max_jobs=800, global_only=True, threads=2)
    out = []
    for j in res.jobs:
        d = j.to_dict()
        d["source"] = "hn_hiring"
        d["approach"] = "hn_hiring"
        out.append(d)
    return out


DORKS_PER_ROUND = 8


def _google_dork_round(cycle: int) -> dict[str, Any]:
    """Profile-built site: searches (LinkedIn Jobs, Indeed, Greenhouse, Lever, Ashby,
    Workable, careers pages). Each round takes the next 8 from the pool so the whole
    pool is covered every few rounds instead of repeating the same searches."""
    from agent.discovery.jobs.google_dorks import build_dork_pool, pick_dorks, run_google_dork_search
    from agent.profile.loader import get_active_profile

    pool = build_dork_pool(get_active_profile())
    dorks = pick_dorks(pool, cycle, DORKS_PER_ROUND)
    out = run_google_dork_search(dorks=dorks, limit=40, per_dork=8, max_dorks=DORKS_PER_ROUND)
    out["pool_size"] = len(pool)
    return out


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
                pack_pages[pack.id] = 1 if (not fr.get("hits") or page >= 6) else page + 1
            strategy_results[pack.id] = {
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
) -> tuple[list[dict[str, Any]], Any, dict[str, Any]]:
    jobs = _dedupe_jobs(all_jobs)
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


def run_job_discovery(
    store: ExcelStore | None = None,
    *,
    limit: int = 25,
    since: str = "2d",
    volume: bool = True,
    packs_per_cycle: int = 3,
    freehire_timeout: int = 90,
    visa_fast_timeout: int = 240,
    visa_volume_timeout: int = 420,
    board_timeout: int = 300,
    force_volume: bool | None = None,
    linkedin_depth: bool = True,
    linkedin_max_queries: int = 6,
    linkedin_timeout: int = 60,
) -> dict[str, Any]:
    """Intelligent multi-approach discovery with auto-improve when finds dry up."""
    store = store or ExcelStore()
    store.ensure_workbook()
    state = _load_search_state()
    cycle = int(state.get("cycle") or 0) + 1
    cursor = int(state.get("pack_cursor") or 0)
    dry_streak = int(state.get("dry_streak") or 0)

    packs, new_cursor, pack_mode = pick_packs_for_dry_streak(
        cursor,
        dry_streak=dry_streak,
        pack_stats=state.get("pack_stats") or {},
        base_n=packs_per_cycle,
    )
    engine_start(
        "jobs",
        f"cycle={cycle} dry_streak={dry_streak} mode={pack_mode} packs={[p.id for p in packs]}",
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

    # --- Strategy 1b: LinkedIn depth (Path A remote + Path B hubs) ---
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

    # --- Strategy 1c: optional AI listing assist (needs API key) ---
    # AI suggests queries + filters real search hits; never invents URLs.
    try:
        from agent.discovery.jobs.ai_listings import ai_enabled, run_ai_listing_assist
        from agent.profile.loader import get_active_profile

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
    is_software = False
    try:
        from agent.profile.match import profile_is_software
        from agent.profile.loader import get_active_profile as _gap

        is_software = profile_is_software(_gap(refresh=True))
    except Exception:  # noqa: BLE001
        is_software = False

    if is_software:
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
    else:
        note("Non-software profile — skipping visa/RemoteOK software firehose")
        strategy_results["visa_fast"] = {"ok": True, "skipped": True, "reason": "non_software"}

    # --- Strategy 3: volume (software only) ---
    if is_software and do_volume:
        strategies_run.append("visa_volume")
        try:
            # When dry, prefer lighter boards (avoid JobSpy 420s hang)
            vol_sources = None
            vol_timeout = visa_volume_timeout
            use_full_volume = True
            if dry_streak >= 1:
                vol_sources = (
                    "arbeitnow,remoteok,weworkremotely,landingjobs,"
                    "himalayas,jobicy,workingnomads,hackernews_whoishiring,hn_jobs,rss_boards,getonboard"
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

    # --- Strategy 4: board scrape if thin raw pool (software only) ---
    if is_software and (len(_dedupe_jobs(all_jobs)) < 8 or dry_streak >= 2):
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

    # --- Strategy: HN "Who is hiring?" — every post open worldwide / with visa ---
    # (this + last month's thread; companies often publish a direct email)
    if bool(_quality_config("google_dork").get("enabled", True)):
        strategies_run.append("google_dork")
        scrape_start("google_dork", note=f"{DORKS_PER_ROUND} site: searches from your profile (rotating)")
        try:
            gd = _with_deadline("google_dork", _google_dork_round, cycle, seconds=600)
            gd_jobs = list(gd.get("hits") or [])
            all_jobs.extend(gd_jobs)
            strategy_results["google_dork"] = {
                "ok": True,
                "hits": len(gd_jobs),
                "backends": gd.get("backends") or [],
                "pool": gd.get("pool_size"),
            }
            empty_all = not gd_jobs and (gd.get("errors") or [])
            scrape_done(
                "google_dork",
                hits=len(gd_jobs),
                samples=gd_jobs,
                errors=list(gd.get("errors") or []) if empty_all else None,
            )
        except Exception as exc:  # noqa: BLE001
            scrape_done("google_dork", error=str(exc))
            strategy_results["google_dork"] = {"ok": False, "error": str(exc)}

    if _hn_hiring_due():
        strategies_run.append("hn_hiring")
        scrape_start("hn_hiring", note="HN Who is hiring? (2 threads) — REMOTE global / visa posts")
        try:
            hn_jobs = _with_deadline("hn_hiring", _hn_hiring_global, seconds=300)
            all_jobs.extend(hn_jobs)
            strategy_results["hn_hiring"] = {"ok": True, "hits": len(hn_jobs)}
            scrape_done("hn_hiring", hits=len(hn_jobs), samples=hn_jobs)
        except Exception as exc:  # noqa: BLE001
            scrape_done("hn_hiring", error=str(exc))
            strategy_results["hn_hiring"] = {"ok": False, "error": str(exc)}

    # --- Strategy: employer-registry sweep (rotating slice of ~29k ATS boards) ---
    reg_cfg = _quality_config("registry_sweep")
    if is_software and reg_cfg.get("enabled", True):
        strategies_run.append("registry_sweep")
        scrape_start("registry_sweep", note=f"boards_per_cycle={reg_cfg.get('boards_per_cycle', 250)}")
        try:
            reg = _with_deadline(
                "registry_sweep", _registry_sweep, reg_cfg, seconds=reg_cfg.get("max_seconds")
            ) or {}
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

            hp = _with_deadline(
                "hiring_posts", find_hiring_posts, config=hp_cfg, cursor=cycle,
                seconds=hp_cfg.get("max_seconds"),
            ) or {}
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
    )
    added = int(result.get("added") or 0)

    # --- Self-heal: if still 0 NEW, escalate once more in this cycle ---
    if added == 0:
        improvements.append("same_cycle_escalation")
        log.info("Auto-improve: 0 new — same-cycle escalation")
        from agent.discovery.jobs.query_packs import pack_by_id

        extra_ids = [
            "emergency_visa_worldwide",
            "emergency_path_b_eu",
            "emergency_pk_local",
            "worldwide_remote",
            "visa_sponsor_react",
        ]
        extra_packs = [pack_by_id(i) for i in extra_ids]
        extra_packs = [p for p in extra_packs if p and p.id not in {x.id for x in packs}]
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
        # Wider API sweep (software only)
        if is_software:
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
