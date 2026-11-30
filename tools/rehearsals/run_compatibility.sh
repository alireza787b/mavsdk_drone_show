#!/usr/bin/env bash
# Rehearse real official software rollback before a PR or release can pass.
set -euo pipefail
umask 022
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."

previous_commit=2ceefb64cea2f59924413daabd47c9ac5d2db35d
official_archive=https://codeload.github.com/alireza787b/mavsdk_drone_show/tar.gz/$previous_commit
printf 'Official compatibility baseline %s\n' "$previous_commit"

scratch=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/mds-compatibility-XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
mkdir "$scratch/previous"
curl --disable --fail --silent --show-error --location --retry 2 --max-time 120 \
    --proto '=https' --proto-redir '=https' --output "$scratch/previous.tar.gz" "$official_archive"
archive_root=mavsdk_drone_show-$previous_commit
tar -xzf "$scratch/previous.tar.gz" -C "$scratch/previous" --strip-components=1 \
    "$archive_root"/{functions,gcs-server,mds_logging,src,config,deployment,resources,smart_swarm_src,VERSION,process_formation.py,data/origin.sitl.default.json}

MDS_REHEARSAL_PREVIOUS_SOFTWARE="$scratch/previous" PYTEST_ADDOPTS= \
    python -m pytest -q -ra -o addopts= tools/rehearsals/migration tools/rehearsals/reconnect \
    --junitxml="$scratch/compatibility.xml"

python - "$scratch/compatibility.xml" <<'PY'
import sys
from xml.etree import ElementTree

cases = ElementTree.parse(sys.argv[1]).findall(".//testcase")
if not cases:
    sys.exit("No migration or reconnect cases executed.")
skipped = [
    f"{case.get('classname')}::{case.get('name')}"
    for case in cases
    if case.find("skipped") is not None
]
if skipped:
    sys.exit("Required compatibility tests did not run:\n" + "\n".join(skipped))
print(f"All {len(cases)} compatibility cases executed.")
PY
