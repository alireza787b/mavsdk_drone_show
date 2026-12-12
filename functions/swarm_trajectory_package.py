"""Staged generation and rollback publication of trajectory artifacts.

Publication spans multiple paths, so it is deliberately NOT described as atomic.
The session is removed first and written last: readers must require a valid
session/output hash before dispatch. Immutable run pinning is a separate concern.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Callable, TypeVar

from src.project_data.contracts import canonical_bytes
from src.project_data.show_artifacts import open_regular
from src.project_data.station_files import open_directory, sync_directory

T = TypeVar("T")


class StagedTrajectoryPackage:
    """Build away from active files, then publish with failure rollback."""

    def __init__(self, folders: dict[str, str], session_file: str):
        self.active = {name: Path(folders[name]) for name in ("processed", "plots")}
        self.session_file = Path(session_file)
        parent = self.active["processed"].parent
        parent.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix=".trajectory-stage-", dir=parent))
        self.folders = dict(folders)
        for name in self.active:
            directory = self.root / name
            directory.mkdir()
            self.folders[name] = str(directory)
        self.preserve_recovery = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if not self.preserve_recovery:
            shutil.rmtree(self.root)

    def record_recovery_basis(self, selection):
        """Persist the old state before replacing any active path."""
        for name in self.active:
            directory = Path(self.folders[name])
            with open_directory(directory) as parent:
                for file in os.listdir(parent):
                    with open_regular(file, dir_fd=parent) as (stream, _):
                        os.fsync(stream.fileno())
                os.fsync(parent)
        basis = {
            'generation': selection.revision,
            'content': hashlib.sha256(canonical_bytes(selection.current)).hexdigest(),
            'present': {name: path.exists() for name, path in {**self.active, 'session': self.session_file}.items()},
        }
        with (self.root / 'publication.json').open('xb') as stream:
            stream.write(canonical_bytes(basis))
            stream.flush()
            os.fsync(stream.fileno())
        sync_directory(self.root)
        sync_directory(self.root.parent)

    @staticmethod
    def recover(folders, selection):
        """Reconcile an interrupted managed publication under the workspace writer lease."""
        base = Path(folders['base'])
        stages = sorted(base.glob('.trajectory-stage-*'))
        if not stages:
            return
        if len(stages) != 1 or stages[0].resolve() != stages[0] or not stages[0].is_dir():
            raise ValueError('Ambiguous interrupted trajectory publication. Preserve the workspace for recovery.')
        stage = stages[0]
        journal = stage / 'publication.json'
        if not journal.exists():
            if any(stage.glob('previous-*')):
                raise ValueError('Trajectory recovery requires the original publication record')
            # Candidate generation never began replacing the active workspace.
            shutil.rmtree(stage)
            return
        if journal.resolve() != journal or journal.stat().st_size > 8192:
            raise ValueError('Invalid trajectory publication record')
        basis = json.loads(journal.read_bytes())
        present = basis.get('present', {})
        if set(present) != {'processed', 'plots', 'session'} or any(type(v) is not bool for v in present.values()):
            raise ValueError('Invalid trajectory recovery inventory')
        session_file = base / '.trajectory_session.json'
        if (selection.revision, hashlib.sha256(canonical_bytes(selection.current)).hexdigest()) == (
                basis['generation'], basis['content']):
            for name in ('plots', 'processed', 'session'):
                backup = stage / ('previous-session.json' if name == 'session' else 'previous-' + name)
                target = session_file if name == 'session' else base / name
                if backup.is_symlink() or target.is_symlink():
                    raise ValueError('Redirected trajectory recovery path')
                if backup.exists() or not present[name]:
                    if name == 'session':
                        target.unlink(missing_ok=True)
                    elif target.is_dir():
                        shutil.rmtree(target)
                    if backup.exists():
                        os.replace(backup, target)
                elif not target.exists():
                    raise ValueError('Missing prior trajectory recovery input')
        elif selection.revision == basis['generation'] + 1 and selection.current:
            # SQLite committed before the prior owner stopped. Preserve the new
            # generation only when both the session and every selected file agree.
            if (session_file.resolve() != session_file or session_file.stat().st_size > 1024 * 1024
                    or json.loads(session_file.read_bytes()).get('session_id') != selection.current['session_id']):
                raise ValueError('Station selection and recovered trajectory session differ')
            files = selection.current['files']
            directory = base / 'processed'
            if directory.resolve() != directory or {v.name for v in directory.iterdir()} != {
                    f'Drone {hw}.csv' for hw in files}:
                raise ValueError('Recovered trajectory inventory differs from the station selection')
            for hw, obj in files.items():
                path = directory / f'Drone {hw}.csv'
                if path.resolve() != path or not path.is_file() or path.stat().st_size != obj['size_bytes']:
                    raise ValueError('Recovered trajectory object differs from the station selection')
                with path.open('rb') as stream:
                    if hashlib.file_digest(stream, 'sha256').hexdigest() != obj['sha256']:
                        raise ValueError('Recovered trajectory object differs from the station selection')
        else:
            raise ValueError('Trajectory recovery conflicts with a later station selection')
        sync_directory(base)
        shutil.rmtree(stage)
        sync_directory(base)

    def publish(self, save_session: Callable[[], T]) -> T:
        """Publish complete artifacts; session callback must propagate failures."""
        backups: dict[str, Path] = {}
        installed: list[str] = []
        old_session = self.root / "previous-session.json"
        had_session = self.session_file.exists()
        session_removed = False
        try:
            if had_session:
                os.replace(self.session_file, old_session)
                session_removed = True
            for name, destination in self.active.items():
                if destination.exists():
                    backup = self.root / f"previous-{name}"
                    os.replace(destination, backup)
                    backups[name] = backup
                os.replace(self.folders[name], destination)
                installed.append(name)
            if (self.root / 'publication.json').exists():
                sync_directory(self.root)
                sync_directory(self.root.parent)
            return save_session()
        except BaseException:
            # If rollback fails, leave the stage/backup directory for recovery.
            if self.preserve_recovery:
                raise  # Catalog commit status must be reconciled before file rollback.
            self.preserve_recovery = True
            try:
                # A callback may have written the new session before failing.
                if session_removed or not had_session:
                    self.session_file.unlink(missing_ok=True)
                for name in reversed(tuple(self.active)):
                    destination = self.active[name]
                    if name in installed:
                        shutil.rmtree(destination)
                    if name in backups:
                        os.replace(backups[name], destination)
                if session_removed:
                    os.replace(old_session, self.session_file)
            except BaseException as rollback_error:
                raise RuntimeError(
                    f"Trajectory publication rollback failed; recovery files retained at {self.root}"
                ) from rollback_error
            self.preserve_recovery = False
            raise
