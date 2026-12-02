"""In-dashboard discovery — required on Streamlit Cloud (no background worker)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def is_streamlit_cloud() -> bool:
    """True on Streamlit Community Cloud / similar hosted runtimes."""
    if os.environ.get("STREAMLIT_SHARING_MODE"):
        return True
    if os.environ.get("STREAMLIT_RUNTIME_ENVIRONMENT", "").lower() in {
        "cloud",
        "streamlit-cloud",
    }:
        return True
    # Community Cloud mounts the app under /mount/src/<app>
    try:
        if Path("/mount/src").is_dir():
            return True
    except OSError:
        pass
    return False


def background_agent_usable() -> bool:
    """Local/VPS can keep a detached agent; Cloud almost never can."""
    if is_streamlit_cloud():
        return False
    try:
        from agent.scheduler.runner import is_agent_alive

        return bool(is_agent_alive())
    except Exception:  # noqa: BLE001
        return False


def run_inline_discovery(
    *,
    engine: str = "jobs",
    slug: str | None = None,
) -> dict[str, Any]:
    """Run hunt inside the Streamlit request for one workspace slug.

    Concurrent users must pass their session slug so they do not hunt/overwrite
    each other's workbooks. On Cloud, timeouts are tightened for proxy limits.
    """
    from agent.profile.loader import get_profile, save_profile, store_for_slug
    from agent.profile.match import plan_engines, profile_is_ready
    from agent.profile.normalize import prepare_profile_for_hunt
    from agent.profile.workspace import get_active_slug, slugify, workspace_context
    from agent.scheduler.runner import AgentRunner

    target = slugify(slug or get_active_slug())
    cloud = is_streamlit_cloud()
    if cloud:
        os.environ.setdefault("UJFA_INLINE_CLOUD", "1")

    runner = AgentRunner()
    jobs_cfg = dict(runner._engines.get("jobs") or {}) if hasattr(runner, "_engines") else {}
    if cloud:
        jobs_cfg["jobspy_timeout"] = min(int(jobs_cfg.get("jobspy_timeout") or 240), 90)
        jobs_cfg["google_dork_timeout"] = min(int(jobs_cfg.get("google_dork_timeout") or 120), 60)
        jobs_cfg["freehire_timeout"] = min(int(jobs_cfg.get("freehire_timeout") or 90), 45)
        jobs_cfg["packs_per_cycle"] = min(int(jobs_cfg.get("packs_per_cycle") or 3), 3)

    # Normalize + ensure profile ready before hunt
    with workspace_context(target):
        prof = get_profile(target, refresh=True)
        prepare_profile_for_hunt(prof)
        save_profile(prof, slug=target)
        if not profile_is_ready(prof):
            return {
                "ok": True,
                "cloud": cloud,
                "engine": engine,
                "slug": target,
                "added": 0,
                "kept": 0,
                "workspaces": [target],
                "skipped": True,
                "reason": "profile_not_ready",
            }
        plan = plan_engines(prof)
        if not plan.get("jobs"):
            return {
                "ok": True,
                "cloud": cloud,
                "engine": engine,
                "slug": target,
                "added": 0,
                "kept": 0,
                "workspaces": [target],
                "skipped": True,
                "reason": "jobs_not_planned",
                "engine_plan": plan,
            }

    # Hunt only THIS slug (not every ready workspace — session-safe)
    try:
        out = runner._run_jobs_for_slug(target, jobs_cfg)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "cloud": cloud,
            "engine": engine,
            "slug": target,
            "added": 0,
            "kept": 0,
            "workspaces": [target],
            "error": str(exc),
            "looking_for": (prof.looking_for or "")[:120],
        }
    jobs_block = out.get("jobs") if isinstance(out.get("jobs"), dict) else {}
    store = store_for_slug(target)
    store.ensure_workbook()
    added = int(jobs_block.get("added") or 0)
    kept = int(jobs_block.get("kept") or 0)
    reason = ""
    if added == 0 and kept == 0:
        reason = (
            "No rows kept — check Looking-for/titles, turn OFF visa filter, "
            "or wait and retry (boards may be slow on Cloud)."
        )
    return {
        "ok": True,
        "cloud": cloud,
        "engine": engine,
        "slug": target,
        "added": added,
        "kept": kept,
        "workspaces": [target],
        "looking_for": (out.get("looking_for") or "")[:120],
        "reason": reason,
        "raw": out,
    }


def save_profile_and_hunt(profile: Any, *, slug: str | None = None) -> dict[str, Any]:
    """Normalize + save + always run inline discovery for one slug."""
    from agent.profile.loader import save_profile
    from agent.profile.normalize import prepare_profile_for_hunt
    from agent.profile.workspace import get_active_slug, slugify
    from agent.scheduler.runner import is_agent_alive, set_control, start_agent_process

    target = slugify(slug or get_active_slug())
    norm = prepare_profile_for_hunt(profile)
    save_profile(profile, slug=target)

    start: dict[str, Any] = {"ok": False, "skipped": True, "reason": "cloud_or_inline"}
    if not is_streamlit_cloud():
        try:
            start = start_agent_process()
            set_control("run_now")
        except Exception as exc:  # noqa: BLE001
            start = {"ok": False, "error": str(exc)}

    discovery = run_inline_discovery(engine="jobs", slug=target)
    return {
        "slug": target,
        "normalize": norm,
        "start": start,
        "discovery": discovery,
        "agent_alive": is_agent_alive(),
        "cloud": is_streamlit_cloud(),
    }
