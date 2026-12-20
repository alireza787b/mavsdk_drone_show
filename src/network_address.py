"""Canonical host-only addresses shared by desired data and approved routing."""
from ipaddress import ip_address
import re
import unicodedata


_DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")


def host_address(value: str) -> str:
    """An address only: no URL, port, credentials, scoped IPv6 or whitespace."""
    if (type(value) is not str or not value or value != value.strip()
            or any(char.isspace() or unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value)):
        raise ValueError("Expected an IP address or DNS hostname")
    if "%" in value:
        raise ValueError("Scoped IPv6 addresses are not supported hostnames")
    try:
        return str(ip_address(value))
    except ValueError:
        pass
    if re.fullmatch(r"[0-9.]+", value):
        raise ValueError("Invalid IP address")
    hostname = value[:-1] if value.endswith(".") else value
    if (len(hostname) > 253 or not hostname
            or any(not _DNS_LABEL.fullmatch(part) for part in hostname.split("."))):
        raise ValueError("Expected an IP address or conservative DNS hostname")
    return hostname.lower()


def address_conflict_owner(address, entries, *, exclude_hw_id=None):
    """Return the other enrolled owner of this route. Works on host names and IP literals."""
    proposed = host_address(address)
    for entry in entries:
        owner = entry.get("hw_id")
        if owner is None or (exclude_hw_id is not None and str(owner) == str(exclude_hw_id)):
            continue
        for field in ("ip", "backup_ip"):
            try:
                existing = host_address(entry.get(field))
            except ValueError:
                # Older fleets can contain placeholder or empty addresses.
                continue
            if existing == proposed:
                return str(owner)
    return None
