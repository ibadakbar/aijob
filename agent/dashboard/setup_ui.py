"""Single 'My Agent Setup' section — everything the agent needs in one place."""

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
from agent.profile.normalize import is_essay_looking_for, prepare_profile_for_hunt
from agent.profile.schema import (
    MOBILITY_FLEXIBLE,
    MOBILITY_LOCAL_ONLY,
    MOBILITY_REMOTE_INTERNATIONAL,
    UserProfile,
)
from agent.profile.workspace import list_workspaces, slugify

_FILL_FROM_DOC = frozenset({"cv", "linkedin", "projects"})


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


def _save_and_start_agent(p: UserProfile) -> dict:
    """Normalize, save, and hunt *inside this Streamlit request* (works on Cloud)."""
    from agent.dashboard.discover import save_profile_and_hunt

    slug = get_session_slug()
    with st.spinner(
        "Hunting jobs for your profile now (Freehire / JobSpy / dorks) — "
        "wait 30–90s on Streamlit Cloud…"
    ):
        return save_profile_and_hunt(p, slug=slug)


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
            bits.append(f"**{label}:** {val}")
    titles = suggestions.get("titles") or []
    skills = suggestions.get("skills") or []
    if titles:
        bits.append(f"**Titles:** {', '.join(titles[:5])}")
    if skills:
        bits.append(f"**Skills:** {', '.join(skills[:12])}")
    return " · ".join(bits) if bits else "No clear fields found — fill the form manually."


def render_my_agent_setup() -> None:
    """One page: nickname → upload docs (autofill) → form → start."""
    from agent.dashboard.browser_store import hydrate_from_browser, persist_to_browser

    # Restore nickname + profile + docs from this browser's localStorage on refresh
    hydrate_from_browser()
    # Align session slug after possible localStorage restore
    restored = st.session_state.get("_ujfa_ls_restored")
    if restored and restored.get("ok") and restored.get("slug"):
        set_session_slug(str(restored["slug"]), sync_disk_active=True)

    from agent.dashboard.discover import is_streamlit_cloud

    st.subheader("My Agent Setup")
    st.success(
        "**Any profession, any user:** nickname → upload CV → fill titles/keywords → "
        "**Start hunting**. Listings are scraped for *your* profile only — no code changes."
    )
    if is_streamlit_cloud():
        st.warning(
            "Streamlit Cloud: **Start hunting** runs search inside this page (30–90s). "
            "Background agent Start does not stay alive on Community Cloud."
        )
    if restored and restored.get("ok") and not st.session_state.get("_ujfa_ls_restored_shown"):
        st.session_state["_ujfa_ls_restored_shown"] = True
        st.info(
            f"Restored from this browser’s localStorage → workspace **`{restored.get('slug')}`** "
            f"· {restored.get('docs', 0)} document(s). Safe to refresh anytime."
        )
    st.caption(
        "Your nickname workspace is session-scoped (safe for many users). "
        "Profile + docs also mirror to browser localStorage."
    )

    p = get_profile(get_session_slug(), refresh=True)

    # ----- 1. Workspace -----
    st.markdown("### 1 · Workspace (nickname)")
    st.caption(
        "No login. Nickname keeps your Excel/listings separate from other visitors. "
        "Overview always shows **this** nickname’s rows."
    )
    active = get_session_slug()
    c1, c2 = st.columns([3, 1])
    nick = c1.text_input(
        "Nickname",
        value=active,
        key="setup_ws_nick",
        placeholder="e.g. ifra  or  sara_nurse  (keeps your files separate)",
    )
    if c2.button("Switch", key="setup_ws_switch"):
        set_session_slug(nick, sync_disk_active=True)
        persist_to_browser(reason="switch")
        st.session_state.pop("_ujfa_ls_restored_shown", None)
        st.rerun()
    st.caption(
        f"Your workspace: `{get_session_slug()}` · Excel + docs under "
        f"`data/workspaces/{get_session_slug()}/`"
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
                mark = " ← you are here" if slug == here else ""
                bits.append(f"`{slug}` ({n} rows){mark}")
            st.info("Ready workspaces: " + " · ".join(bits))
    except Exception:  # noqa: BLE001
        pass
    with st.expander("Other workspaces"):
        rows = list_workspaces()
        if rows:
            st.dataframe(rows, width="stretch")

    st.divider()

    # ----- 2. Documents FIRST (autofill Identity / Looking-for) -----
    st.markdown("### 2 · Upload documents (autofills the form below)")
    st.caption(
        "Upload your **CV** (or LinkedIn export / project summary). We extract name, "
        "email, phone, links, location, headline, titles, and skills into the form. "
        "Empty fields only are filled — you can edit anything after."
    )
    types = sorted({e.lstrip(".") for e in ALLOWED_EXT if e != ".json"})
    for cat, label, help_text in DOC_CATEGORIES:
        with st.expander(
            f"{label}  (`data/workspaces/{get_session_slug()}/documents/{cat}/`)",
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
                # Parse first without applying so we can switch nickname before fill
                path = save_upload(up.name, up.getvalue(), category=cat)
                result = process_upload(
                    path,
                    apply_to_profile=False,
                    category=cat,
                )
                if result.get("ok"):
                    sug = result.get("suggestions") or {}
                    if cat in _FILL_FROM_DOC and sug.get("name"):
                        moved = _maybe_auto_nickname_from_name(str(sug.get("name") or ""))
                        if moved:
                            st.session_state["setup_auto_nick"] = moved
                            # Re-save into the new workspace folder
                            path = save_upload(up.name, up.getvalue(), category=cat)
                    if cat in _FILL_FROM_DOC and sug:
                        apply_suggestions_to_profile(sug, overwrite_empty_only=True)
                        st.session_state["setup_last_fill"] = _format_fill_summary(sug)
                        st.session_state["setup_last_file"] = path.name
                    else:
                        st.session_state["setup_last_fill"] = (
                            f"Saved `{path.name}` (this folder does not autofill — use CV / LinkedIn / Projects)."
                        )
                        st.session_state["setup_last_file"] = path.name
                    persist_to_browser(reason=f"upload_{cat}")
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
            f"Workspace nickname set to **`{st.session_state.pop('setup_auto_nick')}`** "
            "from your CV name (keeps your hunt separate from other users)."
        )
    if st.session_state.get("setup_last_fill"):
        st.info(
            f"From `{st.session_state.get('setup_last_file', 'document')}` → "
            + st.session_state["setup_last_fill"]
        )

    st.markdown("**Or import profile JSON**")
    json_up = st.file_uploader(
        "Profile JSON (one file)",
        type=["json"],
        accept_multiple_files=False,
        key="setup_json_only",
    )
    if json_up and st.button("Import JSON into this setup"):
        try:
            data = json.loads(json_up.getvalue().decode("utf-8"))
            if not isinstance(data, dict):
                st.error("JSON must be an object")
            else:
                save_upload(json_up.name, json_up.getvalue(), category="cv")
                import_profile_json(data, merge=True)
                persist_to_browser(reason="import_json")
                st.success("JSON imported — review fields below, then Save everything.")
                st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error(str(exc))

    st.divider()

    # Refresh after possible autofill
    p = get_profile(get_session_slug(), refresh=True)

    # ----- 3–5. Form: identity + looking for + modes -----
    st.markdown("### 3 · Who you are")
    st.markdown("### 4 · What you are looking for")
    st.markdown("### 5 · How you want to work")
    st.caption(
        "Filled automatically from your CV when possible. Edit anything, then click "
        "**Save everything for agent** once."
    )

    with st.form("agent_setup_all"):
        st.markdown("**Identity**")
        a1, a2 = st.columns(2)
        name = a1.text_input(
            "Full name",
            p.name,
            placeholder="e.g. Your Full Name",
        )
        email = a2.text_input(
            "Email",
            p.email,
            placeholder="e.g. you@email.com",
        )
        phone = a1.text_input(
            "Phone",
            p.phone,
            placeholder="e.g. +92 300 1234567",
        )
        location = a2.text_input(
            "Location",
            p.location,
            placeholder="e.g. Karachi, Pakistan",
        )
        linkedin = a1.text_input(
            "LinkedIn",
            p.linkedin,
            placeholder="e.g. https://www.linkedin.com/in/your-name",
        )
        github = a2.text_input(
            "GitHub",
            p.github,
            placeholder="e.g. https://github.com/your-username",
        )
        headline = st.text_input(
            "Headline",
            p.headline,
            placeholder="e.g. CFO | CMA | Finance Manager   or   Staff Nurse UAE   or   React Engineer",
        )
        industry = st.text_input(
            "Industry (optional)",
            p.industry,
            placeholder="e.g. Software / SaaS / Healthcare / Accounting",
        )
        portfolio = st.text_input(
            "Portfolio / website",
            p.portfolio,
            placeholder="e.g. https://yourname.netlify.app",
        )

        st.markdown("**Looking for (drives job search for any profession)**")
        looking = st.text_area(
            "Looking for",
            p.looking_for,
            height=90,
            placeholder="e.g. Research Assistant OR Policy Analyst   or   Staff Nurse UAE   or   React OR Next.js",
            help=(
                "Short role query for job boards (OR-separated). "
                "Long bios are auto-converted to a search query when you Save."
            ),
        )
        if is_essay_looking_for(p.looking_for):
            st.caption(
                "⚠ This Looking-for reads like a bio — Save will rewrite it into a short "
                "search query from your titles / headline."
            )
        titles = st.text_input(
            "Target job titles (comma-separated)",
            ", ".join(p.target_titles),
            placeholder="e.g. Chief Financial Officer, Finance Manager, CMA",
        )
        skills = st.text_area(
            "Skills / keywords",
            ", ".join(p.skills),
            height=80,
            placeholder="e.g. accounting, IFRS, Excel, SAP   or   React, TypeScript, Node.js",
        )
        keywords = st.text_input(
            "Extra keywords",
            ", ".join(p.keywords),
            placeholder="e.g. SaaS, visa sponsorship, remote-first",
        )
        exclude_kw = st.text_input(
            "Exclude keywords",
            ", ".join(p.exclude_keywords),
            placeholder="e.g. unpaid, internship, PHP only",
        )

        st.markdown("**Work mode & markets**")
        modes = st.multiselect(
            "Work modes",
            ["remote", "hybrid", "onsite"],
            default=[m for m in p.work_modes if m in ("remote", "hybrid", "onsite")] or ["remote"],
            help="Pick how you want to work — remote is recommended when no visa/relocation.",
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
            help=(
                "flexible = your selected modes; "
                "remote_international = visa/worldwide rules; "
                "local_only = prefer your location"
            ),
        )
        visa = st.checkbox(
            "Require visa sponsorship / remote-international language",
            p.require_visa_sponsorship,
            help=(
                "ON = keep only jobs that explicitly say visa/sponsorship/worldwide hire. "
                "Often yields near-zero for junior / NGO / research roles. "
                "Leave OFF for flexible search; keep hybrid/onsite + Open to relocation."
            ),
        )
        if visa:
            st.warning(
                "Visa filter is ON — most listings without explicit sponsorship wording "
                "will be dropped. Turn OFF if you see 0 results."
            )
        reloc = st.checkbox(
            "Open to relocation",
            p.allow_relocation,
            help="Allow onsite/hybrid roles that offer relocation into your markets.",
        )
        markets = st.text_area(
            "Target markets",
            ", ".join(p.markets),
            height=70,
            placeholder="e.g. Germany, Netherlands, UK, Remote, UAE, Canada, Australia",
        )
        exclude = st.text_input(
            "Exclude markets",
            ", ".join(p.exclude_markets),
            placeholder="e.g. India",
        )

        c_save, c_hunt = st.columns(2)
        submitted = c_save.form_submit_button("Save profile only")
        submitted_hunt = c_hunt.form_submit_button(
            "Start hunting",
            type="primary",
        )

    if submitted or submitted_hunt:
        p.name = name.strip()
        p.email = email.strip()
        p.phone = phone.strip()
        p.location = location.strip()
        p.headline = headline.strip()
        p.industry = industry.strip()
        p.linkedin = linkedin.strip()
        p.github = github.strip()
        p.portfolio = portfolio.strip()
        p.looking_for = looking.strip()
        p.target_titles = _split_list(titles)
        p.skills = _split_list(skills)
        p.keywords = _split_list(keywords)
        p.exclude_keywords = _split_list(exclude_kw)
        p.work_modes = modes or ["remote"]
        p.mobility = mobility
        p.require_visa_sponsorship = bool(visa)
        p.allow_relocation = bool(reloc)
        p.markets = _split_list(markets)
        p.exclude_markets = _split_list(exclude) or ["India"]

        moved = _maybe_auto_nickname_from_name(p.name)
        if moved:
            st.session_state["setup_auto_nick"] = moved
        slug = get_session_slug()

        if submitted_hunt:
            outcome = _save_and_start_agent(p)
            persist_to_browser(reason="save_and_hunt")
            st.session_state.pop("setup_last_fill", None)
            norm = outcome.get("normalize") or {}
            disc = outcome.get("discovery") or {}
            msg = (
                f"Saved **`{outcome.get('slug') or slug}`**. "
                f"Hunt finished: **+{disc.get('added', 0)} new** "
                f"(kept {disc.get('kept', 0)} this pass). "
                f"Open **Overview** to see rows."
            )
            if outcome.get("cloud"):
                msg += " (Streamlit Cloud inline hunt.)"
            if norm.get("looking_for_normalized"):
                msg += f" Looking-for → `{norm.get('looking_for_after')}`."
            st.session_state["setup_hunt_msg"] = msg
            st.rerun()
        else:
            norm = prepare_profile_for_hunt(p)
            save_profile(p, slug=slug)
            persist_to_browser(reason="save_form")
            st.session_state.pop("setup_last_fill", None)
            note = "Saved to server + browser localStorage."
            if norm.get("looking_for_normalized"):
                note += f" Looking-for → `{norm.get('looking_for_after')}`."
            st.session_state["setup_hunt_msg"] = note + " Click **Start hunting** when ready."
            st.rerun()

    if st.session_state.get("setup_hunt_msg"):
        st.success(st.session_state.pop("setup_hunt_msg"))

    st.download_button(
        "Export profile JSON",
        data=json.dumps(export_profile_json(get_session_slug()), indent=2),
        file_name=f"profile_{get_session_slug()}.json",
        mime="application/json",
        key="setup_export_json",
    )

    st.divider()

    # ----- 6. Ready / hunt -----
    st.markdown("### 6 · Start hunting")
    p = get_profile(get_session_slug(), refresh=True)
    ready = profile_ready(p)
    if ready:
        st.info(
            f"Looking for: **{p.looking_for or ', '.join(p.target_titles[:3]) or 'skills set'}** · "
            f"Modes: {', '.join(p.work_modes)} · Markets: {', '.join(p.markets[:5]) or '—'}"
        )
    else:
        st.warning("Upload a CV above (or fill Looking-for / titles), then **Start hunting**.")

    store = session_store()
    store.ensure_workbook()
    stats = store.get_statistics()
    m = st.columns(4)
    m[0].metric("Total", stats.get("total_opportunities", 0))
    m[1].metric("New today", stats.get("new_today", 0))
    m[2].metric("Jobs", stats.get("jobs", 0))
    m[3].metric("Clients", stats.get("clients", 0))
    st.caption(
        "**Start hunting** always scrapes for this nickname’s profile and writes Excel here. "
        "Works on Streamlit Cloud and local/VPS."
    )
    b1, b2 = st.columns(2)
    if b1.button("Preview search packs"):
        from agent.profile.packs import packs_from_profile

        packs = packs_from_profile(p)
        st.json(
            [
                {"id": x.id, "label": x.label, "query": x.freehire_q}
                for x in packs
            ]
        )
    if b2.button("Start hunting", type="primary", disabled=not ready, key="setup_hunt_btn"):
        outcome = _save_and_start_agent(p)
        persist_to_browser(reason="hunt_now")
        disc = outcome.get("discovery") or {}
        st.success(
            f"Done for **`{get_session_slug()}`**: +{disc.get('added', 0)} new "
            f"(kept {disc.get('kept', 0)}). Open **Overview**."
        )


# Back-compat aliases (old page names redirect here)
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
    p = p or get_profile(get_session_slug(), refresh=True)
    return bool(p.looking_for or p.target_titles or p.skills)
