"""Official Reddit API access (OAuth, application-only) for reading public subreddits.

Reddit blocks anonymous ``www.reddit.com/....json`` reads (HTTP 403 "Blocked"), so the
Reddit source signs in with a free "script" app instead:

1. https://www.reddit.com/prefs/apps -> "create another app" -> type **script**
   (redirect URI can be http://localhost:8080).
2. Put the keys in Streamlit Secrets (Cloud) or ``.env`` (local) — never in code:
       REDDIT_CLIENT_ID = "..."       # the string under the app name
       REDDIT_CLIENT_SECRET = "..."
       REDDIT_USER_AGENT = "script:job-finder:v1.0 (by /u/<your reddit username>)"  # optional

Read-only: uses the client_credentials grant (no Reddit password, no posting).
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
API_BASE = "https://oauth.reddit.com"
DEFAULT_UA = "script:universal-job-finder:v1.0 (read-only client-post search)"

_lock = threading.Lock()
_token: dict[str, Any] = {"value": "", "expires": 0.0}


class RedditAuthError(RuntimeError):
    """Keys missing or rejected — no point calling every subreddit."""


def _dotenv() -> dict[str, str]:
    path = Path(__file__).resolve().parents[3] / ".env"
    out: dict[str, str] = {}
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
    val = (os.environ.get(name) or "").strip()
    if val:
        return val
    try:
        import streamlit as st

        val = str(st.secrets.get(name, "") or "").strip()
        if val:
            return val
    except Exception:  # noqa: BLE001 — no secrets file / not running in Streamlit
        pass
    return _dotenv().get(name, "").strip()


def credentials() -> tuple[str, str, str]:
    """(client_id, client_secret, user_agent); empty id/secret when not configured."""
    return (
        _setting("REDDIT_CLIENT_ID"),
        _setting("REDDIT_CLIENT_SECRET"),
        _setting("REDDIT_USER_AGENT") or DEFAULT_UA,
    )


def configured() -> bool:
    cid, secret, _ = credentials()
    return bool(cid and secret)


def _fetch_token(cid: str, secret: str, ua: str) -> tuple[str, float]:
    basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    req = urllib.request.Request(
        TOKEN_URL,
        data=urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
        headers={"Authorization": f"Basic {basic}", "User-Agent": ua},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RedditAuthError(f"Reddit rejected the API keys (HTTP {exc.code})") from exc
    tok = str(data.get("access_token") or "")
    if not tok:
        raise RedditAuthError(f"Reddit token error: {data.get('error') or 'no access_token'}")
    return tok, time.time() + float(data.get("expires_in") or 3600) - 60


def access_token(*, refresh: bool = False) -> str:
    cid, secret, ua = credentials()
    if not (cid and secret):
        raise RedditAuthError("REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET not set")
    with _lock:
        if refresh or not _token["value"] or time.time() >= _token["expires"]:
            _token["value"], _token["expires"] = _fetch_token(cid, secret, ua)
        return _token["value"]


def get(path: str, params: dict[str, Any] | None = None, *, timeout: float = 25.0) -> Any:
    """GET an oauth.reddit.com endpoint (e.g. ``/r/forhire/new``) and return JSON."""
    _, _, ua = credentials()
    url = f"{API_BASE}{path}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    for attempt in range(3):
        req = urllib.request.Request(
            url, headers={"Authorization": f"bearer {access_token(refresh=attempt > 0)}", "User-Agent": ua}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                remaining = resp.headers.get("x-ratelimit-remaining")
                data = json.loads(resp.read().decode("utf-8"))
            if remaining is not None and float(remaining) < 5:
                time.sleep(float(resp.headers.get("x-ratelimit-reset") or 10))
            return data
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and attempt == 0:
                continue  # token expired early — get a fresh one
            if exc.code == 429 and attempt < 2:
                time.sleep(float(exc.headers.get("retry-after") or 5 * (attempt + 1)))
                continue
            raise
    raise RuntimeError(f"Reddit API: gave up on {path}")
