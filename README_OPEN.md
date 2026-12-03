# Universal Job Finder — open site (no login)

Any profession. No auth. Each visitor picks a **nickname**, uploads a CV, confirms Looking-for / titles, presses **Start hunting**, and gets listings for **their** profile — no code changes per customer.

## User journey (pro form wizard)

1. Open the dashboard  
2. **My Agent Setup** — five gated steps:
   1. **Nickname** — workspace slug (or leave `default`; CV name can auto-switch)
   2. **Upload CV** — PDF/DOCX/TXT (images store-only; **no OCR** in v1)
   3. **Review autofill** — confidence badges (high/medium/low); edit identity + Looking-for
   4. **Search prefs** — markets, work modes, visa/relocation, excludes
   5. **Start hunting** — staged progress (queued → sources → Excel)
3. After a successful hunt you land on **Overview** with an “N new for you” banner  
4. Rows live in `data/workspaces/<nickname>/opportunities.xlsx`

### Readiness rule (important)

Hunting unlocks only when **Looking-for** *or* **target titles** are set.  
**Skills alone are not enough** (aligned with `profile_is_ready`).

### What Start hunting does

- Normalizes long CV bios into a short job-board query (`Role A OR Role B`)
- Saves profile + docs (server + browser localStorage)
- Runs **inline discovery** for *this* nickname only (session-safe; per-workspace hunt lock)
- On VPS/local, also kicks the optional 24/7 background agent
- Surfaces hunt mode: **Cloud one-shot** vs **BG agent live** vs **Inline (BG off)**

### Visa checkbox

Leave **Require visa sponsorship** **OFF** unless you only want listings that literally say sponsorship / worldwide hire. ON often means near-zero for junior / NGO / non-tech roles.

### Optional LLM CV enrich

Set `UJFA_LLM_EXTRACT=1` and `OPENAI_API_KEY` (or `UJFA_OPENAI_API_KEY`) to fill only empty/low-confidence fields after heuristic parse. Never invents employers/dates. Optional model: `UJFA_LLM_MODEL` (default `gpt-4o-mini`).

---

## Go-live checklist

### A — Streamlit Community Cloud (demo / light)

| Setting | Value |
|---------|--------|
| Main file | `agent/dashboard/app.py` |
| Requirements | `requirements-streamlit.txt` |

1. Deploy / reboot app  
2. Open URL → My Agent Setup wizard → upload CV → confirm → **Start hunting**  
3. Wait for status stages → Overview should show non-zero rows (or empty-state guidance)  
4. Second browser / nickname = separate Excel (session-scoped)

**Limits:** no 24/7 background scrape; Cloud reboots wipe server disk (localStorage restores profile/docs); JobSpy may be slow — Freehire still yields.

### B — VPS (recommended for “local-like” continuous)

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-streamlit.txt   # or Windows .venv\Scripts\...
streamlit run agent/dashboard/app.py --server.address 0.0.0.0 --server.port 8501
python agent/cli.py start
```

Keep **both** processes up. Background agent rotates every ready nickname; dashboard **Start hunting** still works as a one-shot refresh.

---

## Local (Windows)

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-agent.txt
.venv\Scripts\python.exe -m pip install -r job_scraper\requirements-volume.txt
run_all.bat
```

Dashboard: http://localhost:8501  

Clean empty start:

```bat
.venv\Scripts\python.exe tools\reset_agent_clean.py
```

### Smoke checklist

1. Clean / empty workspace  
2. My Agent Setup → nickname → upload sample CV  
3. Review autofill (check confidence) → prefs → **Start hunting**  
4. Overview shows ≥1 row (or clear empty-state if boards empty)  
5. Row action → Apply Assist → prepare packet → Mark applied / Skip  
6. Source Performance shows sheet and/or source aggregates  
7. Clean wipe resets to empty `default`

---

## Notes

- Hunting uses Looking-for / titles / skills / markets — not the PDF bytes after extract.  
- Workspaces: `data/workspaces/<slug>/` (session-scoped in the UI).  
- Repo `documents/`, `cv/`, `cover_letters/` stay empty templates for hosting.  
- Template JSON: [`data/profile_template.json`](data/profile_template.json)  
- Claude `/setup` → `/scrape` (markdown + `seen_jobs.json`) is **unchanged** and separate from this Excel agent path.  
- Non-goals: login/auth, Next.js rebuild, Bun Danish portal CLIs in the dashboard, merging `seen_jobs.json` with Excel.
