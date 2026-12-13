#!/usr/bin/env python3
"""Fixed installed entry; service wiring follows lifecycle qualification."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.companion_service import main

if __name__ == '__main__':
    raise SystemExit(main())
