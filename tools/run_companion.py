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

from src.companion_service import main

if __name__ == '__main__':
    raise SystemExit(main())
