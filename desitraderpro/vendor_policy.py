"""Presentation-only vendor policy. No requests, account state or market-data access."""

import ipaddress
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Website:
    key: str
    name: str
    home: str
    domain: str
    authentication_hosts: tuple[str, ...] = ()


WEBSITES = {
    "heatcharting": Website(
        "heatcharting", "HeatCharting", "https://heatcharting.com/chart", "heatcharting.com",
        ("accounts.google.com",),
    ),
    "tradfye": Website("tradfye", "Tradfye", "https://tradfye.com/", "tradfye.com"),
}
DASHBOARD_ORIGIN = "http://127.0.0.1:8765"


def is_dashboard_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme == "http" and parsed.hostname == "127.0.0.1"
            and parsed.port == 8765 and not parsed.username and not parsed.password
        )
    except ValueError:
        return False


def public_https_host(value: str) -> str | None:
    """Validate navigation, not subresources. Never relax Chromium network security."""
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or parsed.username or parsed.password:
            return None
        if parsed.port not in (None, 443) or not host or "\\" in parsed.netloc:
            return None
        try:
            ipaddress.ip_address(host)
            return None  # No direct IP navigation, public or private.
        except ValueError:
            pass
        if "." not in host or host.endswith((".localhost", ".local", ".internal", ".test")):
            return None
        if host.rsplit(".", 1)[-1].isdigit():
            return None  # Chromium also recognizes noncanonical dotted IPv4 forms.
        return host.encode("idna").decode("ascii")
    except (ValueError, UnicodeError):
        return None


def vendor_host(website: Website, host: str) -> bool:
    return host == website.domain or host.endswith("." + website.domain)


def navigation_kind(website: Website, value: str) -> str:
    host = public_https_host(value)
    if not host:
        return "blocked"
    if vendor_host(website, host):
        return "vendor"
    if host in website.authentication_hosts:
        return "authentication"
    if any(vendor_host(other, host) for other in WEBSITES.values() if other != website):
        return "blocked"
    return "external"
