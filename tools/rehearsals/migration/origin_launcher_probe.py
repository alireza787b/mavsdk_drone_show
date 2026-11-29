"""Read and edit administrative station metadata through the normal GCS API."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from enrollment_launcher_probe import main


def inspect_origin(software, scratch, request, setup, edit):
    url = "/api/v1/origin"
    preview_url = "/api/v1/system/projects/station/preview"
    before = request("GET", url, expected=setup["expected_status"])
    if edit:
        request("PUT", url, {"method": "manual", **edit})
    current = request("GET", url)
    preview = request("GET", preview_url)
    source = next(row for row in preview["domains"] if row["domain"] == "origin")
    assert preview["snapshot_digest"] and source["state"] == "ready"
    return {"before": before, "origin": current, "review_source": source["sources"]}


if __name__ == "__main__":
    main(inspect_origin)
