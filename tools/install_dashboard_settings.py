#!/usr/bin/env python3
"""Bootstrap station-owned browser settings from a production dashboard installation."""

import argparse
import os
from pathlib import Path
import sys
import tempfile

from dashboard_public_settings import TOKEN, read_legacy_public_settings, read_public_settings


HEADER = """# MDS dashboard settings for this station. Restart the dashboard after an edit.
# Empty server URL uses the browser host. Empty ports follow the GCS and drone API ports.
# REACT_APP_MDS_SERVER_URL=
# REACT_APP_GCS_PORT=
# REACT_APP_DRONE_PORT=
# REACT_APP_MAP_PROVIDER=leaflet
# REACT_APP_MAPBOX_ACCESS_TOKEN=
"""


def prepare(checkout: Path, system_env: Path, settings: Path, already_bound: bool, token: str):
    destination = settings.resolve()
    if not settings.is_absolute() or destination.is_relative_to(checkout.resolve()):
        raise ValueError("Dashboard settings need an absolute path outside the software checkout")
    if destination == system_env.resolve():
        raise ValueError("The dashboard and GCS environment files need separate paths")
    if settings.exists() or settings.is_symlink() or already_bound:
        read_public_settings(settings)
        return

    dashboard = checkout / "app/dashboard/drone-dashboard"
    # CRA reads these layers with the most specific value taking precedence.
    layers = (dashboard / name for name in (".env", ".env.production", ".env.local", ".env.production.local"))
    public = read_legacy_public_settings([path for path in layers if path.exists() or path.is_symlink()])
    if token:
        if "\n" in token or "\r" in token:
            raise ValueError("The public Mapbox token must fit on one line")
        public[TOKEN] = token

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                     prefix=".dashboard-env-", delete=False) as handle:
        stage = Path(handle.name)
        try:
            handle.write(HEADER)
            for key, value in public.items():
                handle.write(f"{key}={value}\n")
            handle.flush()
            if read_public_settings(stage) != public:
                raise ValueError("Could not verify the migrated dashboard settings")
            os.fchmod(handle.fileno(), 0o644)  # Only validated, browser-public fields are copied.
            os.fsync(handle.fileno())
            # Publish once, including if two installer invocations overlap.
            try:
                os.link(stage, destination)
            except FileExistsError:
                read_public_settings(destination)
        finally:
            stage.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("checkout", "system-env", "settings"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--already-bound", action="store_true")
    args = parser.parse_args()
    try:
        prepare(args.checkout, args.system_env, args.settings, args.already_bound, sys.stdin.read())
    except (OSError, ValueError) as error:
        parser.exit(1, f"Could not prepare dashboard settings: {error}\n")


if __name__ == "__main__":
    main()
