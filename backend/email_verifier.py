"""Optional email-domain verification — MX existence check only.

Ported concept from ``Useful OS Projects/MailFinder-main/mail_validator.py``,
stripped of everything unsafe/unusable there: NO SMTP ``RCPT`` probing (Gmail
accepts-then-bounces and probing gets IPs blacklisted), NO hardcoded Tor proxy,
NO borrowed third-party API keys. What remains is the one cheap, safe, free
signal: does the address's domain actually publish MX records?

This is a *domain* check, not a mailbox check — a valid MX means the domain can
receive mail, not that the specific local-part exists. It is opt-in (it adds DNS
latency) and best-effort: a DNS failure yields ``mx_valid: None`` (unknown),
never a hard rejection, so a transient resolver hiccup doesn't discard a good
address. Uses ``dnspython`` (``dns.resolver``).
"""
from __future__ import annotations

from typing import Any

import dns.resolver

_TIMEOUT = 5.0


def verify_mx(email: str) -> dict[str, Any]:
    """Check whether the email's domain publishes MX records.

    Returns ``{email, domain, mx_valid, mx_hosts, error}``. ``mx_valid`` is
    True/False when determined, or None when the lookup failed (unknown).
    """
    email = (email or "").strip().lower()
    domain = email.partition("@")[2]
    result: dict[str, Any] = {"email": email, "domain": domain, "mx_valid": None, "mx_hosts": []}
    if not domain or "." not in domain:
        result["error"] = "invalid domain"
        result["mx_valid"] = False
        return result
    try:
        resolver = dns.resolver.Resolver()
        resolver.timeout = _TIMEOUT
        resolver.lifetime = _TIMEOUT
        answers = resolver.resolve(domain, "MX")
        hosts = sorted(
            (str(r.exchange).rstrip(".") for r in answers),
            key=lambda h: h.lower(),
        )
        result["mx_hosts"] = hosts
        # A single null MX (RFC 7505, "." preference 0) means the domain accepts no mail.
        result["mx_valid"] = bool(hosts) and hosts != [""]
    except dns.resolver.NXDOMAIN:
        result["mx_valid"] = False
        result["error"] = "domain does not exist"
    except dns.resolver.NoAnswer:
        result["mx_valid"] = False
        result["error"] = "no MX records"
    except dns.resolver.NoNameservers:
        result["mx_valid"] = False
        result["error"] = "no nameservers"
    except Exception as exc:  # noqa: BLE001 — timeout/network → unknown, not rejected
        result["error"] = str(exc)
    return result


def verify_emails(emails: list[str]) -> dict[str, dict[str, Any]]:
    """Batch MX verification keyed by address (deduped)."""
    out: dict[str, dict[str, Any]] = {}
    for e in emails:
        key = (e or "").strip().lower()
        if key and key not in out:
            out[key] = verify_mx(key)
    return out