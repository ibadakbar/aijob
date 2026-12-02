# Universal Job Finder — open site (no login)

Any profession. No auth. Each visitor picks a **nickname**, uploads a CV, fills titles/keywords, presses **Start hunting**, and gets listings for **their** profile — no code changes per customer.

## User journey

1. Open the dashboard  
2. **My Agent Setup** → nickname (or leave `default`; CV name auto-switches)  
3. Upload **CV** → review Looking-for / titles / skills / markets  
4. Click **Start hunting** (wait 30–90s)  
5. Open **Overview** — rows in `data/workspaces/<nickname>/opportunities.xlsx`

### What Start hunting does

- Normalizes long CV bios into a short job-board query (`Role A OR Role B`)
- Saves profile + docs (server + browser localStorage)
- Runs **inline discovery** for *this* nickname only (session-safe for many users)
- On VPS/local, also kicks the optional 24/7 background agent

### Visa checkbox

Leave **Require visa sponsorship** **OFF** unless you only want listings that literally say sponsorship / worldwide hire. ON often means near-zero for junior / NGO / non-tech roles.

---

## Go-live checklist

### A — Streamlit Community Cloud (demo / light)

| Setting | Value |
|---------|--------|
| Main file | `agent/dashboard/app.py` |
| Requirements | `requirements-streamlit.txt` |

1. Deploy / reboot app  
2. Open URL → My Agent Setup → upload CV → **Start hunting**  
3. Wait for spinner → Overview should show non-zero rows  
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

---

## Notes

- Hunting uses Looking-for / titles / skills / markets — not the PDF bytes.  
- Workspaces: `data/workspaces/<slug>/` (session-scoped in the UI).  
- Repo `documents/`, `cv/`, `cover_letters/` stay empty templates for hosting.  
- Template JSON: [`data/profile_template.json`](data/profile_template.json)
