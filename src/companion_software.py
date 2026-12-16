"""Read the station's startup target for the existing companion updater."""
import json
import os
import sys

import httpx

from src.gcs_auth_client import gcs_api_url, gcs_auth_headers
from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, coerce_value, load_env_registry
from src.settings.runtime import preload_local_env
from src.software_approval import SoftwareApproval


def fetch_station_approval(client):
    with client.stream("GET", gcs_api_url("/api/v1/system/software-approval"),
                       headers=gcs_auth_headers(), follow_redirects=False) as response:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes(chunk_size=4096):
            body.extend(chunk)
            if len(body) > 16_384:
                raise ValueError("Station approval exceeds its size limit")
    payload = json.loads(body)
    return SoftwareApproval.model_validate(payload) if payload is not None else None


def main():
    preload_local_env()
    try:
        setting = load_env_registry(DEFAULT_ENV_REGISTRY_PATH).require("MDS_SOFTWARE_UPDATE_POLICY")
        policy = coerce_value(setting, os.environ.get(setting.name, setting.default))
        if policy == "manual":
            print("manual")
            return 0
        with httpx.Client(timeout=4, trust_env=False) as client:
            approval = fetch_station_approval(client)
        if approval is None:
            print("pending")
            return 0
        # Line-delimited values are consumed as arguments, never evaluated as shell code.
        print("approved", approval.branch, approval.commit, approval.source_ref, approval.repository, sep="\n")
        return 0
    except (OSError, KeyError, ValueError, httpx.HTTPError):
        print("Station software approval unavailable. Keeping installed software.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
