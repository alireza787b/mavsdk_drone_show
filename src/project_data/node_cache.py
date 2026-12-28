"""Offline fleet-plan cache and receipts, not delivery or flight authority.

Each node needs its own persistent data root. Pairing identifiers and the current
boot ID are supplied by a trusted local owner; neither these strings nor SHA-256
authenticate a remote party. There is deliberately no re-pair, network, Git,
mission, restart, safety-boolean or garbage-collection operation here.
The boot ID identifies the native PROCESS/session: generate a new UUID whenever
that owner restarts, even within the same Linux boot. An OS boot ID alone would
incorrectly retain application evidence across native process restarts.

Selection only chooses durable desired configuration bytes. Native input
admission and consumer adoption remain separate. Readbacks describe explicit evidence,
not fleet readiness, and never survive a boot/selection change as current proof.
All methods are synchronous local I/O; callers must keep them off event loops.
"""
from __future__ import annotations

from src.enrollment_endpoints import ControlPolicy
from .endpoint_policies import canonical_endpoint_policies

from contextlib import contextmanager
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import sqlite3
import stat
import threading
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator, model_serializer

from .assets import AssetStore
from .mission_assets import MissionAssets
from .contracts import (MAX_PAYLOAD_BYTES, MAX_REVISION, RevisionConflict, SchemaVersionError,
                        canonical_bytes, digest as validate_digest, identifier, revision_number)
from .paths import ProjectPaths
from .settings_preset import PortableSettingsProfile
from .resources import validate_configuration
from .storage_identity import FileIdentity


SCHEMA_VERSION = 2
_SCHEMA = (
    """CREATE TABLE cache_context (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        deployment_id TEXT NOT NULL, project_id TEXT NOT NULL,
        device_uuid TEXT NOT NULL, incarnation TEXT NOT NULL,
        hw_id INTEGER NOT NULL CHECK(hw_id>0),
        runtime_mode TEXT NOT NULL CHECK(runtime_mode IN ('real','sitl')),
        boot_id TEXT NOT NULL, boot_generation INTEGER NOT NULL,
        selected_revision INTEGER REFERENCES staged_plans(revision),
        selection_generation INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE staged_plans (
        revision INTEGER PRIMARY KEY CHECK(revision>0), digest TEXT NOT NULL,
        source_catalog_digest TEXT, staged_at TEXT NOT NULL)""",
    """CREATE TABLE cache_receipts (
        receipt_id INTEGER PRIMARY KEY, phase TEXT NOT NULL,
        revision INTEGER NOT NULL REFERENCES staged_plans(revision),
        digest TEXT NOT NULL, boot_id TEXT NOT NULL, boot_generation INTEGER NOT NULL,
        selection_generation INTEGER, consumer TEXT, recorded_at TEXT NOT NULL)""",
    "CREATE INDEX receipt_context ON cache_receipts(boot_generation, selection_generation, consumer, phase)",
    """CREATE TRIGGER immutable_plan_update BEFORE UPDATE ON staged_plans
        BEGIN SELECT RAISE(ABORT, 'staged plans are immutable'); END""",
    """CREATE TRIGGER immutable_plan_delete BEFORE DELETE ON staged_plans
        BEGIN SELECT RAISE(ABORT, 'staged plans are immutable'); END""",
    """CREATE TRIGGER immutable_receipt_update BEFORE UPDATE ON cache_receipts
        BEGIN SELECT RAISE(ABORT, 'cache receipts are immutable'); END""",
    """CREATE TRIGGER immutable_receipt_delete BEFORE DELETE ON cache_receipts
        BEGIN SELECT RAISE(ABORT, 'cache receipts are immutable'); END""",
)


class PairingMismatch(ValueError):
    """The cache or projection belongs to a different locally provisioned scope."""


class BootMismatch(RevisionConflict):
    """This owner/readback belongs to a boot that is not current in the ledger."""


def inspect_node_schema(db, *, allow_empty=False):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if version == 0 and not tables and allow_empty:
        return version
    if version != SCHEMA_VERSION or tables != {'cache_context', 'staged_plans', 'cache_receipts'}:
        raise SchemaVersionError('Unsupported node cache database schema')
    return version


def _require_no_orphan_sqlite_sidecars(path):
    if not os.path.lexists(path) and any(os.path.lexists(path.with_name(path.name + suffix))
                                       for suffix in ('-journal', '-wal', '-shm')):
        raise FileNotFoundError('Native SQLite sidecars exist without their configuration ledger; restore the installed data')


def require_empty_unpaired_assets(paths):
    """Bootstrap directories are not pairing; received artifacts need their ledger."""
    _require_no_orphan_sqlite_sidecars(paths.mode_root / 'node' / 'config-cache.sqlite3')
    if paths.assets.exists() or paths.assets.is_symlink():
        if (paths.assets.resolve() != paths.assets or not paths.assets.is_dir() or any(
                child.name not in {'objects', '.staging'} or child.is_symlink()
                or not child.is_dir() or any(child.iterdir()) for child in paths.assets.iterdir())):
            raise FileNotFoundError('Native artifacts exist without their configuration ledger; restore the installed data')


def _body(payload: dict, schema_version: int = 1, mission_assets=None, endpoint_policies=None, node_settings=None) -> dict:
    if type(schema_version) is not int or schema_version not in (1, 2):
        raise ValueError("Unsupported fleet-plan projection schema")
    if not isinstance(payload, dict) or set(payload) != {"fleet", "swarm", "origin"}:
        raise ValueError("A fleet plan requires fleet, swarm and explicit origin")
    normalized = validate_configuration(payload["fleet"], payload["swarm"], payload["origin"],
                                        schema_version=schema_version)
    result = {"schema_version": schema_version, "data": normalized}
    policies = canonical_endpoint_policies(endpoint_policies, normalized['fleet'])
    if policies is not None:
        result['endpoint_policies'] = policies
    if mission_assets is not None:
        manifest = MissionAssets.model_validate(mission_assets)
        result['mission_assets'] = manifest.model_dump()
    if node_settings is not None:
        profile = PortableSettingsProfile.model_validate(node_settings)
        if profile.scope != 'node':
            raise ValueError('Receiver settings require node scope')
        result['node_settings'] = profile.model_dump()
    return result


def projection_digest(payload: dict, *, schema_version: int = 1) -> str:
    """Digest canonical typed configuration only, not catalog audit/source assets."""
    return hashlib.sha256(canonical_bytes(_body(payload, schema_version))).hexdigest()


class _CachePairing(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)

    deployment_id: str
    project_id: str
    device_uuid: str
    incarnation: str
    hw_id: int = Field(gt=0, le=MAX_REVISION)
    runtime_mode: Literal["real", "sitl"]

    @field_validator("deployment_id", "project_id", "device_uuid", "incarnation")
    @classmethod
    def scope_identifiers(cls, value):
        return identifier(value)


class FleetPlanProjection(_CachePairing):
    """Canonical fleet-plan bytes and the receiver authorized to select them.

    The source catalog digest describes audit lineage and may include other assets.
    """
    revision: int = Field(gt=0, le=MAX_REVISION)
    schema_version: int = Field(default=1, ge=1, le=2)
    payload: dict
    digest: str
    source_catalog_digest: str | None = None
    mission_assets: MissionAssets | None = None
    endpoint_policies: list[ControlPolicy] | None = None
    node_settings: PortableSettingsProfile | None = None

    def formation_change_from(self, previous):
        """Compare every field except the formation and its revision/audit metadata."""
        def fixed_inputs(plan):
            data = plan.model_dump(exclude={"revision", "digest", "source_catalog_digest"})
            del data["payload"]["swarm"]
            return canonical_bytes(data)

        return (self.revision > previous.revision and self.digest != previous.digest
                and fixed_inputs(self) == fixed_inputs(previous))

    @model_validator(mode='before')
    @classmethod
    def explicit_manifest(cls, value):
        if isinstance(value, dict) and 'node_settings' in value and value['node_settings'] is None:
            raise ValueError('Omit absent node_settings')
        if isinstance(value, dict) and 'mission_assets' in value and value['mission_assets'] is None:
            raise ValueError('Omit legacy mission_assets or provide an explicit manifest')
        if isinstance(value, dict) and 'endpoint_policies' in value and not value['endpoint_policies']:
            raise ValueError('Omit endpoint_policies when no backup addresses are approved')
        return value

    @model_serializer(mode='wrap')
    def legacy_wire(self, handler):
        result = handler(self)
        if self.mission_assets is None:
            result.pop('mission_assets', None)
        if self.endpoint_policies is None:
            result.pop('endpoint_policies', None)
        if self.node_settings is None:
            result.pop('node_settings', None)
        return result

    @field_validator("digest", "source_catalog_digest")
    @classmethod
    def content_identities(cls, value):
        return validate_digest(value) if value is not None else None

    @model_validator(mode="after")
    def complete_canonical_projection(self):
        body = _body(self.payload, self.schema_version, self.mission_assets, self.endpoint_policies, self.node_settings)
        if self.endpoint_policies is not None:
            policies = canonical_endpoint_policies(self.endpoint_policies, self.payload['fleet'], runtime_mode=self.runtime_mode)
            if policies != [value.model_dump() for value in self.endpoint_policies]:
                raise ValueError('Peer endpoints must be in canonical hardware order')
        if canonical_bytes(body["data"]) != canonical_bytes(self.payload):
            raise ValueError("Projection payload must already be in canonical typed form")
        if not any(row["hw_id"] == self.hw_id for row in self.payload["fleet"]):
            raise ValueError("Projection receiver hardware ID must be in the assigned fleet")
        if self.mission_assets is not None:
            own = next(row for row in self.payload['fleet'] if row['hw_id'] == self.hw_id)
            self.mission_assets.require_receiver(hw_id=self.hw_id, pos_id=own['pos_id'])
        expected = hashlib.sha256(canonical_bytes(body)).hexdigest()
        if not hmac.compare_digest(expected, self.digest):
            raise ValueError("Projection digest does not match the canonical configuration")
        return self


def build_projection(*, deployment_id: str, project_id: str, device_uuid: str,
                     incarnation: str, hw_id: int, runtime_mode: Literal["real", "sitl"],
                     revision: int, payload: dict,
                     schema_version: int = 1,
                     source_catalog_digest: str | None = None, mission_assets=None,
                     endpoint_policies=None, node_settings=None) -> FleetPlanProjection:
    """Normalize a typed plan without I/O; this does not authorize its sender."""
    body = _body(payload, schema_version, mission_assets, endpoint_policies, node_settings)
    return FleetPlanProjection(
        deployment_id=deployment_id, project_id=project_id, device_uuid=device_uuid,
        incarnation=incarnation, hw_id=hw_id, runtime_mode=runtime_mode,
        revision=revision, schema_version=schema_version,
        payload=body["data"], digest=hashlib.sha256(canonical_bytes(body)).hexdigest(),
        source_catalog_digest=source_catalog_digest,
        **({'node_settings': body['node_settings']} if 'node_settings' in body else {}),
        **({'mission_assets': body['mission_assets']} if mission_assets is not None else {}),
        **({'endpoint_policies': body['endpoint_policies']} if 'endpoint_policies' in body else {}),
    )


def read_staged_projection(db, assets, scope, revision):
    """Decode the same immutable object for the owner and standalone read-only snapshot."""
    row = db.execute('SELECT * FROM staged_plans WHERE revision=?', (revision,)).fetchone()
    if row is None:
        raise KeyError('Fleet-plan revision is not staged')
    size = assets.size(row['digest'])
    if not 0 < size <= MAX_PAYLOAD_BYTES:
        raise ValueError('Stored projection exceeds its byte limit')
    with assets.open(row['digest'], expected_size=size) as source:
        encoded = source.read(MAX_PAYLOAD_BYTES + 1)
    body = json.loads(encoded)
    if (not isinstance(body, dict) or not {'schema_version', 'data'} <= body.keys()
            or body.keys() - {'schema_version', 'data', 'mission_assets', 'endpoint_policies', 'node_settings'}
            or canonical_bytes(body) != encoded):
        raise ValueError('Stored fleet-plan projection is not a canonical schema envelope')
    return FleetPlanProjection(**scope, revision=revision, digest=row['digest'],
        schema_version=body['schema_version'], payload=body['data'], source_catalog_digest=row['source_catalog_digest'],
        **({'node_settings': body['node_settings']} if 'node_settings' in body else {}),
        **({'mission_assets': body['mission_assets']} if 'mission_assets' in body else {}),
        **({'endpoint_policies': body['endpoint_policies']} if 'endpoint_policies' in body else {}))


class NodeConfigCache:
    """One fixed pairing's installation ledger; not a second project catalog.

    New stages must advance the ordered revision; exact old retries only return
    their original receipt. A rollback is a new higher revision with old bytes.
    No retention/GC is enabled: selected, historical and staged objects stay pinned.
    Offline provisioning may create storage; adopted owners pass ``create=False``.
    File pins detect ordinary replacement, not privileged ABA swaps or attestation
    of SQLite's internal descriptor. Reopening belongs to an explicit new owner.
    """

    @classmethod
    def open_installed(cls, paths: ProjectPaths, *, device_uuid: str, hw_id: int,
                       runtime_mode: Literal["real", "sitl"], boot_id: str):
        """Reopen the local binding without a second writable pairing file.

        Only the native lifecycle owner calls this, before opening its cache.
        Status readers receive that owner's snapshot rather than reopening it.
        Missing storage is unassigned; damaged existing storage is never reset.
        """
        path = paths.mode_root / "node" / "config-cache.sqlite3"
        try:
            info = path.lstat()
        except FileNotFoundError:
            _require_no_orphan_sqlite_sidecars(path)
            return None
        identity = FileIdentity(path, info.st_dev, info.st_ino)
        identity.require_current()
        # Existing-only rw permits SQLite's own hot-journal rollback. query_only
        # still forbids application writes during pairing discovery.
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True,
                                     isolation_level=None, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            inspect_node_schema(db)
            row = db.execute("SELECT * FROM cache_context WHERE singleton=1").fetchone()
            if row is None:
                raise SchemaVersionError("Installed node cache pairing is missing")
            pairing = _CachePairing.model_validate({key: row[key] for key in _CachePairing.model_fields})
            if (pairing.device_uuid, pairing.hw_id, pairing.runtime_mode) != (device_uuid, hw_id, runtime_mode):
                raise PairingMismatch("Installed configuration belongs to a different companion identity or mode")
            identity.require_current()
        instance = cls(paths, **pairing.model_dump(), boot_id=boot_id, create=False)
        try:
            identity.require_current()
            if instance._identity != identity:
                raise ValueError("Installed configuration storage identity changed")
            return instance
        except BaseException:
            instance.close()
            raise

    def __init__(self, paths: ProjectPaths, *, deployment_id: str, project_id: str,
                 device_uuid: str, incarnation: str, hw_id: int, runtime_mode: Literal["real", "sitl"],
                 boot_id: str, create: bool = True):
        self._scope = _CachePairing(deployment_id=deployment_id, project_id=project_id,
                                    device_uuid=device_uuid, incarnation=incarnation,
                                    hw_id=hw_id, runtime_mode=runtime_mode).model_dump()
        self.boot_id = identifier(boot_id)
        if not paths.root.is_absolute() or paths.mode not in {"real", "sitl"}:
            raise ValueError("Use an absolute, mode-scoped ProjectPaths root")
        if paths.mode != runtime_mode:
            raise PairingMismatch("Node installation mode differs from the cache path mode")
        self.path = paths.mode_root / "node" / "config-cache.sqlite3"
        if self.path.is_symlink() or self.path.parent.resolve() != self.path.parent:
            raise ValueError("Node cache path must not follow a symlink")
        if create:
            _require_no_orphan_sqlite_sidecars(self.path)
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Create an empty private regular file without opening a second
            # descriptor to SQLite's inode. Closing one can drop live POSIX locks.
            try:
                os.mknod(self.path, stat.S_IFREG | 0o600)
            except FileExistsError:
                pass
        self._lock = threading.RLock()
        info = self.path.lstat()
        self._identity = FileIdentity(self.path, info.st_dev, info.st_ino)
        self._identity.require_current()
        self._db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True,
                                   timeout=5, isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        try:
            self._identity.require_current()
            version = inspect_node_schema(self._db, allow_empty=create)
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute("PRAGMA synchronous=FULL")
            journal_pragma = "PRAGMA journal_mode=DELETE" if create else "PRAGMA journal_mode"
            if self._db.execute(journal_pragma).fetchone()[0] != "delete":
                raise RuntimeError("Node cache requires DELETE journal mode")
            self.assets = AssetStore(paths.assets, create=create)
            basis = None
            selected = None
            if version == SCHEMA_VERSION:
                with self._transaction(write=False):
                    previous = self._db.execute('SELECT * FROM cache_context WHERE singleton=1').fetchone()
                    if previous is None:
                        raise SchemaVersionError('Node cache pairing record is missing')
                    self._check_scope(dict(previous))
                    basis = dict(previous)
                    if previous['selected_revision'] is not None:
                        selected = self._projection(previous['selected_revision'])
                # Verify outside the SQLite transaction, before claiming the boot.
                if selected is not None and selected.mission_assets is not None:
                    selected.mission_assets.verify_objects(self.assets)
            with self._transaction():
                version = self._db.execute("PRAGMA user_version").fetchone()[0]
                new_database = version == 0
                if version == 0:
                    if not create:
                        raise SchemaVersionError("An existing initialized node cache is required")
                    if self._db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone():
                        raise SchemaVersionError("Unrecognized database is not an empty node cache")
                    for statement in _SCHEMA:
                        self._db.execute(statement)
                    self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version != SCHEMA_VERSION:
                    raise SchemaVersionError("Unsupported node cache database schema")
                context = self._db.execute("SELECT * FROM cache_context WHERE singleton=1").fetchone()
                if context is None:
                    if not new_database:
                        raise SchemaVersionError("Node cache pairing record is missing")
                    self._db.execute(
                        """INSERT INTO cache_context VALUES (1, :deployment_id, :project_id, :device_uuid,
                            :incarnation, :hw_id, :runtime_mode, :boot_id, 1, NULL, 0)""",
                        {**self._scope, "boot_id": self.boot_id})
                else:
                    self._check_scope(dict(context))
                    if basis is not None and dict(context) != basis:
                        raise RevisionConflict('Installed node cache changed during reopen verification')
                    if context["boot_id"] != self.boot_id:
                        self._db.execute(
                            "UPDATE cache_context SET boot_id=?, boot_generation=boot_generation+1 WHERE singleton=1",
                            (self.boot_id,))
                self._boot_generation = self._db.execute(
                    "SELECT boot_generation FROM cache_context WHERE singleton=1").fetchone()[0]
            self._identity.require_current()
        except BaseException:
            self._db.close()
            raise

    @contextmanager
    def _transaction(self, *, write: bool = True):
        with self._lock:
            self._identity.require_current()
            self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield
                self._identity.require_current()
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            # A post-commit fault is uncertain completion, not a successful
            # receipt or permission to repeat a mutation against another file.
            self._identity.require_current()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _check_scope(self, value: dict) -> None:
        if any(value.get(key) != expected for key, expected in self._scope.items()):
            raise PairingMismatch("Configuration cache pairing does not match this node/project")

    def _context(self) -> sqlite3.Row:
        context = self._db.execute("SELECT * FROM cache_context WHERE singleton=1").fetchone()
        if context is None:
            raise SchemaVersionError("Node cache pairing record is missing")
        self._check_scope(dict(context))
        if (context["boot_id"] != self.boot_id
                or context["boot_generation"] != self._boot_generation):
            raise BootMismatch("Node cache owner belongs to an obsolete boot")
        return context

    def _receipt(self, row: sqlite3.Row) -> dict:
        return {**self._scope, **dict(row)}

    def _append_receipt(self, phase: str, revision: int, digest: str, *,
                        selection_generation: int | None = None,
                        consumer: str | None = None) -> dict:
        cursor = self._db.execute(
            """INSERT INTO cache_receipts
               (phase, revision, digest, boot_id, boot_generation, selection_generation, consumer, recorded_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (phase, revision, digest, self.boot_id, self._boot_generation,
             selection_generation, consumer, datetime.now(timezone.utc).isoformat()))
        return self._receipt(self._db.execute(
            "SELECT * FROM cache_receipts WHERE receipt_id=?", (cursor.lastrowid,)).fetchone())

    def _stage_retry(self, projection: FleetPlanProjection) -> dict | None:
        self._context()
        existing = self._db.execute("SELECT * FROM staged_plans WHERE revision=?",
                                    (projection.revision,)).fetchone()
        if existing is not None:
            if not hmac.compare_digest(existing["digest"], projection.digest):
                raise RevisionConflict("Revision is already bound to different configuration bytes")
            self.assets.verify(projection.digest)
            # First audit lineage wins; retry metadata never rewrites history.
            return self._receipt(self._db.execute(
                "SELECT * FROM cache_receipts WHERE phase='staged' AND revision=?",
                (projection.revision,)).fetchone())
        highest = self._db.execute("SELECT MAX(revision) FROM staged_plans").fetchone()[0]
        if highest is not None and projection.revision <= highest:
            raise RevisionConflict("A new stage must advance the highest received revision")
        return None

    def stage(self, projection: FleetPlanProjection | dict, *, require_current=None) -> dict:
        """Persist complete typed bytes before their stage receipt; never select.

        A failed database/asset receipt may leave an unreferenced complete asset.
        It never publishes a partial stage or changes selected/native state.
        """
        value = projection.model_dump() if isinstance(projection, FleetPlanProjection) else projection
        # Detach and revalidate even a frozen model: its nested dict is mutable.
        projection = FleetPlanProjection.model_validate(json.loads(canonical_bytes(value)))
        self._check_scope(projection.model_dump())
        with self._transaction(write=False):
            if require_current is not None:
                require_current()
            retry = self._stage_retry(projection)
        if projection.mission_assets is not None:
            projection.mission_assets.verify_objects(self.assets)
        if retry is not None:
            with self._transaction(write=False):
                if require_current is not None:
                    require_current()
                return self._stage_retry(projection)
        encoded = canonical_bytes(_body(projection.payload, projection.schema_version, projection.mission_assets,
                                       projection.endpoint_policies, projection.node_settings))
        stored = self.assets.put(encoded, max_bytes=MAX_PAYLOAD_BYTES)
        if not hmac.compare_digest(stored.sha256, projection.digest):
            raise ValueError("Stored projection differs from the validated configuration")
        with self._transaction():
            if require_current is not None:
                require_current()
            retry = self._stage_retry(projection)
            if retry is not None:
                return retry
            self._db.execute("INSERT INTO staged_plans VALUES (?, ?, ?, ?)",
                             (projection.revision, projection.digest, projection.source_catalog_digest,
                              datetime.now(timezone.utc).isoformat()))
            return self._append_receipt("staged", projection.revision, projection.digest)

    def _projection(self, revision: int) -> FleetPlanProjection:
        return read_staged_projection(self._db, self.assets, self._scope, revision)

    def get_staged(self, revision: int) -> FleetPlanProjection:
        with self._transaction(write=False):
            self._context()
            return self._projection(revision_number(revision))

    def select(self, revision: int, digest: str, *, expected_selected_revision: int | None,
               require_current=None) -> dict:
        """CAS durable desired intent; native input admission is a separate step.

        No native consumer is invoked and no applied/verified claim is created.
        Exact current-selection retries return the original durable receipt.
        """
        revision_number(revision)
        validate_digest(digest)
        if expected_selected_revision is not None:
            revision_number(expected_selected_revision)
        candidate = self.get_staged(revision)
        if not hmac.compare_digest(candidate.digest, digest):
            raise RevisionConflict('Selected digest does not match the staged revision')
        if candidate.mission_assets is not None:
            candidate.mission_assets.verify_objects(self.assets)
        with self._transaction():
            if require_current is not None:
                require_current()
            context = self._context()
            projection = self._projection(revision)
            if not hmac.compare_digest(projection.digest, digest):
                raise RevisionConflict("Selected digest does not match the staged revision")
            if context["selected_revision"] == revision:
                return self._receipt(self._db.execute(
                    "SELECT * FROM cache_receipts WHERE phase='selected' AND selection_generation=?",
                    (context["selection_generation"],)).fetchone())
            if context["selected_revision"] != expected_selected_revision:
                raise RevisionConflict("Selected configuration changed since review")
            highest = self._db.execute("SELECT MAX(revision) FROM staged_plans").fetchone()[0]
            if revision != highest:
                raise RevisionConflict("A newer staged revision supersedes this selection")
            generation = context["selection_generation"] + 1
            self._db.execute(
                "UPDATE cache_context SET selected_revision=?, selection_generation=? WHERE singleton=1",
                (revision, generation))
            return self._append_receipt("selected", revision, digest, selection_generation=generation)

    def load_selected(self) -> FleetPlanProjection | None:
        """Read verified cache bytes offline; never substitute another revision."""
        with self._transaction(write=False):
            context = self._context()
            revision = context["selected_revision"]
            return self._projection(revision) if revision is not None else None

    def verify_selected_assets(self):
        """Explicit lifecycle check; status loads only the small manifest."""
        selected = self.load_selected()
        if selected is not None and selected.mission_assets is not None:
            selected.mission_assets.verify_objects(self.assets)
        return selected

    def record_running(self, revision: int, digest: str, *, boot_id: str, verified_consumers=(),
                       previous_formation=None) -> dict:
        """Retain the last native start independently of the desired selection."""
        revision_number(revision)
        validate_digest(digest)
        consumers = tuple(dict.fromkeys(identifier(consumer) for consumer in verified_consumers))
        with self._transaction():
            context = self._context()
            if boot_id != self.boot_id:
                raise BootMismatch("Native start does not belong to the current node boot")
            selection = self._db.execute(
                """SELECT selection_generation FROM cache_receipts
                   WHERE phase='selected' AND revision=? AND digest=?
                   ORDER BY receipt_id DESC LIMIT 1""", (revision, digest)).fetchone()
            target = self._projection(revision) if selection is not None else None
            if target is None or target.digest != digest:
                raise RevisionConflict("Native start does not name a verified selection")
            previous = self._last_running()
            if previous_formation is not None:
                if (previous is None or previous["boot_generation"] != self._boot_generation
                        or (previous["revision"], previous["digest"]) != previous_formation
                        or revision != context["selected_revision"]
                        or not target.formation_change_from(self._projection(previous["revision"]))
                        or not {"fleet", "swarm"}.issubset(consumers)
                        or (target.payload["origin"] is not None and "api-origin" not in consumers)):
                    raise RevisionConflict("Formation readback no longer matches the running and selected configurations")
            elif previous is not None and previous["boot_generation"] == self._boot_generation:
                if (previous["revision"], previous["digest"]) != (revision, digest):
                    raise RevisionConflict("This boot already recorded another running revision")
                return self._receipt(previous)
            generation = selection["selection_generation"]
            receipt = self._append_receipt("running", revision, digest, selection_generation=generation)
            for consumer in consumers:
                for phase in ("applied", "verified"):
                    self._append_receipt(phase, revision, digest,
                                         selection_generation=generation, consumer=consumer)
            return receipt

    def _last_running(self):
        return self._db.execute(
            "SELECT * FROM cache_receipts WHERE phase='running' ORDER BY receipt_id DESC LIMIT 1"
        ).fetchone()

    def record_handover(self, revision: int, digest: str):
        """Record one attempt only after the previous native run has drained."""
        with self._transaction():
            context = self._context()
            working = self._last_running()
            if (working is None or working["boot_generation"] != self._boot_generation
                    or revision != context["selected_revision"]
                    or self._projection(revision).digest != digest or working["digest"] == digest):
                raise RevisionConflict("Handover no longer matches the running and selected configurations")
            return self._append_receipt("handover", revision, digest,
                                        selection_generation=context["selection_generation"])

    def incomplete_handover(self):
        with self._transaction(write=False):
            context = self._context()
            selected = context["selected_revision"]
            if selected is None:
                return None
            row = self._db.execute(
                """SELECT attempt.* FROM cache_receipts AS attempt
                   JOIN staged_plans AS desired ON desired.revision=? AND desired.digest=attempt.digest
                   WHERE attempt.phase='handover' AND attempt.receipt_id >
                       COALESCE((SELECT MAX(receipt_id) FROM cache_receipts
                                 WHERE phase='running' AND digest=attempt.digest),0)
                   ORDER BY attempt.receipt_id DESC LIMIT 1""", (selected,)).fetchone()
            return self._receipt(row) if row is not None else None

    def load_last_working(self) -> FleetPlanProjection | None:
        """Verify the exact prior start and its objects without selecting it."""
        with self._transaction(write=False):
            self._context()
            working = self._last_running()
            if working is None:
                return None
            projection = self._projection(working["revision"])
            if projection.digest != working["digest"]:
                raise RevisionConflict("Last working revision does not match stored bytes")
        if projection.mission_assets is not None:
            projection.mission_assets.verify_objects(self.assets)
        return projection

    def record_readback(self, revision: int, digest: str, *, boot_id: str,
                        consumer: str, phase: Literal["applied", "verified"]) -> dict:
        """Record explicit native-consumer evidence, not infer it from selection.

        Verification requires this consumer's applied receipt in the same boot
        and selection. The caller must obtain real native readback; this module
        cannot authenticate a caller or inspect aircraft state.
        """
        revision_number(revision)
        validate_digest(digest)
        identifier(consumer)
        if not isinstance(phase, str) or phase not in {"applied", "verified"}:
            raise ValueError("Readback phase must be applied or verified")
        with self._transaction():
            context = self._context()
            if boot_id != self.boot_id:
                raise BootMismatch("Readback does not belong to the current node boot")
            if revision != context["selected_revision"]:
                raise RevisionConflict("Readback does not name the selected revision")
            if not hmac.compare_digest(self._projection(revision).digest, digest):
                raise RevisionConflict("Readback digest differs from selected configuration")
            binding = (self._boot_generation, context["selection_generation"], consumer)
            rows = {row["phase"]: row for row in self._db.execute(
                """SELECT * FROM cache_receipts WHERE boot_generation=?
                   AND selection_generation=? AND consumer=?""", binding)}
            if phase in rows:
                return self._receipt(rows[phase])
            if phase == "verified" and "applied" not in rows:
                raise RevisionConflict("This consumer has not reported current native application")
            return self._append_receipt(phase, revision, digest,
                                        selection_generation=context["selection_generation"], consumer=consumer)

    def status(self, *, staged_revision: int | None = None) -> dict:
        """Current per-consumer evidence; no global applied/ready Boolean."""
        if staged_revision is not None:
            revision_number(staged_revision)
        with self._transaction(write=False):
            context = self._context()
            selected = (self._projection(context["selected_revision"])
                        if context["selected_revision"] is not None else None)
            consumers = {}
            for row in self._db.execute(
                """SELECT * FROM cache_receipts WHERE boot_generation=?
                   AND selection_generation=? AND consumer IS NOT NULL ORDER BY receipt_id""",
                (self._boot_generation, context["selection_generation"])):
                consumers.setdefault(row["consumer"], {"applied": None, "verified": None})[row["phase"]] = self._receipt(row)
            result = {**self._scope, "boot_id": self.boot_id, "boot_generation": self._boot_generation,
                    "highest_staged_revision": self._db.execute("SELECT MAX(revision) FROM staged_plans").fetchone()[0],
                    "selected": ({"revision": selected.revision, "digest": selected.digest,
                                  "source_catalog_digest": selected.source_catalog_digest}
                                 if selected else None),
                    "selection_generation": context["selection_generation"], "consumers": consumers}
            working = self._last_running()
            result["last_working"] = ({key: working[key] for key in ("revision", "digest", "boot_id")}
                                      if working else None)
            if staged_revision is not None:
                present = self._db.execute("SELECT 1 FROM staged_plans WHERE revision=?", (staged_revision,)).fetchone()
                # Verify actual immutable bytes under the same read transaction.
                # Corruption/missing assets are errors, never stage absence.
                inspected = self._projection(staged_revision) if present is not None else None
                result["inspected_stage"] = {"revision": staged_revision,
                    "phase": "staged" if inspected is not None else "not_staged",
                    "digest": inspected.digest if inspected is not None else None}
            return result

    def receipts(self, *, after_id: int = 0, limit: int = 100) -> list[dict]:
        """Bounded historical lookup; old-boot records are never current proof."""
        if type(after_id) is not int or not 0 <= after_id <= MAX_REVISION:
            raise ValueError("after_id must be a nonnegative signed 64-bit integer")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Receipt limit must be between 1 and 1000")
        with self._transaction(write=False):
            self._context()
            return [self._receipt(row) for row in self._db.execute(
                "SELECT * FROM cache_receipts WHERE receipt_id>? ORDER BY receipt_id LIMIT ?",
                (after_id, limit))]
