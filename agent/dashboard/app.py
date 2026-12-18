"""Streamlit dashboard — reads Excel; does not run the agent loop."""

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

# Drop cached agent.* so Streamlit soft-reruns pick up new symbols from disk.
for _mod_name in list(sys.modules):
    if _mod_name == "agent" or _mod_name.startswith("agent."):
        del sys.modules[_mod_name]
importlib.invalidate_caches()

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
    is_agent_alive,
    live_status,
    load_control,
    load_state,
    request_stop_agent,
    set_control,
    start_agent_process,
)
from agent.storage.excel_store import ExcelStore  # noqa: E402

st.set_page_config(page_title="Opportunity Agent", layout="wide", page_icon="🛰️")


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
        index=2 if lo == hi else 0,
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


store = ExcelStore()
store.ensure_workbook()

st.title("Opportunity Discovery Agent")
st.caption("Excel-only persistence · dashboard does not own the background worker")

_HIDE_EXPIRED = frozenset({"expired", "closed", "rejected", "withdrawn"})

page = st.sidebar.radio(
    "Pages",
    [
        "Overview",
        "Today's Clients",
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
    ],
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
c1, c2, c3, c4 = st.sidebar.columns(4)
if c1.button("Start", help="Launch background agent; keeps running until you press Stop"):
    result = start_agent_process()
    if result.get("crashed"):
        st.sidebar.error("Agent crashed on start — last output:")
        st.sidebar.code(str(result.get("error") or "")[-800:])
    elif result.get("already_running"):
        st.sidebar.success(f"Agent already running (pid {result.get('pid')})")
    else:
        st.sidebar.success(f"Agent started (pid {result.get('pid')}) — keeps running until Stop")
if c2.button("Pause"):
    if is_agent_alive():
        set_control("pause")
        st.sidebar.warning("Agent paused (still alive — Resume to continue)")
    else:
        st.sidebar.error("Agent not running — press Start first")
if c3.button("Resume"):
    if is_agent_alive():
        set_control("run")
        st.sidebar.success("Agent resumed")
    else:
        result = start_agent_process()
        if result.get("crashed"):
            st.sidebar.error("Agent crashed on start — last output:")
            st.sidebar.code(str(result.get("error") or "")[-800:])
        else:
            st.sidebar.success(f"Agent was stopped — restarted (pid {result.get('pid')})")
if c4.button("Stop", help="Manually stop the background agent"):
    result = request_stop_agent(force=True)
    st.sidebar.info("Agent stopped" if result.get("stopped") else f"Stop signaled: {result}")

if st.sidebar.button("Run discovery now"):
    if not is_agent_alive():
        start_agent_process()
        time.sleep(1.5)
    set_control("run_now")
    st.sidebar.success("Discovery pass signaled (agent keeps running)")

if st.sidebar.button("Backup workbook"):
    path = store.backup("dashboard")
    st.sidebar.success(f"Backup: {path.name}")

if st.sidebar.button("Open data folder"):
    st.sidebar.code(str(ROOT / "data"))

stats = store.get_statistics()
state = load_state()
control = load_control()
agent_live = live_status()

if page == "Overview":
    try:
        from agent.quality.source_health import problem_count

        _red, _amber = problem_count()
        if _red or _amber:
            st.warning(
                f"Source health: {_red} failing, {_amber} finding nothing — "
                "open **Source Performance** for details."
            )
    except Exception:  # noqa: BLE001
        pass
    st.subheader("Live metrics (from Excel)")
    cols = st.columns(5)
    cols[0].metric("Total", stats.get("total_opportunities", 0))
    cols[1].metric("New today", stats.get("new_today", 0))
    cols[2].metric("Grade A", stats.get("grade_a", 0))
    cols[3].metric("Jobs", stats.get("jobs", 0))
    cols[4].metric("Contracts", stats.get("contracts", 0))
    cols2 = st.columns(5)
    cols2[0].metric("Clients", stats.get("clients", 0))
    cols2[1].metric("Founders", stats.get("founders", 0))
    cols2[2].metric("Recruiters", stats.get("recruiters", 0))
    cols2[3].metric("Emails / phones", f"{stats.get('public_emails', 0)} / {stats.get('public_phones', 0)}")
    cols2[4].metric("Agent", agent_live.get("status", "unknown"))
    st.write("Last discovery:", stats.get("last_discovery") or "—")
    st.write("Last Excel update:", stats.get("last_excel_update") or "—")
    st.write(
        "Agent process:",
        f"pid {agent_live.get('pid')}" if agent_live.get("alive") else "not running",
        "· Control:",
        control,
    )
    if agent_live.get("alive"):
        st.success(
            "Agent is running in the background. Searching / filtering the table "
            "only refreshes this page — it will **not** stop the agent. Press **Stop** to end it."
        )
    else:
        st.warning(
            "Agent is stopped. Press **Start** in the sidebar — it stays up until you press **Stop** "
            "(PC must stay on / awake for continuous discovery)."
        )

    st.subheader("Excel opportunities (live)")
    ov_rows = _visible_rows(store.load_all_opportunities())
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
    ov_data = rows_to_table(filtered)
    st.dataframe(ov_data, use_container_width=True, height=480, column_config=_open_link_config())
    st.caption(
        f"{len(ov_data)} rows · newest Found at on top · "
        f"Found at = when found · Posted = date only · {date_label}"
    )

elif page == "Today's Clients":
    from agent.quality import client_focus as cf

    _rows = store.load_all_opportunities()
    _day = cf.daily_shortlist(_rows)
    st.subheader("Today's best clients")
    st.caption(
        "Focus: " + ", ".join(cf.MARKETS[c][0] for c in cf.focus_config()["countries"])
        + f" · {_day['passed']} of {_day['checked']} leads passed the strict filter · nothing is sent for you"
    )
    _fresh = cf.fresh_posts(_rows)
    st.subheader(f"New hiring posts (last {cf.max_age_days()} days)")
    st.caption(
        "Facebook groups, LinkedIn, X, Reddit, Hacker News and the Shopify forum. Reply fast: these go stale "
        "in days. Older or undated posts are no longer saved."
    )
    if not _fresh:
        st.info("No fresh posts right now. The client hunt runs every 20 minutes and adds new ones here.")
    for r in _fresh[:30]:
        _age = cf._age_days(r.posted_date, date.today())
        _when = "today" if _age == 0 else ("yesterday" if _age == 1 else f"{_age} days ago")
        with st.container(border=True):
            st.markdown(f"**{r.role_or_title[:140]}**")
            st.caption(f"{r.company} · posted {_when} · {r.country or 'location not stated'} · {r.source_name}")
            c1, c2, c3 = st.columns(3)
            c1.link_button("Open post", r.source_url, key=f"fp_open_{r.id}")
            if c2.button("I replied", key=f"fp_contacted_{r.id}"):
                cf.mark_outcome(store, r, "contacted")
                st.rerun()
            if c3.button("Not a fit", key=f"fp_skipped_{r.id}"):
                cf.mark_outcome(store, r, "skipped")
                st.rerun()

    st.subheader("Best clients to message")
    if not _day["picks"]:
        st.info("No lead is strong enough today. Press **Hunt clients now** on the Clients page to look for more.")
    for p in _day["picks"]:
        r = p.record
        with st.container(border=True):
            st.markdown(f"**{r.company}** · {p.market_name} · {cf.OFFERS[p.offer][0]}")
            st.write(p.reason)
            st.write(f"Contact by {p.channel}: {p.contact}")
            st.link_button("Open lead", r.company_website or r.source_url, key=f"open_{r.id}")
            if p.caution:
                st.warning(p.caution)
            with st.expander("Draft message (check the facts before you send it)"):
                st.text_input("Subject", p.draft["subject"], key=f"subj_{r.id}")
                st.text_area("Message", p.draft["body"], height=300, key=f"body_{r.id}")
            b1, b2 = st.columns(2)
            for _col, _label, _outcome in ((b1, "I contacted them", "contacted"), (b2, "Not a fit", "skipped")):
                if _col.button(_label, key=f"{_outcome}_{r.id}"):
                    cf.mark_outcome(store, r, _outcome)
                    st.rerun()
    with st.expander("Why other leads were left out"):
        st.dataframe([{"Reason": k, "Leads": v} for k, v in _day["rejected"].items()], hide_index=True)

    _active = {r.id: r for r in _rows if (r.status or "").lower() in ("contacted", "replied", "call")}
    if _active:
        st.subheader("Clients you contacted")
        for d in cf.follow_ups_due(_rows):
            st.warning(f"Follow up with {d['company']}: no reply after {d['days']} days ({d['contact']})")
        _who = st.selectbox(
            "Client", list(_active), format_func=lambda i: f"{_active[i].company} ({_active[i].status})"
        )
        _what = st.selectbox("What happened?", ["replied", "call", "won", "lost"])
        if st.button("Save result"):
            cf.mark_outcome(store, _active[_who], _what)
            st.rerun()
    _rep = cf.outcome_report(_rows)
    if _rep["rows"]:
        st.subheader("What gets replies")
        st.dataframe(_rep["rows"], hide_index=True, use_container_width=True)
        st.caption("After 50 messages, offers and sources with 10+ messages and no reply are ranked lower.")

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
        st.warning("No applyable rows (need URL or email; not expired/applied).")
    else:
        labels = [
            (
                f"{'AN · ' if is_arbeitnow(r) else ''}"
                f"{r.grade or '-'} {int(r.opportunity_score or 0)} · {r.company} — {r.role_or_title}"
            )
            for r in candidates[:80]
        ]
        pick = st.selectbox("Choose listing", options=list(range(len(labels))), format_func=lambda i: labels[i])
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

            m1, m2 = st.columns(2)
            if m1.button("I submitted — mark Applied"):
                store.update_opportunity_fields(
                    rec.id,
                    status="applied",
                    notes_append=f"[manual-applied {datetime.now().strftime('%Y-%m-%d %H:%M')}]",
                    next_action="await_response",
                )
                st.success("Marked applied in Excel.")
            if m2.button("Skip / not a fit"):
                store.update_opportunity_fields(
                    rec.id,
                    status="skipped",
                    notes_append="[skipped via apply-assist]",
                    next_action="",
                )
                st.warning("Marked skipped.")

elif page == "Clients":
    st.subheader("Clients — buyers needing your stack")
    st.caption(
        "Worldwide client/project demand matched to your profile (React / Next / TS / full-stack). "
        "Email & phone only when published on a public source — never invented. "
        "Run: `python agent\\cli.py hunt-clients`"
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
    if st.button("Hunt clients now", key="clients_hunt_btn"):
        from agent.discovery.clients.hunt import run_client_discovery

        with st.spinner("Hunting clients (leads radar + store)…"):
            result = run_client_discovery(store, discover=True)
        st.success(
            f"Fetched {result.get('fetched')} · kept {result.get('kept')} · "
            f"added {result.get('added')} · email {result.get('with_email')} · "
            f"phone {result.get('with_phone')}"
        )
        st.json(result.get("gate") or {})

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
    rows = [r for r in _visible_rows(store.load_all_opportunities()) if r.contact_email]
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
                "Status": r.email_status,
                "LinkedIn": r.linkedin_url,
                "Source": r.source_url,
                "Found at": format_found_at(r.discovered_date),
            }
            for r in rows
        ],
        use_container_width=True,
    )
    st.caption(f"{len(rows)} contacts · {date_label}")

elif page == "Source Performance":
    from agent.net_health import breaker
    from agent.quality.source_health import AMBER, RED, health_report
    from agent.quality.source_yield import source_yield_report

    st.subheader("Source health at a glance")
    st.caption(
        "🔴 Failing = errors 2+ runs in a row (blocked, broken, offline). "
        "🟠 Finding nothing = 0 results 3+ runs in a row, or 100+ listings sent and none "
        "passed your filters. 🟢 OK."
    )
    _health = health_report()
    _bad = [r for r in _health if r["Status"] in (RED, AMBER)]
    if _bad:
        st.warning(f"{len(_bad)} source(s) need attention — see the top of the table.")
    if _health:
        st.dataframe(_health, use_container_width=True, hide_index=True)
    else:
        st.caption("No runs recorded yet — start a hunt.")

    st.subheader("Which sources earn their run time")
    st.caption(
        "Gate seen/kept = listings the source sent and how many passed the filters. "
        "Apply+ = open Strong apply / Apply rows. Expired later = dropped afterwards by "
        "rescreen, the job-page recheck or the closed-job check."
    )
    st.dataframe(source_yield_report(store), use_container_width=True, hide_index=True)
    st.subheader("Paused sources (repeated network failures)")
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
    st.write("Backups:", ROOT / "backups")
    st.write("Existing `/scrape` and `/leads` workflows are unchanged.")
    st.write("Agent Excel store is additive and is the persistent opportunity SoT for the 24/7 worker.")
