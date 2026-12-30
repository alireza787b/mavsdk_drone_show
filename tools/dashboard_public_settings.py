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
LAYER = "REACT_APP_MAP_DEFAULT_LAYER"
STYLE = "REACT_APP_MAPBOX_DEFAULT_STYLE"
MAPTILER_KEY = "REACT_APP_MAPTILER_KEY"
MAPTILER_STYLE = "REACT_APP_MAPTILER_DEFAULT_STYLE"
MAP_PROVIDERS = ("auto", "leaflet", "mapbox", "maptiler")
MAP_LAYERS = ("esriSatellite", "osm", "openTopoMap", "googleSatellite")
MAP_STYLES = ("satellite-streets-v12", "streets-v12", "outdoors-v12", "light-v11", "dark-v11")
MAPTILER_STYLES = ("hybrid", "streets-v2", "outdoor-v2")
MAP_KEYS = (PROVIDER, TOKEN, LAYER, STYLE, MAPTILER_KEY, MAPTILER_STYLE)
PUBLIC_MAPBOX_TOKEN = re.compile(r"pk\.[A-Za-z0-9._-]{1,2045}")
# MapTiler service tokens contain an underscore between the key and private part.
PUBLIC_MAPTILER_KEY = re.compile(r"[A-Za-z0-9]{1,128}")
_ALIASES = {URL: ("REACT_APP_SERVER_URL",), TOKEN: ("REACT_APP_MAPBOX_TOKEN", "REACT_APP_MAP_TOKEN")}
_PUBLIC = (URL, GCS, DRONE, *MAP_KEYS)
_RECOGNIZED = {*_PUBLIC, *(alias for aliases in _ALIASES.values() for alias in aliases)}
_KEY = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)")
_LIMIT = 256 * 1024


def _port(value, field):
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
        raise ValueError(f"{field} must be a port between 1 and 65535")
    return str(int(value))


def read_settings_text(path: Path) -> str:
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
    return raw.decode("utf-8")


def _assignments(text: str) -> dict[str, str]:
    settings = {}
    for number, line in enumerate(text.removeprefix("\ufeff").splitlines(), 1):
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
    return public_settings_from_text(read_settings_text(path))


def public_settings_from_text(text: str) -> dict[str, str]:
    if len(text.encode("utf-8")) > _LIMIT:
        raise ValueError("Dashboard settings file exceeds the size limit")
    return _canonical_settings(_assignments(text), legacy=False)


def read_legacy_public_settings(paths) -> dict[str, str]:
    """Read CRA dotenv layers from lowest to highest precedence before resolving aliases."""
    settings = {}
    for path in paths:
        settings.update(_assignments(read_settings_text(path)))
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
        if public[PROVIDER] and public[PROVIDER] not in MAP_PROVIDERS:
            raise ValueError(f"{PROVIDER} must be auto, leaflet, mapbox or maptiler")
    if public.get(TOKEN) == "your_mapbox_token_here":
        public[TOKEN] = ""
    if public.get(TOKEN) and not PUBLIC_MAPBOX_TOKEN.fullmatch(public[TOKEN]):
        raise ValueError(f"{TOKEN} requires a public Mapbox token (pk.)")
    if public.get(MAPTILER_KEY) and not PUBLIC_MAPTILER_KEY.fullmatch(public[MAPTILER_KEY]):
        raise ValueError(f"{MAPTILER_KEY} requires a public MapTiler API key")
    for key, choices in ((LAYER, MAP_LAYERS), (STYLE, MAP_STYLES), (MAPTILER_STYLE, MAPTILER_STYLES)):
        if public.get(key) and public[key] not in choices:
            raise ValueError(f"{key} must name a supported base layer")
    return public


def runtime_script(path, environ):
    public = read_public_settings(path)
    for key, fallback in ((GCS, ("MDS_GCS_API_PORT", "MDS_DEFAULT_GCS_API_PORT", "5030")),
                          (DRONE, ("MDS_DRONE_API_PORT", "MDS_DEFAULT_DRONE_API_PORT", "7070"))):
        if not public.get(key):
            active, default, stock = fallback
            override = urlsplit(public[URL]).port if key == GCS and public.get(URL) else None
            public[key] = _port(str(override or environ.get(active) or environ.get(default) or stock), key)
    for key in (URL, *MAP_KEYS):
        public.setdefault(key, "")
    encoded = json.dumps(public, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")
    return f"window.__MDS_DASHBOARD_CONFIG__={encoded};\n".encode("ascii")
