#!/usr/bin/env python3
"""Fixed installed entry; service wiring follows lifecycle qualification."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.project_data.pull_owner_lock import inherited_pull_owner_fd
from src.project_data.companion_handover import seal_handover_udp

inherited_pull_owner_fd()  # Seal the private exec handoff before runtime imports can spawn helpers.
seal_handover_udp()

from src.companion_service import main

if __name__ == '__main__':
    raise SystemExit(main())
