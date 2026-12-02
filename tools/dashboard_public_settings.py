"""Public dashboard settings read as dotenv data, never shell commands."""

import ipaddress
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit


URL = "REACT_APP_MDS_SERVER_URL"
GCS = "REACT_APP_GCS_PORT"
DRONE = "REACT_APP_DRONE_PORT"
PROVIDER = "REACT_APP_MAP_PROVIDER"
TOKEN = "REACT_APP_MAPBOX_ACCESS_TOKEN"
_ALIASES = {URL: ("REACT_APP_SERVER_URL",), TOKEN: ("REACT_APP_MAPBOX_TOKEN", "REACT_APP_MAP_TOKEN")}
_PUBLIC = (URL, GCS, DRONE, PROVIDER, TOKEN)
_RECOGNIZED = {*_PUBLIC, *(alias for aliases in _ALIASES.values() for alias in aliases)}
_KEY = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)")
_LIMIT = 256 * 1024


def _port(value, field):
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
        raise ValueError(f"{field} must be a port between 1 and 65535")
    return str(int(value))


def _assignments(path: Path) -> dict[str, str]:
    path = Path(path)
    if not path.is_absolute():
        raise ValueError("The dashboard settings path must be absolute")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("The dashboard settings must be a regular file")
        raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError("Dashboard settings file exceeds the size limit")
    settings = {}
    for number, line in enumerate(raw.decode("utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = _KEY.fullmatch(line)
        if not match:
            raise ValueError(f"Invalid dashboard settings syntax on line {number}")
        key, value = match.groups()
        if value.startswith(("'", '"', "`")):
            quote = value[0]
            match = re.fullmatch(re.escape(quote) + r"(.*?)" + re.escape(quote) + r"\s*(?:#.*)?", value)
            if not match:
                raise ValueError(f"Invalid quoted dashboard setting on line {number}")
            value = match.group(1)
        else:
            value = value.split("#", 1)[0].strip()
        if key in _RECOGNIZED:
            settings[key] = value
    return settings


def read_public_settings(path: Path) -> dict[str, str]:
    return _canonical_settings(_assignments(path), legacy=False)


def read_legacy_public_settings(paths) -> dict[str, str]:
    """Read CRA dotenv layers from lowest to highest precedence before resolving aliases."""
    settings = {}
    for path in paths:
        settings.update(_assignments(path))
    return _canonical_settings(settings, legacy=True)


def _canonical_settings(settings, *, legacy):
    public = {}
    for key in _PUBLIC:
        for spelling in (key, *_ALIASES.get(key, ())):
            if spelling in settings:
                public[key] = settings[spelling].strip()
                if key != TOKEN or not legacy or public[key]:
                    break
    for key in (GCS, DRONE):
        if public.get(key):
            public[key] = _port(public[key], key)
    if public.get(URL):
        try:
            url = urlsplit(public[URL])
            valid = (url.scheme in ("https", "http") and url.hostname and url.username is None and url.password is None
                     and url.path in ("", "/") and not url.query and not url.fragment
                     and not re.search(r"[\\\s\x00-\x1f\x7f]", public[URL]))
            valid = valid and url.port != 0
            if valid and ":" in url.hostname:
                ipaddress.IPv6Address(url.hostname)
            elif valid:
                valid = re.fullmatch(r"[a-zA-Z0-9._-]+", url.hostname.encode("idna").decode("ascii"))
        except (ValueError, UnicodeError):
            valid = False
        if not valid:
            raise ValueError(f"{URL} must be an HTTP(S) origin without credentials")
    if PROVIDER in public:
        public[PROVIDER] = public[PROVIDER].lower()
        if public[PROVIDER] not in ("", "auto", "leaflet", "mapbox"):
            raise ValueError(f"{PROVIDER} must be auto, leaflet or mapbox")
    if public.get(TOKEN) == "your_mapbox_token_here":
        public[TOKEN] = ""
    if public.get(TOKEN) and not re.fullmatch(r"pk\.[A-Za-z0-9._-]+", public[TOKEN]):
        raise ValueError(f"{TOKEN} requires a public Mapbox token (pk.)")
    return public


def runtime_script(path, environ):
    public = read_public_settings(path)
    for key, fallback in ((GCS, ("MDS_GCS_API_PORT", "MDS_DEFAULT_GCS_API_PORT", "5030")),
                          (DRONE, ("MDS_DRONE_API_PORT", "MDS_DEFAULT_DRONE_API_PORT", "7070"))):
        if not public.get(key):
            active, default, stock = fallback
            override = urlsplit(public[URL]).port if key == GCS and public.get(URL) else None
            public[key] = _port(str(override or environ.get(active) or environ.get(default) or stock), key)
    for key in (URL, TOKEN, PROVIDER):
        public.setdefault(key, "")
    encoded = json.dumps(public, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")
    return f"window.__MDS_DASHBOARD_CONFIG__={encoded};\n".encode("ascii")
