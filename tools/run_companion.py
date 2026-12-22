#!/usr/bin/env python3
"""Fixed installed entry; service wiring follows lifecycle qualification."""
from pathlib import Path
import os
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.project_data.pull_owner_lock import inherited_pull_owner_fd

inherited_pull_owner_fd()  # Seal the private exec handoff before runtime imports can spawn helpers.
if "_MDS_HANDOVER_UDP_FD" in os.environ:
    raise SystemExit("Obsolete companion UDP handoff. Restart through the installed service owner.")

from src.project_data.companion_settings import preload_companion_settings

try:
    preload_companion_settings(Path(__file__).resolve().parents[1])
except Exception as exc:
    from mds_logging import get_logger
    get_logger('companion').error('Installed companion startup failed: %s', exc, exc_info=True)
    raise SystemExit(1)

from src.companion_service import main

if __name__ == '__main__':
    raise SystemExit(main())
