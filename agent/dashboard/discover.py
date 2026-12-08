"""In-dashboard discovery — required on Streamlit Cloud (no background worker)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

ProgressCb = Callable[[str, dict[str, Any]], None]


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


def hunt_mode_label() -> str:
    """Short UI label: Cloud one-shot vs BG agent live vs inline-only."""
    if is_streamlit_cloud():
        return "Cloud mode"
    if background_agent_usable():
        return "BG agent live"
    return "Inline hunt (BG off)"


def empty_hunt_guidance(*, visa_on: bool = False, looking_for: str = "") -> str:
    """User-facing empty-state copy when a hunt yields nothing."""
    bits = [
        "No rows kept this pass.",
        "Check Looking-for / target titles on My Agent Setup.",
    ]
    if visa_on:
        bits.append(
            "Visa filter is ON — turn it OFF unless you only want listings that "
            "literally say sponsorship / worldwide hire (often near-zero)."
        )
    if not (looking_for or "").strip():
        bits.append("Looking-for is empty — fill a short role query or titles.")
    bits.append("Retry Find jobs now; boards can be slow on Cloud.")
    return " ".join(bits)


def run_inline_discovery(
    *,
    engine: str = "jobs",
    slug: str | None = None,
    progress: ProgressCb | None = None,
) -> dict[str, Any]:
    """Run hunt inside the Streamlit request for one workspace slug.

    Concurrent users must pass their session slug so they do not hunt/overwrite
    each other's workbooks. On Cloud, timeouts are tightened for proxy limits.
    """
    from agent.dashboard.hunt_lock import hunt_lock
    from agent.profile.loader import get_profile, save_profile, store_for_slug
    from agent.profile.match import plan_engines, profile_is_ready
    from agent.profile.normalize import prepare_profile_for_hunt
    from agent.profile.workspace import get_active_slug, slugify, workspace_context
    from agent.scheduler.runner import AgentRunner

    def _prog(stage: str, **extra: Any) -> None:
        if progress:
            try:
                progress(stage, extra)
            except Exception:  # noqa: BLE001
                pass

    target = slugify(slug or get_active_slug())
    cloud = is_streamlit_cloud()
    if cloud:
        os.environ.setdefault("UJFA_INLINE_CLOUD", "1")

    with hunt_lock(target) as lock:
        if lock.get("busy"):
            return {
                "ok": False,
                "cloud": cloud,
                "engine": engine,
                "slug": target,
                "added": 0,
                "kept": 0,
                "workspaces": [target],
                "busy": True,
                "error": f"Hunt already running for `{target}` ({lock.get('info')})",
                "reason": "hunt_locked",
                "mode": hunt_mode_label(),
            }

        _prog("queued", slug=target, mode=hunt_mode_label())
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
                _prog("skipped", reason="profile_not_ready")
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
                    "mode": hunt_mode_label(),
                    "looking_for": (prof.looking_for or "")[:120],
                    "visa_on": bool(getattr(prof, "require_visa_sponsorship", False)),
                }
            plan = plan_engines(prof)
            if engine == "jobs" and not plan.get("jobs"):
                _prog("skipped", reason="jobs_not_planned")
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
                    "mode": hunt_mode_label(),
                }
            visa_on = bool(getattr(prof, "require_visa_sponsorship", False))
            looking = (prof.looking_for or "")[:120]

        _prog(
            "sources",
            slug=target,
            looking_for=looking,
            packs=jobs_cfg.get("packs_per_cycle"),
            mode=hunt_mode_label(),
        )
        parts: dict[str, Any] = {}
        errors: list[str] = []
        added = kept = 0
        out: dict[str, Any] = {}
        # 1) Jobs — Hunt only THIS slug (not every ready workspace — session-safe)
        if engine in ("all", "jobs"):
            _prog("jobs", slug=target)
            try:
                out = runner._run_jobs_for_slug(target, jobs_cfg)
                jobs_block = out.get("jobs") if isinstance(out.get("jobs"), dict) else {}
                parts["jobs"] = {
                    "added": int(jobs_block.get("added") or 0),
                    "kept": int(jobs_block.get("kept") or 0),
                }
            except Exception as exc:  # noqa: BLE001
                errors.append(f"jobs: {exc}")
                parts["jobs"] = {"added": 0, "kept": 0, "error": str(exc)}
            _prog("jobs_done", **parts["jobs"])
        # 2) Client leads — public posts matched to this profile (any profession)
        if engine in ("all", "clients"):
            _prog("clients", slug=target)
            try:
                # leads_cli web discover is slow; the free public sources are enough inline
                cr = runner._run_engine_for_slug(target, "clients", discover=False)
                parts["clients"] = {
                    "added": int(cr.get("added") or 0),
                    "kept": int(cr.get("kept") or 0),
                    "with_email": int(cr.get("with_email") or 0),
                }
            except Exception as exc:  # noqa: BLE001
                errors.append(f"clients: {exc}")
                parts["clients"] = {"added": 0, "kept": 0, "error": str(exc)}
            _prog("clients_done", **parts["clients"])
        # 3) Contacts — published emails/phones from company sites (never guessed)
        if engine in ("all", "contacts"):
            _prog("contacts", slug=target)
            try:
                er = runner._run_engine_for_slug(target, "enrichment", limit=40 if cloud else 60)
                parts["contacts"] = {
                    "checked": int(er.get("candidates") or 0),
                    "found": int(er.get("enriched") or 0),
                }
            except Exception as exc:  # noqa: BLE001
                errors.append(f"contacts: {exc}")
                parts["contacts"] = {"checked": 0, "found": 0, "error": str(exc)}
            _prog("contacts_done", **parts["contacts"])

        for k in ("jobs", "clients"):
            added += int((parts.get(k) or {}).get("added") or 0)
            kept += int((parts.get(k) or {}).get("kept") or 0)
        store = store_for_slug(target)
        store.ensure_workbook()
        reason = ""
        if added == 0 and kept == 0:
            reason = empty_hunt_guidance(visa_on=visa_on, looking_for=looking)
        _prog("writing_excel", added=added, kept=kept)
        try:
            from agent.storage.supabase_sync import push_now

            push_now(target)  # save this round's listings to Supabase right away
        except Exception:  # noqa: BLE001
            pass
        _prog("done", added=added, kept=kept)
        ok = not errors or bool(added or kept)
        return {
            "ok": ok,
            "cloud": cloud,
            "engine": engine,
            "slug": target,
            "added": added,
            "kept": kept,
            "parts": parts,
            "error": "; ".join(errors) if errors and not ok else "",
            "warnings": errors,
            "workspaces": [target],
            "looking_for": (out.get("looking_for") or looking)[:120],
            "visa_on": visa_on,
            "reason": reason,
            "raw": out,
            "mode": hunt_mode_label(),
            "stages": ["queued", "sources", "jobs", "clients", "contacts", "writing_excel", "done"],
        }


def start_continuous_hunt(
    *,
    slug: str | None = None,
    first_pass: bool = True,
    progress: ProgressCb | None = None,
) -> dict[str, Any]:
    """Start agent loop that keeps searching with rotating methods until Stop.

    Local/VPS: arms continuous flag for this nickname, spawns/keeps BG worker,
    optional immediate first pass. Never auto-clears until Stop.
    Cloud: one inline pass only (no 24/7 process).
    """
    from agent.profile.workspace import get_active_slug, slugify
    from agent.scheduler.runner import (
        arm_continuous_hunt,
        is_agent_alive,
        start_agent_process,
    )

    target = slugify(slug or get_active_slug())
    cloud = is_streamlit_cloud()
    # Fresh agent: nothing is searched until this user's CV/profile is filled in
    try:
        from agent.profile.loader import get_profile
        from agent.profile.match import profile_is_ready

        if not profile_is_ready(get_profile(target, refresh=True)):
            return {
                "slug": target,
                "start": {"ok": False, "skipped": True, "reason": "profile_not_ready"},
                "discovery": {
                    "ok": True,
                    "skipped": True,
                    "slug": target,
                    "added": 0,
                    "kept": 0,
                    "reason": "Upload your CV and fill in Looking-for / job titles first.",
                },
                "agent_alive": False if cloud else is_agent_alive(),
                "cloud": cloud,
                "continuous": False,
                "already_running": False,
                "mode": hunt_mode_label(),
            }
    except Exception:  # noqa: BLE001
        pass
    if cloud:
        # No separate agent process here: keep searching in a thread inside the app
        from agent.dashboard import cloud_hunt

        start = cloud_hunt.start(target)
        return {
            "slug": target,
            "start": start,
            "discovery": {
                "ok": True,
                "slug": target,
                "added": 0,
                "kept": 0,
                "skipped": True,
                "reason": "already_running_continuous",
            },
            "agent_alive": True,
            "cloud": True,
            "continuous": True,
            "already_running": True,
            "mode": hunt_mode_label(),
        }
    already = is_agent_alive()
    start: dict[str, Any] = {"ok": False, "skipped": True, "reason": "cloud"}
    if not cloud:
        try:
            arm_continuous_hunt(slug=target)
            start = start_agent_process(force_restart=False)
            already = already or bool(start.get("already_running")) or bool(start.get("restarted"))
        except Exception as exc:  # noqa: BLE001
            start = {"ok": False, "error": str(exc)}

    discovery: dict[str, Any] = {"ok": True, "skipped": True, "reason": "no_first_pass"}
    # If agent already running, skip another long inline pass — just keep looping
    do_first = first_pass and not already
    if do_first:
        discovery = run_inline_discovery(engine="all", slug=target, progress=progress)
    elif already:
        discovery = {
            "ok": True,
            "slug": target,
            "added": 0,
            "kept": 0,
            "skipped": True,
            "reason": "already_running_continuous",
        }

    return {
        "slug": target,
        "start": start,
        "discovery": discovery,
        "agent_alive": False if cloud else is_agent_alive(),
        "cloud": cloud,
        "continuous": not cloud,
        "already_running": already,
        "mode": hunt_mode_label(),
    }


def stop_continuous_hunt(slug: str | None = None) -> dict[str, Any]:
    """Stop continuous hunting for this user. The background agent only exits when
    no other user is still hunting (hosted site: one user's Stop must not stop others)."""
    from agent.scheduler.runner import (
        disarm_continuous_hunt,
        is_agent_alive,
        request_stop_agent,
    )

    if is_streamlit_cloud():
        from agent.dashboard import cloud_hunt
        from agent.profile.workspace import get_active_slug, slugify

        out = cloud_hunt.stop(slugify(slug or get_active_slug()))
        return {**out, "cloud": True}
    try:
        remaining = disarm_continuous_hunt(slug)
        if remaining:
            return {
                "ok": True,
                "stopped": True,
                "cloud": False,
                "others_still_hunting": len(remaining),
                "agent_alive": is_agent_alive(),
            }
        result = request_stop_agent(force=True, clear_continuous=True)
        return {**result, "ok": True, "cloud": False, "agent_alive": is_agent_alive()}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "cloud": False}


def save_profile_and_hunt(profile: Any, *, slug: str | None = None, progress: ProgressCb | None = None) -> dict[str, Any]:
    """Normalize + save + start continuous hunt (BG loop) with an immediate first pass."""
    from agent.profile.loader import save_profile
    from agent.profile.normalize import prepare_profile_for_hunt
    from agent.profile.workspace import get_active_slug, slugify
    from agent.scheduler.runner import is_agent_alive

    target = slugify(slug or get_active_slug())
    norm = prepare_profile_for_hunt(profile)
    save_profile(profile, slug=target)

    continuous = start_continuous_hunt(slug=target, first_pass=True, progress=progress)
    return {
        "slug": target,
        "normalize": norm,
        "start": continuous.get("start") or {},
        "discovery": continuous.get("discovery") or {},
        "agent_alive": continuous.get("agent_alive", is_agent_alive()),
        "cloud": continuous.get("cloud", is_streamlit_cloud()),
        "continuous": continuous.get("continuous", False),
        "already_running": continuous.get("already_running", False),
        "mode": hunt_mode_label(),
    }
