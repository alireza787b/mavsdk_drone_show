"""Persist the reviewed station update across worker and service restarts."""

from contextlib import closing, contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from uuid import uuid4

from running_software import capture_running_software
from schemas import GCSApprovedSoftware, GCSInstallerSource, GCSRunningSoftware, GCSUpdateReceipt
from src.settings.defaults_history import read_references, record_reference, shipped_reference, verified_registry
from src.settings.env_registry import load_env_registry
from src.settings.env_files import read_env_assignments
from src.software_source import git_read, repository_identity
from src.project_data.runtime_paths import resolve_gcs_runtime_dir


class StationUpdatePending(Exception):
    """A previous review is still waiting for its worker or relaunch."""


def read_station_software_approval(params, code_root=Path(__file__).resolve().parents[1]):
    state_dir = getattr(params, "GCS_COMMAND_STATE_DIR", None)
    return StationSoftwareUpdates(state_dir, code_root).approval() if state_dir else None


class StationSoftwareUpdates:
    def __init__(self, state_dir, code_root):
        self.code_root = Path(code_root).resolve()
        state_dir = (resolve_gcs_runtime_dir(code_root=code_root)
                     if "MDS_GCS_RUNTIME_DIR" in os.environ else Path(state_dir))
        if not state_dir.is_absolute():
            raise ValueError("Station update state directory must be absolute")
        key = hashlib.sha256(os.fsencode(self.code_root)).hexdigest()[:16]
        self.path = state_dir / f"station-software-{key}.sqlite3"

    @contextmanager
    def _write(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS update_receipt (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
            yield db

    @staticmethod
    def _read(db):
        row = db.execute("SELECT payload FROM update_receipt WHERE id = 1").fetchone()
        return GCSUpdateReceipt.model_validate_json(row[0]) if row else None

    @staticmethod
    def _save(db, receipt):
        db.execute("INSERT OR REPLACE INTO update_receipt (id, payload) VALUES (1, ?)",
                   (receipt.model_dump_json(),))
        return receipt

    def read(self):
        if not self.path.exists():
            return None
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=5)) as db:
            return self._read(db)

    def approval(self):
        receipt = self.read()
        return self._approval(receipt.last_verified if receipt else None)

    @staticmethod
    def _approval(running):
        if not running or running.tracked_changes is not False:
            return None
        try:
            return GCSApprovedSoftware(
                approval_id=running.launch_id, repository=running.repository, source_ref=running.source_ref,
                branch=running.branch, commit=running.commit,
            )
        except ValueError:
            return None

    def begin(self, before: GCSRunningSoftware, target_commit: str):
        with self._write() as db:
            previous = self._read(db)
            if previous and previous.phase in {"pending", "restore_pending"}:
                raise StationUpdatePending
            return self._save(db, GCSUpdateReceipt(
                operation_id=uuid4(), phase="pending", previous=before, target_commit=target_commit,
                last_verified=previous.last_verified if previous else before,
            ))

    def review_install(self, env_path, expected_commit):
        """Keep the prior approval until a new worker starts from this verified installation."""
        if not self.path.exists():
            return  # First startup already records its clean running source.
        config = read_env_assignments(env_path)
        target = capture_running_software(self.code_root)
        if (self._approval(target) is None or target.commit != expected_commit
                or target.repository != repository_identity(config.get("MDS_REPO_URL", ""))
                or target.branch != config.get("MDS_BRANCH")
                or target.source_ref != f"refs/heads/{target.branch}"
                or git_read(self.code_root, "rev-parse", "--verify", "@{upstream}") != target.commit):
            raise ValueError("The installed source differs from the verified repository or revision.")
        source = GCSInstallerSource.model_validate(target, from_attributes=True)
        with self._write() as db:
            prior = self._read(db)
            if prior is None:
                return
            before = prior.last_verified
            same_approval = (before.commit == expected_commit and before.repository == source.repository
                             and before.branch == source.branch and before.source_ref == source.source_ref)
            if (prior.installer_source and same_approval
                    and prior.phase in {"pending", "unconfirmed", "restore_pending"}):
                # Reinstalling the exact prior source is the cross-repository
                # equivalent of restoring the previous checkout.
                self._save(db, prior.model_copy(update={"phase": "restore_pending"}))
                return
            if prior.phase in {"pending", "restore_pending"}:
                if (prior.phase == "pending" and prior.installer_source == source
                        and prior.target_commit == expected_commit):
                    return
                raise StationUpdatePending("Another station software change is pending.")
            if same_approval:
                return
            self._save(db, GCSUpdateReceipt(
                operation_id=uuid4(), phase="pending", previous=before, target_commit=expected_commit,
                last_verified=before, installer_source=source,
            ))

    def observe_startup(self, running: GCSRunningSoftware):
        current = self.read()
        if current is None:
            if self._approval(running) is None:
                return None
            with self._write() as db:
                # Another worker may have recorded startup or begun an update meanwhile.
                latest = self._read(db)
                if latest is not None:
                    return latest
                return self._save(db, GCSUpdateReceipt(
                    operation_id=uuid4(), phase="verified", previous=running,
                    target_commit=running.commit, last_verified=running,
                ))
        if (current.phase not in {"pending", "restore_pending"}
                or running.launch_id == current.previous.launch_id):
            return current
        with self._write() as db:
            latest = self._read(db)
            if latest != current:
                return latest
            restoring = current.phase == "restore_pending"
            expected = current.previous.commit if restoring else current.target_commit
            source = current.previous if restoring else current.installer_source or current.previous
            matches = (
                running.commit is not None and running.commit == expected
                and running.branch == source.branch
                and running.repository == source.repository
                and running.source_ref == source.source_ref
                and running.tracked_changes is False
            )
            updated = current.model_copy(update={
                "phase": ("restored" if restoring else "verified") if matches else "unconfirmed",
                "last_verified": running if matches else current.last_verified,
            })
            return self._save(db, updated)

    def record_verified_defaults(self, running):
        if self._approval(running) is None:
            return
        registry = load_env_registry(self.code_root / "resources/config/mds_env_registry.json")
        try:
            version = git_read(self.code_root, 'show', f'{running.commit}:VERSION')
            if not re.fullmatch(r'[0-9][A-Za-z0-9.+-]{0,47}', version):
                return
            checked = verified_registry(self.code_root, running.commit, registry.content_hash)
            reference = shipped_reference(running.commit, registry=checked, software_version=version)
        except (OSError, ValueError, subprocess.SubprocessError):
            return
        with self._write() as db:
            receipt = self._read(db)
            if not receipt or receipt.phase not in {'verified', 'restored'}:
                return
            last = receipt.last_verified
            if last is None or any(getattr(last, key) != getattr(running, key)
                                   for key in ('repository', 'commit', 'branch', 'source_ref')):
                return
            record_reference(db, reference)

    def defaults_references(self):
        if not self.path.exists():
            return None, None
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=5)) as db:
            return read_references(db)

    def mark_worker_failed(self, operation_id):
        with self._write() as db:
            current = self._read(db)
            if current and current.operation_id == operation_id and current.phase == "pending":
                self._save(db, current.model_copy(update={"phase": "unconfirmed"}))

    def restore_previous_checkout(self):
        """Restore the checkout after the operator stops the station."""
        def git(*args):
            return subprocess.check_output(
                ["git", *args], cwd=self.code_root, text=True, timeout=15,
            ).strip()

        git_dir = Path(git("rev-parse", "--absolute-git-dir"))
        with (git_dir / "mds-runtime-update.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self._write() as db:
                receipt = self._read(db)
                if not receipt or receipt.phase not in {"pending", "unconfirmed", "restore_pending"}:
                    raise ValueError("There is no interrupted station software update to restore.")
                prior = receipt.previous
                if receipt.installer_source and receipt.installer_source != GCSInstallerSource.model_validate(
                        prior, from_attributes=True):
                    raise ValueError("The installer changed the software source. Restore the prior source with the installer.")
                head = git("rev-parse", "--verify", "HEAD")
                branch = git("symbolic-ref", "--quiet", "--short", "HEAD")
                if (prior.branch != branch or prior.tracked_changes is not False
                        or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", prior.commit or "")
                        or head not in (prior.commit, receipt.target_commit)
                        or git("status", "--porcelain", "--untracked-files=normal")):
                    raise ValueError("The checkout changed since review. Inspect it before restoring.")
                # Save the recovery intent before moving the branch, so an interruption can be resumed.
                self._save(db, receipt.model_copy(update={"phase": "restore_pending"}))
            if head != prior.commit:
                git("checkout", "--no-overwrite-ignore", "-B", branch, prior.commit)
            return prior.commit


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--verified-install", nargs=2, metavar=("GCS_ENV", "COMMIT"))
    args = parser.parse_args()
    if args.verified_install:
        env_path, commit = args.verified_install
        root = Path(__file__).resolve().parents[1]
        try:
            settings = read_env_assignments(env_path)
            if "MDS_GCS_RUNTIME_DIR" not in settings:
                raise ValueError("Missing GCS runtime directory.")
            runtime = resolve_gcs_runtime_dir(code_root=root, environ=settings)
            StationSoftwareUpdates(runtime, root).review_install(env_path, commit)
        except (OSError, sqlite3.Error, ValueError, StationUpdatePending, subprocess.SubprocessError) as exc:
            raise SystemExit(f"Could not review installed station software. {exc}") from exc
        raise SystemExit(0)

    from src.params import Params

    try:
        commit = StationSoftwareUpdates(
            Params.GCS_COMMAND_STATE_DIR, Path(__file__).resolve().parents[1],
        ).restore_previous_checkout()
    except (OSError, sqlite3.Error, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Could not restore the previous GCS checkout. {exc}") from exc
    print(f"Checkout restored to {commit[:8]}. Start the GCS to verify it.")
