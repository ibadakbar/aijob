"""Streamlit dashboard — Excel opportunities + inline/BG hunt + Apply Assist."""

from __future__ import annotations

import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

import streamlit as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import importlib

import threading as _threading


def _agent_src_mtime() -> float:
    try:
        return max(p.stat().st_mtime for p in (ROOT / "agent").rglob("*.py"))
    except (OSError, ValueError):
        return 0.0


# Drop cached agent.* so soft-reruns pick up edited code (local dev) — but ONLY when
# the source changed on disk. Purging on every rerun races with background threads
# (cloud hunt, Supabase backup timer, other users' sessions) that import the same
# modules, which raises importlib _DeadlockError. On Streamlit Cloud the code never
# changes without a full restart, so this never purges there.
_reload_lock = getattr(sys, "_ujfa_reload_lock", None)
if _reload_lock is None:
    _reload_lock = _threading.Lock()
    sys._ujfa_reload_lock = _reload_lock  # type: ignore[attr-defined]
with _reload_lock:
    _mtime = _agent_src_mtime()
    _seen = getattr(sys, "_ujfa_agent_mtime", None)
    _busy = [t for t in _threading.enumerate()
             if t.name.startswith("hunt-") or isinstance(t, _threading.Timer)]
    if _seen is not None and _mtime > _seen and not _busy:
        for _mod_name in list(sys.modules):
            if _mod_name == "agent" or _mod_name.startswith("agent."):
                del sys.modules[_mod_name]
        importlib.invalidate_caches()
    if _seen is None or not _busy:
        sys._ujfa_agent_mtime = _mtime  # type: ignore[attr-defined]

from agent.dashboard.listing_filters import render_listing_filters  # noqa: E402
from agent.apply_assist import (  # noqa: E402
    CANDIDATE,
    is_arbeitnow,
    prepare_application,
    rank_apply_candidates,
)
from agent.models.opportunity import (  # noqa: E402
    OpportunityRecord,
    format_12h,
    format_found_at,
    parse_datetime_flexible,
)
from agent.scheduler.runner import (  # noqa: E402
    live_status,
    load_control,
    load_state,
)
from agent.profile.loader import get_profile  # noqa: E402
from agent.storage.excel_store import ExcelStore  # noqa: E402
from agent.dashboard import setup_ui  # noqa: E402
# Pre-load what background threads (cloud hunt, Supabase backup) import lazily, so a
# thread never does a first-time import in parallel with a page rerun.
import agent.dashboard.discover  # noqa: E402,F401
import agent.quality  # noqa: E402,F401
import agent.storage.supabase_sync  # noqa: E402,F401
import agent.profile.match  # noqa: E402,F401
import agent.profile.normalize  # noqa: E402,F401
from agent.dashboard.session_workspace import (  # noqa: E402
    get_session_slug,
    session_store,
    set_session_slug,
)

st.set_page_config(page_title="Universal Job Finder", layout="wide", page_icon="🛰️")


def _agent_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(ROOT / "agent" / "cli.py"), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )


def _parse_day(value: str) -> Optional[date]:
    if not value:
        return None
    raw = str(value).strip()
    # Prefer full datetime (incl. 12h AM/PM), then date-only
    for fmt in (
        "%Y-%m-%d %I:%M:%S %p",
        "%Y-%m-%d %I:%M %p",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%d-%m-%Y",
    ):
        try:
            chunk = raw[:22].strip() if "%p" in fmt else raw[:19].replace("T", " ")
            if fmt.endswith("%Y-%m-%d") or fmt in ("%Y/%m/%d", "%d-%m-%Y"):
                chunk = raw[:10]
            return datetime.strptime(chunk, fmt).date()
        except ValueError:
            continue
    # Fallback: first 10 chars as YYYY-MM-DD
    try:
        return datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _row_day(r: OpportunityRecord, field: str) -> Optional[date]:
    if field == "Posted":
        return _parse_day(r.posted_date) or _parse_day(r.discovered_date)
    # "Found at" / Discovered
    return _parse_day(r.discovered_date) or _parse_day(r.posted_date)


def _date_bounds(rows: list[OpportunityRecord], field: str) -> tuple[date, date]:
    days = [d for r in rows if (d := _row_day(r, field)) is not None]
    today = date.today()
    if not days:
        return today - timedelta(days=7), today
    return min(days), max(days)


def render_date_filter(
    rows: list[OpportunityRecord],
    *,
    key_prefix: str,
) -> tuple[list[OpportunityRecord], str]:
    """Day-by-day / range filter. Returns (filtered_rows, caption)."""
    field = st.radio(
        "Date field",
        ["Found at", "Posted"],
        horizontal=True,
        key=f"{key_prefix}_date_field",
    )
    lo, hi = _date_bounds(rows, field)
    today = date.today()
    # Clamp defaults into available range
    default_day = min(max(today, lo), hi)

    mode = st.radio(
        "Date filter",
        ["All dates", "Today", "Single day", "Date range"],
        horizontal=True,
        key=f"{key_prefix}_date_mode",
        # Always default to All dates — Single-day hid every row after refresh
        # when Found-at parsing / timezone did not match the picker day.
        index=0,
    )

    start: Optional[date] = None
    end: Optional[date] = None
    if mode == "Today":
        start = end = today
    elif mode == "Single day":
        c1, c2, c3 = st.columns([1, 2, 1])
        with c1:
            if st.button("← Prev", key=f"{key_prefix}_prev"):
                st.session_state[f"{key_prefix}_day"] = (
                    _parse_day(str(st.session_state.get(f"{key_prefix}_day", default_day)))
                    or default_day
                ) - timedelta(days=1)
        with c3:
            if st.button("Next →", key=f"{key_prefix}_next"):
                st.session_state[f"{key_prefix}_day"] = (
                    _parse_day(str(st.session_state.get(f"{key_prefix}_day", default_day)))
                    or default_day
                ) + timedelta(days=1)
        if f"{key_prefix}_day" not in st.session_state:
            st.session_state[f"{key_prefix}_day"] = default_day
        # Keep picker in bounds when possible
        cur = st.session_state[f"{key_prefix}_day"]
        if isinstance(cur, str):
            cur = _parse_day(cur) or default_day
        if cur < lo:
            cur = lo
        if cur > hi:
            cur = hi
        st.session_state[f"{key_prefix}_day"] = cur
        with c2:
            picked = st.date_input(
                "Day",
                value=cur,
                min_value=lo,
                max_value=hi,
                key=f"{key_prefix}_day_picker",
            )
        if isinstance(picked, tuple):
            picked = picked[0] if picked else cur
        st.session_state[f"{key_prefix}_day"] = picked
        start = end = picked
    elif mode == "Date range":
        rng = st.date_input(
            "From → To",
            value=(lo, hi),
            min_value=lo,
            max_value=hi,
            key=f"{key_prefix}_range",
        )
        if isinstance(rng, tuple) and len(rng) == 2:
            start, end = rng[0], rng[1]
        elif isinstance(rng, date):
            start = end = rng

    if mode == "All dates" or start is None or end is None:
        return rows, "all dates"

    if start > end:
        start, end = end, start

    filtered: list[OpportunityRecord] = []
    for r in rows:
        d = _row_day(r, field)
        if d is None:
            continue  # undated hidden when a date filter is active
        if start <= d <= end:
            filtered.append(r)

    if start == end:
        label = f"{field.lower()} = {start.isoformat()}"
    else:
        label = f"{field.lower()} {start.isoformat()} → {end.isoformat()}"
    return filtered, label


def _found_at_sort_key(r: OpportunityRecord) -> datetime:
    """Newest Found-at first; missing times sort last."""
    dt = parse_datetime_flexible(r.discovered_date)
    return dt or datetime.min


def sort_newest_found(rows: list[OpportunityRecord]) -> list[OpportunityRecord]:
    """Latest finds on top; score breaks ties."""
    return sorted(
        rows,
        key=lambda r: (_found_at_sort_key(r), float(r.opportunity_score or 0)),
        reverse=True,
    )


def sort_fit_then_fresh(rows: list[OpportunityRecord]) -> list[OpportunityRecord]:
    """Fit/score first, then freshness — default Overview ranking."""
    return sorted(
        rows,
        key=lambda r: (float(r.opportunity_score or 0), _found_at_sort_key(r)),
        reverse=True,
    )
def _open_link_config() -> dict[str, Any]:
    """'Open' column: a clickable link that opens the listing in a new tab."""
    try:
        return {"Open": st.column_config.LinkColumn("Open", display_text="Open \u2197", width="small")}
    except Exception:  # noqa: BLE001 — older Streamlit: plain link column
        try:
            return {"Open": st.column_config.LinkColumn("Open")}
        except Exception:  # noqa: BLE001
            return {}


def rows_to_table(rows: list[OpportunityRecord]) -> list[dict[str, Any]]:
    data = []
    for r in sort_newest_found(rows):
        data.append(
            {
                "Found at": format_found_at(r.discovered_date),
                "Score": r.opportunity_score,
                "Grade": r.grade,
                "Type": r.opportunity_type,
                "Company": r.company,
                "Title": r.role_or_title,
                "Path": r.path,
                "Remote": r.remote_type,
                "Visa": r.visa_sponsorship,
                "Email": r.contact_email,
                "Phone": getattr(r, "contact_phone", "") or "",
                "WhatsApp": getattr(r, "contact_whatsapp", "") or "",
                "LinkedIn": r.linkedin_url,
                "Intent": r.intent_classification,
                "Source": r.source_name,
                "URL": r.source_url,
                "Open": r.source_url,
                "Status": r.status,
                # Posted = listing publish date only (no fake 12:00 AM)
                "Posted": format_12h(r.posted_date) if r.posted_date else "",
            }
        )
    return data


# Restore nickname + profile from browser localStorage on EVERY page (not only Setup).
# Without this, a refresh on Overview reseeds the wrong workspace and looks empty.
from agent.dashboard.browser_store import hydrate_from_browser  # noqa: E402

hydrate_from_browser()

# Session workspace is the UI source of truth (multi-user safe)
_session_slug = get_session_slug()
try:
    store = session_store()
except Exception:  # noqa: BLE001
    store = ExcelStore()
store.ensure_workbook()

st.title("Universal Job Finder")
try:
    _prof_banner = get_profile(_session_slug, refresh=True)
    _looking_banner = (_prof_banner.looking_for or "")[:80] or "(no Looking-for yet)"
    _name_banner = (_prof_banner.name or "").strip() or "(no name)"
    _visa_banner = bool(getattr(_prof_banner, "require_visa_sponsorship", False))
except Exception:  # noqa: BLE001
    _looking_banner = "—"
    _name_banner = "—"
    _visa_banner = False

st.caption(
    f"Open site · no login · your workspace `{_session_slug}` · {_name_banner} · "
    "any profession · Looking-for / titles drive the hunt · Excel-only"
)

from agent.dashboard.discover import (  # noqa: E402
    empty_hunt_guidance,
    hunt_mode_label,
    is_streamlit_cloud,
    start_continuous_hunt,
    stop_continuous_hunt,
)

_agent_live = live_status()
_cloud = is_streamlit_cloud()
_mode_label = hunt_mode_label()
if _cloud:
    st.info(
        f"**{_mode_label}:** press **Start** and the agent keeps searching for you every "
        "15 minutes while this site is awake. Stop ends it."
    )
elif not _agent_live.get("alive"):
    st.warning(
        "**Agent stopped.** Click **Start** — it searches with rotating methods "
        "until you click **Stop**."
    )
else:
    st.success(
        f"**Agent RUNNING** (pid {_agent_live.get('pid')}) · workspace "
        f"`{_session_slug}` · Looking-for: {_looking_banner} · "
        "keeps hunting until Stop"
    )


def _run_start_continuous() -> None:
    from agent.profile.phone import is_phone_slug

    if not is_phone_slug(get_session_slug()):
        # The number keeps this user's profile + listings saved (Supabase); ask for it first
        st.warning(
            "**Enter your mobile number first** — open **My Agent Setup** (Step 1). "
            "Your profile, CV and listings are saved under it."
        )
        return
    stages: list[str] = []

    def _cb(stage: str, extra: dict) -> None:
        stages.append(stage)

    with st.status(
        "Starting agent — first pass, then continuous search until Stop…",
        expanded=True,
    ) as status:
        out = start_continuous_hunt(
            slug=get_session_slug(),
            first_pass=True,
            progress=_cb,
        )
        disc = out.get("discovery") or {}
        st.write(" → ".join(stages) or "—")
        added = int(disc.get("added") or 0)
        kept = int(disc.get("kept") or 0)
        if disc.get("busy") or disc.get("error"):
            status.update(label=disc.get("error") or "busy", state="error")
            st.error(disc.get("error") or "Hunt locked")
        elif out.get("continuous") and (
            out.get("agent_alive") or out.get("already_running")
        ):
            if disc.get("reason") == "already_running_continuous":
                status.update(label="Searching for you now", state="complete")
                st.session_state["hunt_notice"] = (
                    f"**Searching now for `{get_session_slug()}`** — jobs, then client leads, then "
                    "emails/phones. New listings appear below in about 2–6 minutes. "
                    "You don't need to press Start again."
                )
            else:
                status.update(
                    label=f"RUNNING · first pass +{added} (kept {kept})",
                    state="complete",
                )
                st.session_state["overview_banner"] = (
                    f"**{added} new** on first pass. Agent keeps searching until Stop."
                )
                st.session_state["dashboard_page"] = "Overview"
                st.success(
                    f"Agent ON (pid {(out.get('start') or {}).get('pid')}) · "
                    f"+{added} · `{out.get('slug')}` · leave it until Stop"
                )
        elif disc.get("skipped") or (added == 0 and kept == 0 and not out.get("continuous")):
            reason = disc.get("reason") or empty_hunt_guidance(
                visa_on=bool(disc.get("visa_on", _visa_banner)),
                looking_for=str(disc.get("looking_for") or ""),
            )
            status.update(label="No new rows", state="complete")
            st.warning(
                f"Workspace `{disc.get('slug')}` · +{added} · kept {kept} · {reason}"
            )
        else:
            status.update(label=f"+{added} new · kept {kept}", state="complete")
            st.session_state["overview_banner"] = (
                f"**{added} new** (kept {kept}). "
                + ("Agent continues until Stop." if out.get("continuous") else "")
            )
            st.session_state["dashboard_page"] = "Overview"
            st.success(f"+{added} · `{out.get('slug')}`")
    st.rerun()


if st.session_state.get("hunt_notice"):
    st.success(st.session_state["hunt_notice"])


def _my_hunt_on() -> bool:
    """Is the agent searching for THIS user right now (cloud thread or BG process)?"""
    try:
        slug = get_session_slug()
        if is_streamlit_cloud():
            from agent.dashboard import cloud_hunt

            return cloud_hunt.is_running(slug)
        from agent.scheduler.runner import armed_slugs, is_agent_alive

        return is_agent_alive() and slug in armed_slugs()
    except Exception:  # noqa: BLE001
        return False


def _live_hunt_panel() -> None:
    """Step-by-step live view of what the agent is doing for THIS user (auto-refresh)."""
    try:
        from agent.dashboard.live_steps import parse_round, read_tail, render_markdown
        slug = get_session_slug()
        alive = _my_hunt_on()
        if not alive:
            try:
                from agent.profile.loader import get_profile
                from agent.profile.match import profile_is_ready

                if profile_is_ready(get_profile(slug)):
                    st.info("⏸️ **Agent is OFF for you.** Press **Start** below to begin searching.")
            except Exception:  # noqa: BLE001
                pass
            return
        n = int(session_store().get_statistics().get("total_opportunities") or 0)
        try:
            box = st.container(border=True)
        except TypeError:
            box = st.container()
        with box:
            st.markdown(
                f"### 🟢 Agent is ON and searching for you\n"
                f"Saved so far: **{n}** · this list updates by itself every 20 seconds"
            )
            info = parse_round(read_tail(ROOT / "logs" / "agent_activity.log"), slug)
            st.markdown(render_markdown(info, agent_alive=alive))
            if is_streamlit_cloud():
                import time as _t

                from agent.dashboard import cloud_hunt

                ci = cloud_hunt.info(slug)
                if ci.get("state") == "resting" and ci.get("next_at"):
                    mins = max(1, int((ci["next_at"] - _t.time()) / 60))
                    st.caption(f"Round {ci.get('rounds')} finished. Next round in about {mins} min.")
                elif ci.get("state") == "waiting_turn":
                    st.caption("Another user's round is running; yours starts right after it.")
            st.caption(
                "It repeats these steps on its own until you press Stop "
                + ("(a new round every 15 min while the site is awake)." if is_streamlit_cloud()
                   else "(jobs about every 12 min, client leads every 20 min, emails & phones every 30 min).")
            )
    except Exception:  # noqa: BLE001
        pass


if hasattr(st, "fragment"):
    st.fragment(run_every=20)(_live_hunt_panel)()
else:
    _live_hunt_panel()

_bs1, _bs2 = st.columns(2)
if _bs1.button("Start", type="primary", key="banner_start_agent"):
    _run_start_continuous()
if _bs2.button("Stop", key="banner_stop_agent", disabled=not _my_hunt_on()):
    st.session_state.pop("hunt_notice", None)
    _stop_out = stop_continuous_hunt(get_session_slug())
    st.warning(
        "Stopped for you."
        + (" (Agent keeps running for other users.)" if _stop_out.get("others_still_hunting") else "")
    )
    st.rerun()

_HIDE_EXPIRED = frozenset({"expired", "closed", "rejected", "withdrawn"})
_PAGES = [
    "My Agent Setup",
    "Overview",
    "Apply Assist",
    "All Opportunities",
    "Jobs",
    "Clients",
    "Contracts & Freelance",
    "Founders & Clients",
    "Recruiters",
    "Agencies",
    "Companies",
    "Contacts",
    "Source Performance",
    "Search Configuration",
    "Logs",
    "Settings",
]
if st.session_state.get("dashboard_page") not in _PAGES:
    st.session_state["dashboard_page"] = "My Agent Setup"

page = st.sidebar.radio(
    "Pages",
    _PAGES,
    key="dashboard_page",
    help="Update My Agent Setup — profile, docs, looking-for, work mode. Agent follows that.",
)
hide_expired = st.sidebar.checkbox(
    "Hide expired / closed (>3 months)",
    value=True,
    help="Listings older than 3 months are auto-marked expired and hidden by default.",
)


def _visible_rows(rows: list[OpportunityRecord]) -> list[OpportunityRecord]:
    if not hide_expired:
        return rows
    return [r for r in rows if (r.status or "").strip().lower() not in _HIDE_EXPIRED]

# Sidebar controls — Start launches a detached worker that survives Streamlit reruns
# (search / filters / page changes do NOT stop the agent).
st.sidebar.caption(f"Your workspace: `{get_session_slug()}`")
_side_st = live_status()
if _cloud:
    from agent.dashboard import cloud_hunt as _ch

    if _ch.is_running(get_session_slug()):
        st.sidebar.success("Agent ON · searching until Stop")
    else:
        st.sidebar.caption("Agent off — click Start to hunt")
elif _side_st.get("alive"):
    st.sidebar.success(f"Agent ON (pid {_side_st.get('pid')}) · until Stop")
else:
    st.sidebar.caption("Agent off — click Start to hunt continuously")

if st.sidebar.button("Start", type="primary", key="sidebar_start_agent"):
    _run_start_continuous()
if st.sidebar.button(
    "Stop",
    key="sidebar_stop_agent",
    disabled=not _my_hunt_on(),
):
    st.session_state.pop("hunt_notice", None)
    stop_continuous_hunt(get_session_slug())
    st.sidebar.warning("Stopped for you")
    st.rerun()

if st.sidebar.button("Backup workbook"):
    path = session_store().backup("dashboard")
    st.sidebar.success(f"Backup: {path.name}")

if st.sidebar.button("Open data folder"):
    st.sidebar.code(str(ROOT / "data"))

st.sidebar.divider()
if st.sidebar.button(
    "Clean",
    type="primary",
    help="Wipe YOUR jobs/Excel/profile/uploads (other users are not touched)",
):
    st.session_state["confirm_clean"] = True

if st.session_state.get("confirm_clean"):
    st.sidebar.warning(
        f"Delete **your** (`{get_session_slug()}`) jobs, leads, uploaded docs and profile? "
        "This cannot be undone. Other users are not touched."
    )
    cy, cn = st.sidebar.columns(2)
    if cy.button("Yes, clean all", key="confirm_clean_yes"):
        # Hosted site: wipe only THIS user's workspace, never everyone's
        from tools.reset_agent_clean import reset_workspace

        summary = reset_workspace(get_session_slug())
        # Clear browser localStorage backup so refresh does not restore old jobs/profile
        try:
            from streamlit_js_eval import streamlit_js_eval

            streamlit_js_eval(
                js_expressions=(
                    "Object.keys(localStorage).filter(k=>k==='ujfa_workspace_v1'"
                    "||k.startsWith('ujfa_ws_')).forEach(k=>localStorage.removeItem(k));"
                    "'cleared'"
                ),
                key="ujfa_ls_clear_on_clean",
            )
        except Exception:  # noqa: BLE001
            pass
        # Drop UI caches so forms show empty defaults
        for k in list(st.session_state.keys()):
            if str(k).startswith(
                ("setup_", "_ujfa_", "confirm_clean", "apply_", "workspace_slug", "overview_", "dashboard_page")
            ):
                del st.session_state[k]
        st.session_state["setup_wizard_step"] = 1
        st.session_state["dashboard_page"] = "My Agent Setup"
        from agent.dashboard.session_workspace import new_guest_slug

        set_session_slug(new_guest_slug(), sync_disk_active=False)
        st.session_state["clean_done_msg"] = (
            "Cleaned. Empty workspace `default` · workbook ready · "
            "profile empty. Upload a CV on My Agent Setup."
        )
        st.session_state["clean_done_detail"] = summary
        st.rerun()
    if cn.button("Cancel", key="confirm_clean_no"):
        st.session_state.pop("confirm_clean", None)
        st.rerun()

if st.session_state.get("clean_done_msg"):
    st.sidebar.success(st.session_state.pop("clean_done_msg"))
    st.session_state.pop("clean_done_detail", None)

# Always rebind Excel to this browser session's nickname (after Setup switches)
store = session_store()
store.ensure_workbook()
stats = store.get_statistics()
state = load_state()
control = load_control()
agent_live = live_status()

# No profile yet = fresh agent: show nothing and search nothing until CV/profile is set
try:
    from agent.profile.match import profile_is_ready as _ready_fn

    _profile_ready_now = _ready_fn(get_profile(get_session_slug(), refresh=True))
except Exception:  # noqa: BLE001
    _profile_ready_now = True
if not _profile_ready_now and page not in ("My Agent Setup", "Settings", "Logs"):
    st.info(
        "Your agent is empty. Go to **My Agent Setup**, upload your CV and fill in "
        "**Looking for** / job titles. Jobs, client leads and contacts will then be "
        "found for your profile only."
    )
    def _goto_setup() -> None:
        st.session_state["dashboard_page"] = "My Agent Setup"

    st.button("Go to My Agent Setup", type="primary", key="goto_setup_empty", on_click=_goto_setup)
    st.stop()

if page == "My Agent Setup":
    setup_ui.render_my_agent_setup()
elif page == "Overview":
    st.subheader("Live metrics (from Excel)")
    if st.session_state.get("overview_banner"):
        st.success(st.session_state.pop("overview_banner"))
    # Count from the opportunity sheet (source of truth) — stats sheet can lag.
    _all_live = store.load_all_opportunities()
    _live_total = len(_all_live)
    _live_jobs = sum(1 for r in _all_live if (r.opportunity_type or "").lower() == "job")
    _live_contracts = sum(
        1 for r in _all_live if (r.opportunity_type or "").lower() in ("contract", "freelance")
    )
    _live_clients = sum(1 for r in _all_live if (r.opportunity_type or "").lower() == "client")
    _live_founders = sum(1 for r in _all_live if (r.opportunity_type or "").lower() == "founder")
    _live_recruiters = sum(1 for r in _all_live if (r.opportunity_type or "").lower() == "recruiter")
    _live_grade_a = sum(1 for r in _all_live if (r.grade or "").upper() == "A")
    _live_emails = sum(1 for r in _all_live if r.contact_email)
    _live_phones = sum(1 for r in _all_live if getattr(r, "contact_phone", ""))
    today = date.today()
    _live_new_today = 0
    for r in _all_live:
        d = _row_day(r, "Found at")
        if d == today:
            _live_new_today += 1
    try:
        _ap = get_profile(get_session_slug(), refresh=True)
        st.caption(
            f"Workspace `{get_session_slug()}` · {_ap.name or '(unnamed)'} · looking for: "
            f"{(_ap.looking_for or '—')[:80]}"
        )
    except Exception:  # noqa: BLE001
        pass
    st.info(
        f"Saved listings: **{_live_total}** in `{store.path.name}` "
        f"(`data/workspaces/{get_session_slug()}/`). Refresh keeps this nickname via "
        f"`?ws={get_session_slug()}` + browser backup."
    )
    cols = st.columns(5)
    cols[0].metric("Total", _live_total)
    cols[1].metric("New today", _live_new_today)
    cols[2].metric("Grade A", _live_grade_a)
    cols[3].metric("Jobs", _live_jobs)
    cols[4].metric("Contracts", _live_contracts)
    cols2 = st.columns(5)
    cols2[0].metric("Clients", _live_clients)
    cols2[1].metric("Founders", _live_founders)
    cols2[2].metric("Recruiters", _live_recruiters)
    cols2[3].metric("Emails / phones", f"{_live_emails} / {_live_phones}")
    cols2[4].metric("Hunt", _mode_label)
    st.write("Last discovery:", stats.get("last_discovery") or "—")
    st.write("Last Excel update:", stats.get("last_excel_update") or "—")
    st.write("Workbook:", str(store.path))
    if _live_total == 0:
        st.warning(
            "No listings in this workspace yet. Go to **My Agent Setup → Start hunting**, "
            "or **Find jobs now**. Check nickname matches the one you hunted with."
        )
    elif _cloud:
        st.info("Press **Start** to keep searching, or **Find jobs now** for one quick round.")
    elif agent_live.get("alive"):
        st.success("BG agent live — continuous hunt on VPS/local.")
    else:
        st.caption("Tip: on a VPS, start the background agent for continuous hunting.")

    st.subheader("Ranked opportunities")
    ov_rows = _visible_rows(_all_live)
    ov_rows, date_label = render_date_filter(ov_rows, key_prefix="overview")
    ov_rows, _flt = render_listing_filters(ov_rows, key_prefix="overview")
    date_label = f"{date_label} · {_flt}"
    ov_q = st.text_input("Filter company / title", key="overview_search")
    ov_min = st.slider("Min score", 0, 100, 0, key="overview_min_score")
    filtered = []
    for r in ov_rows:
        if r.opportunity_score < ov_min:
            continue
        blob = f"{r.company} {r.role_or_title}".lower()
        if ov_q and ov_q.lower() not in blob:
            continue
        filtered.append(r)
    ranked = sort_fit_then_fresh(filtered)
    # Fit/score order (rows_to_table would re-sort newest first)
    ov_data = []
    for r in ranked:
        ov_data.append(
            {
                "Score": r.opportunity_score,
                "Grade": r.grade,
                "Found at": format_found_at(r.discovered_date),
                "Type": r.opportunity_type,
                "Company": r.company,
                "Title": r.role_or_title,
                "Path": r.path,
                "Remote": r.remote_type,
                "Visa": r.visa_sponsorship,
                "Email": r.contact_email,
                "Phone": getattr(r, "contact_phone", "") or "",
                "LinkedIn": r.linkedin_url,
                "Source": r.source_name,
                "URL": r.source_url,
                "Status": r.status,
                "Posted": format_12h(r.posted_date) if r.posted_date else "",
                "Open": r.source_url or "",
            }
        )
    st.dataframe(ov_data, use_container_width=True, height=480, column_config=_open_link_config())
    st.caption(
        f"{len(ov_data)} rows · sorted by fit score then freshness · {date_label}"
    )

    st.markdown("#### Row actions")
    if not ranked:
        st.caption("No rows match filters.")
    else:
        labels = [
            f"{int(r.opportunity_score or 0)} · {r.company} — {r.role_or_title}"[:100]
            for r in ranked[:60]
        ]
        pick = st.selectbox(
            "Select listing",
            options=list(range(len(labels))),
            format_func=lambda i: labels[i],
            key="overview_row_pick",
        )
        rec = ranked[pick]
        a1, a2, a3, a4, a5 = st.columns(5)
        if rec.source_url:
            a1.markdown(f"[Open posting]({rec.source_url})")
        else:
            a1.caption("No URL")
        if a2.button("Apply Assist", key="ov_to_apply"):
            st.session_state["dashboard_page"] = "Apply Assist"
            st.session_state["apply_preselect_id"] = rec.id
            st.rerun()
        if a3.button("Mark applied", key="ov_mark_applied"):
            store.update_opportunity_fields(
                rec.id,
                status="applied",
                notes_append=f"[overview-applied {datetime.now().strftime('%Y-%m-%d %H:%M')}]",
                next_action="await_response",
            )
            st.success("Marked applied.")
            st.rerun()
        if a4.button("Skip", key="ov_mark_skip"):
            store.update_opportunity_fields(
                rec.id,
                status="skipped",
                notes_append="[skipped via overview]",
                next_action="",
            )
            st.warning("Skipped.")
            st.rerun()
        contact_bits = [
            x
            for x in (
                rec.contact_email,
                getattr(rec, "contact_phone", "") or "",
                rec.linkedin_url,
            )
            if x
        ]
        a5.code(contact_bits[0] if contact_bits else "(no contact)", language=None)
        if contact_bits:
            st.caption("Contact: " + " · ".join(contact_bits))

elif page == "Apply Assist":
    st.subheader("Apply Assist — review before you send")
    st.caption(
        "Opens the apply URL and builds email / form drafts for **you** to paste. "
        "Nothing is submitted automatically. Arbeitnow listings are listed first "
        "(they usually redirect to the employer ATS)."
    )
    all_rows = _visible_rows(store.load_all_opportunities())
    candidates = rank_apply_candidates(all_rows)
    only_an = st.checkbox("Arbeitnow only", value=False, key="apply_arbeitnow_only")
    if only_an:
        candidates = [r for r in candidates if is_arbeitnow(r)]
    min_sc = st.slider("Min score", 0, 100, 40, key="apply_min_score")
    candidates = [r for r in candidates if float(r.opportunity_score or 0) >= min_sc]

    if not candidates:
        st.warning("No applyable rows (need URL or email; not expired/applied). Hunt first from My Agent Setup.")
    else:
        labels = [
            (
                f"{'AN · ' if is_arbeitnow(r) else ''}"
                f"{r.grade or '-'} {int(r.opportunity_score or 0)} · {r.company} — {r.role_or_title}"
            )
            for r in candidates[:80]
        ]
        pre_id = st.session_state.pop("apply_preselect_id", None)
        default_idx = 0
        if pre_id:
            for i, r in enumerate(candidates[:80]):
                if r.id == pre_id:
                    default_idx = i
                    break
        pick = st.selectbox(
            "Choose listing",
            options=list(range(len(labels))),
            format_func=lambda i: labels[i],
            index=min(default_idx, len(labels) - 1),
            key="apply_listing_pick",
        )
        rec = candidates[pick]
        st.write(
            f"**{rec.company}** — {rec.role_or_title}  \n"
            f"Source: `{rec.source_name or '—'}` · Path {rec.path or '—'} · "
            f"Status `{rec.status}` · Visa `{rec.visa_sponsorship or '—'}`"
        )
        if rec.source_url:
            st.markdown(f"[Open listing URL]({rec.source_url})")
        if rec.contact_email:
            st.write("Contact email:", rec.contact_email)

        # One-click outcome: these marks are what `calibrate` and `follow-ups` learn from
        st.caption("Quick status: every mark teaches the scoring what you actually want")
        q1, q2, q3, q4 = st.columns(4)
        quick = None
        if q1.button("Applied", key=f"q_applied_{rec.id}"):
            quick = ("applied", "await_response")
        if q2.button("Not a fit", key=f"q_skip_{rec.id}"):
            quick = ("skipped", "")
        if q3.button("Interview", key=f"q_int_{rec.id}"):
            quick = ("interview", "prepare_interview")
        if q4.button("Rejected", key=f"q_rej_{rec.id}"):
            quick = ("rejected", "")
        if quick:
            store.update_opportunity_fields(
                rec.id,
                status=quick[0],
                notes_append=f"[{quick[0]} {datetime.now().strftime('%Y-%m-%d %H:%M')}]",
                next_action=quick[1],
            )
            st.success(f"Marked {quick[0]}.")

        c1, c2, c3 = st.columns(3)
        do_url = c1.checkbox("Open apply URL in browser", value=True)
        do_mail = c2.checkbox("Open mail draft (mailto)", value=False)
        do_save = c3.checkbox("Save markdown draft", value=True)

        if st.button("Prepare apply packet", type="primary"):
            packet = prepare_application(
                rec,
                open_url=do_url,
                open_mail=do_mail and bool(rec.contact_email),
                save_draft=do_save,
            )
            st.session_state["apply_packet"] = packet.to_dict()
            store.update_opportunity_fields(
                rec.id,
                status="drafted" if (rec.status or "").lower() in ("", "new", "qualified", "needs_review") else None,
                notes_append=f"[apply-assist {packet.draft_path or 'no-file'}]",
                next_action="review_and_submit_manually",
            )
            st.success(
                "Packet ready. Review below, then submit yourself on the employer site. "
                + (f"Draft saved: `{packet.draft_path}`" if packet.draft_path else "")
            )

        packet_data = st.session_state.get("apply_packet")
        if packet_data and packet_data.get("opportunity_id") == rec.id:
            st.markdown("### Email subject")
            st.code(packet_data.get("subject") or "", language=None)
            st.markdown("### Email body")
            st.text_area("body", value=packet_data.get("email_body") or "", height=280, label_visibility="collapsed")
            st.markdown("### Short pitch")
            st.code(packet_data.get("short_pitch") or "", language=None)
            st.markdown("### Form answers")
            st.json(packet_data.get("form_answers") or {})
            st.markdown("### Checklist")
            for item in packet_data.get("checklist") or []:
                st.write(f"- [ ] {item}")
            st.info(packet_data.get("notes") or "")
            st.caption(f"Candidate profile used: {CANDIDATE['name']} · {CANDIDATE['email']}")

            m1, m2, m3 = st.columns(3)
            if m1.button("I submitted — mark Applied", key="apply_mark_applied"):
                store.update_opportunity_fields(
                    rec.id,
                    status="applied",
                    notes_append=f"[manual-applied {datetime.now().strftime('%Y-%m-%d %H:%M')}]",
                    next_action="await_response",
                )
                st.session_state.pop("apply_packet", None)
                st.success("Marked applied in Excel.")
                st.rerun()
            if m2.button("Skip / not a fit", key="apply_mark_skip"):
                store.update_opportunity_fields(
                    rec.id,
                    status="skipped",
                    notes_append="[skipped via apply-assist]",
                    next_action="",
                )
                st.session_state.pop("apply_packet", None)
                st.warning("Marked skipped.")
                st.rerun()
            if m3.button("Back to Overview", key="apply_to_overview"):
                st.session_state["dashboard_page"] = "Overview"
                st.rerun()

elif page == "Clients":
    st.subheader("Clients — people who need your skills")
    st.caption(
        "Public posts from Reddit, Hacker News, Freelancer.com, X/LinkedIn/Facebook posts (via free "
        "web search), RemoteOK and Remotive, matched to YOUR titles, skills and Looking-for "
        "(any profession). Email & phone only when published — never invented."
    )
    rows = [
        r
        for r in _visible_rows(store.load_all_opportunities())
        if r.opportunity_type.lower() == "client"
    ]
    rows, date_label = render_date_filter(rows, key_prefix="clients")
    rows, _flt = render_listing_filters(rows, key_prefix="clients")
    date_label = f"{date_label} · {_flt}"
    f1, f2, f3 = st.columns(3)
    only_email = f1.checkbox("Has email", value=False, key="clients_email")
    only_phone = f2.checkbox("Has phone", value=False, key="clients_phone")
    only_contact = f3.checkbox("Any contact (email/phone/LinkedIn)", value=False, key="clients_any")
    min_score = st.slider("Min score", 0, 100, 0, key="clients_min")
    grade = st.multiselect(
        "Grade", ["A", "B", "C", "Low"], default=["A", "B", "C", "Low"], key="clients_grade"
    )
    q = st.text_input("Search company / need", key="clients_q")
    filtered = []
    for r in rows:
        if r.opportunity_score < min_score:
            continue
        if r.grade and r.grade not in grade:
            continue
        if only_email and not r.contact_email:
            continue
        if only_phone and not getattr(r, "contact_phone", ""):
            continue
        if only_contact and not (
            r.contact_email
            or getattr(r, "contact_phone", "")
            or getattr(r, "contact_whatsapp", "")
            or r.linkedin_url
        ):
            continue
        blob = f"{r.company} {r.role_or_title} {r.description}".lower()
        if q and q.lower() not in blob:
            continue
        filtered.append(r)
    client_view = []
    for r in sort_newest_found(filtered):
        client_view.append(
            {
                "Found at": format_found_at(r.discovered_date),
                "Score": r.opportunity_score,
                "Grade": r.grade,
                "Company": r.company,
                "Need / Title": r.role_or_title,
                "Email": r.contact_email,
                "Phone": getattr(r, "contact_phone", "") or "",
                "WhatsApp": getattr(r, "contact_whatsapp", "") or "",
                "LinkedIn": r.linkedin_url,
                "Budget": r.salary_or_budget,
                "Location": r.location,
                "Remote": r.remote_type,
                "Intent": r.intent_classification,
                "Source": r.source_name,
                "URL": r.source_url,
                "Open": r.source_url,
                "Status": r.status,
            }
        )
    st.dataframe(client_view, use_container_width=True, height=520, column_config=_open_link_config())
    with_email = sum(1 for r in filtered if r.contact_email)
    with_phone = sum(1 for r in filtered if getattr(r, "contact_phone", ""))
    st.caption(
        f"{len(client_view)} clients · email {with_email} · phone {with_phone} · "
        f"{date_label} · {store.path}"
    )
    if st.button("Find client leads now", key="clients_hunt_btn", type="primary"):
        from agent.dashboard.discover import run_inline_discovery

        with st.spinner("Searching public client posts for your profile (1–3 min)…"):
            result = run_inline_discovery(engine="clients", slug=get_session_slug())
        part = (result.get("parts") or {}).get("clients") or {}
        if result.get("busy"):
            st.warning(result.get("error") or "A search is already running for you.")
        elif part.get("error"):
            st.error(part.get("error"))
        else:
            st.success(
                f"Added {part.get('added', 0)} new client leads · kept {part.get('kept', 0)} · "
                f"with email {part.get('with_email', 0)}"
            )

elif page in (
    "All Opportunities",
    "Jobs",
    "Contracts & Freelance",
    "Founders & Clients",
    "Recruiters",
    "Agencies",
    "Companies",
):
    rows = _visible_rows(store.load_all_opportunities())
    type_filter = {
        "Jobs": {"job"},
        "Contracts & Freelance": {"contract", "freelance"},
        "Founders & Clients": {"founder"},
        "Recruiters": {"recruiter"},
        "Agencies": {"agency"},
        "Companies": {"company"},
    }.get(page)
    if type_filter:
        rows = [r for r in rows if r.opportunity_type.lower() in type_filter]

    rows, date_label = render_date_filter(rows, key_prefix=page.replace(" ", "_").lower())
    rows, _flt = render_listing_filters(rows, key_prefix=page.replace(" ", "_").lower())
    date_label = f"{date_label} · {_flt}"
    min_score = st.slider("Min score", 0, 100, 0)
    grade = st.multiselect("Grade", ["A", "B", "C", "Low"], default=["A", "B", "C", "Low"])
    q = st.text_input("Search company / title")
    filtered = []
    for r in rows:
        if r.opportunity_score < min_score:
            continue
        if r.grade and r.grade not in grade:
            continue
        blob = f"{r.company} {r.role_or_title}".lower()
        if q and q.lower() not in blob:
            continue
        filtered.append(r)
    data = rows_to_table(filtered)
    st.dataframe(data, use_container_width=True, height=520, column_config=_open_link_config())
    st.caption(
        f"{len(data)} rows · newest on top · "
        f"Found at = current time when saved · Posted = listing publish date · "
        f"{date_label} · {store.path}"
    )

elif page == "Contacts":
    rows = [
        r
        for r in _visible_rows(store.load_all_opportunities())
        if r.contact_email or getattr(r, "contact_phone", "") or getattr(r, "contact_whatsapp", "")
    ]
    rows, date_label = render_date_filter(rows, key_prefix="contacts")
    rows, _flt = render_listing_filters(rows, key_prefix="contacts")
    date_label = f"{date_label} · {_flt}"
    st.dataframe(
        [
            {
                "Company": r.company,
                "Name": r.contact_name,
                "Position": r.contact_position,
                "Email": r.contact_email,
                "Phone": getattr(r, "contact_phone", "") or "",
                "WhatsApp": getattr(r, "contact_whatsapp", "") or "",
                "Status": r.email_status,
                "Type": r.opportunity_type,
                "LinkedIn": r.linkedin_url,
                "Source": r.source_url,
                "Found at": format_found_at(r.discovered_date),
            }
            for r in rows
        ],
        use_container_width=True,
    )
    st.caption(f"{len(rows)} contacts · {date_label}")
    if st.button("Find emails & phones now", key="contacts_enrich_btn", type="primary"):
        from agent.dashboard.discover import run_inline_discovery

        with st.spinner("Reading public contact pages of your leads (1–2 min)…"):
            result = run_inline_discovery(engine="contacts", slug=get_session_slug())
        part = (result.get("parts") or {}).get("contacts") or {}
        if result.get("busy"):
            st.warning(result.get("error") or "A search is already running for you.")
        else:
            st.success(f"Checked {part.get('checked', 0)} leads · found contacts for {part.get('found', 0)}")

elif page == "Source Performance":
    from agent.net_health import breaker
    from agent.quality.source_yield import source_yield_report

    st.subheader("Which sources earn their run time")
    st.caption(
        "Gate seen/kept = listings the source sent and how many passed the filters. "
        "Apply+ = open Strong apply / Apply rows. Expired later = dropped afterwards by "
        "rescreen, the job-page recheck or the closed-job check."
    )
    st.dataframe(source_yield_report(store), use_container_width=True, hide_index=True)
    st.subheader("Source health")
    health = breaker.status()
    if health:
        st.dataframe(
            [
                {
                    "Source": k,
                    "Paused": "yes" if v.get("paused") else "",
                    "Paused until": v.get("paused_until_human", "") if v.get("paused") else "",
                    "Fails in a row": v.get("fails", 0),
                    "Last error": v.get("last_error", ""),
                    "Last OK": v.get("last_ok", ""),
                }
                for k, v in health.items()
            ],
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.caption("No source failures recorded.")
    st.caption(f"Workbook: {store.path}")
    st.subheader("Source performance")
    st.caption(f"Workbook: `{store.path}`")
    sheet_rows = store.load_source_performance()
    if sheet_rows:
        st.markdown("#### Engine run stats (Source Performance sheet)")
        st.dataframe(sheet_rows, use_container_width=True, height=320)
    else:
        st.info("No Source Performance rows yet — run a hunt once.")
    agg = store.source_stats_from_opportunities()
    if agg:
        st.markdown("#### Listings by source (from Excel opportunities)")
        st.dataframe(agg, use_container_width=True, height=360)
        st.caption(f"{len(agg)} sources · {sum(int(x['Listings']) for x in agg)} listings")
    else:
        st.warning("No opportunities yet — Start hunting from My Agent Setup.")

elif page == "Search Configuration":
    cfg = ROOT / "agent" / "config" / "default.yaml"
    st.code(cfg.read_text(encoding="utf-8") if cfg.exists() else "missing config", language="yaml")

elif page == "Logs":
    st.caption("Live scrape trail — scrapers + Gemini/AI steps (lines starting with AI ▶ / AI ✔)")
    activity = ROOT / "logs" / "agent_activity.log"
    log_path = ROOT / "logs" / "agent.log"
    if activity.exists():
        raw_act = activity.read_text(encoding="utf-8")
        st.subheader("Activity (scrape / read / save / AI)")
        st.code(raw_act[-12000:], language="text")
        ai_lines = [ln for ln in raw_act.splitlines() if " AI " in ln or ln.endswith("ai_listings") or "Gemini" in ln or "AI ▶" in ln or "AI ✔" in ln or "AI ✖" in ln or "AI ·" in ln]
        st.subheader("Gemini / AI only")
        if ai_lines:
            st.code("\n".join(ai_lines[-80:]), language="text")
        else:
            st.info(
                "No Gemini lines yet. Press **Start** / **Run discovery now** with "
                "`GEMINI_API_KEY` in `.env` — then refresh this page."
            )
    else:
        st.write("No agent_activity.log yet — start the agent once.")
    if log_path.exists():
        with st.expander("Full agent.log (technical)"):
            st.text(log_path.read_text(encoding="utf-8")[-8000:])
    st.json({"state": state, "control": control})
    st.code(
        "Watch live in PowerShell:\n"
        "Get-Content D:\\jobboard\\ai-job-search\\logs\\agent_activity.log -Wait -Tail 50",
        language="powershell",
    )

elif page == "Settings":
    st.write("Workbook:", store.path)
    st.write("Workspace:", get_session_slug())
    st.write("Backups:", ROOT / "backups")
    st.write("Open-site guide:", ROOT / "README_OPEN.md")
    st.write("Profile template JSON:", ROOT / "data" / "profile_template.json")
    st.write("No login — each visitor enters their mobile number, uploads docs, hunts.")
    st.write("Existing `/scrape` and `/leads` workflows are unchanged.")
    st.write("Agent Excel store is per-workspace under data/workspaces/m-<number>/.")
    st.markdown("#### Cloud backup (Supabase)")
    from agent.storage import supabase_sync

    _cs = supabase_sync.status()
    if _cs["enabled"]:
        st.success(f"ON · bucket `{_cs['bucket']}` · {_cs['url']}")
        if st.button("Back up my workspace now", key="supabase_push_now"):
            st.write(supabase_sync.push_now(get_session_slug()))
    else:
        st.warning(
            "OFF — add SUPABASE_URL and SUPABASE_SECRET_KEY to Streamlit Secrets. "
            "Without it, listings are lost when the hosted app restarts."
        )
