"""Read and edit administrative station metadata through the normal GCS API."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from enrollment_launcher_probe import main


def inspect_origin(software, scratch, request, setup, edit):
    url = "/api/v1/origin"
    before = request("GET", url, expected=setup["expected_status"])
    if edit:
        request("PUT", url, {"method": "manual", **edit})
    receipt = {"before": before, "origin": request("GET", url)}
    if setup["review_origin"]:
        preview = request("GET", "/api/v1/system/projects/station/preview")
        source = next(row for row in preview["domains"] if row["domain"] == "origin")
        assert preview["snapshot_digest"] and source["state"] == "ready"
        receipt["review_source"] = source["sources"]
    return receipt


if __name__ == "__main__":
    main(inspect_origin)
