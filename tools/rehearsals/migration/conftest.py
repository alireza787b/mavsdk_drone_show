"""Use the GCS source layout when this isolated directory is tested directly."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "gcs-server"))
