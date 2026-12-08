"""One shared "is this a real person/inbox email?" check.

Pages are full of addresses nobody reads: error-tracker DSNs
(``d1b12a8f…@errors.figma.com``, ``…@o123.ingest.sentry.io``), mail-provider
bounce addresses, image file names that look like emails (``logo@2x.png``),
placeholders and no-reply inboxes. Saving one as a contact wastes an outreach
and makes the row look warmer than it is.
"""

from __future__ import annotations

import re

_FAKE_LOCAL = {
    "example", "email", "name", "user", "test", "you", "someone", "firstname", "lastname",
    "yourname", "username", "your.name", "john.doe", "jane.doe", "noreply", "no-reply",
    "donotreply", "do-not-reply", "do_not_reply", "mailer-daemon", "postmaster", "bounce",
    "bounces", "unsubscribe", "privacy", "dpo", "gdpr", "legal", "abuse", "security",
    "webmaster", "hostmaster", "notifications", "notification", "alerts", "reasonableaccommodations",
    "accommodations", "accommodation", "accessibility", "eeo", "compliance",
}
_FAKE_DOMAINS = {
    "example.com", "example.org", "example.net", "email.com", "domain.com", "company.com",
    "yourcompany.com", "sentry.io", "wixpress.com", "sentry-next.wixpress.com", "googleapis.com",
    "schema.org", "placeholder.local", "sendgrid.net", "mailgun.org", "amazonses.com",
    "mcsv.net", "list-manage.com", "hubspotemail.net", "mandrillapp.com", "sparkpostmail.com",
    "bugsnag.com", "rollbar.com", "datadoghq.com", "logrocket.com", "intercom-mail.com",
}
# Subdomains used by tracking / error / bulk-mail infrastructure
_INFRA_SUB = re.compile(
    r"^(errors?|sentry|ingest|o\d+\.ingest|bounces?|bnc|mailer|em\d*|email\.(?:mg|mail)|"
    r"notifications?|tracking|track|click|links?|reply\.[a-z0-9]+|parse)\.",
    re.I,
)
_FILE_TLD = {"png", "jpg", "jpeg", "gif", "svg", "webp", "css", "js", "ico", "avif", "mp4", "pdf"}
_HASHY = re.compile(r"^[0-9a-f]{16,}$|[0-9a-f]{24,}|\d{9,}", re.I)


def junk_email_reason(email: str) -> str:
    """Why ``email`` is not a usable contact, or '' when it looks real."""
    e = (email or "").strip().strip(".").lower()
    if "@" not in e or len(e) > 254:
        return "malformed"
    local, _, domain = e.partition("@")
    if not local or "." not in domain:
        return "malformed"
    if domain.rsplit(".", 1)[-1] in _FILE_TLD or re.search(r"@\d+x\.", e):
        return "file_name"
    if local.split("+")[0] in _FAKE_LOCAL:
        return "role_or_placeholder_inbox"
    if domain in _FAKE_DOMAINS or any(domain.endswith("." + d) for d in _FAKE_DOMAINS):
        return "infrastructure_domain"
    if domain.endswith((".example", ".invalid", ".localhost", ".local")) or domain == "example":
        return "reserved_domain"
    if _INFRA_SUB.match(domain):
        return "tracking_or_error_subdomain"
    if _HASHY.search(local):
        return "machine_generated_local_part"
    return ""


def is_junk_email(email: str) -> bool:
    return bool(junk_email_reason(email))
