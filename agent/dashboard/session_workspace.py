"""Per-browser session workspace — avoids concurrent users stealing active_workspace.json."""

from __future__ import annotations

from typing import Any

import streamlit as st

_SESSION_KEY = "workspace_slug"


def _restore(slug: str) -> None:
    """Bring this workspace's saved files back from Supabase (once per server process)."""
    if not slug or slug == "default" or slug.startswith("guest-"):
        return  # brand-new visitors have nothing saved yet
    try:
        from agent.storage.supabase_sync import ensure_restored

        ensure_restored(slug)
    except Exception:  # noqa: BLE001
        pass


def get_session_slug() -> str:
    """UI source of truth for this browser tab.

    Order: session state → ``?ws=`` query param → ``default``.

    Does **not** follow ``data/active_workspace.json`` (the BG agent rotates that
    pointer, which made refresh jump to another nickname and look like listings
    vanished).
    """
    from agent.profile.workspace import slugify

    from agent.profile.workspace import bind_request_workspace

    raw = st.session_state.get(_SESSION_KEY)
    if isinstance(raw, str) and raw.strip():
        _restore(slugify(raw))
        return bind_request_workspace(raw)

    try:
        qp = st.query_params.get("ws")
        if isinstance(qp, list):
            qp = qp[0] if qp else ""
        if isinstance(qp, str) and qp.strip():
            slug = slugify(qp)
            _restore(slug)
            st.session_state[_SESSION_KEY] = slug
            return bind_request_workspace(slug)
    except Exception:  # noqa: BLE001
        pass

    # First visit: a brand-new private, EMPTY workspace. Never the shared "default"
    # one, which held another person's old listings.
    slug = new_guest_slug()
    st.session_state[_SESSION_KEY] = slug
    try:
        st.query_params["ws"] = slug
    except Exception:  # noqa: BLE001
        pass
    return bind_request_workspace(slug)


def is_guest_slug(slug: str) -> bool:
    return slug in ("", "default") or slug.startswith("guest-")


def new_guest_slug() -> str:
    """Fresh empty workspace for a first-time visitor (no profile, no listings)."""
    import secrets

    from agent.profile.loader import ensure_profile
    from agent.profile.workspace import WORKSPACES

    for _ in range(20):
        slug = f"guest-{secrets.token_hex(4)}"
        if not (WORKSPACES / slug).exists():
            break
    ensure_profile(slug)  # writes an empty profile; no hunting until CV/profile is filled
    return slug


def set_session_slug(nickname: str, *, sync_disk_active: bool = True) -> str:
    """Bind this session to a nickname workspace; optionally update global active pointer."""
    from agent.profile.loader import ensure_profile, switch_workspace
    from agent.profile.workspace import slugify, workspace_dir

    from agent.profile.workspace import bind_request_workspace

    slug = slugify(nickname)
    workspace_dir(slug)
    bind_request_workspace(slug)
    _restore(slug)  # before ensure_profile, which would write an empty profile
    ensure_profile(slug)
    st.session_state[_SESSION_KEY] = slug
    try:
        st.query_params["ws"] = slug
    except Exception:  # noqa: BLE001
        pass
    if sync_disk_active:
        # Keep VPS background agent aware of last-focused workspace
        switch_workspace(slug)
    return slug


def session_profile(*, refresh: bool = True) -> Any:
    from agent.profile.loader import ensure_profile

    return ensure_profile(get_session_slug())


def session_store():
    from agent.profile.loader import store_for_slug

    return store_for_slug(get_session_slug())
