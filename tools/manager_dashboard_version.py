#!/usr/bin/env python3
"""Read the build version from the configured management dashboard's HTTP listener."""
import http.client
import json
import re
import subprocess
import sys
from urllib.parse import urlsplit


def running_version(listen, endpoint):
    address = urlsplit("//" + listen)
    host = address.hostname
    if host in {"", "0.0.0.0", None}:
        host = "127.0.0.1"
    elif host == "::":
        host = "::1"
    conn = http.client.HTTPConnection(host, address.port, timeout=1)
    try:
        conn.request("GET", endpoint)
        response = conn.getresponse()
        if response.status != 200:
            return None
        payload = json.loads(response.read(65537))
        version = payload.get("version") if isinstance(payload, dict) else None
        if isinstance(version, str) and re.fullmatch(r"v?[0-9][0-9A-Za-z.+-]{0,62}", version):
            return "v" + version.removeprefix("v")
    finally:
        conn.close()


def matches_binary(version, binary, requested):
    result = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=1)
    parts = result.stdout.split()
    if result.returncode or len(parts) < 3 or parts[1] != "dashboard":
        return False
    if parts[2].lstrip("v") != version.lstrip("v"):
        return False
    return not re.match(r"^v?[0-9]+\.[0-9]+\.", requested) or requested.lstrip("v") == version.lstrip("v")


if __name__ == "__main__":
    try:
        version = running_version(sys.argv[1], sys.argv[2])
        if version and len(sys.argv) > 3 and not matches_binary(version, *sys.argv[3:5]):
            version = None
    except (OSError, ValueError, subprocess.SubprocessError, http.client.HTTPException):
        version = None
    if not version:
        sys.exit(1)
    print(version)
