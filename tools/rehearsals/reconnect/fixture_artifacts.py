"""Small, real Git and MDS artifacts for the disconnected maintenance rehearsal."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

from src.project_data.bundles import verify_project_bundle
from src.project_data.contracts import canonical_bytes, content_digest


SOURCE = Path(__file__).resolve().parents[3]
SAMPLE = SOURCE / "app/dashboard/drone-dashboard/public/project-sample.zip"
BRANCH = "demo-main"


def publish(path: Path, data: bytes):
    """Ensure a crash cannot expose a partially written fixture artifact."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, staged = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(staged).unlink(missing_ok=True)


class Artifacts:
    def __init__(self, root: Path):
        self.root = root
        self.repo = root / "software.git"
        self.packages = root / "packages"
        self.packages.mkdir(parents=True, exist_ok=True)
        self.git_env = {
            "PATH": os.defpath, "HOME": str(root), "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "Local fixture",
            "GIT_AUTHOR_EMAIL": "fixture@localhost", "GIT_COMMITTER_NAME": "Local fixture",
            "GIT_COMMITTER_EMAIL": "fixture@localhost", "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
        }

    def git(self, *args, stdin=None) -> bytes:
        return subprocess.run(["git", "--git-dir", str(self.repo), *args], input=stdin,
                              capture_output=True, check=True, env=self.git_env, timeout=5).stdout

    def releases(self):
        # Idempotent even if initial process stopped before publishing both refs.
        self.git("init", "--bare", "--initial-branch=" + BRANCH)
        commits = []
        for i in (1, 2):
            blob = self.git("hash-object", "-w", "--stdin", stdin=f"rehearsal release {i}\n".encode()).strip()
            tree = self.git("mktree", stdin=b"100644 blob " + blob + b"\tVERSION\n").decode().strip()
            parents = ["-p", commits[-1]] if commits else []
            sha = self.git("commit-tree", tree, *parents, "-m", f"Synthetic release {i}").decode().strip()
            commits.append(sha)
        self.git("update-ref", "refs/heads/" + BRANCH, commits[-1])
        return commits

    def version_file(self, sha: str) -> bytes:
        return self.git("show", sha + ":VERSION")

    def package(self, callsign: str, revision: int) -> str:
        # Preserve the fixture's validated resource, references and object set.
        with zipfile.ZipFile(SAMPLE) as original:
            manifest = json.loads(original.read("manifest.json"))
            record = manifest["resources"][0]
            fleet = record["payload"]["data"]["fleet"]
            next(row for row in fleet if row["hw_id"] == 2)["callsign"] = callsign
            record["revision"] = revision
            record["digest"] = content_digest(record["payload"], tuple(record["assets"]), record["references"])
            manifest["heads"][0]["revision"] = revision
            fd, name = tempfile.mkstemp(dir=self.packages)
            os.close(fd)
            temp = Path(name)
            try:
                with zipfile.ZipFile(temp, "w") as target:
                    for entry in original.infolist():
                        data = canonical_bytes(manifest) if entry.filename == "manifest.json" else original.read(entry)
                        target.writestr(entry, data)
                digest = verify_project_bundle(temp)["portable_content_digest"]
                publish(self.packages / (digest + ".zip"), temp.read_bytes())
            finally:
                temp.unlink(missing_ok=True)
        return digest

    def node_dir(self, id_: str) -> Path:
        return self.root / "nodes" / id_

    def verify_data(self, path: Path, expected: str):
        if verify_project_bundle(path)["portable_content_digest"] != expected:
            raise ValueError("Different project content")

    def read_project(self, path: Path) -> tuple[int, str]:
        with zipfile.ZipFile(path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        resource = manifest["resources"][0]
        row = next(row for row in resource["payload"]["data"]["fleet"] if row["hw_id"] == 2)
        return resource["revision"], row["callsign"]
