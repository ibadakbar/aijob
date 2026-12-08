"""Keep each user's workspace in Supabase Storage so nothing is lost on a restart.

Streamlit Cloud wipes local files when the app sleeps, reboots or redeploys. Every
workspace folder (``data/workspaces/<slug>/``: profile JSON, listings workbook,
uploaded CV / documents) is mirrored to a private Supabase Storage bucket under
``ws/<slug>/``. The app keeps working on the local files; this module

- pushes changed files after each save (debounced, in a background thread), and
- restores a workspace's files when they are missing locally (fresh server).

Config (Streamlit secrets or environment / .env):
    SUPABASE_URL          https://<project>.supabase.co
    SUPABASE_SECRET_KEY   sb_secret_... (server-side key; never commit it)
    SUPABASE_BUCKET       optional, default "ujfa-workspaces"

With no config every function is a no-op, so local runs work exactly as before.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

log = logging.getLogger("opportunity_agent")

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BUCKET = "ujfa-workspaces"
REMOTE_ROOT = "ws"
MANIFEST = "tmp/.cloud_manifest.json"
MAX_FILE_BYTES = 45 * 1024 * 1024
_SKIP_DIRS = {"tmp", "backups", "__pycache__"}
_SKIP_SUFFIXES = (".lock", ".tmp", ".xlsx.tmp")

_lock = threading.Lock()
_timers: dict[str, threading.Timer] = {}
_restored: set[str] = set()
_bucket_ready = False
_auth_mode: str | None = None  # "apikey" or "bearer", learned on first call


# ---------------------------------------------------------------- config
def _dotenv() -> dict[str, str]:
    path = ROOT / ".env"
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def _setting(name: str) -> str:
    val = os.environ.get(name, "")
    if not val:
        try:
            import streamlit as st

            val = str(st.secrets.get(name, "") or "")
        except Exception:  # noqa: BLE001 — no secrets file / not in Streamlit
            val = ""
    if not val:
        val = _dotenv().get(name, "")
    return val.strip()


def config() -> dict[str, str]:
    return {
        "url": _setting("SUPABASE_URL").rstrip("/"),
        "key": _setting("SUPABASE_SECRET_KEY") or _setting("SUPABASE_SERVICE_ROLE_KEY"),
        "bucket": _setting("SUPABASE_BUCKET") or DEFAULT_BUCKET,
    }


def enabled() -> bool:
    if "pytest" in sys.modules and not os.environ.get("UJFA_SYNC_IN_TESTS"):
        return False
    c = config()
    return bool(c["url"].startswith("https://") and c["key"])


# ---------------------------------------------------------------- http
def _headers(mode: str, key: str) -> dict[str, str]:
    h = {"apikey": key}
    if mode == "bearer":
        h["Authorization"] = f"Bearer {key}"
    return h


def _request(method: str, path: str, **kw: Any):
    """Call the Storage API; learns which auth header style the key needs."""
    import httpx

    global _auth_mode
    c = config()
    url = f"{c['url']}/storage/v1/{path.lstrip('/')}"
    extra = kw.pop("headers", {}) or {}
    modes = [_auth_mode] if _auth_mode else ["apikey", "bearer"]
    resp = None
    for i, mode in enumerate(modes):
        resp = httpx.request(method, url, headers={**_headers(mode, c["key"]), **extra}, timeout=60, **kw)
        denied = resp.status_code in (401, 403)
        if denied and i < len(modes) - 1:
            continue  # try the other header style
        if not denied:
            _auth_mode = mode
        return resp
    return resp


def _obj_path(slug: str, rel: str) -> str:
    return f"{REMOTE_ROOT}/{slug}/{rel}".replace("\\", "/")


def ensure_bucket() -> bool:
    """Create the private bucket once (the secret key is allowed to)."""
    global _bucket_ready
    if _bucket_ready:
        return True
    b = config()["bucket"]
    r = _request("GET", f"bucket/{b}")
    if r is not None and r.status_code == 200:
        _bucket_ready = True
        return True
    r = _request("POST", "bucket", json={"id": b, "name": b, "public": False})
    if r is not None and (r.status_code in (200, 201) or "already exists" in r.text.lower()):
        _bucket_ready = True
        return True
    log.warning("supabase bucket setup failed: %s %s", getattr(r, "status_code", "?"), getattr(r, "text", "")[:200])
    return False


# ---------------------------------------------------------------- local files
def _workspace(slug: str) -> Path:
    from agent.profile.workspace import WORKSPACES

    return WORKSPACES / slug


def _local_files(slug: str) -> dict[str, Path]:
    base = _workspace(slug)
    out: dict[str, Path] = {}
    if not base.is_dir():
        return out
    for p in base.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(base).as_posix()
        parts = rel.split("/")
        if parts[0] in _SKIP_DIRS or any(x in _SKIP_DIRS for x in parts[:-1]):
            continue
        if p.name.endswith(_SKIP_SUFFIXES) or "_write_fail_" in p.name or ".OLD-" in p.name:
            continue
        try:
            if p.stat().st_size > MAX_FILE_BYTES:
                continue
        except OSError:
            continue
        out[rel] = p
    return out


def _sha1(p: Path) -> str:
    h = hashlib.sha1()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_manifest(slug: str) -> dict[str, str]:
    p = _workspace(slug) / MANIFEST
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_manifest(slug: str, manifest: dict[str, str]) -> None:
    p = _workspace(slug) / MANIFEST
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(manifest, indent=0), encoding="utf-8")


# ---------------------------------------------------------------- push / pull
def push_workspace(slug: str) -> dict[str, Any]:
    """Upload changed files of one workspace; delete remote copies of removed files."""
    if not enabled() or not slug:
        return {"ok": False, "skipped": "disabled"}
    if not ensure_bucket():
        return {"ok": False, "error": "bucket"}
    b = config()["bucket"]
    manifest = _load_manifest(slug)
    files = _local_files(slug)
    uploaded, failed = 0, []
    for rel, p in files.items():
        try:
            digest = _sha1(p)
        except OSError:
            continue
        if manifest.get(rel) == digest:
            continue
        r = _request(
            "POST",
            f"object/{b}/{quote(_obj_path(slug, rel))}",
            content=p.read_bytes(),
            headers={"x-upsert": "true", "content-type": "application/octet-stream"},
        )
        if r is not None and r.status_code in (200, 201):
            manifest[rel] = digest
            uploaded += 1
        else:
            failed.append(f"{rel}: {getattr(r, 'status_code', '?')}")
    gone = [rel for rel in list(manifest) if rel not in files]
    if gone:
        r = _request("DELETE", f"object/{b}", json={"prefixes": [_obj_path(slug, g) for g in gone]})
        if r is not None and r.status_code in (200, 204):
            for g in gone:
                manifest.pop(g, None)
    _save_manifest(slug, manifest)
    if failed:
        log.warning("supabase push %s: %s failed (%s)", slug, len(failed), "; ".join(failed[:3]))
    return {"ok": not failed, "uploaded": uploaded, "deleted": len(gone), "failed": failed}


def _list_remote(prefix: str) -> list[str]:
    """All object paths under prefix (recursive)."""
    b = config()["bucket"]
    out: list[str] = []
    stack = [prefix.rstrip("/")]
    while stack:
        cur = stack.pop()
        offset = 0
        while True:
            r = _request(
                "POST",
                f"object/list/{b}",
                json={"prefix": cur + "/", "limit": 1000, "offset": offset,
                      "sortBy": {"column": "name", "order": "asc"}},
            )
            if r is None or r.status_code != 200:
                return out
            items = r.json() or []
            for it in items:
                name = it.get("name") or ""
                if not name:
                    continue
                if it.get("id") is None:  # a folder
                    stack.append(f"{cur}/{name}")
                else:
                    out.append(f"{cur}/{name}")
            if len(items) < 1000:
                break
            offset += 1000
    return out


def remote_has(slug: str) -> bool:
    if not enabled():
        return False
    return bool(_list_remote(f"{REMOTE_ROOT}/{slug}"))


def pull_workspace(slug: str, *, overwrite: bool = False, overwrite_rel: set[str] | None = None) -> dict[str, Any]:
    """Download the workspace's files. Existing local files are kept unless overwrite."""
    if not enabled() or not slug:
        return {"ok": False, "skipped": "disabled"}
    if not ensure_bucket():
        return {"ok": False, "error": "bucket"}
    b = config()["bucket"]
    base = _workspace(slug)
    prefix = f"{REMOTE_ROOT}/{slug}/"
    manifest = _load_manifest(slug)
    got, kept = 0, 0
    for obj in _list_remote(f"{REMOTE_ROOT}/{slug}"):
        rel = obj[len(prefix):]
        if not rel or ".." in rel.split("/"):
            continue
        dest = base / rel
        if dest.exists() and not overwrite and rel not in (overwrite_rel or set()):
            kept += 1
            continue
        r = _request("GET", f"object/{b}/{quote(obj)}")
        if r is None or r.status_code != 200:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(r.content)
        manifest[rel] = hashlib.sha1(r.content).hexdigest()
        got += 1
    if got:
        _save_manifest(slug, manifest)
        try:
            from agent.profile import loader

            loader._CACHE.pop(slug, None)  # noqa: SLF001 — drop stale cached profile
            loader._CACHE_MTIME.pop(slug, None)  # noqa: SLF001
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "downloaded": got, "kept_local": kept}


def _local_profile_empty(slug: str) -> bool:
    p = _workspace(slug) / "user_profile.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True
    return not any(str(data.get(k) or "").strip() for k in ("name", "looking_for", "email")) and not data.get("target_titles")


def ensure_restored(slug: str) -> dict[str, Any]:
    """Once per server process: bring back this workspace's files if they are missing."""
    if not enabled() or not slug or slug in _restored:
        return {"ok": True, "skipped": True}
    _restored.add(slug)
    try:
        over = {"user_profile.json"} if _local_profile_empty(slug) else set()
        return pull_workspace(slug, overwrite_rel=over)
    except Exception as exc:  # noqa: BLE001
        log.warning("supabase restore %s failed: %s", slug, exc)
        return {"ok": False, "error": str(exc)}


# ---------------------------------------------------------------- triggers
def push_now(slug: str) -> dict[str, Any]:
    with _lock:
        t = _timers.pop(slug, None)
    if t:
        t.cancel()
    try:
        return push_workspace(slug)
    except Exception as exc:  # noqa: BLE001
        log.warning("supabase push %s failed: %s", slug, exc)
        return {"ok": False, "error": str(exc)}


def schedule_push(slug: str, delay: float = 10.0) -> None:
    """Debounced push: many saves in a row become one upload."""
    if not slug or not enabled():
        return
    with _lock:
        old = _timers.get(slug)
        if old:
            old.cancel()
        t = threading.Timer(delay, push_now, args=(slug,))
        t.daemon = True
        _timers[slug] = t
        t.start()


def slug_for_path(path: Path | str) -> str:
    """Workspace slug when the path is inside data/workspaces/<slug>/, else ''."""
    try:
        from agent.profile.workspace import WORKSPACES

        rel = Path(path).resolve().relative_to(WORKSPACES.resolve())
        return rel.parts[0] if rel.parts else ""
    except (ValueError, OSError):
        return ""


def notify_saved(path: Path | str) -> None:
    """Called after any workspace file is written."""
    slug = slug_for_path(path)
    if slug:
        schedule_push(slug)


def status() -> dict[str, Any]:
    c = config()
    return {
        "enabled": enabled(),
        "url": c["url"],
        "bucket": c["bucket"],
        "key_set": bool(c["key"]),
        "pending": sorted(_timers),
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
