# Universal Opportunity Agent (Excel-only)

Open, no-login job/client hunter. **Any profession** — profile comes only from **My Agent Setup** (CV upload + form), not from hardcoded skills.

See [README_OPEN.md](README_OPEN.md) for the public site flow.

## Quick start

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-agent.txt
.venv\Scripts\python.exe -m pip install -r job_scraper\requirements-volume.txt
run_all.bat
```

1. Dashboard → **My Agent Setup** → nickname → upload CV → **Start hunting**  
2. Inline hunt fills that nickname’s workbook (Cloud-safe); VPS background agent can also rotate ready workspaces  
3. Results in `data/workspaces/<nickname>/opportunities.xlsx`

Clean slate: `python tools/reset_agent_clean.py`

### 24/7

PC must stay on and awake. Agent runs via `start_agent.bat` / `python agent/cli.py start`, not inside the IDE.

## What it hunts

| Engine | Source |
|--------|--------|
| Jobs | Profile search packs + visa/remote boards (freehire, Arbeitnow, RemoteOK, …) |
| ATS | Careers / board scrape |
| Clients / founders / recruiters / agencies | Public boards + leads bridge |
| Enrichment | Published contact chain only (never invents emails) |

## Quality

- Zero-repeat fingerprints  
- Work-mode rule (every profile except "local only"): **remote** roles open to the user's country (Path A), **onsite/hybrid only with visa sponsorship or relocation** (Path B), and **any mode in the user's home country** (Path PK for Pakistan, HOME otherwise). Remote with no worldwide wording yet = Path C, rechecked against the job page each cycle  
- Job-description eligibility check: country locks, region-only remote (LATAM/Africa), "no sponsorship", office days hidden in a remote listing  
- Liveness + recheck each cycle, source cool-downs when offline/failing, junk-email filter  
- Contact ladder: published email → founder LinkedIn → apply URL  
- No auto-apply / no auto-outreach  

## CLI

```bat
python agent\cli.py init
python agent\cli.py status
python agent\cli.py run-once --engine all
python agent\cli.py start
python agent\cli.py stop
```

## Config

`agent/config/default.yaml` — intervals and engine toggles.  
**Profile skills/markets in YAML are empty on purpose** — use the dashboard.
