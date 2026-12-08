"""Scam heuristics + posting-only email deobfuscation (from remote-job-hunter patterns).

Never invents contacts — only extracts what the listing text already publishes.
"""

from __future__ import annotations

import re

from .email_quality import is_junk_email
from typing import Iterable

SCAM_RULES: list[tuple[str, str]] = [
    (
        "pay_to_work",
        r"(registration|training|onboarding|starter|application|processing)\s+(fee|kit|cost)|"
        r"pay\s+(for|a)\s+(training|kit|equipment|fee|registration)|"
        r"purchase\s+(equipment|software|a laptop)|refundable deposit",
    ),
    (
        "crypto_or_check",
        r"(paid|pay|payment|salary|compensation)\s+(is\s+)?(in|via|with|through)\s+"
        r"(crypto|bitcoin|btc|usdt|ethereum|gift cards?)|"
        r"cashier'?s check|check deposit|mobile deposit|payment by check|send you a check",
    ),
    (
        "money_mule",
        r"\b(reship|reshipping|package forwarding|receive packages|"
        r"money transfer agent|payment processing agent|process payments for)\b",
    ),
    (
        "too_good_to_be_true",
        r"(no experience|no skills|anyone can|easy money|work \d+ (min|minutes|hours) a day)"
        r".{0,120}\$\s?\d{2,}|"
        r"\$\s?\d{2,}.{0,120}(no experience|no skills|anyone can|easy money)",
    ),
]

_EMAIL_RE = re.compile(
    r"(?<![\w.+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})"
)
_NOT_TLD = frozenset({"png", "jpg", "jpeg", "gif", "svg", "webp"})
_NOISE_EMAIL = re.compile(
    r"@(indeed|linkedin|example|sentry|wixpress|glassdoor)\.|"
    r"^(privacy|dpo|gdpr|legal|accommodations?|accessibility|noreply|no-reply|"
    r"donotreply|abuse|security)@",
    re.I,
)
_FREE_MAIL = frozenset(
    {
        "gmail.com",
        "yahoo.com",
        "hotmail.com",
        "outlook.com",
        "live.com",
        "aol.com",
        "icloud.com",
        "mail.com",
        "protonmail.com",
        "gmx.com",
    }
)
_OFF_PLATFORM = re.compile(r"\b(telegram|whatsapp|signal|wickr|kik)\b", re.I)
_CORP_CLAIM = re.compile(
    r"\b(inc|llc|ltd|corp|corporation|fortune|leading|global company|enterprise)\b",
    re.I,
)


def deobfuscate_text(text: str) -> str:
    """Turn jobs [at] company [dot] com into jobs@company.com."""
    t = text or ""
    t = re.sub(r"\s*[\[({<]\s*at\s*[\])}>]\s*", "@", t, flags=re.I)
    t = re.sub(r"\s*[\[({<]\s*dot\s*[\])}>]\s*", ".", t, flags=re.I)
    t = re.sub(
        r"\b([\w.+-]+)\s+(?:at|AT)\s+([\w-]+)\s+(?:dot|DOT)\s+([a-z]{2,})\b",
        r"\1@\2.\3",
        t,
    )
    return t


def extract_published_emails(*blobs: str) -> list[str]:
    """Emails published in listing text only — no guessing."""
    found: list[str] = []
    for blob in blobs:
        for e in _EMAIL_RE.findall(deobfuscate_text(blob or "")):
            e = e.strip(".").lower()
            if e.rsplit(".", 1)[-1] in _NOT_TLD:
                continue
            if e in found or _NOISE_EMAIL.search(e) or is_junk_email(e):
                continue
            found.append(e)
    return found


def scam_flags(
    *,
    title: str = "",
    description: str = "",
    emails: Iterable[str] | None = None,
    has_apply_path: bool = False,
) -> list[str]:
    """Return scam flag names. Drop when len >= 2; warn when len == 1."""
    text = f"{title}\n{description}".lower()
    flags = [name for name, rx in SCAM_RULES if re.search(rx, text, re.I | re.S)]
    if _OFF_PLATFORM.search(text) and not has_apply_path and not list(emails or []):
        flags.append("off_platform_contact_only")
    mail_list = [e.lower() for e in (emails or []) if e]
    if (
        mail_list
        and all(e.split("@")[-1] in _FREE_MAIL for e in mail_list)
        and _CORP_CLAIM.search(text)
    ):
        flags.append("free_email_for_company")
    # de-dupe preserve order
    out: list[str] = []
    seen: set[str] = set()
    for f in flags:
        if f not in seen:
            seen.add(f)
            out.append(f)
    return out


def should_drop_scam(flags: list[str]) -> bool:
    return len(flags) >= 2
