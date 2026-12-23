#!/usr/bin/env python3
"""CLI for the Excel-backed opportunity agent."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.discovery.agencies.collect import run_agency_discovery
from agent.discovery.clients.hunt import run_client_discovery
from agent.discovery.clients.ingest import ingest_leads_store
from agent.discovery.companies.careers import run_ats_deep_crawl
from agent.discovery.founders.collect import run_founder_discovery
from agent.discovery.recruiters.collect import run_recruiter_discovery
from agent.scheduler.runner import (
    AgentRunner,
    live_status,
    load_control,
    load_state,
    request_stop_agent,
    set_control,
    start_agent_process,
)
from agent.storage.excel_store import ExcelStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Excel-only opportunity discovery agent")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Create workbook + folders")
    sub.add_parser("status", help="Show agent + workbook stats")
    p_run = sub.add_parser("run-once", help="Run discovery once then exit")
    p_run.add_argument(
        "--engine",
        default="all",
        choices=[
            "all",
            "jobs",
            "ats",
            "leads",
            "clients",
            "founders",
            "recruiters",
            "agencies",
            "enrichment",
            "ingest_only",
        ],
    )
    sub.add_parser("start", help="Start background loop (blocking)")
    sub.add_parser("stop", help="Signal running agent to stop")
    sub.add_parser("pause", help="Pause background agent")
    sub.add_parser("resume", help="Resume background agent")
    sub.add_parser("run-now", help="Ask running agent to run all engines now")
    sub.add_parser("backup", help="Backup workbook")
    sub.add_parser("ingest-leads", help="Sync leads_store.json → Excel (quality-gated)")
    sub.add_parser("hunt-clients", help="Run worldwide client hunter once (HN+RemoteOK+Remotive)")
    sub.add_parser("daily-clients", help="Today's best few clients with a draft message each (nothing is sent)")
    p_mark = sub.add_parser("mark-client", help="Record what happened with a client lead")
    p_mark.add_argument("--id", required=True)
    p_mark.add_argument("--outcome", required=True, choices=["contacted", "replied", "call", "won", "lost", "skipped"])
    sub.add_parser("client-results", help="Replies, calls and wins by offer, market and source")
    sub.add_parser("hunt-founders", help="Run founder collector once (live YC + store)")
    sub.add_parser("hunt-recruiters", help="Run recruiter collector once")
    sub.add_parser("hunt-agencies", help="Run agency collector once (radar + store)")
    sub.add_parser("hunt-ats", help="Run ATS/careers deep crawl once")
    p_li = sub.add_parser(
        "hunt-linkedin",
        help="Run LinkedIn Path A/B depth search once (jobs → Excel)",
    )
    p_li.add_argument("--max-queries", type=int, default=8, help="Max LinkedIn queries this run")
    p_li.add_argument("--dry-streak", type=int, default=1, help="Widen packs as if dry (0–3)")
    sub.add_parser(
        "expire-stale",
        help="Mark listings older than 3 months as expired (LinkedIn age + posted date)",
    )
    sub.add_parser(
        "hunt-remote-companies",
        help="Add companies that hire remotely worldwide (Remote In Tech directory) to the Companies sheet",
    )
    sub.add_parser(
        "archive",
        help="Move expired/disqualified rows older than 7 days to <workbook>_archive.xlsx",
    )
    sub.add_parser(
        "repair-found-at",
        help="Fix bulk-identical Discovered/Found-at times from leads checked/published dates",
    )
    p_enrich = sub.add_parser(
        "enrich-contacts",
        help="Public contact-chain: site → /contact /about /team → published email/phone/WhatsApp",
    )
    p_enrich.add_argument("--limit", type=int, default=20, help="Max rows to enrich this run")
    p_enrich.add_argument("--clients", type=int, default=None, help="Rows reserved for client leads")
    p_enrich.add_argument("--search", type=int, default=None, help="Client rows that may web-search")
    p_fix = sub.add_parser(
        "fix-contacts",
        help="Clear platform emails (x@remoteok.com) and directory/CDN websites (dry run unless --apply)",
    )
    p_fix.add_argument("--apply", action="store_true", help="Write changes (backs up first)")
    p_rs = sub.add_parser(
        "rescreen",
        help="Re-run current quality rules over stored rows (dry run unless --apply)",
    )
    p_rs.add_argument("--apply", action="store_true", help="Write changes (backs up first)")
    p_rs.add_argument("--all-types", action="store_true", help="Also re-judge clients/founders/agencies")
    sub.add_parser("filter-audit", help="Show which title keywords keep / drop listings")
    p_reg = sub.add_parser("registry-sweep", help="Read the next slice of the employer registry (~29k ATS boards)")
    p_reg.add_argument("--boards", type=int, default=0, help="Boards this run (default: config)")
    p_reg.add_argument("--ingest", action="store_true", help="Gate and save hits to Excel (else print only)")
    sub.add_parser("registry-status", help="Registry rotation progress and dead/empty board counts")
    p_live = sub.add_parser("liveness", help="Check the best open listings are still open; expire closed ones")
    p_live.add_argument("--limit", type=int, default=25)
    p_rc = sub.add_parser("recheck", help="Re-judge Path C / thin rows against the full job page")
    p_rc.add_argument("--limit", type=int, default=40)
    p_rc.add_argument("--dry-run", action="store_true", help="Report only, write nothing")
    sub.add_parser("source-health", help="Paused / failing sources (circuit breakers)")
    sub.add_parser("source-yield", help="Per source: seen, kept, Apply+ rows, contacts, acted on")
    sub.add_parser("calibrate", help="Does the fit band predict what you act on?")
    p_cov = sub.add_parser("coverage-check", help="Why would this listing be kept or dropped?")
    p_cov.add_argument("--title", required=True)
    p_cov.add_argument("--company", default="Example Co")
    p_cov.add_argument("--url", default="")
    p_cov.add_argument("--location", default="")
    p_cov.add_argument("--remote-type", default="")
    p_cov.add_argument("--description", default="", help="JD text, or @path/to/file.txt")
    p_dc = sub.add_parser("discover-companies", help="Promote employers with A/B rows to curated boards")
    p_dc.add_argument("--write", action="store_true", help="Append found boards to job_scraper/boards.json")
    sub.add_parser("follow-ups", help="Applications waiting 7+ / 14+ days for a reply")
    sub.add_parser("title-suggestions", help="Common titles the filter keeps rejecting")
    p_apply = sub.add_parser(
        "apply-assist",
        help="Build review-only apply packet (open URL + draft); never auto-submits",
    )
    p_apply.add_argument("--id", required=True, help="Opportunity ID from Excel")
    p_apply.add_argument("--open-url", action="store_true", help="Open apply URL in browser")
    p_apply.add_argument("--mailto", action="store_true", help="Open mail client draft")

    args = parser.parse_args(argv)
    store = ExcelStore()

    if args.cmd == "init":
        path = store.ensure_workbook()
        print(json.dumps({"workbook": str(path), "ok": True}))
        return 0
    if args.cmd == "status":
        store.ensure_workbook()
        print(
            json.dumps(
                {
                    "workbook": str(store.path),
                    "exists": store.path.is_file(),
                    "stats": store.get_statistics(),
                    "agent": live_status(),
                    "agent_state": load_state(),
                    "control": load_control(),
                },
                indent=2,
                default=str,
            )
        )
        return 0
    if args.cmd == "run-once":
        result = AgentRunner().run_once(args.engine)
        print(json.dumps(result, indent=2, default=str))
        return 0 if result else 1
    if args.cmd == "start":
        # Foreground loop (used by start_agent.bat / detached spawn)
        AgentRunner().loop()
        return 0
    if args.cmd == "stop":
        print(json.dumps(request_stop_agent(force=True), indent=2))
        return 0
    if args.cmd == "pause":
        set_control("pause")
        print('{"ok": true, "command": "pause"}')
        return 0
    if args.cmd == "resume":
        set_control("run")
        print('{"ok": true, "command": "run"}')
        return 0
    if args.cmd == "run-now":
        if not live_status().get("alive"):
            start_agent_process()
        set_control("run_now")
        print('{"ok": true, "command": "run_now"}')
        return 0
    if args.cmd == "backup":
        path = store.backup("manual")
        print(json.dumps({"backup": str(path)}))
        return 0
    if args.cmd == "ingest-leads":
        print(json.dumps(ingest_leads_store(store), indent=2))
        return 0
    if args.cmd == "hunt-clients":
        print(json.dumps(run_client_discovery(store), indent=2, default=str))
        return 0
    if args.cmd in ("daily-clients", "mark-client", "client-results"):
        from agent.quality import client_focus as cf

        rows = store.load_all_opportunities()
        if args.cmd == "mark-client":
            rec = next((r for r in rows if r.id == args.id), None)
            ok = rec is not None and cf.mark_outcome(store, rec, args.outcome)
            print(json.dumps({"ok": ok, "id": args.id, "outcome": args.outcome}))
            return 0 if ok else 1
        if args.cmd == "client-results":
            report = {**cf.outcome_report(rows), "follow_ups_due": cf.follow_ups_due(rows)}
        else:
            report = cf.daily_shortlist(rows)
            report["picks"] = [p.to_dict() for p in report["picks"]]
        print(json.dumps(report, indent=2, default=str))
        return 0
    if args.cmd == "hunt-founders":
        print(json.dumps(run_founder_discovery(store), indent=2, default=str))
        return 0
    if args.cmd == "hunt-recruiters":
        print(json.dumps(run_recruiter_discovery(store), indent=2, default=str))
        return 0
    if args.cmd == "hunt-agencies":
        print(json.dumps(run_agency_discovery(store), indent=2, default=str))
        return 0
    if args.cmd == "hunt-ats":
        print(json.dumps(run_ats_deep_crawl(store), indent=2, default=str))
        return 0
    if args.cmd == "hunt-linkedin":
        from agent.discovery.jobs.ingest import _gate_and_upsert
        from agent.discovery.jobs.linkedin_depth import run_linkedin_depth

        store.ensure_workbook()
        li = run_linkedin_depth(
            cycle=1,
            dry_streak=int(args.dry_streak),
            max_queries=int(args.max_queries),
            path_a_n=4,
            path_b_n=4,
        )
        jobs = list(li.get("jobs") or [])
        _jobs, gated, result = _gate_and_upsert(
            store,
            jobs,
            history_summary="hunt-linkedin depth Path A+B",
        )
        print(
            json.dumps(
                {
                    "ok": True,
                    "linkedin": {
                        "hits": li.get("hits"),
                        "queries": li.get("queries"),
                        "per_query": li.get("per_query"),
                    },
                    "kept": len(gated.kept),
                    "dropped": len(gated.dropped),
                    **result,
                },
                indent=2,
                default=str,
            )
        )
        return 0
    if args.cmd == "rescreen":
        from agent.quality.rescreen import rescreen

        print(json.dumps(rescreen(store, apply=bool(args.apply), include_non_jobs=bool(args.all_types)), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "filter-audit":
        from agent.quality.screening import audit_path

        path = audit_path()
        if not path.is_file():
            print(json.dumps({"ok": False, "error": "no audit yet — run a jobs cycle first", "path": str(path)}))
            return 1
        print(path.read_text(encoding="utf-8"))
        return 0
    if args.cmd in (
        "registry-sweep",
        "registry-status",
        "recheck",
        "source-health",
        "source-yield",
        "liveness",
        "calibrate",
        "coverage-check",
        "discover-companies",
        "follow-ups",
        "title-suggestions",
    ):
        from agent.quality import learn

        out: Any
        if args.cmd == "registry-sweep":
            from agent.discovery.jobs.ingest import _gate_and_upsert, _quality_config, _registry_sweep

            cfg = _quality_config("registry_sweep")
            if args.boards:
                cfg["boards_per_cycle"] = args.boards
            reg = _registry_sweep(cfg)
            out = {"meta": reg["meta"], "hits": len(reg["jobs"])}
            if args.ingest and reg["jobs"]:
                _jobs, gated, res = _gate_and_upsert(store, reg["jobs"], history_summary="registry sweep (cli)")
                out.update(kept=len(gated.kept), dropped=len(gated.dropped), **res)
            else:
                out["sample"] = [f"{h['company']} | {h['title']} | {h['location']}" for h in reg["jobs"][:15]]
        elif args.cmd == "recheck":
            from agent.quality.recheck import recheck_maybe

            out = recheck_maybe(store, per_cycle=args.limit, recheck_days=0, apply=not args.dry_run)
        elif args.cmd == "source-yield":
            from agent.quality.source_yield import source_yield_report

            out = source_yield_report(store)
        elif args.cmd == "source-health":
            from agent.net_health import breaker, online

            out = {"online": online(cache_seconds=0), "sources": breaker.status()}
        elif args.cmd == "registry-status":
            out = learn.registry_status()
        elif args.cmd == "liveness":
            from agent.quality.liveness_job import run_liveness

            out = run_liveness(store, per_cycle=args.limit, recheck_days=0)
        elif args.cmd == "calibrate":
            out = learn.calibrate(store)
        elif args.cmd == "coverage-check":
            desc = args.description
            if desc.startswith("@"):
                desc = Path(desc[1:]).read_text(encoding="utf-8")
            out = learn.coverage_check(
                store,
                title=args.title,
                company=args.company,
                url=args.url,
                location=args.location,
                description=desc,
                remote_type=args.remote_type,
            )
        elif args.cmd == "discover-companies":
            out = learn.discover_companies(store, write=bool(args.write))
        elif args.cmd == "follow-ups":
            out = learn.follow_ups(store)
        else:
            out = learn.title_suggestions()
        print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
        return 0
    if args.cmd == "expire-stale":
        print(json.dumps(store.expire_stale_opportunities(), indent=2))
        return 0
    if args.cmd == "hunt-remote-companies":
        from agent.discovery.companies.remote_companies import run_remote_companies

        print(json.dumps(run_remote_companies(store, force=True), indent=2, default=str))
        return 0
    if args.cmd == "archive":
        print(json.dumps(store.archive_old(), indent=2))
        return 0
    if args.cmd == "repair-found-at":
        print(json.dumps(store.repair_found_at_times(), indent=2))
        return 0
    if args.cmd == "fix-contacts":
        from agent.enrichment.contact_chain import repair_foreign_contacts

        print(json.dumps(repair_foreign_contacts(store, apply=bool(args.apply)), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "enrich-contacts":
        from agent.enrichment.contact_chain import run_contact_chain_enrichment

        print(
            json.dumps(
                run_contact_chain_enrichment(
                    store,
                    limit=int(args.limit),
                    **({"client_limit": int(args.clients)} if args.clients is not None else {}),
                    **({"search_budget": int(args.search)} if args.search is not None else {}),
                ),
                indent=2,
                default=str,
            )
        )
        return 0
    if args.cmd == "apply-assist":
        from agent.apply_assist import prepare_application

        rows = {r.id: r for r in store.load_all_opportunities()}
        rec = rows.get(args.id)
        if not rec:
            print(json.dumps({"ok": False, "error": f"id not found: {args.id}"}))
            return 1
        packet = prepare_application(
            rec,
            open_url=bool(args.open_url),
            open_mail=bool(args.mailto),
            save_draft=True,
        )
        store.update_opportunity_fields(
            rec.id,
            status="drafted"
            if (rec.status or "").lower() in ("", "new", "qualified", "needs_review")
            else None,
            notes_append=f"[apply-assist {packet.draft_path}]",
            next_action="review_and_submit_manually",
        )
        print(json.dumps(packet.to_dict(), indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
