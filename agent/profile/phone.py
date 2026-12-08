"""Mobile number = the user's workspace id (profile, CV and listings are saved under it)."""

from __future__ import annotations

import re

PREFIX = "m-"
_DIGITS = re.compile(r"\d+")


def normalize_phone(raw: str) -> tuple[str, str]:
    """Return (digits with country code, error). '+92 300-1234567' -> ('923001234567', '')."""
    s = (raw or "").strip()
    if not s:
        return "", "Enter your mobile number."
    if re.search(r"[A-Za-z]", s):
        return "", "Use digits only, e.g. +92 300 1234567."
    plus = s.startswith("+")
    digits = "".join(_DIGITS.findall(s))
    if not plus and digits.startswith("00"):
        digits = digits[2:]  # 0092... -> 92...
    elif not plus and digits.startswith("0"):
        return "", "Add your country code, e.g. +92 300 1234567 instead of 0300 1234567."
    if not 8 <= len(digits) <= 15:
        return "", "That number looks too short or too long. Include the country code."
    return digits, ""


def phone_slug(digits: str) -> str:
    return f"{PREFIX}{digits}"


def is_phone_slug(slug: str | None) -> bool:
    s = str(slug or "")
    return s.startswith(PREFIX) and s[len(PREFIX):].isdigit()


def display_phone(slug_or_digits: str) -> str:
    s = str(slug_or_digits or "")
    if s.startswith(PREFIX):
        s = s[len(PREFIX):]
    return f"+{s}" if s else ""
