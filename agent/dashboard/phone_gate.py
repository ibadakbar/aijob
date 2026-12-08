"""Step 1 of My Agent Setup: the mobile number that keeps this user's data together."""

from __future__ import annotations

import shutil
from typing import Any

import streamlit as st

from agent.profile.phone import display_phone, is_phone_slug, normalize_phone, phone_slug


def _has_data(slug: str) -> bool:
    """Profile filled in, a document uploaded, or listings saved."""
    from agent.profile.loader import get_profile
    from agent.profile.workspace import WORKSPACES

    base = WORKSPACES / slug
    if not base.is_dir():
        return False
    if (base / "opportunities.xlsx").is_file():
        return True
    for sub in ("documents", "uploads"):
        d = base / sub
        if d.is_dir() and any(p.is_file() for p in d.rglob("*")):
            return True
    try:
        p = get_profile(slug, refresh=True)
        return bool((p.name or "").strip() or (p.looking_for or "").strip() or p.target_titles)
    except Exception:  # noqa: BLE001
        return False


def adopt_phone_workspace(new_slug: str, *, from_slug: str = "") -> dict[str, Any]:
    """Point this visitor at their number's workspace.

    1. Saved in Supabase → restore it (returning user on a fresh server).
    2. Already on this server → use it.
    3. Otherwise carry over what they filled in as a guest (CV, profile).
    """
    from agent.profile.workspace import WORKSPACES

    out: dict[str, Any] = {"slug": new_slug, "source": "new"}
    try:
        from agent.storage import supabase_sync

        if supabase_sync.enabled() and supabase_sync.remote_has(new_slug):
            res = supabase_sync.pull_workspace(new_slug, overwrite_rel={"user_profile.json"})
            supabase_sync._restored.add(new_slug)  # noqa: SLF001 — already restored
            out.update(source="cloud", downloaded=res.get("downloaded", 0))
            return out
    except Exception as exc:  # noqa: BLE001
        out["cloud_error"] = str(exc)[:200]
    if _has_data(new_slug):
        out["source"] = "server"
        return out
    if from_slug and from_slug != new_slug and _has_data(from_slug):
        src, dst = WORKSPACES / from_slug, WORKSPACES / new_slug
        shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.lock", "tmp"))
        out["source"] = "guest"
    return out


def _set_profile_phone(slug: str, digits: str) -> None:
    from agent.profile.loader import get_profile, save_profile

    try:
        p = get_profile(slug, refresh=True)
        if not (p.phone or "").strip():
            p.phone = f"+{digits}"
        save_profile(p, slug=slug)  # also queues the Supabase backup
    except Exception:  # noqa: BLE001
        pass


def render_phone_gate() -> bool:
    """True when this visitor has entered their number; else shows the form and returns False."""
    from agent.dashboard.browser_store import persist_to_browser
    from agent.dashboard.session_workspace import get_session_slug, set_session_slug

    slug = get_session_slug()
    if is_phone_slug(slug):
        c1, c2 = st.columns([4, 1])
        c1.caption(
            f"📱 Saved under **{display_phone(slug)}** — use the same number next time to get your "
            "profile, CV and listings back."
        )
        if c2.button("Change number", key="phone_change"):
            st.session_state["_phone_change"] = True
            st.rerun()
        if not st.session_state.get("_phone_change"):
            return True

    st.markdown("### Step 1 — Your mobile number")
    st.caption(
        "Your profile, CV and listings are saved under this number. "
        "Next time, enter the same number to get everything back."
    )
    with st.form("phone_gate_form"):
        raw = st.text_input("Mobile number (with country code)", placeholder="+92 300 1234567")
        go = st.form_submit_button("Continue", type="primary")
    if not go:
        return False
    digits, err = normalize_phone(raw)
    if err:
        st.error(err)
        return False
    new_slug = phone_slug(digits)
    res = adopt_phone_workspace(new_slug, from_slug=slug)
    set_session_slug(new_slug, sync_disk_active=True)
    _set_profile_phone(new_slug, digits)
    persist_to_browser(reason="phone")
    st.session_state.pop("_phone_change", None)
    for k in list(st.session_state.keys()):
        if str(k).startswith("setup_"):
            del st.session_state[k]  # show the restored / carried-over values
    st.session_state["setup_hunt_msg"] = {
        "cloud": f"Welcome back — restored your saved profile, CV and listings for {display_phone(digits)}.",
        "server": f"Welcome back — using your saved workspace for {display_phone(digits)}.",
        "guest": f"Saved under {display_phone(digits)}. Now complete your profile below.",
        "new": f"Saved under {display_phone(digits)}. Now upload your CV and complete your profile.",
    }.get(res.get("source", "new"), "")
    st.rerun()
    return False
