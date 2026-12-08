"""Single-page My Agent Setup — mobile number, upload, profile form, hunt together."""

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
from agent.profile.seniority import LEVEL_LABELS, VALID_LEVELS, normalize_levels
from agent.profile.workspace import slugify

_FILL_FROM_DOC = frozenset({"cv", "linkedin", "projects"})


def _clear_form_widgets() -> None:
    """Forget typed-in form values so freshly autofilled CV values show up."""
    for k in list(st.session_state.keys()):
        if str(k).startswith("FormSubmitter:") or str(k).startswith("$$WIDGET_ID"):
            st.session_state.pop(k, None)


def _maybe_auto_nickname_from_name(name: str) -> str | None:
    """If still on default, switch session (+ disk) to a nickname from CV name."""
    from agent.dashboard.session_workspace import is_guest_slug
    from agent.profile.workspace import WORKSPACES

    active = get_session_slug()
    if not is_guest_slug(active):
        return None
    nick = slugify(name)
    if not nick or nick == "default" or nick.startswith("guest-"):
        return None
    # Never drop a newcomer into an existing workspace that already has someone's listings
    if (WORKSPACES / nick / "opportunities.xlsx").exists():
        return None
    set_session_slug(nick, sync_disk_active=True)
    return nick


def _hunt_with_progress(p: UserProfile) -> dict:
    """Save profile, run first search pass, keep BG agent searching until Stop."""
    from agent.dashboard.discover import save_profile_and_hunt

    slug = get_session_slug()
    stages: list[str] = []

    def _cb(stage: str, extra: dict) -> None:
        stages.append(stage)
        label = {
            "queued": "Queued hunt…",
            "sources": f"Searching for {extra.get('looking_for') or 'your profile'}…",
            "jobs": "1/3 Searching job boards…",
            "jobs_done": f"Jobs: +{extra.get('added', 0)} new",
            "clients": "2/3 Searching client posts (Reddit, HN, Freelancer.com, web posts)…",
            "clients_done": f"Client leads: +{extra.get('added', 0)} new",
            "contacts": "3/3 Finding published emails & phones…",
            "contacts_done": f"Contacts found for {extra.get('found', 0)} leads",
            "writing_excel": f"Writing Excel (+{extra.get('added', 0)} new)…",
            "done": "Done",
            "skipped": f"Skipped: {extra.get('reason') or '—'}",
            "error": f"Error: {extra.get('error') or '—'}",
        }.get(stage, stage)
        st.session_state["_hunt_stage_label"] = label
        try:
            st.write(label)
        except Exception:  # noqa: BLE001
            pass

    with st.status(
        "Hunting jobs, client leads and contacts for your profile — first pass 2–5 min…",
        expanded=True,
    ) as status:
        outcome = save_profile_and_hunt(p, slug=slug, progress=_cb)
        disc = outcome.get("discovery") or {}
        continuous = bool(outcome.get("continuous"))
        alive = bool(outcome.get("agent_alive"))
        already = bool(outcome.get("already_running") or (outcome.get("start") or {}).get("already_running"))
        if disc.get("busy") or disc.get("error"):
            status.update(label=f"Hunt blocked: {disc.get('error') or 'busy'}", state="error")
        elif disc.get("skipped") and not continuous and disc.get("reason") != "already_running_continuous":
            status.update(label=f"Skipped — {disc.get('reason')}", state="error")
        else:
            added = int(disc.get("added") or 0)
            kept = int(disc.get("kept") or 0)
            if continuous and (alive or already):
                if already and disc.get("reason") == "already_running_continuous":
                    status.update(
                        label="Searching for you now — results in about 2–6 minutes",
                        state="complete",
                    )
                    st.session_state["hunt_notice"] = (
                        f"**Searching now for `{slug}`** — jobs, then client leads, then "
                        "emails/phones. New listings appear in about 2–6 minutes."
                    )
                else:
                    status.update(
                        label=f"Agent RUNNING · first pass +{added} (kept {kept}) · until Stop",
                        state="complete",
                    )
            elif continuous:
                status.update(
                    label=f"Start requested · +{added} · check sidebar Agent ON",
                    state="complete",
                )
            else:
                status.update(
                    label=f"Cloud one-shot · +{added} (kept {kept})",
                    state="complete",
                )
        st.write("Stages:", " → ".join(stages) or "—")
        if continuous:
            st.caption("Methods rotate in the background until you click **Stop**.")
        else:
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


def _render_confidence_preview(confidence: dict) -> None:
    if not confidence:
        return
    high = [k for k, v in confidence.items() if v == "high"]
    med = [k for k, v in confidence.items() if v == "medium"]
    low = [k for k, v in confidence.items() if v == "low"]
    c1, c2, c3 = st.columns(3)
    c1.success("High: " + (", ".join(high) if high else "—"))
    c2.warning("Medium: " + (", ".join(med) if med else "—"))
    c3.error("Low / empty: " + (", ".join(low) if low else "—"))


def render_my_agent_setup() -> None:
    """One page: mobile number + upload + form + hunt (no step wizard)."""
    from agent.dashboard.browser_store import persist_to_browser
    from agent.dashboard.discover import hunt_mode_label, is_streamlit_cloud

    # hydrate_from_browser() already ran in app.py (all pages).
    restored = st.session_state.get("_ujfa_ls_restored")
    if restored and restored.get("ok") and restored.get("slug"):
        want = slugify(str(restored["slug"]))
        if get_session_slug() != want:
            set_session_slug(want, sync_disk_active=True)

    # Drop any leftover wizard step state
    st.session_state.pop("setup_wizard_step", None)

    st.subheader("My Agent Setup")
    st.success(
        "**Any profession:** mobile number → upload CV → edit Looking-for / titles → "
        "**Start**. Listings are found for *your* profile only and saved under your number."
    )
    mode = hunt_mode_label()
    if is_streamlit_cloud():
        st.warning(
            f"**{mode}:** Start keeps searching for you every 15 minutes while this site is "
            "awake (free hosting sleeps when nobody visits). Stop ends it."
        )
    else:
        st.caption(f"Hunt mode: **{mode}** · inline one-shot always works; BG is optional on VPS/local.")

    if restored and restored.get("ok") and not st.session_state.get("_ujfa_ls_restored_shown"):
        st.session_state["_ujfa_ls_restored_shown"] = True
        st.info(
            f"Restored from this browser’s localStorage → workspace **`{restored.get('slug')}`** "
            f"· {restored.get('docs', 0)} document(s)."
        )

    if st.session_state.get("setup_hunt_msg"):
        st.success(st.session_state.pop("setup_hunt_msg"))

    p = get_profile(get_session_slug(), refresh=True)

    # ----- Step 1: mobile number (workspace id) -----
    from agent.dashboard.phone_gate import render_phone_gate

    if not render_phone_gate():
        return  # profile, CV and Start come after the number
    p = get_profile(get_session_slug(), refresh=True)

    st.divider()

    # ----- Documents -----
    st.markdown("### Upload documents (autofills the form below)")
    st.caption(
        "Upload your **CV** (PDF/DOCX/TXT) — the form below fills itself right away "
        "(name, email, phone, location, links, headline, titles, skills, Looking-for). "
        "Images are stored only (no OCR). Empty fields only are filled — edit anything, then Save."
    )
    types = sorted({e.lstrip(".") for e in ALLOWED_EXT if e != ".json"})
    for cat, label, help_text in DOC_CATEGORIES:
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
            # Process a newly chosen file right away (no extra click needed);
            # the button stays for re-reading the same file again.
            _sig = f"{get_session_slug()}|{up.name}|{up.size}" if up else ""
            _new_file = bool(up) and st.session_state.get(f"_setup_doc_done_{cat}") != _sig
            if up and (_new_file or st.button(f"Read again → {cat}", key=f"setup_doc_save_{cat}")):
                st.session_state[f"_setup_doc_done_{cat}"] = _sig
                path = save_upload(up.name, up.getvalue(), category=cat, slug=get_session_slug())
                result = process_upload(path, apply_to_profile=False, category=cat)
                if result.get("ok"):
                    sug = result.get("suggestions") or {}
                    if cat in _FILL_FROM_DOC and sug.get("name"):
                        moved = _maybe_auto_nickname_from_name(str(sug.get("name") or ""))
                        if moved:
                            st.session_state["setup_auto_nick"] = moved
                            st.session_state[f"_setup_doc_done_{cat}"] = f"{moved}|{up.name}|{up.size}"
                            path = save_upload(up.name, up.getvalue(), category=cat, slug=moved)
                    if cat in _FILL_FROM_DOC and sug:
                        apply_suggestions_to_profile(sug, overwrite_empty_only=True)
                        _clear_form_widgets()
                        st.session_state["setup_last_fill"] = _format_fill_summary(sug)
                        st.session_state["setup_last_file"] = path.name
                        st.session_state["setup_last_confidence"] = sug.get("confidence") or {}
                    else:
                        st.session_state["setup_last_fill"] = (
                            result.get("note")
                            or f"Saved `{path.name}` (this folder does not autofill — use CV / LinkedIn / Projects)."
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
            f"Nickname set to **`{st.session_state.pop('setup_auto_nick')}`** from CV name."
        )
    if st.session_state.get("setup_last_fill"):
        st.info(
            f"From `{st.session_state.get('setup_last_file', 'document')}` → "
            + st.session_state["setup_last_fill"]
        )
    conf = st.session_state.get("setup_last_confidence") or {}
    if conf:
        st.markdown("**Parse confidence**")
        _render_confidence_preview(conf)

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
                st.success("JSON imported — review fields below.")
                st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error(str(exc))

    st.divider()

    # Refresh after possible autofill
    p = get_profile(get_session_slug(), refresh=True)

    st.markdown("### Profile & search preferences")
    st.caption(
        "Hunting needs Looking-for **or** target titles (skills alone are not enough). "
        "Edit anything, then Save or Start hunting."
    )

    with st.form("agent_setup_all"):
        st.markdown("**Identity**")
        a1, a2 = st.columns(2)
        name = a1.text_input("Full name", p.name, placeholder="e.g. Your Full Name")
        email = a2.text_input("Email", p.email, placeholder="e.g. you@email.com")
        phone = a1.text_input("Phone", p.phone, placeholder="e.g. +92 300 1234567")
        location = a2.text_input("Location", p.location, placeholder="e.g. Karachi, Pakistan")
        linkedin = a1.text_input("LinkedIn", p.linkedin)
        github = a2.text_input("GitHub", p.github)
        headline = st.text_input("Headline", p.headline)
        industry = st.text_input("Industry (optional)", p.industry)
        portfolio = st.text_input("Portfolio / website", p.portfolio)

        st.markdown("**Looking for**")
        looking = st.text_area(
            "Looking for",
            p.looking_for,
            height=90,
            placeholder="e.g. React OR Next.js   or   Staff Nurse UAE",
        )
        if is_essay_looking_for(p.looking_for):
            st.caption("⚠ Looking-for reads like a bio — Save will shorten it to a search query.")
        titles = st.text_input(
            "Target job titles (comma-separated)",
            ", ".join(p.target_titles),
        )
        skills = st.text_area("Skills / keywords", ", ".join(p.skills), height=80)
        keywords = st.text_input("Extra keywords", ", ".join(p.keywords))
        exclude_kw = st.text_input("Exclude keywords", ", ".join(p.exclude_keywords))

        st.markdown("**Job experience level**")
        _level_options = [LEVEL_LABELS[k] for k in VALID_LEVELS]
        _label_to_id = {LEVEL_LABELS[k]: k for k in VALID_LEVELS}
        _default_labels = [
            LEVEL_LABELS[k]
            for k in normalize_levels(p.experience_levels)
            if k in LEVEL_LABELS
        ]
        exp_labels = st.multiselect(
            "Experience levels to hunt",
            options=_level_options,
            default=_default_labels,
            help=(
                "Leave empty = all levels. "
                "Pick Entry so senior/director roles are dropped. "
                "You can select more than one."
            ),
        )
        st.caption(
            "Example: Entry level only → Junior / Graduate / Intern titles kept; "
            "Senior / Lead / Manager / Director titles dropped."
        )

        st.markdown("**Where you live & what kind of jobs you want**")
        from job_scraper.engine.markets import all_country_choices

        _countries = all_country_choices()
        _names = ["— choose your country —"] + [n for n, _iso in _countries]
        _iso_by_name = {n: iso for n, iso in _countries}
        _cur_iso = p.home_iso()
        _cur_name = next((n for n, iso in _countries if iso == _cur_iso), _names[0])
        country_pick = st.selectbox(
            "Current country (where you live now)",
            _names,
            index=_names.index(_cur_name),
            help="All listings in this country are searched — onsite, hybrid and remote, as you pick below.",
        )
        _mode_labels = {"onsite": "Onsite (in the office)", "hybrid": "Hybrid", "remote": "Remote"}
        home_modes_pick = st.multiselect(
            "Jobs in my current country — which work modes?",
            options=list(_mode_labels),
            default=[m for m in p.home_modes if m in _mode_labels],
            format_func=lambda m: _mode_labels[m],
            help="Some jobs can only be done in person — keep Onsite if you want those. Empty = none in my country.",
        )
        _abroad_labels = {
            "remote": "Remote jobs abroad / worldwide (that hire from my country)",
            "visa": "Onsite or hybrid abroad — only with visa sponsorship or relocation",
        }
        abroad_pick = st.multiselect(
            "Jobs outside my country — what do you want?",
            options=list(_abroad_labels),
            default=[m for m in p.abroad_modes if m in _abroad_labels],
            format_func=lambda m: _abroad_labels[m],
            help="Leave empty to search only in your current country.",
        )
        markets = st.text_area(
            "Preferred countries abroad (optional)", ", ".join(p.markets), height=70,
            help="Used for remote / visa searches outside your country. Empty = worldwide.",
        )
        exclude = st.text_input(
            "Exclude markets",
            ", ".join(p.exclude_markets) or "India",
        )

        c_save, c_hunt = st.columns(2)
        submitted = c_save.form_submit_button("Save profile only")
        submitted_hunt = c_hunt.form_submit_button(
            "Start (keeps searching until Stop)",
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
        p.experience_levels = normalize_levels(
            [_label_to_id[x] for x in (exp_labels or []) if x in _label_to_id]
        )
        p.home_country = _iso_by_name.get(country_pick, "")
        p.home_modes = list(home_modes_pick)
        p.abroad_modes = list(abroad_pick)
        # Older fields kept in step for code that still reads them
        _all_modes = set(home_modes_pick)
        if "remote" in abroad_pick:
            _all_modes.add("remote")
        if "visa" in abroad_pick:
            _all_modes.update({"onsite", "hybrid"})
        p.work_modes = [m for m in ("remote", "hybrid", "onsite") if m in _all_modes] or ["remote"]
        p.mobility = MOBILITY_FLEXIBLE
        p.require_visa_sponsorship = "visa" in abroad_pick
        p.allow_relocation = "visa" in abroad_pick
        p.markets = _split_list(markets)
        p.exclude_markets = _split_list(exclude) or ["India"]

        moved = _maybe_auto_nickname_from_name(p.name)
        if moved:
            st.session_state["setup_auto_nick"] = moved
        slug = get_session_slug()

        if submitted_hunt:
            if not profile_is_ready(p):
                prepare_profile_for_hunt(p)
                save_profile(p, slug=slug)
                persist_to_browser(reason="save_not_ready")
                st.session_state["setup_hunt_msg"] = (
                    "Saved, but hunting needs Looking-for **or** target titles "
                    "(skills alone are not enough)."
                )
                st.rerun()
            outcome = _hunt_with_progress(p)
            persist_to_browser(reason="save_and_hunt")
            st.session_state.pop("setup_last_fill", None)
            disc = outcome.get("discovery") or {}
            norm = outcome.get("normalize") or {}
            added = int(disc.get("added") or 0)
            kept = int(disc.get("kept") or 0)
            msg = (
                f"Saved **`{outcome.get('slug') or slug}`**. "
                f"Hunt: **+{added} new** (kept {kept})."
            )
            if disc.get("busy") or disc.get("error"):
                st.session_state["setup_hunt_msg"] = disc.get("error") or "Hunt busy"
            elif disc.get("skipped"):
                st.session_state["setup_hunt_msg"] = f"Skipped: {disc.get('reason')}"
            else:
                if norm.get("looking_for_normalized"):
                    msg += f" Looking-for → `{norm.get('looking_for_after')}`."
                if disc.get("reason") and added == 0:
                    msg += f" {disc['reason']}"
                if outcome.get("continuous") and outcome.get("agent_alive"):
                    msg += " **Agent keeps searching** (rotating methods) until you click **Stop**."
                st.session_state["setup_hunt_msg"] = msg
                st.session_state["overview_banner"] = (
                    f"**{added} new** on first pass (kept {kept}). "
                    + (
                        "Agent is running continuously — open Overview anytime."
                        if outcome.get("continuous")
                        else "Review rows below."
                    )
                )
                st.session_state["dashboard_page"] = "Overview"
            st.rerun()
        else:
            norm = prepare_profile_for_hunt(p)
            save_profile(p, slug=slug)
            persist_to_browser(reason="save_form")
            st.session_state.pop("setup_last_fill", None)
            note = "Saved to server + browser localStorage."
            if norm.get("looking_for_normalized"):
                note += f" Looking-for → `{norm.get('looking_for_after')}`."
            st.session_state["setup_hunt_msg"] = (
                note + " Click **Start** when ready — it keeps searching until **Stop**."
            )
            st.rerun()

    st.download_button(
        "Export profile JSON",
        data=json.dumps(export_profile_json(get_session_slug()), indent=2),
        file_name=f"profile_{get_session_slug()}.json",
        mime="application/json",
        key="setup_export_json",
    )

    st.divider()

    # ----- Ready / metrics / continuous start-stop -----
    st.markdown("### Agent search")
    from agent.dashboard.discover import stop_continuous_hunt
    from agent.scheduler.runner import is_agent_alive, live_status

    p = get_profile(get_session_slug(), refresh=True)
    ready = profile_is_ready(p)
    alive = is_agent_alive()
    st.caption(
        f"Mode: **{hunt_mode_label()}** · "
        + ("**RUNNING** — searching until you Stop" if alive else "stopped")
    )
    if ready:
        levels = normalize_levels(p.experience_levels)
        level_txt = (
            ", ".join(LEVEL_LABELS.get(x, x) for x in levels) if levels else "All levels"
        )
        st.info(
            f"Looking for: **{p.looking_for or ', '.join(p.target_titles[:3])}** · "
            f"Level: **{level_txt}** · "
            + (
                f"Home ({p.home_country}): {', '.join(p.home_modes) or 'none'} · "
                if p.home_country else ""
            )
            + f"Abroad: {', '.join(p.abroad_modes) or 'none'} · "
            f"Markets: {', '.join(p.markets[:5]) or '—'}"
        )
    else:
        st.warning("Upload a CV (or fill Looking-for / titles), then **Start**.")

    store = session_store()
    store.ensure_workbook()
    stats = store.get_statistics()
    m = st.columns(4)
    m[0].metric("Total", stats.get("total_opportunities", 0))
    m[1].metric("New today", stats.get("new_today", 0))
    m[2].metric("Jobs", stats.get("jobs", 0))
    m[3].metric("Clients", stats.get("clients", 0))

    st.caption(
        "**Start** = searches jobs, client leads and contacts for your profile now, then keeps "
        "searching in the background until **Stop**."
    )
    b1, b2, b3 = st.columns(3)
    if b1.button("Preview search packs"):
        from agent.profile.packs import packs_from_profile

        packs = packs_from_profile(p)
        st.json([{"id": x.id, "label": x.label, "query": x.freehire_q} for x in packs])
    if b2.button(
        "Start",
        type="primary",
        disabled=not ready,
        key="setup_hunt_btn",
        help="Continuous search until Stop",
    ):
        outcome = _hunt_with_progress(p)
        persist_to_browser(reason="hunt_now")
        disc = outcome.get("discovery") or {}
        added = int(disc.get("added") or 0)
        kept = int(disc.get("kept") or 0)
        if disc.get("busy") or disc.get("error"):
            st.error(disc.get("error") or "Hunt busy")
        elif disc.get("skipped") and not outcome.get("continuous"):
            st.warning(f"Skipped: {disc.get('reason')}")
        else:
            tail = (
                " Agent keeps searching until Stop."
                if outcome.get("continuous")
                else ""
            )
            st.session_state["setup_hunt_msg"] = (
                f"**`{get_session_slug()}`**: first pass +{added} (kept {kept}).{tail}"
            )
            st.session_state["overview_banner"] = (
                f"**{added} new** on first pass (kept {kept}).{tail}"
            )
            st.session_state["dashboard_page"] = "Overview"
            st.rerun()
    if b3.button("Stop", key="setup_stop_btn", disabled=not alive):
        st.session_state.pop("hunt_notice", None)
        stop_continuous_hunt(get_session_slug())
        st.session_state["setup_hunt_msg"] = "Stopped — no more background searches for you."
        st.rerun()

    st.caption("Or run one part now:")
    o1, o2, o3 = st.columns(3)
    _one = None
    if o1.button("Find jobs now", disabled=not ready, key="setup_one_jobs"):
        _one = ("jobs", "Searching job boards for your profile…")
    if o2.button("Find client leads now", disabled=not ready, key="setup_one_clients"):
        _one = ("clients", "Searching client posts for your profile…")
    if o3.button("Find emails & phones now", key="setup_one_contacts"):
        _one = ("contacts", "Reading public contact pages of your leads…")
    if _one:
        from agent.dashboard.discover import run_inline_discovery

        with st.spinner(_one[1]):
            res = run_inline_discovery(engine=_one[0], slug=get_session_slug())
        part = (res.get("parts") or {}).get(_one[0]) or {}
        if res.get("busy"):
            st.warning(res.get("error") or "A search is already running for you.")
        elif part.get("error"):
            st.error(part.get("error"))
        elif _one[0] == "contacts":
            st.success(f"Checked {part.get('checked', 0)} leads · found contacts for {part.get('found', 0)}")
        else:
            st.success(f"+{part.get('added', 0)} new · kept {part.get('kept', 0)}")
    if alive:
        st.success(
            f"Agent ON (pid {live_status().get('pid')}) — leave this page; it keeps hunting."
        )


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
