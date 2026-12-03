"""Per-browser session workspace — avoids concurrent users stealing active_workspace.json."""

from __future__ import annotations

from typing import Any

import streamlit as st

_SESSION_KEY = "workspace_slug"


def get_session_slug() -> str:
    """UI source of truth for this browser tab.

    Order: session state → ``?ws=`` query param → ``default``.

    Does **not** follow ``data/active_workspace.json`` (the BG agent rotates that
    pointer, which made refresh jump to another nickname and look like listings
    vanished).
    """
    from agent.profile.workspace import slugify

    raw = st.session_state.get(_SESSION_KEY)
    if isinstance(raw, str) and raw.strip():
        return slugify(raw)

    try:
        qp = st.query_params.get("ws")
        if isinstance(qp, list):
            qp = qp[0] if qp else ""
        if isinstance(qp, str) and qp.strip():
            slug = slugify(qp)
            st.session_state[_SESSION_KEY] = slug
            return slug
    except Exception:  # noqa: BLE001
        pass

    st.session_state[_SESSION_KEY] = "default"
    return "default"


def set_session_slug(nickname: str, *, sync_disk_active: bool = True) -> str:
    """Bind this session to a nickname workspace; optionally update global active pointer."""
    from agent.profile.loader import ensure_profile, switch_workspace
    from agent.profile.workspace import slugify, workspace_dir

    slug = slugify(nickname)
    workspace_dir(slug)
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
