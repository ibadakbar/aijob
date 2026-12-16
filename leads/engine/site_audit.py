"""Quick website audit for client pitches (Shopify stores, small SaaS sites).

1. Google PageSpeed Insights API (mobile) when ``PAGESPEED_API_KEY`` is set — a free
   key from Google Cloud (no billing needed). The keyless quota is shared and usually
   used up, so without a key this step is skipped.
2. Always: an own quick check of the homepage — server response time, page size,
   script count, third-party app scripts, images without lazy-loading, and how many
   days the SSL certificate has left.

Numbers become a pitch line: "mobile score 31/100, LCP 6.2 s, 41 scripts".
Read-only GETs of public pages; nothing is submitted.
"""

from __future__ import annotations

import re
import socket
import ssl
import time
from datetime import datetime, timezone
from html import unescape
from typing import Any
from urllib.parse import urlparse

PSI_URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"
_FIRST_PARTY = ("shopify", "cdn.shopify", "shopifycdn", "myshopify")


def _key() -> str:
    try:
        from agent.discovery.jobs.google_dorks import _setting

        return _setting("PAGESPEED_API_KEY")
    except Exception:  # noqa: BLE001
        import os

        return (os.environ.get("PAGESPEED_API_KEY") or "").strip()


def pagespeed(url: str, *, key: str | None = None, timeout: int = 90) -> dict[str, Any] | None:
    """Mobile performance from PageSpeed Insights, or None (no key / quota / error)."""
    key = _key() if key is None else key
    if not key:
        return None
    import requests

    try:
        r = requests.get(
            PSI_URL,
            params={"url": url, "strategy": "mobile", "category": "performance", "key": key},
            timeout=timeout,
        )
        if r.status_code != 200:
            return None
        lh = r.json().get("lighthouseResult") or {}
    except Exception:  # noqa: BLE001
        return None
    audits = lh.get("audits") or {}
    score = ((lh.get("categories") or {}).get("performance") or {}).get("score")

    def _num(name: str) -> float | None:
        v = (audits.get(name) or {}).get("numericValue")
        return round(float(v) / 1000, 1) if isinstance(v, (int, float)) else None

    return {
        "score": int(round(score * 100)) if isinstance(score, (int, float)) else None,
        "lcp_s": _num("largest-contentful-paint"),
        "tbt_s": _num("total-blocking-time"),
        "speed_index_s": _num("speed-index"),
    }


def ssl_days_left(host: str, timeout: float = 8.0) -> int | None:
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, 443), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                not_after = tls.getpeercert().get("notAfter")
        exp = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
        return (exp - datetime.now(timezone.utc)).days
    except ssl.SSLCertVerificationError:
        return -1  # invalid / expired certificate
    except Exception:  # noqa: BLE001
        return None


def analyse_html(page: str, host: str) -> dict[str, Any]:
    scripts = re.findall(r"(?is)<script\b[^>]*>", page)
    srcs = re.findall(r'(?is)<script\b[^>]*\bsrc=["\']([^"\']+)', page)
    third = set()
    for s in srcs:
        h = (urlparse(s if s.startswith("http") else "https:" + s if s.startswith("//") else "").hostname or "").lower()
        if h and host not in h and not any(fp in h for fp in _FIRST_PARTY):
            third.add(h.removeprefix("www."))
    imgs = re.findall(r"(?is)<img\b[^>]*>", page)
    no_lazy = [i for i in imgs if "lazy" not in i.lower()]
    name = re.search(r'(?is)<meta[^>]+property=["\']og:site_name["\'][^>]+content=["\']([^"\']+)', page)
    return {
        "is_shopify": bool(re.search(r"cdn\.shopify\.com|Shopify\.shop\b|/cdn/shop/", page)),
        "site_name": unescape(name.group(1)).strip()[:80] if name else "",
        "html_kb": round(len(page.encode("utf-8", "ignore")) / 1024),
        "scripts": len(scripts),
        "third_party_hosts": sorted(third)[:12],
        "images": len(imgs),
        "images_not_lazy": len(no_lazy),
    }


def quick_audit(url: str, *, timeout: int = 25) -> dict[str, Any]:
    import requests

    host = (urlparse(url).hostname or "").lower()
    out: dict[str, Any] = {"url": url, "ok": False}
    try:
        t0 = time.time()
        r = requests.get(url, headers={"User-Agent": _UA}, timeout=timeout, stream=True)
        first = time.time() - t0
        body = r.raw.read(1_500_000, decode_content=True).decode(r.encoding or "utf-8", "replace")
        out.update({"ok": r.status_code < 400, "status": r.status_code, "response_s": round(first, 2)})
        out.update(analyse_html(body, host.removeprefix("www.")))
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)[:160]
    if host:
        out["ssl_days_left"] = ssl_days_left(host)
    return out


def issues(audit: dict[str, Any], psi: dict[str, Any] | None = None) -> list[str]:
    """Concrete, pitchable problems (empty when the site looks fine)."""
    found = []
    if psi and psi.get("score") is not None and psi["score"] < 50:
        found.append(f"mobile PageSpeed score {psi['score']}/100")
    if psi and (psi.get("lcp_s") or 0) > 4:
        found.append(f"main content appears after {psi['lcp_s']} s on mobile (LCP)")
    if (audit.get("html_kb") or 0) > 500:
        found.append(f"homepage HTML is {audit['html_kb']} KB")
    if (audit.get("scripts") or 0) > 40:
        found.append(f"{audit['scripts']} scripts on the homepage")
    if len(audit.get("third_party_hosts") or []) >= 8:
        found.append(f"{len(audit['third_party_hosts'])} third-party app/script hosts")
    if (audit.get("images_not_lazy") or 0) > 15:
        found.append(f"{audit['images_not_lazy']} images load without lazy-loading")
    days = audit.get("ssl_days_left")
    if days is not None and days < 0:
        found.append("SSL certificate is invalid or expired")
    elif days is not None and days < 14:
        found.append(f"SSL certificate expires in {days} days")
    if audit.get("status") and audit["status"] >= 400:
        found.append(f"homepage returns HTTP {audit['status']}")
    if (audit.get("response_s") or 0) > 1.5:  # last: partly our own distance from the server
        found.append(f"server responds in {audit['response_s']} s")
    return found


def audit_site(url: str) -> dict[str, Any]:
    psi = pagespeed(url)
    quick = quick_audit(url)
    probs = issues(quick, psi)
    return {"pagespeed": psi, "quick": quick, "issues": probs, "slow": bool(probs)}


def pitch_line(result: dict[str, Any]) -> str:
    probs = result.get("issues") or []
    if not probs:
        return ""
    return "Quick audit: " + "; ".join(probs[:4]) + "."
