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

from agent.activity_log import banner, engine_done, engine_start, note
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
    root = ROOT / "agent"
    if not root.is_dir():
        return newest
    for p in root.rglob("*.py"):
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            continue
    return newest


def start_agent_process(*, force_restart: bool = False) -> dict[str, Any]:
    """Spawn detached background worker.

    While ``continuous`` is armed (user Start, no Stop yet), never kill the
    process for stale code — only ``force_restart=True`` or Stop may end it.
    """
    ROOT.joinpath("logs").mkdir(parents=True, exist_ok=True)
    did_restart = False
    if is_agent_alive():
        state = load_state()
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


def arm_continuous_hunt(*, slug: str) -> None:
    """Mark hunt as continuous for this nickname until Stop."""
    from agent.profile.workspace import slugify

    set_control(
        "run_now",
        continuous=True,
        focus_slug=slugify(slug),
    )


def disarm_continuous_hunt() -> None:
    """User pressed Stop — do not respawn."""
    set_control("stop", continuous=False)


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

            focus = focus_hunt_slug()
            if focus:
                return [slugify(focus)]
            ready = list_ready_slugs()
            active = get_active_slug()
            # Default: active nickname only (not every workspace on disk)
            if active:
                return [active]
            return ready[:1] or ["default"]
        except Exception:  # noqa: BLE001
            return ["default"]

    def _run_jobs_for_slug(self, slug: str, jobs_cfg: dict[str, Any]) -> dict[str, Any]:
        """Hunt one workspace using its own profile + Excel workbook."""
        from agent.profile.loader import get_active_profile, store_for_active
        from agent.profile.match import plan_engines, profile_is_ready, record_matches_profile
        from agent.profile.normalize import prepare_profile_for_hunt
        from agent.profile.workspace import workspace_context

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
            )
            # Keep runner.store pointing at last hunted workbook for status helpers
            self.store = store
            return out

    def run_once(self, engine: str = "all") -> dict[str, Any]:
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

        if (
            plan.get("ats")
            and engine in ("all", "ats", "jobs")
            and self._engine_on("companies", True)
        ):
            self.log.info("Running ATS/careers deep crawl")
            results["ats"] = run_ats_deep_crawl(
                self.store,
                limit=int((self._engines.get("companies") or {}).get("limit", 25)),
                since=str((self._engines.get("companies") or {}).get("since", "7d")),
                harvest=bool((self._engines.get("companies") or {}).get("harvest", False)),
            )
        elif engine in ("all", "ats", "jobs"):
            results["ats"] = {"ok": True, "skipped": True, "reason": "non_software_profile"}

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
            if plan.get("leads_ingest"):
                results["leads_ingest"] = ingest_leads_store(self.store)
        elif engine in ("all", "leads"):
            results["leads"] = {"ok": True, "skipped": True, "reason": "non_software_profile"}

        if plan.get("clients") and engine in ("all", "clients") and self._engine_on("clients", True):
            self.log.info("Running client hunter")
            ccfg = self._engines.get("clients") or {}
            results["clients"] = run_client_discovery(
                self.store,
                limit=int(ccfg.get("limit", 50)),
                discover=bool(ccfg.get("discover", True)),
                prompt=str(ccfg.get("prompt") or "") or None,
            )
        elif engine in ("all", "clients"):
            results["clients"] = {"ok": True, "skipped": True, "reason": "non_software_profile"}

        if plan.get("founders") and engine in ("all", "founders") and self._engine_on("founders", True):
            results["founders"] = run_founder_discovery(self.store)
        elif engine in ("all", "founders"):
            results["founders"] = {"ok": True, "skipped": True, "reason": "non_software_profile"}

        if (
            plan.get("recruiters")
            and engine in ("all", "recruiters")
            and self._engine_on("recruiters", True)
        ):
            results["recruiters"] = run_recruiter_discovery(self.store)
        elif engine in ("all", "recruiters"):
            results["recruiters"] = {"ok": True, "skipped": True, "reason": "non_software_profile"}

        if plan.get("agencies") and engine in ("all", "agencies") and self._engine_on("agencies", True):
            results["agencies"] = run_agency_discovery(self.store)
        elif engine in ("all", "agencies"):
            results["agencies"] = {"ok": True, "skipped": True, "reason": "non_software_profile"}

        if (
            plan.get("enrichment")
            and engine in ("all", "enrichment", "enrich")
            and self._engine_on("enrichment", True)
        ):
            self.log.info("Running public contact-chain enrichment")
            ecfg = self._engines.get("enrichment") or {}
            results["enrichment"] = run_contact_chain_enrichment(
                self.store,
                limit=int(ecfg.get("limit", 20)),
            )
        if engine in ("all", "ingest_only") and plan.get("leads_ingest"):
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
                ("ats", self.intervals["ats"], "companies", lambda: run_ats_deep_crawl(self.store), bool(plan.get("ats"))),
                ("leads", self.intervals["leads"], "leads_bridge", lambda: ingest_leads_store(self.store), bool(plan.get("leads_ingest"))),
                ("clients", self.intervals["clients"], "clients", lambda: run_client_discovery(self.store, discover=False), bool(plan.get("clients"))),
                ("founders", self.intervals["founders"], "founders", lambda: run_founder_discovery(self.store), bool(plan.get("founders"))),
                ("recruiters", self.intervals["recruiters"], "recruiters", lambda: run_recruiter_discovery(self.store), bool(plan.get("recruiters"))),
                ("agencies", self.intervals["agencies"], "agencies", lambda: run_agency_discovery(self.store), bool(plan.get("agencies"))),
                ("enrichment", self.intervals.get("enrichment", 3600), "enrichment", _enrich_worker, bool(plan.get("enrichment"))),
            ]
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
