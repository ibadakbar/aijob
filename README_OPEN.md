# Universal Job Finder — open site (no login)

Any profession. No auth. Upload a CV → review the form → Save → Start. The agent hunts from **that** profile only.

## 3 steps

1. Open the dashboard (`run_dashboard.bat` or deploy URL)  
2. **My Agent Setup** → nickname → upload CV / LinkedIn / projects → review autofilled fields → **Save everything for agent**  
3. Sidebar **Start** or **Run discovery now**

Profile + docs live under `data/workspaces/<nickname>/` (also mirrored to browser localStorage on refresh).

## Local

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-agent.txt
.venv\Scripts\python.exe -m pip install -r job_scraper\requirements-volume.txt
run_all.bat
```

Dashboard: http://localhost:8501  
Live scrape log: `logs\agent_activity.log`

Clean empty start (wipe local workspaces + old library):

```bat
.venv\Scripts\python.exe tools\reset_agent_clean.py
```

## Deploy (public, no login)

**Streamlit Cloud:** point at `agent/dashboard/app.py`, install `requirements-agent.txt`.  
**VPS 24/7:**

```bash
streamlit run agent/dashboard/app.py --server.address 0.0.0.0 --server.port 8501
python agent/cli.py start
```

## Notes

- Hunting uses Looking-for / titles / skills / markets — not the PDF bytes.  
- Repo `documents/`, `cv/`, `cover_letters/` are empty templates; do not put personal CVs there for the agent.  
- Template JSON: [`data/profile_template.json`](data/profile_template.json)
