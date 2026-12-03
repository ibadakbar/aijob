"""Guided My Agent Setup wizard — nickname → CV → review → prefs → hunt."""

from __future__ import annotations

import json

import streamlit as st

from agent.profile.documents import (
    ALLOWED_EXT,
    DOC_CATEGORIES,
    apply_suggestions_to_profile,
    list_category_files,
    process_upload,
    remove_document,
    save_upload,
)
from agent.dashboard.session_workspace import (
    get_session_slug,
    session_store,
    set_session_slug,
)
from agent.profile.loader import (
    export_profile_json,
    get_profile,
    import_profile_json,
    save_profile,
)
from agent.profile.match import profile_is_ready
from agent.profile.normalize import is_essay_looking_for, prepare_profile_for_hunt
from agent.profile.schema import (
    MOBILITY_FLEXIBLE,
    MOBILITY_LOCAL_ONLY,
    MOBILITY_REMOTE_INTERNATIONAL,
    UserProfile,
)
from agent.profile.workspace import list_workspaces, slugify

_FILL_FROM_DOC = frozenset({"cv", "linkedin", "projects"})
_WIZARD_STEPS = (
    (1, "Nickname"),
    (2, "Upload CV"),
    (3, "Review autofill"),
    (4, "Search prefs"),
    (5, "Start hunting"),
)


def _maybe_auto_nickname_from_name(name: str) -> str | None:
    """If still on default, switch session (+ disk) to a nickname from CV name."""
    active = get_session_slug()
    if active not in ("default", ""):
        return None
    nick = slugify(name)
    if not nick or nick == "default":
        return None
    set_session_slug(nick, sync_disk_active=True)
    return nick


def _hunt_with_progress(p: UserProfile) -> dict:
    """Normalize, save, and hunt with staged status UI."""
    from agent.dashboard.discover import save_profile_and_hunt

    slug = get_session_slug()
    stages: list[str] = []

    def _cb(stage: str, extra: dict) -> None:
        stages.append(stage)
        label = {
            "queued": "Queued hunt…",
            "sources": f"Searching boards ({extra.get('looking_for') or 'your profile'})…",
            "writing_excel": f"Writing Excel (+{extra.get('added', 0)} new)…",
            "done": "Done",
            "skipped": f"Skipped: {extra.get('reason') or '—'}",
            "error": f"Error: {extra.get('error') or '—'}",
        }.get(stage, stage)
        st.session_state["_hunt_stage_label"] = label

    with st.status(
        "Hunting jobs for your profile (Freehire / JobSpy / dorks) — wait 30–90s…",
        expanded=True,
    ) as status:
        outcome = save_profile_and_hunt(p, slug=slug, progress=_cb)
        label = st.session_state.pop("_hunt_stage_label", "Done")
        disc = outcome.get("discovery") or {}
        if disc.get("busy") or disc.get("error"):
            status.update(label=f"Hunt blocked: {disc.get('error') or 'busy'}", state="error")
        elif disc.get("skipped"):
            status.update(label=f"Skipped — {disc.get('reason')}", state="error")
        elif int(disc.get("added") or 0) == 0 and int(disc.get("kept") or 0) == 0:
            status.update(label=disc.get("reason") or "No new rows", state="complete")
        else:
            status.update(
                label=f"Done · +{disc.get('added', 0)} new · kept {disc.get('kept', 0)} · {label}",
                state="complete",
            )
        st.write("Stages:", " → ".join(stages) or "—")
        st.caption(f"Mode: {outcome.get('mode') or disc.get('mode') or '—'}")
    outcome["_stages"] = stages
    return outcome


def _format_fill_summary(suggestions: dict) -> str:
    bits: list[str] = []
    for key, label in (
        ("name", "Name"),
        ("email", "Email"),
        ("phone", "Phone"),
        ("location", "Location"),
        ("linkedin", "LinkedIn"),
        ("github", "GitHub"),
        ("portfolio", "Portfolio"),
        ("headline", "Headline"),
        ("industry", "Industry"),
        ("looking_for", "Looking for"),
    ):
        val = (suggestions.get(key) or "").strip()
        if val:
            conf = (suggestions.get("confidence") or {}).get(key, "")
            tag = f" [{conf}]" if conf else ""
            bits.append(f"**{label}:** {val}{tag}")
    titles = suggestions.get("titles") or []
    skills = suggestions.get("skills") or []
    if titles:
        bits.append(f"**Titles:** {', '.join(titles[:5])}")
    if skills:
        bits.append(f"**Skills:** {', '.join(skills[:12])}")
    return " · ".join(bits) if bits else "No clear fields found — fill the form manually."


def _wizard_step() -> int:
    step = int(st.session_state.get("setup_wizard_step") or 1)
    return max(1, min(5, step))


def _set_step(step: int) -> None:
    st.session_state["setup_wizard_step"] = max(1, min(5, int(step)))


def _go_overview_after_hunt(added: int, kept: int, msg: str) -> None:
    st.session_state["setup_hunt_msg"] = msg
    st.session_state["overview_banner"] = (
        f"**{added} new** for you this hunt (kept {kept}). Review rows below."
    )
    st.session_state["dashboard_page"] = "Overview"
    _set_step(5)


def _render_step_indicator(current: int) -> None:
    cols = st.columns(len(_WIZARD_STEPS))
    for i, (num, label) in enumerate(_WIZARD_STEPS):
        if num < current:
            cols[i].success(f"{num} · {label}")
        elif num == current:
            cols[i].info(f"**{num} · {label}**")
        else:
            cols[i].caption(f"{num} · {label}")


def _nav_row(*, back: int | None, next_step: int | None, next_label: str = "Continue", next_disabled: bool = False) -> None:
    c1, c2, _ = st.columns([1, 1, 2])
    if back is not None and c1.button("← Back", key=f"wiz_back_{_wizard_step()}"):
        _set_step(back)
        st.rerun()
    if next_step is not None and c2.button(
        next_label,
        type="primary",
        disabled=next_disabled,
        key=f"wiz_next_{_wizard_step()}",
    ):
        _set_step(next_step)
        st.rerun()


def render_my_agent_setup() -> None:
    """Gated wizard: nickname → upload → review → prefs → hunt."""
    from agent.dashboard.browser_store import hydrate_from_browser, persist_to_browser
    from agent.dashboard.discover import hunt_mode_label, is_streamlit_cloud

    hydrate_from_browser()
    restored = st.session_state.get("_ujfa_ls_restored")
    if restored and restored.get("ok") and restored.get("slug"):
        set_session_slug(str(restored["slug"]), sync_disk_active=True)

    st.subheader("My Agent Setup")
    st.success(
        "**Pro form:** nickname → upload CV → confirm profile → **Start hunting**. "
        "Listings are scraped for *your* profile only."
    )
    mode = hunt_mode_label()
    if is_streamlit_cloud():
        st.warning(
            f"**{mode}:** Start hunting runs inside this page (30–90s). "
            "Background agent cannot stay alive on Community Cloud."
        )
    else:
        st.caption(f"Hunt mode: **{mode}** · inline one-shot always works; BG is optional on VPS/local.")

    if restored and restored.get("ok") and not st.session_state.get("_ujfa_ls_restored_shown"):
        st.session_state["_ujfa_ls_restored_shown"] = True
        st.info(
            f"Restored from this browser’s localStorage → workspace **`{restored.get('slug')}`** "
            f"· {restored.get('docs', 0)} document(s)."
        )

    step = _wizard_step()
    _render_step_indicator(step)

    if st.session_state.get("setup_hunt_msg"):
        st.success(st.session_state.pop("setup_hunt_msg"))

    p = get_profile(get_session_slug(), refresh=True)

    if step == 1:
        _render_step_nickname(persist_to_browser)
    elif step == 2:
        _render_step_upload(persist_to_browser)
    elif step == 3:
        _render_step_review(p, persist_to_browser)
    elif step == 4:
        _render_step_prefs(p, persist_to_browser)
    else:
        _render_step_hunt(persist_to_browser)


def _render_step_nickname(persist_to_browser) -> None:
    st.markdown("### Step 1 · Workspace nickname")
    st.caption(
        "No login. Nickname keeps your Excel/listings separate from other visitors."
    )
    active = get_session_slug()
    c1, c2 = st.columns([3, 1])
    nick = c1.text_input(
        "Nickname",
        value=active,
        key="setup_ws_nick",
        placeholder="e.g. ifra  or  sara_nurse",
    )
    if c2.button("Switch", key="setup_ws_switch"):
        set_session_slug(nick, sync_disk_active=True)
        persist_to_browser(reason="switch")
        st.session_state.pop("_ujfa_ls_restored_shown", None)
        st.rerun()
    st.caption(
        f"Workspace: `{get_session_slug()}` · `data/workspaces/{get_session_slug()}/`"
    )
    try:
        from agent.profile.workspace import list_ready_slugs, workbook_path
        from agent.storage.excel_store import ExcelStore

        ready = list_ready_slugs()
        if ready:
            bits = []
            here = get_session_slug()
            for slug in ready:
                try:
                    n = len(ExcelStore(workbook_path(slug)).load_all_opportunities())
                except Exception:  # noqa: BLE001
                    n = 0
                mark = " ← you" if slug == here else ""
                bits.append(f"`{slug}` ({n}){mark}")
            st.info("Ready workspaces: " + " · ".join(bits))
    except Exception:  # noqa: BLE001
        pass
    with st.expander("Other workspaces"):
        rows = list_workspaces()
        if rows:
            st.dataframe(rows, width="stretch")

    slug_ok = bool(slugify(get_session_slug()))
    _nav_row(back=None, next_step=2, next_label="Continue to upload", next_disabled=not slug_ok)


def _render_step_upload(persist_to_browser) -> None:
    st.markdown("### Step 2 · Upload CV")
    st.caption(
        "Upload your **CV** (PDF/DOCX/TXT). We extract name, email, titles, skills. "
        "Images are stored only (no OCR). Optional: LinkedIn / projects."
    )
    types = sorted({e.lstrip(".") for e in ALLOWED_EXT if e != ".json"})
    for cat, label, help_text in DOC_CATEGORIES:
        if cat not in ("cv", "linkedin", "projects"):
            continue
        with st.expander(
            f"{label}  (`documents/{cat}/`)",
            expanded=(cat == "cv"),
        ):
            st.caption(help_text)
            up = st.file_uploader(
                f"One file → {cat}",
                type=types,
                accept_multiple_files=False,
                key=f"setup_doc_up_{cat}",
            )
            if up and st.button(f"Save to {cat}", key=f"setup_doc_save_{cat}"):
                path = save_upload(up.name, up.getvalue(), category=cat)
                result = process_upload(path, apply_to_profile=False, category=cat)
                if result.get("ok"):
                    sug = result.get("suggestions") or {}
                    if cat in _FILL_FROM_DOC and sug.get("name"):
                        moved = _maybe_auto_nickname_from_name(str(sug.get("name") or ""))
                        if moved:
                            st.session_state["setup_auto_nick"] = moved
                            path = save_upload(up.name, up.getvalue(), category=cat)
                    if cat in _FILL_FROM_DOC and sug:
                        apply_suggestions_to_profile(sug, overwrite_empty_only=True)
                        st.session_state["setup_last_fill"] = _format_fill_summary(sug)
                        st.session_state["setup_last_file"] = path.name
                        st.session_state["setup_last_confidence"] = sug.get("confidence") or {}
                        st.session_state["setup_last_suggestions"] = sug
                    else:
                        st.session_state["setup_last_fill"] = (
                            result.get("note")
                            or f"Saved `{path.name}`."
                        )
                        st.session_state["setup_last_file"] = path.name
                    persist_to_browser(reason=f"upload_{cat}")
                    _set_step(3)
                    st.rerun()
                else:
                    st.error(result.get("error") or "upload failed")
            files = list_category_files(cat)
            if not files:
                st.write("_Empty_")
            else:
                for f in files:
                    x1, x2, x3 = st.columns([5, 2, 2])
                    x1.write(f"**{f['name']}**")
                    x2.caption(f"{f['size']} B")
                    if x3.button("Remove", key=f"setup_rm_{cat}_{f['rel']}"):
                        out = remove_document(f["rel"])
                        if out.get("ok"):
                            persist_to_browser(reason=f"rm_{cat}")
                            st.rerun()
                        else:
                            st.error(out.get("error") or "remove failed")

    if st.session_state.get("setup_auto_nick"):
        st.success(
            f"Nickname set to **`{st.session_state.pop('setup_auto_nick')}`** from CV name."
        )
    if st.session_state.get("setup_last_fill"):
        st.info(
            f"From `{st.session_state.get('setup_last_file', 'document')}` → "
            + st.session_state["setup_last_fill"]
        )

    st.markdown("**Or import profile JSON**")
    json_up = st.file_uploader(
        "Profile JSON",
        type=["json"],
        accept_multiple_files=False,
        key="setup_json_only",
    )
    if json_up and st.button("Import JSON"):
        try:
            data = json.loads(json_up.getvalue().decode("utf-8"))
            if not isinstance(data, dict):
                st.error("JSON must be an object")
            else:
                save_upload(json_up.name, json_up.getvalue(), category="cv")
                import_profile_json(data, merge=True)
                persist_to_browser(reason="import_json")
                _set_step(3)
                st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error(str(exc))

    has_cv = bool(list_category_files("cv")) or bool(st.session_state.get("setup_last_fill"))
    _nav_row(
        back=1,
        next_step=3,
        next_label="Continue to review",
        next_disabled=False,
    )
    if not has_cv:
        st.caption("You can continue without a CV and fill fields manually.")


def _render_confidence_preview(confidence: dict) -> None:
    if not confidence:
        return
    st.markdown("**Parse confidence**")
    high = [k for k, v in confidence.items() if v == "high"]
    med = [k for k, v in confidence.items() if v == "medium"]
    low = [k for k, v in confidence.items() if v == "low"]
    c1, c2, c3 = st.columns(3)
    c1.success("High: " + (", ".join(high) if high else "—"))
    c2.warning("Medium: " + (", ".join(med) if med else "—"))
    c3.error("Low / empty: " + (", ".join(low) if low else "—"))
    st.caption("Fix low-confidence fields below before hunting.")


def _render_step_review(p: UserProfile, persist_to_browser) -> None:
    st.markdown("### Step 3 · Review autofill")
    st.caption("Confirm identity and Looking-for. Hunting needs Looking-for **or** target titles (skills alone are not enough).")
    conf = st.session_state.get("setup_last_confidence") or {}
    _render_confidence_preview(conf)

    with st.form("wizard_review_identity"):
        st.markdown("**Identity**")
        a1, a2 = st.columns(2)
        name = a1.text_input("Full name", p.name)
        email = a2.text_input("Email", p.email)
        phone = a1.text_input("Phone", p.phone)
        location = a2.text_input("Location", p.location)
        linkedin = a1.text_input("LinkedIn", p.linkedin)
        github = a2.text_input("GitHub", p.github)
        headline = st.text_input("Headline", p.headline)
        industry = st.text_input("Industry (optional)", p.industry)
        portfolio = st.text_input("Portfolio / website", p.portfolio)

        st.markdown("**Looking for**")
        looking = st.text_area("Looking for", p.looking_for, height=90)
        if is_essay_looking_for(p.looking_for):
            st.caption("⚠ Looking-for reads like a bio — Save will shorten it to a search query.")
        titles = st.text_input("Target job titles (comma-separated)", ", ".join(p.target_titles))
        skills = st.text_area("Skills / keywords", ", ".join(p.skills), height=80)
        keywords = st.text_input("Extra keywords", ", ".join(p.keywords))
        submitted = st.form_submit_button("Save & continue to prefs", type="primary")

    if submitted:
        p.name = name.strip()
        p.email = email.strip()
        p.phone = phone.strip()
        p.location = location.strip()
        p.linkedin = linkedin.strip()
        p.github = github.strip()
        p.headline = headline.strip()
        p.industry = industry.strip()
        p.portfolio = portfolio.strip()
        p.looking_for = looking.strip()
        p.target_titles = _split_list(titles)
        p.skills = _split_list(skills)
        p.keywords = _split_list(keywords)
        moved = _maybe_auto_nickname_from_name(p.name)
        if moved:
            st.session_state["setup_auto_nick"] = moved
        prepare_profile_for_hunt(p)
        save_profile(p, slug=get_session_slug())
        persist_to_browser(reason="wizard_review")
        _set_step(4)
        st.rerun()

    _nav_row(back=2, next_step=4, next_label="Skip to prefs")


def _render_step_prefs(p: UserProfile, persist_to_browser) -> None:
    st.markdown("### Step 4 · Search preferences")
    ready = profile_is_ready(p)
    if ready:
        st.info(
            f"Ready to hunt: **{p.looking_for or ', '.join(p.target_titles[:3])}**"
        )
    else:
        st.warning(
            "Not ready — add Looking-for **or** at least one target title "
            "(skills alone do not unlock hunting)."
        )

    with st.form("wizard_prefs"):
        exclude_kw = st.text_input("Exclude keywords", ", ".join(p.exclude_keywords))
        modes = st.multiselect(
            "Work modes",
            ["remote", "hybrid", "onsite"],
            default=[m for m in p.work_modes if m in ("remote", "hybrid", "onsite")] or ["remote"],
        )
        mobility = st.selectbox(
            "Mobility",
            [MOBILITY_FLEXIBLE, MOBILITY_REMOTE_INTERNATIONAL, MOBILITY_LOCAL_ONLY],
            index=[
                MOBILITY_FLEXIBLE,
                MOBILITY_REMOTE_INTERNATIONAL,
                MOBILITY_LOCAL_ONLY,
            ].index(
                p.mobility
                if p.mobility
                in (MOBILITY_FLEXIBLE, MOBILITY_REMOTE_INTERNATIONAL, MOBILITY_LOCAL_ONLY)
                else MOBILITY_FLEXIBLE
            ),
        )
        visa = st.checkbox(
            "Require visa sponsorship / remote-international language",
            p.require_visa_sponsorship,
            help="ON often yields near-zero. Leave OFF for flexible search.",
        )
        if visa:
            st.warning("Visa filter ON — most listings without sponsorship wording will drop.")
        reloc = st.checkbox("Open to relocation", p.allow_relocation)
        markets = st.text_area("Target markets", ", ".join(p.markets), height=70)
        exclude = st.text_input("Exclude markets", ", ".join(p.exclude_markets) or "India")
        submitted = st.form_submit_button("Save prefs & continue", type="primary")

    if submitted:
        p.exclude_keywords = _split_list(exclude_kw)
        p.work_modes = modes or ["remote"]
        p.mobility = mobility
        p.require_visa_sponsorship = bool(visa)
        p.allow_relocation = bool(reloc)
        p.markets = _split_list(markets)
        p.exclude_markets = _split_list(exclude) or ["India"]
        prepare_profile_for_hunt(p)
        save_profile(p, slug=get_session_slug())
        persist_to_browser(reason="wizard_prefs")
        _set_step(5)
        st.rerun()

    _nav_row(back=3, next_step=5, next_label="Continue to hunt", next_disabled=not profile_is_ready(p))


def _render_step_hunt(persist_to_browser) -> None:
    from agent.dashboard.discover import hunt_mode_label

    st.markdown("### Step 5 · Start hunting")
    p = get_profile(get_session_slug(), refresh=True)
    ready = profile_is_ready(p)
    st.caption(f"Mode: **{hunt_mode_label()}**")

    if ready:
        st.info(
            f"Looking for: **{p.looking_for or ', '.join(p.target_titles[:3])}** · "
            f"Modes: {', '.join(p.work_modes)} · Markets: {', '.join(p.markets[:5]) or '—'}"
        )
    else:
        st.warning("Fill Looking-for or titles (steps 3–4), then return here.")

    store = session_store()
    store.ensure_workbook()
    stats = store.get_statistics()
    m = st.columns(4)
    m[0].metric("Total", stats.get("total_opportunities", 0))
    m[1].metric("New today", stats.get("new_today", 0))
    m[2].metric("Jobs", stats.get("jobs", 0))
    m[3].metric("Clients", stats.get("clients", 0))

    b1, b2, b3 = st.columns(3)
    if b1.button("Preview search packs"):
        from agent.profile.packs import packs_from_profile

        packs = packs_from_profile(p)
        st.json(
            [{"id": x.id, "label": x.label, "query": x.freehire_q} for x in packs]
        )
    if b2.button("Save profile only", key="wiz_save_only"):
        prepare_profile_for_hunt(p)
        save_profile(p, slug=get_session_slug())
        persist_to_browser(reason="save_only")
        st.success("Saved.")
    if b3.button("Start hunting", type="primary", disabled=not ready, key="setup_hunt_btn"):
        outcome = _hunt_with_progress(p)
        persist_to_browser(reason="hunt_now")
        disc = outcome.get("discovery") or {}
        norm = outcome.get("normalize") or {}
        added = int(disc.get("added") or 0)
        kept = int(disc.get("kept") or 0)
        msg = (
            f"Saved **`{outcome.get('slug') or get_session_slug()}`**. "
            f"Hunt: **+{added} new** (kept {kept})."
        )
        if disc.get("busy") or disc.get("error"):
            st.error(disc.get("error") or "Hunt busy")
        elif disc.get("skipped"):
            st.warning(f"Skipped: {disc.get('reason')}")
        else:
            if norm.get("looking_for_normalized"):
                msg += f" Looking-for → `{norm.get('looking_for_after')}`."
            if disc.get("reason") and added == 0:
                st.warning(disc["reason"])
            _go_overview_after_hunt(added, kept, msg)
            st.rerun()

    st.download_button(
        "Export profile JSON",
        data=json.dumps(export_profile_json(get_session_slug()), indent=2),
        file_name=f"profile_{get_session_slug()}.json",
        mime="application/json",
        key="setup_export_json",
    )
    _nav_row(back=4, next_step=None)


# Back-compat aliases
def render_home() -> None:
    render_my_agent_setup()


def render_profile_setup() -> None:
    render_my_agent_setup()


def render_looking_for() -> None:
    render_my_agent_setup()


def render_documents() -> None:
    render_my_agent_setup()


def render_preferences() -> None:
    render_my_agent_setup()


def render_hunt() -> None:
    render_my_agent_setup()


def _split_list(raw: str) -> list[str]:
    parts: list[str] = []
    for line in (raw or "").replace("\n", ",").split(","):
        s = line.strip()
        if s:
            parts.append(s)
    return parts


def profile_ready(p: UserProfile | None = None) -> bool:
    """UI readiness — aligned with hunt gate (looking-for OR titles)."""
    p = p or get_profile(get_session_slug(), refresh=True)
    return profile_is_ready(p)
