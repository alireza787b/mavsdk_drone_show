#!/usr/bin/env python3
"""Render the companion unit independently of the caller's working directory."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.project_data.coordinator_service import main


if __name__ == '__main__':
    raise SystemExit(main())
