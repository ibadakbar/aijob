"""Background agent runner — independent of Streamlit dashboard."""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from agent.activity_log import banner, engine_done, engine_start, note, user_marker
from agent.discovery.agencies.collect import run_agency_discovery
from agent.discovery.clients.hunt import run_client_discovery
from agent.discovery.clients.ingest import ingest_leads_store, run_leads_discover
from agent.discovery.companies.careers import run_ats_deep_crawl
from agent.discovery.founders.collect import run_founder_discovery
from agent.discovery.jobs.ingest import run_job_discovery
from agent.discovery.recruiters.collect import run_recruiter_discovery
from agent.enrichment.contact_chain import run_contact_chain_enrichment
from agent.storage.excel_store import ExcelStore

ROOT = Path(__file__).resolve().parents[2]
STATE_PATH = ROOT / "logs" / "agent_state.json"
PID_PATH = ROOT / "logs" / "agent.pid"
CONTROL_PATH = ROOT / "logs" / "agent_control.json"
CONFIG_PATH = ROOT / "agent" / "config" / "default.yaml"


def read_pid() -> int | None:
    if not PID_PATH.is_file():
        return None
    try:
        return int(PID_PATH.read_text(encoding="utf-8").strip().split()[0])
    except (ValueError, OSError):
        return None


def pid_is_alive(pid: int | None) -> bool:
    """True if OS process exists. Avoid os.kill(pid, 0) on Windows (WinError 87)."""
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid)
            )
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            # Fallback: tasklist (OpenProcess can fail for protected/access denied)
            out = subprocess.check_output(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            return str(pid) in out and "INFO:" not in out
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except (OSError, SystemError):
        return False


def is_agent_alive() -> bool:
    return pid_is_alive(read_pid())


def live_status() -> dict[str, Any]:
    """Authoritative status for dashboard — process alive beats stale state file."""
    state = load_state()
    control = load_control()
    pid = read_pid()
    alive = pid_is_alive(pid)
    cmd = str(control.get("command") or "run")
    if not alive:
        status = "stopped"
    elif cmd == "pause" or state.get("status") == "paused":
        status = "paused"
    else:
        status = "running"
    return {
        "status": status,
        "alive": alive,
        "pid": pid if alive else None,
        "control": cmd,
        "continuous": bool(control.get("continuous")),
        "focus_slug": str(control.get("focus_slug") or ""),
        "state_file": state.get("status"),
        "last_runs": state.get("last_runs") or {},
    }


def _agent_code_mtime() -> float:
    """Newest mtime under agent/ — used to force worker reload after code fixes."""
    newest = 0.0
    for root in (ROOT / "agent", ROOT / "leads"):
        if not root.is_dir():
            continue
        for p in root.rglob("*.py"):
            try:
                newest = max(newest, p.stat().st_mtime)
            except OSError:
                continue
    return newest


def _worker_is_stale(state: dict[str, Any]) -> bool:
    """True when agent code changed after the running worker started."""
    started = str(state.get("started_at") or "")
    if not started:
        return False
    try:
        return _agent_code_mtime() > datetime.fromisoformat(started).timestamp() + 1
    except ValueError:
        return False


def start_agent_process(*, force_restart: bool = False) -> dict[str, Any]:
    """Spawn detached background worker.

    While ``continuous`` is armed (user Start, no Stop yet), never kill the
    process for stale code — only ``force_restart=True`` or Stop may end it.
    """
    ROOT.joinpath("logs").mkdir(parents=True, exist_ok=True)
    did_restart = False
    if is_agent_alive():
        state = load_state()
        # Code updated since this worker started? Restart it on Start so the
        # newest fixes load (armed users list is kept in the control file).
        if want_continuous() and not force_restart and _worker_is_stale(state):
            force_restart = True
        # Continuous mode: leave the running agent alone (user must not re-Start forever)
        if want_continuous() and not force_restart:
            cur = load_control()
            if str(cur.get("command") or "") in ("stop", "pause"):
                set_control("run_now", continuous=True, focus_slug=cur.get("focus_slug") or "")
            else:
                set_control("run_now")
            state["status"] = "running"
            save_state(state)
            return {
                "ok": True,
                "already_running": True,
                "pid": read_pid(),
                "continuous": True,
            }
        started = str(state.get("started_at") or "")
        code_mtime = _agent_code_mtime()
        stale = False
        if started:
            try:
                started_ts = datetime.fromisoformat(started).timestamp()
                stale = code_mtime > started_ts + 1
            except ValueError:
                stale = True
        else:
            stale = True
        # Never auto-kill for stale code when user wants continuous hunting
        if force_restart or (stale and not want_continuous()):
            did_restart = True
            cont = want_continuous()
            focus = focus_hunt_slug()
            request_stop_agent(force=True, clear_continuous=False)
            time.sleep(1.2)
            if cont:
                set_control("run", continuous=True, focus_slug=focus)
        else:
            set_control("run_now")
            state["status"] = "running"
            save_state(state)
            return {"ok": True, "already_running": True, "pid": read_pid()}

    # Keep continuous/focus if already armed
    cur = load_control()
    set_control(
        "run",
        continuous=bool(cur.get("continuous")),
        focus_slug=cur.get("focus_slug") or "",
    )
    py = sys.executable
    venv_py = ROOT / ".venv" / "Scripts" / "python.exe"
    if venv_py.is_file():
        py = str(venv_py)

    stdout_path = ROOT / "logs" / "agent_stdout.log"
    stdout_fh = open(stdout_path, "a", encoding="utf-8")  # noqa: SIM115 — kept for process life
    creationflags = 0
    if sys.platform == "win32":
        # Detach so Streamlit reruns never kill the worker
        creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]

    proc = subprocess.Popen(
        [py, str(ROOT / "agent" / "cli.py"), "start"],
        cwd=str(ROOT),
        stdout=stdout_fh,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=sys.platform != "win32",
    )
    # Seed pid; the child overwrites with os.getpid() once the loop starts
    # (Windows DETACHED_PROCESS may use a different child pid than Popen.pid).
    PID_PATH.write_text(str(proc.pid), encoding="utf-8")
    real_pid = proc.pid
    for _ in range(40):
        time.sleep(0.25)
        candidate = read_pid()
        if candidate and pid_is_alive(candidate):
            real_pid = candidate
            break
    state = load_state()
    state["status"] = "running"
    state["started_at"] = datetime.now().isoformat()
    state["code_mtime"] = _agent_code_mtime()
    state["pid"] = real_pid
    save_state(state)
    return {
        "ok": True,
        "already_running": False,
        "pid": real_pid,
        "alive": pid_is_alive(real_pid),
        "restarted": did_restart,
    }


def request_stop_agent(
    *,
    force: bool = False,
    clear_continuous: bool = True,
) -> dict[str, Any]:
    """Signal stop; optionally force-kill after grace period.

    ``clear_continuous=False`` keeps the continuous flag (internal restart only).
    UI Stop must use ``clear_continuous=True`` (default).
    """
    cur = load_control()
    if clear_continuous:
        set_control("stop", continuous=False, focus_slug=cur.get("focus_slug") or "")
    else:
        set_control(
            "stop",
            continuous=bool(cur.get("continuous")),
            focus_slug=cur.get("focus_slug") or "",
        )
    pid = read_pid()
    if not pid_is_alive(pid):
        state = load_state()
        state["status"] = "stopped"
        save_state(state)
        if PID_PATH.exists():
            PID_PATH.unlink(missing_ok=True)
        return {"ok": True, "stopped": True, "forced": False}

    # Give the loop a few seconds to exit cleanly
    for _ in range(20):
        time.sleep(0.25)
        if not pid_is_alive(pid):
            state = load_state()
            state["status"] = "stopped"
            save_state(state)
            if PID_PATH.exists():
                PID_PATH.unlink(missing_ok=True)
            return {"ok": True, "stopped": True, "forced": False}

    if force and pid:
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10)
            else:
                os.kill(pid, signal.SIGTERM)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc), "pid": pid}
        state = load_state()
        state["status"] = "stopped"
        save_state(state)
        if PID_PATH.exists():
            PID_PATH.unlink(missing_ok=True)
        return {"ok": True, "stopped": True, "forced": True, "pid": pid}

    return {"ok": True, "stopped": False, "pid": pid, "note": "stop signaled; process still exiting"}


def _setup_logging(log_dir: Path) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("opportunity_agent")
    if not logger.handlers:
        logger.setLevel(logging.INFO)
        fh = logging.FileHandler(log_dir / "agent.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(fh)
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(sh)
    return logger


def load_yaml_config() -> dict[str, Any]:
    if not CONFIG_PATH.is_file():
        return {}
    try:
        import yaml

        return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return {}


def load_control() -> dict[str, Any]:
    if CONTROL_PATH.is_file():
        try:
            data = json.loads(CONTROL_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    return {"command": "run", "updated": None, "continuous": False, "focus_slug": ""}


def save_control(data: dict[str, Any]) -> None:
    CONTROL_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(data)
    payload["updated"] = datetime.now().isoformat()
    CONTROL_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def set_control(command: str, **extra: Any) -> None:
    """Update control command; preserves continuous/focus_slug unless overridden."""
    cur = load_control()
    cur["command"] = command
    for k, v in extra.items():
        cur[k] = v
    save_control(cur)


def want_continuous() -> bool:
    """True while user has pressed Start and not yet Stop."""
    ctrl = load_control()
    return bool(ctrl.get("continuous")) and str(ctrl.get("command") or "") != "stop"


def focus_hunt_slug() -> str:
    """Nickname the continuous agent should hunt (empty = active only)."""
    return str(load_control().get("focus_slug") or "").strip()


def armed_slugs() -> list[str]:
    """Every user (nickname) who pressed Start and has not pressed Stop yet."""
    ctrl = load_control()
    raw = ctrl.get("armed") or []
    out = [str(s).strip() for s in raw if str(s).strip()] if isinstance(raw, list) else []
    if not out and ctrl.get("continuous") and str(ctrl.get("focus_slug") or "").strip():
        out = [str(ctrl.get("focus_slug")).strip()]
    return out


def arm_continuous_hunt(*, slug: str) -> None:
    """Mark hunt as continuous for this nickname until Stop (many users can be armed)."""
    from agent.profile.workspace import slugify

    s = slugify(slug)
    armed = [x for x in armed_slugs() if x != s] + [s]
    set_control(
        "run_now",
        continuous=True,
        focus_slug=s,
        armed=armed[-50:],
    )


def disarm_continuous_hunt(slug: str | None = None) -> list[str]:
    """User pressed Stop. With a slug only that user stops; the agent keeps
    hunting for other users. Returns the users still armed."""
    from agent.profile.workspace import slugify

    if slug:
        s = slugify(slug)
        remaining = [x for x in armed_slugs() if x != s]
    else:
        remaining = []
    if remaining:
        set_control("run", continuous=True, focus_slug=remaining[-1], armed=remaining)
    else:
        set_control("stop", continuous=False, armed=[])
    return remaining


def load_state() -> dict[str, Any]:
    if STATE_PATH.is_file():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"last_runs": {}, "status": "stopped"}


def save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


class AgentRunner:
    def __init__(self, intervals: dict[str, int] | None = None) -> None:
        self.log = _setup_logging(ROOT / "logs")
        try:
            from agent.profile.loader import store_for_active

            self.store = store_for_active()
        except Exception:  # noqa: BLE001
            self.store = ExcelStore()
        self.cfg = load_yaml_config()
        mins = (self.cfg.get("intervals_minutes") or {}) if self.cfg else {}
        self.intervals = intervals or {
            "jobs": int(mins.get("jobs_feeds", 15)) * 60,
            "ats": int(mins.get("ats_jobs", 30)) * 60,
            "leads": int(mins.get("clients_projects", 45)) * 60,
            "clients": int(mins.get("clients_projects", 45)) * 60,
            "founders": int(mins.get("founders", 60)) * 60,
            "recruiters": int(mins.get("recruiters", 60)) * 60,
            "agencies": int(mins.get("agencies", 60)) * 60,
            "enrichment": int(mins.get("enrichment", 60)) * 60,
            "stats": int(mins.get("excel_stats_refresh", 30)) * 60,
        }
        self._stop = threading.Event()
        self._engines = (self.cfg.get("engines") or {}) if self.cfg else {}
        self._quality = (self.cfg.get("quality") or {}) if self.cfg else {}

    def _engine_on(self, name: str, default: bool = True) -> bool:
        block = self._engines.get(name)
        if isinstance(block, dict):
            return bool(block.get("enabled", default))
        return default

    def _due(self, key: str, interval_sec: int, state: dict[str, Any]) -> bool:
        last = (state.get("last_runs") or {}).get(key)
        if not last:
            return True
        try:
            ts = datetime.fromisoformat(last)
        except ValueError:
            return True
        return (datetime.now() - ts).total_seconds() >= interval_sec

    def _mark(self, key: str, state: dict[str, Any]) -> None:
        state.setdefault("last_runs", {})[key] = datetime.now().isoformat()
        save_state(state)

    def _load_plan(self) -> tuple[Any, dict[str, bool]]:
        """Refresh store + profile and return (profile, plan_engines)."""
        from agent.profile.loader import get_active_profile, store_for_active
        from agent.profile.match import plan_engines

        self.store = store_for_active()
        profile = get_active_profile(refresh=True)
        return profile, plan_engines(profile)

    def _ready_hunt_slugs(self) -> list[str]:
        """Workspaces to hunt this cycle.

        Continuous Start pins to ``focus_slug`` so the agent keeps searching
        *your* profile instead of rotating every smoke/test workspace.
        """
        try:
            from agent.profile.workspace import get_active_slug, list_ready_slugs, slugify

            armed = armed_slugs()
            if armed and want_continuous():
                # Hosted site: rotate every user who pressed Start
                ready_set = set(list_ready_slugs())
                return [slugify(s) for s in armed if slugify(s) in ready_set]
            focus = focus_hunt_slug()
            if focus:
                return [slugify(focus)]
            ready = list_ready_slugs()
            active = get_active_slug()
            # Default: active nickname only, and only if its profile is filled in
            if active and active in ready:
                return [active]
            return []
        except Exception:  # noqa: BLE001
            return []

    def _run_jobs_for_slug(self, slug: str, jobs_cfg: dict[str, Any]) -> dict[str, Any]:
        """Hunt one workspace using its own profile + Excel workbook."""
        from agent.profile.loader import get_active_profile, store_for_active
        from agent.profile.match import plan_engines, profile_is_ready, record_matches_profile
        from agent.profile.normalize import prepare_profile_for_hunt
        from agent.profile.workspace import workspace_context

        user_marker(slug)
        with workspace_context(slug):
            store = store_for_active()
            store.ensure_workbook()
            profile = get_active_profile(refresh=True)
            try:
                prepare_profile_for_hunt(profile)
                from agent.profile.loader import save_profile

                save_profile(profile)
            except Exception:  # noqa: BLE001
                pass
            plan = plan_engines(profile)
            out: dict[str, Any] = {
                "slug": slug,
                "looking_for": (profile.looking_for or "")[:80],
                "engine_plan": plan,
            }
            try:
                out["expire_stale"] = store.expire_stale_opportunities(backup=False)
            except Exception as exc:  # noqa: BLE001
                out["expire_stale"] = {"ok": False, "error": str(exc)}

            if profile_is_ready(profile):
                try:
                    rows = store.load_all_opportunities()
                    keep = [r for r in rows if record_matches_profile(r, profile)]
                    if len(keep) < len(rows):
                        store.clear_all_opportunity_rows()
                        if keep:
                            store.upsert_opportunities(
                                keep, history_summary="auto-purge profile_mismatch"
                            )
                        out["profile_purge"] = {
                            "removed": len(rows) - len(keep),
                            "kept": len(keep),
                        }
                except Exception as exc:  # noqa: BLE001
                    out["profile_purge_error"] = str(exc)

            if not plan.get("jobs"):
                out["jobs"] = {"ok": True, "skipped": True, "reason": "profile_not_ready"}
                return out

            self.log.info(
                "jobs workspace=%s software=%s looking_for=%r",
                slug,
                plan.get("software"),
                (profile.looking_for or "")[:60],
            )
            out["jobs"] = run_job_discovery(
                store,
                limit=int(jobs_cfg.get("limit", 30)),
                since=str(jobs_cfg.get("since", "3d")),
                volume=bool(jobs_cfg.get("volume", True)) if plan.get("jobs_volume") else False,
                packs_per_cycle=int(jobs_cfg.get("packs_per_cycle", 3)),
                freehire_timeout=int(jobs_cfg.get("freehire_timeout", 90)),
                jobspy_timeout=int(jobs_cfg.get("jobspy_timeout", 240)),
                google_dork=bool(jobs_cfg.get("google_dork", True)),
                google_dork_timeout=int(jobs_cfg.get("google_dork_timeout", 120)),
                visa_fast_timeout=int(jobs_cfg.get("visa_fast_timeout", 240)),
                visa_volume_timeout=int(jobs_cfg.get("visa_volume_timeout", 420)),
                board_timeout=int(jobs_cfg.get("board_timeout", 300)),
                linkedin_depth=bool(jobs_cfg.get("linkedin_depth", True)),
                linkedin_max_queries=int(jobs_cfg.get("linkedin_max_queries", 6)),
                linkedin_timeout=int(jobs_cfg.get("linkedin_timeout", 60)),
            )
            # Retire closed postings + re-judge "maybe" rows for this workspace
            out["liveness"] = self._liveness(store)
            out["recheck"] = self._recheck(store)
            # Keep runner.store pointing at last hunted workbook for status helpers
            self.store = store
            return out

    def _liveness(self, store: Any) -> dict[str, Any]:
        """Retire closed postings among the best open listings (career-ops liveness)."""
        try:
            from agent.discovery.jobs.ingest import _quality_config
            from agent.quality.liveness_job import run_liveness

            lcfg = _quality_config("liveness")
            if not lcfg.get("enabled", True):
                return {"skipped": "disabled"}
            return run_liveness(
                store,
                per_cycle=int(lcfg.get("per_cycle", 25)),
                recheck_days=int(lcfg.get("recheck_days", 5)),
            )
        except Exception as exc:  # noqa: BLE001
            self.log.warning("liveness failed: %s", exc)
            return {"ok": False, "error": str(exc)}

    def _recheck(self, store: Any) -> dict[str, Any]:
        """Re-judge Path C / thin rows against their full job page."""
        try:
            from agent.discovery.jobs.ingest import _quality_config
            from agent.quality.recheck import recheck_maybe

            cfg = _quality_config("recheck")
            if not cfg.get("enabled", True):
                return {"skipped": "disabled"}
            return recheck_maybe(
                store,
                per_cycle=int(cfg.get("per_cycle", 40)),
                recheck_days=int(cfg.get("recheck_days", 7)),
            )
        except Exception as exc:  # noqa: BLE001
            self.log.warning("recheck failed: %s", exc)
            return {"ok": False, "error": str(exc)}

    def _run_engine_for_slug(self, slug: str, key: str, **overrides: Any) -> dict[str, Any]:
        """Run one non-job engine for one user's workspace (their profile + workbook)."""
        from agent.profile.loader import get_active_profile, store_for_active
        from agent.profile.match import plan_engines
        from agent.profile.workspace import workspace_context

        plan_key = {"leads": "leads_ingest", "companies": "ats"}.get(key, key)
        user_marker(slug)
        with workspace_context(slug):
            store = store_for_active()
            store.ensure_workbook()
            plan = plan_engines(get_active_profile(refresh=True))
            if not plan.get(plan_key):
                return {"ok": True, "skipped": True, "slug": slug, "reason": "not_planned_for_profile"}
            ccfg = self._engines.get("clients") or {}
            ecfg = self._engines.get("enrichment") or {}
            kcfg = self._engines.get("companies") or {}
            if key == "clients":
                out = run_client_discovery(
                    store,
                    limit=int(overrides.get("limit") or ccfg.get("limit", 50)),
                    discover=bool(overrides.get("discover", ccfg.get("discover", True))),
                    prompt=str(ccfg.get("prompt") or "") or None,
                )
            elif key == "enrichment":
                out = run_contact_chain_enrichment(
                    store, limit=int(overrides.get("limit") or ecfg.get("limit", 20))
                )
            elif key in ("ats", "companies"):
                out = run_ats_deep_crawl(
                    store,
                    limit=int(kcfg.get("limit", 25)),
                    since=str(kcfg.get("since", "7d")),
                    harvest=bool(kcfg.get("harvest", False)),
                )
            elif key == "leads":
                out = ingest_leads_store(store)
            elif key == "founders":
                out = run_founder_discovery(store)
            elif key == "recruiters":
                out = run_recruiter_discovery(store)
            elif key == "agencies":
                out = run_agency_discovery(store)
            else:
                return {"ok": False, "error": f"unknown engine {key}", "slug": slug}
            self.store = store
            if isinstance(out, dict):
                out.setdefault("slug", slug)
            return out if isinstance(out, dict) else {"ok": True, "result": out, "slug": slug}

    def _engine_all_slugs(self, key: str, **overrides: Any) -> dict[str, Any]:
        """Run an engine for every user being hunted; sum the counts."""
        per: list[dict[str, Any]] = []
        for slug in self._ready_hunt_slugs():
            try:
                per.append(self._run_engine_for_slug(slug, key, **overrides))
            except Exception as exc:  # noqa: BLE001
                self.log.exception("%s failed for workspace %s: %s", key, slug, exc)
                per.append({"slug": slug, "ok": False, "error": str(exc)})

        def _n(d: dict[str, Any], k: str) -> int:
            try:
                return int(d.get(k) or 0)
            except (TypeError, ValueError):
                return 0

        return {
            "ok": True,
            "workspaces": [p.get("slug") for p in per],
            "by_workspace": per,
            "added": sum(_n(p, "added") for p in per),
            "kept": sum(_n(p, "kept") for p in per),
            "fetched": sum(_n(p, "fetched") for p in per),
            "enriched": sum(_n(p, "enriched") for p in per),
        }

    def run_once(self, engine: str = "all") -> dict[str, Any]:
        # Offline? Skip the whole cycle instead of timing out every source and
        # recording every board as failed.
        from agent.net_health import online

        if not online(cache_seconds=0):
            self.log.warning("Network down: skipping this cycle")
            return {"skipped": "offline"}
        # Re-bind workbook + profile workspace each cycle (Setup may have changed)
        profile = None
        plan: dict[str, bool] = {
            "ready": False,
            "software": False,
            "jobs": False,
            "jobs_volume": False,
            "ats": False,
            "leads_bridge": False,
            "leads_ingest": False,
            "clients": False,
            "founders": False,
            "recruiters": False,
            "agencies": False,
            "enrichment": False,
        }
        try:
            profile, plan = self._load_plan()
        except Exception:  # noqa: BLE001
            pass
        self.store.ensure_workbook()
        results: dict[str, Any] = {"engine_plan": plan}

        jobs_cfg = self._engines.get("jobs") or {}
        if engine in ("all", "jobs") and self._engine_on("jobs", True):
            # Multi-user: hunt EVERY ready workspace (each user's CV/profile)
            per_ws: list[dict[str, Any]] = []
            for slug in self._ready_hunt_slugs():
                try:
                    per_ws.append(self._run_jobs_for_slug(slug, jobs_cfg))
                except Exception as exc:  # noqa: BLE001
                    self.log.exception("jobs failed for workspace %s: %s", slug, exc)
                    per_ws.append({"slug": slug, "ok": False, "error": str(exc)})
            results["workspaces"] = [x.get("slug") for x in per_ws]
            results["jobs_by_workspace"] = per_ws
            # Compatibility: top-level jobs = first / active workspace result
            results["jobs"] = (per_ws[0].get("jobs") if per_ws else None) or {
                "ok": True,
                "skipped": True,
                "reason": "no_ready_workspace",
            }
            if per_ws:
                results["engine_plan"] = per_ws[0].get("engine_plan") or plan
                if per_ws[0].get("expire_stale") is not None:
                    results["expire_stale"] = per_ws[0].get("expire_stale")
                if per_ws[0].get("profile_purge") is not None:
                    results["profile_purge"] = per_ws[0].get("profile_purge")
        elif engine in ("all", "jobs"):
            results["jobs"] = {"ok": True, "skipped": True, "reason": "jobs_engine_disabled"}

        # Every other engine runs per user workspace (their profile decides what runs)
        if engine in ("all", "ats", "jobs") and self._engine_on("companies", True):
            results["ats"] = self._engine_all_slugs("ats")

        if (
            plan.get("leads_bridge")
            and engine in ("all", "leads")
            and self._engine_on("leads_bridge", True)
        ):
            self.log.info("Running leads bridge")
            # Empty YAML prompt → profile-based default in run_leads_discover
            cfg_prompt = str((self._engines.get("leads_bridge") or {}).get("prompt") or "").strip()
            prompt = cfg_prompt or None
            results["leads_discover"] = run_leads_discover(prompt=prompt, store=self.store)
        if engine in ("all", "leads") and self._engine_on("leads_bridge", True):
            results["leads_ingest"] = self._engine_all_slugs("leads")

        for key in ("clients", "founders", "recruiters", "agencies"):
            if engine in ("all", key) and self._engine_on(key, True):
                self.log.info("Running %s hunter", key)
                results[key] = self._engine_all_slugs(key)

        if engine in ("all", "enrichment", "enrich") and self._engine_on("enrichment", True):
            self.log.info("Running public contact-chain enrichment")
            results["enrichment"] = self._engine_all_slugs("enrichment")
        if engine == "ingest_only" and plan.get("leads_ingest"):
            results["leads_ingest"] = ingest_leads_store(self.store)
        return results

    def loop(self) -> None:
        self.store.ensure_workbook()
        ROOT.joinpath("logs").mkdir(parents=True, exist_ok=True)
        PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
        state = load_state()
        state["status"] = "running"
        state["pid"] = os.getpid()
        save_state(state)
        self.log.info("Agent started pid=%s (Excel store=%s)", os.getpid(), self.store.path)
        banner(f"AGENT LIVE pid={os.getpid()} workbook={self.store.path}")
        note("Watch live scrapes: Get-Content logs\\agent_activity.log -Wait")
        note("Also: logs\\agent.log | Dashboard → Logs")

        def _handle_sig(*_args):
            self.log.info("Shutdown signal received")
            self._stop.set()

        try:
            signal.signal(signal.SIGINT, _handle_sig)
            signal.signal(signal.SIGTERM, _handle_sig)
        except Exception:
            pass

        try:
            self.run_once("jobs")
            state = load_state()
            self._mark("jobs", state)
        except Exception as exc:  # noqa: BLE001
            self.log.exception("Initial jobs run failed: %s", exc)

        while not self._stop.is_set():
            ctrl = load_control().get("command", "run")
            if ctrl == "stop":
                self.log.info("Stop command received")
                break
            if ctrl == "pause":
                state = load_state()
                state["status"] = "paused"
                save_state(state)
                time.sleep(2)
                continue
            if ctrl == "run_now":
                set_control("run")
                try:
                    self.run_once("all")
                except Exception as exc:  # noqa: BLE001
                    self.log.exception("run_now failed: %s", exc)
                state = load_state()
                now = datetime.now().isoformat()
                state.setdefault("last_runs", {})
                for k in (
                    "jobs",
                    "ats",
                    "leads",
                    "clients",
                    "founders",
                    "recruiters",
                    "agencies",
                    "enrichment",
                ):
                    state["last_runs"][k] = now
                state["status"] = "running"
                save_state(state)
                continue

            state = load_state()
            state["status"] = "running"
            try:
                _profile, plan = self._load_plan()
            except Exception:  # noqa: BLE001
                plan = {"jobs": True, "jobs_volume": False, "ats": False, "leads_ingest": False,
                        "clients": False, "founders": False, "recruiters": False,
                        "agencies": False, "enrichment": True}
            jcfg = self._engines.get("jobs") or {}

            def _jobs_worker():
                # Host every ready nickname workspace (each uploaded CV/profile)
                per_ws = []
                for slug in self._ready_hunt_slugs():
                    try:
                        per_ws.append(self._run_jobs_for_slug(slug, jcfg))
                    except Exception as exc:  # noqa: BLE001
                        self.log.exception("loop jobs failed for %s: %s", slug, exc)
                        per_ws.append({"slug": slug, "ok": False, "error": str(exc)})
                return {
                    "ok": True,
                    "workspaces": [x.get("slug") for x in per_ws],
                    "jobs_by_workspace": per_ws,
                    "added": sum(int((x.get("jobs") or {}).get("added") or 0) for x in per_ws),
                    "kept": sum(int((x.get("jobs") or {}).get("kept") or 0) for x in per_ws),
                }

            ecfg = self._engines.get("enrichment") or {}

            def _enrich_worker():
                return run_contact_chain_enrichment(
                    self.store,
                    limit=int(ecfg.get("limit", 20)),
                )

            # Jobs: any ready workspace (multi-user). Other engines stay profile-gated.
            any_ready = bool(self._ready_hunt_slugs())
            workers: list[tuple[str, int, str, Any, bool]] = [
                ("jobs", self.intervals["jobs"], "jobs", _jobs_worker, any_ready),
                ("ats", self.intervals["ats"], "companies", lambda: self._engine_all_slugs("ats"), any_ready),
                ("leads", self.intervals["leads"], "leads_bridge", lambda: self._engine_all_slugs("leads"), any_ready),
                ("clients", self.intervals["clients"], "clients", lambda: self._engine_all_slugs("clients"), any_ready),
                ("founders", self.intervals["founders"], "founders", lambda: self._engine_all_slugs("founders"), any_ready),
                ("recruiters", self.intervals["recruiters"], "recruiters", lambda: self._engine_all_slugs("recruiters"), any_ready),
                ("agencies", self.intervals["agencies"], "agencies", lambda: self._engine_all_slugs("agencies"), any_ready),
                ("enrichment", self.intervals.get("enrichment", 3600), "enrichment", lambda: self._engine_all_slugs("enrichment"), any_ready),
            ]
            from agent.net_health import online

            if not online(cache_seconds=0):
                # Offline: run nothing, mark nothing, so every engine runs as
                # soon as the network is back.
                self.log.warning("Network down: engines wait for it to come back")
                note("network down: cycle skipped")
                save_state(state)
                self._stop.wait(60)
                continue
            for key, interval, eng_name, fn, allowed in workers:
                if not allowed:
                    continue
                if not self._engine_on(
                    eng_name,
                    eng_name
                    in (
                        "jobs",
                        "leads_bridge",
                        "companies",
                        "clients",
                        "founders",
                        "recruiters",
                        "agencies",
                        "enrichment",
                    ),
                ):
                    continue
                if self._due(key, interval, state):
                    try:
                        if key not in ("jobs", "clients"):
                            engine_start(key)
                        r = fn()
                        self.log.info("%s result: %s", key, r)
                        if isinstance(r, dict):
                            note(
                                f"{key} summary: added={r.get('added')} kept={r.get('kept')} "
                                f"fetched={r.get('fetched')} error={r.get('error') or '-'}"
                            )
                        if key not in ("jobs", "clients"):
                            engine_done(key)
                    except Exception as exc:  # noqa: BLE001
                        self.log.exception("%s worker failed: %s", key, exc)
                        note(f"{key} FAILED: {exc}")
                    self._mark(key, state)
            save_state(state)
            time.sleep(5)

        state = load_state()
        state["status"] = "stopped"
        save_state(state)
        if PID_PATH.exists():
            PID_PATH.unlink(missing_ok=True)
        self.log.info("Agent stopped")


def main() -> None:
    AgentRunner().loop()


if __name__ == "__main__":
    main()
