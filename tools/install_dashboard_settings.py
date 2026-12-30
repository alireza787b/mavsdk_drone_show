#!/usr/bin/env python3
"""Bootstrap station-owned browser settings from a production dashboard installation."""

import argparse
import os
from pathlib import Path
import sys
import tempfile

from dashboard_public_settings import (
    PUBLIC_MAPBOX_TOKEN, TOKEN, read_legacy_public_settings, read_public_settings, read_settings_text,
)


HEADER = """# Public MDS dashboard settings for this station. Browser reload applies saved edits.
# Empty server URL uses the browser host. Empty ports follow the GCS and drone API ports.
# REACT_APP_MDS_SERVER_URL=
# REACT_APP_GCS_PORT=
# REACT_APP_DRONE_PORT=
# REACT_APP_MAP_PROVIDER=auto
# REACT_APP_MAPBOX_ACCESS_TOKEN=
# REACT_APP_MAP_DEFAULT_LAYER=esriSatellite
# REACT_APP_MAPBOX_DEFAULT_STYLE=satellite-streets-v12
# REACT_APP_MAPTILER_KEY=
# REACT_APP_MAPTILER_DEFAULT_STYLE=hybrid
"""


def prepare(checkout: Path, system_env: Path, settings: Path, already_bound: bool, token: str,
            legacy_settings: Path | None = None):
    destination = settings.resolve()
    if not settings.is_absolute() or destination.is_relative_to(checkout.resolve()):
        raise ValueError("Dashboard settings need an absolute path outside the software checkout")
    if destination == system_env.resolve():
        raise ValueError("The dashboard and GCS environment files need separate paths")
    if settings.exists() or settings.is_symlink() or already_bound:
        read_public_settings(settings)
        if legacy_settings and read_settings_text(settings) != read_settings_text(legacy_settings):
            raise ValueError("Prepared dashboard settings differ from the legacy file. Review both before rebinding.")
        return

    dashboard = checkout / "app/dashboard/drone-dashboard"
    # CRA reads these layers with the most specific value taking precedence.
    layers = (dashboard / name for name in (".env", ".env.production", ".env.local", ".env.production.local"))
    if legacy_settings:
        if legacy_settings.is_symlink():
            raise ValueError("A linked dashboard settings file needs a manual migration")
        content = read_settings_text(legacy_settings)
    else:
        public = read_legacy_public_settings([path for path in layers if path.exists() or path.is_symlink()])
        if token:
            if not PUBLIC_MAPBOX_TOKEN.fullmatch(token):
                raise ValueError("Enter a public Mapbox token starting with pk.")
            public[TOKEN] = token
        content = HEADER + "".join(f"{key}={value}\n" for key, value in public.items())

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                     prefix=".dashboard-env-", delete=False) as handle:
        stage = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            read_public_settings(stage)
            os.fchmod(handle.fileno(), 0o600 if legacy_settings else 0o644)
            os.fsync(handle.fileno())
            # Publish once, including if two installer invocations overlap.
            try:
                os.link(stage, destination)
            except FileExistsError:
                read_public_settings(destination)
                if legacy_settings and read_settings_text(destination) != content:
                    raise ValueError("Prepared dashboard settings differ from the legacy file. Review both before rebinding.")
        finally:
            stage.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("checkout", "system-env", "settings"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--already-bound", action="store_true")
    parser.add_argument("--legacy-settings", type=Path)
    args = parser.parse_args()
    try:
        prepare(args.checkout, args.system_env, args.settings, args.already_bound, sys.stdin.read(), args.legacy_settings)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Could not prepare dashboard settings: {error}\n")


if __name__ == "__main__":
    main()
