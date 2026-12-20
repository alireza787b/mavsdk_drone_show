"""Disposable offline-cache contracts; no network, discovery or flight I/O."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import sqlite3

import pytest

from src.project_data.assets import AssetCorruptionError
from src.project_data.contracts import RevisionConflict, SchemaVersionError, canonical_bytes
from src.project_data.node_cache import (
    BootMismatch, FleetPlanProjection, NodeConfigCache, PairingMismatch,
    build_projection, projection_digest,
)
from src.project_data.paths import ProjectPaths


SCOPE = {"deployment_id": "deployment-a", "project_id": "project-a",
         "device_uuid": "device-a", "incarnation": "incarnation-a", "hw_id": 1, "runtime_mode": "sitl"}


def _plan(*, offset=3.0):
    return {
        "fleet": [
            {"hw_id": 2, "pos_id": 2, "ip": "192.0.2.12", "mavlink_port": 14551},
            {"hw_id": 1, "pos_id": 1, "ip": "192.0.2.11", "mavlink_port": 14550},
        ],
        "swarm": [{"hw_id": 2, "follow": 1, "offset_x": offset}, {"hw_id": 1}],
        "origin": {"lat": 35.0, "lon": 50.0, "alt": 100.0, "alt_source": "manual"},
    }


def _projection(revision=1, *, payload=None, **overrides):
    return build_projection(**{**SCOPE, **overrides}, revision=revision,
                            payload=_plan() if payload is None else payload)


@pytest.fixture
def paths(tmp_path):
    return ProjectPaths.resolve(code_root=tmp_path / "code", mode="sitl",
                                environ={"MDS_DATA_ROOT": str(tmp_path / "data")})


@pytest.fixture
def open_cache(paths):
    instances = []

    def factory(*, boot_id="boot-a", cache_paths=None, **scope):
        instance = NodeConfigCache(cache_paths or paths, **{**SCOPE, **scope}, boot_id=boot_id)
        instances.append(instance)
        return instance

    yield factory
    for instance in instances:
        instance.close()


def _select(cache, projection, *, expected=None):
    cache.stage(projection)
    return cache.select(projection.revision, projection.digest,
                        expected_selected_revision=expected)


def _applied(cache, projection, *, boot_id="boot-a", consumer="coordinator"):
    return cache.record_readback(projection.revision, projection.digest,
                                 boot_id=boot_id, consumer=consumer, phase="applied")


def test_projection_digest_covers_only_complete_canonical_schema_body():
    payload = _plan()
    projection = _projection(payload=payload, source_catalog_digest="a" * 64)
    assert projection.digest == hashlib.sha256(canonical_bytes({
        "schema_version": 1, "data": projection.payload})).hexdigest()
    assert projection.digest == projection_digest(payload)
    assert projection.digest != projection.source_catalog_digest
    assert [row["hw_id"] for row in projection.payload["fleet"]] == [1, 2]
    assert [row["hw_id"] for row in projection.payload["swarm"]] == ["1", "2"]
    assert projection.payload["origin"]["version"] == 2
    payload["fleet"][0]["ip"] = "different.example"
    assert projection.payload["fleet"][1]["ip"] == "192.0.2.12"


def test_legacy_projection_with_plain_address_hint_keeps_its_wire_and_cache_bytes(open_cache):
    payload = _plan()
    payload["fleet"][0]["backup_ip"] = "10.1.1.12"
    projection = _projection(payload=payload)
    encoded = canonical_bytes({"schema_version": 1, "data": projection.payload})
    assert projection.digest == projection_digest(payload) == hashlib.sha256(encoded).hexdigest()
    assert "endpoint_policies" not in projection.model_dump()
    assert "endpoint_policies" not in projection.model_dump_json()
    cache = open_cache()
    _select(cache, projection)
    with cache.assets.open(projection.digest) as stored:
        assert stored.read() == encoded
    cache.close()
    restored = open_cache(boot_id="boot-b").load_selected()
    assert restored == projection
    assert restored.endpoint_policies is None


@pytest.mark.parametrize("change,error", [
    ("strip", "digest"),
    ("node_uuid", "digest"),
    ("revision", "digest"),
    ("incarnation", "digest"),
    ("runtime_mode", "approval differs"),
    ("backup_ip", "approval differs"),
    ("null", "Omit endpoint_policies"),
    ("empty", "Omit endpoint_policies"),
])
def test_rejects_altered_peer_endpoint_approval(open_cache, change, error):
    payload = _plan()
    payload["fleet"][0]["backup_ip"] = "10.1.1.12"
    approval = {
        "hw_id": "2", "node_uuid": "peer-node", "runtime_mode": "sitl",
        "incarnation": "a" * 64, "revision": "b" * 64,
        "primary_ip": "192.0.2.12", "backup_ip": "10.1.1.12",
    }
    projection = build_projection(**SCOPE, revision=1, payload=payload, endpoint_policies=[approval])
    envelope = projection.model_dump()
    if change == "strip":
        envelope.pop("endpoint_policies")
    elif change == "null":
        envelope["endpoint_policies"] = None
    elif change == "empty":
        envelope["endpoint_policies"] = []
    else:
        envelope["endpoint_policies"][0][change] = {
            "node_uuid": "another-node", "revision": "c" * 64, "incarnation": "d" * 64,
            "runtime_mode": "real", "backup_ip": "10.1.1.19",
        }[change]
    cache = open_cache()
    with pytest.raises(ValueError, match=error):
        cache.stage(envelope)
    assert cache.receipts() == []
    assert cache.load_selected() is None


@pytest.mark.parametrize("field,value", [
    ("revision", True), ("revision", 0), ("revision", -1), ("revision", 1.0),
    ("revision", "1"), ("revision", 2**63), ("schema_version", True),
    ("schema_version", 3), ("schema_version", "1"), ("digest", "a" * 63),
    ("digest", "A" * 64), ("source_catalog_digest", "invalid"),
    ("hw_id", False), ("hw_id", 0), ("hw_id", "1"), ("runtime_mode", "REAL"),
    ("device_uuid", "../device"), ("incarnation", 1), ("project_id", ""),
])
def test_projection_rejects_invalid_envelope(field, value):
    envelope = _projection().model_dump()
    envelope[field] = value
    with pytest.raises(ValueError):
        FleetPlanProjection.model_validate(envelope)


@pytest.mark.parametrize("payload", [
    {"fleet": [], "swarm": []},
    {"fleet": [], "swarm": [], "origin": None, "secret": "not-a-secret"},
    {"fleet": [], "swarm": [{"hw_id": 1}], "origin": None},
])
def test_builder_rejects_partial_or_invalid_domain_payload(payload):
    with pytest.raises(ValueError):
        _projection(payload=payload)


def test_stage_revalidates_mutable_model_and_rejects_noncanonical_wire_payload(open_cache):
    cache = open_cache()
    projection = _projection()
    projection.payload["fleet"][0]["ip"] = "different.example"
    with pytest.raises(ValueError, match="digest"):
        cache.stage(projection)
    envelope = _projection().model_dump()
    envelope["payload"] = _plan()  # Missing defaults and unsorted arrays, despite same semantics.
    with pytest.raises(ValueError, match="canonical"):
        cache.stage(envelope)
    assert cache.receipts() == []
    assert cache.status()["highest_staged_revision"] is None


def test_stage_is_durable_but_does_not_select_or_claim_application(open_cache, paths):
    cache = open_cache()
    projection = _projection(source_catalog_digest="a" * 64)
    receipt = cache.stage(projection)
    assert receipt["phase"] == "staged"
    assert receipt["revision"] == 1
    assert receipt["consumer"] is None
    assert receipt["selection_generation"] is None
    assert all(receipt[key] == value for key, value in SCOPE.items())
    assert cache.load_selected() is None
    assert cache.status()["selected"] is None
    assert cache.status()["consumers"] == {}
    assert "applied" not in cache.status()
    assert "verified" not in cache.status()
    assert not paths.catalog.exists()
    cache.close()
    reopened = open_cache()
    assert reopened.get_staged(1) == projection
    assert reopened.receipts() == [receipt]
    assert reopened.load_selected() is None


def test_same_revision_retry_returns_original_receipt_and_audit_lineage(open_cache):
    cache = open_cache()
    projection = _projection(source_catalog_digest="a" * 64)
    first = cache.stage(projection)
    assert cache.stage(projection.model_dump()) == first
    same_bytes_other_lineage = _projection(source_catalog_digest="b" * 64)
    assert cache.stage(same_bytes_other_lineage) == first
    assert cache.get_staged(1).source_catalog_digest == "a" * 64
    assert cache.receipts() == [first]


def test_stage_requires_monotonic_revision_but_old_exact_receipts_remain_lookup_safe(open_cache):
    cache = open_cache()
    original = _projection()
    first = cache.stage(original)
    cache.stage(_projection(3, payload=_plan(offset=7.0)))
    with pytest.raises(RevisionConflict, match="highest"):
        cache.stage(_projection(2))
    with pytest.raises(RevisionConflict, match="different"):
        cache.stage(_projection(1, payload=_plan(offset=8.0)))
    assert cache.stage(original) == first
    assert [receipt["revision"] for receipt in cache.receipts()] == [1, 3]


@pytest.mark.parametrize("field", list(SCOPE))
def test_wrong_projection_pairing_rejected_before_asset_publication(open_cache, field):
    cache = open_cache()
    foreign = _projection(**{field: {"hw_id": 2, "runtime_mode": "real"}.get(field, "different-identity")})
    with pytest.raises(PairingMismatch):
        cache.stage(foreign)
    assert cache.receipts() == []
    with pytest.raises(FileNotFoundError):
        cache.assets.verify(foreign.digest)


@pytest.mark.parametrize("field", list(SCOPE))
def test_same_ledger_cannot_be_reopened_for_another_pairing(open_cache, field):
    cache = open_cache()
    projection = _projection()
    _select(cache, projection)
    _applied(cache, projection)
    before = cache.status()
    with pytest.raises(PairingMismatch):
        open_cache(boot_id="boot-b", **{field: {"hw_id": 2, "runtime_mode": "real"}.get(field, "different-identity")})
    assert cache.status() == before


def test_distinct_node_roots_and_modes_do_not_share_selection(open_cache, paths, tmp_path):
    first = open_cache()
    _select(first, _projection())
    other_root = ProjectPaths.resolve(code_root=tmp_path / "code", mode="sitl",
                                     environ={"MDS_DATA_ROOT": str(tmp_path / "other-data")})
    second = open_cache(cache_paths=other_root, device_uuid="device-b")
    other_mode = open_cache(cache_paths=ProjectPaths(paths.root, "real"), runtime_mode="real")
    assert second.load_selected() is None
    assert other_mode.load_selected() is None


def test_select_is_explicit_cas_and_not_native_adoption(open_cache):
    cache = open_cache()
    projection = _projection()
    with pytest.raises(KeyError):
        cache.select(1, projection.digest, expected_selected_revision=None)
    cache.stage(projection)
    with pytest.raises(RevisionConflict, match="digest"):
        cache.select(1, "a" * 64, expected_selected_revision=None)
    with pytest.raises(RevisionConflict, match="changed"):
        cache.select(1, projection.digest, expected_selected_revision=2)
    selected = cache.select(1, projection.digest, expected_selected_revision=None)
    assert selected["phase"] == "selected"
    assert cache.load_selected() == projection
    assert cache.status()["consumers"] == {}
    assert cache.select(1, projection.digest, expected_selected_revision=None) == selected
    assert len(cache.receipts()) == 2


@pytest.mark.parametrize("revision", [False, 0, -1, 1.0, "1", 2**63])
def test_select_and_expected_revision_are_strict(open_cache, revision):
    cache = open_cache()
    projection = _projection()
    cache.stage(projection)
    with pytest.raises(ValueError):
        cache.select(revision, projection.digest, expected_selected_revision=None)
    with pytest.raises(ValueError):
        cache.select(1, projection.digest, expected_selected_revision=revision)


def test_new_stage_does_not_replace_selected_or_current_native_evidence(open_cache):
    cache = open_cache()
    first = _projection()
    original_selection = _select(cache, first)
    applied = _applied(cache, first)
    cache.stage(_projection(2, payload=_plan(offset=9.0)))
    assert cache.load_selected() == first
    assert cache.status()["consumers"]["coordinator"]["applied"] == applied
    assert cache.select(1, first.digest, expected_selected_revision=None) == original_selection


def test_select_superseded_stage_never_rewinds_and_new_selection_clears_current_proof(open_cache):
    cache = open_cache()
    first, second, third = _projection(), _projection(2), _projection(3)
    _select(cache, first)
    applied = _applied(cache, first)
    cache.stage(second)
    cache.stage(third)
    with pytest.raises(RevisionConflict, match="supersedes"):
        cache.select(2, second.digest, expected_selected_revision=1)
    with pytest.raises(RevisionConflict, match="changed"):
        cache.select(3, third.digest, expected_selected_revision=None)
    cache.select(3, third.digest, expected_selected_revision=1)
    assert cache.status()["consumers"] == {}
    assert applied in cache.receipts()
    with pytest.raises(RevisionConflict, match="supersedes"):
        cache.select(1, first.digest, expected_selected_revision=3)


def test_rollback_is_a_new_revision_reusing_old_bytes_not_old_evidence(open_cache):
    cache = open_cache()
    first = _projection()
    _select(cache, first)
    _applied(cache, first)
    _select(cache, _projection(2, payload=_plan(offset=9.0)), expected=1)
    rollback = _projection(3)
    assert rollback.digest == first.digest
    _select(cache, rollback, expected=2)
    assert cache.load_selected().revision == 3
    assert cache.load_selected().payload == first.payload
    assert cache.status()["consumers"] == {}


def test_readback_is_explicit_per_consumer_and_verification_requires_its_application(open_cache):
    cache = open_cache()
    projection = _projection()
    cache.stage(projection)
    with pytest.raises(RevisionConflict, match="selected"):
        _applied(cache, projection)
    cache.select(1, projection.digest, expected_selected_revision=None)
    with pytest.raises(RevisionConflict, match="not reported"):
        cache.record_readback(1, projection.digest, boot_id="boot-a", consumer="coordinator", phase="verified")
    applied = _applied(cache, projection)
    assert _applied(cache, projection) == applied
    verified = cache.record_readback(1, projection.digest, boot_id="boot-a", consumer="coordinator", phase="verified")
    assert cache.record_readback(1, projection.digest, boot_id="boot-a", consumer="coordinator", phase="verified") == verified
    _applied(cache, projection, consumer="swarm")
    assert cache.status()["consumers"] == {
        "coordinator": {"applied": applied, "verified": verified},
        "swarm": {"applied": cache.receipts()[-1], "verified": None},
    }
    assert len(cache.receipts()) == 5


@pytest.mark.parametrize("changes,error", [
    ({"revision": 2}, RevisionConflict), ({"digest": "a" * 64}, RevisionConflict),
    ({"boot_id": "old-boot"}, BootMismatch), ({"consumer": "../consumer"}, ValueError),
    ({"phase": "ready"}, ValueError),
])
def test_readback_rejects_wrong_revision_digest_boot_or_provenance(open_cache, changes, error):
    cache = open_cache()
    projection = _projection()
    _select(cache, projection)
    arguments = {"revision": 1, "digest": projection.digest, "boot_id": "boot-a",
                 "consumer": "coordinator", "phase": "applied", **changes}
    with pytest.raises(error):
        cache.record_readback(**arguments)
    assert cache.status()["consumers"] == {}
    assert len(cache.receipts()) == 2


def test_offline_boot_retains_selected_cache_and_history_but_not_current_readback(open_cache):
    old = open_cache()
    projection = _projection()
    selection = _select(old, projection)
    prior_applied = _applied(old, projection)
    old.record_readback(1, projection.digest, boot_id="boot-a", consumer="coordinator", phase="verified")
    historical = old.receipts()
    current = open_cache(boot_id="boot-b")
    assert current.load_selected() == projection
    assert current.status()["consumers"] == {}
    assert current.receipts() == historical
    assert current.select(1, projection.digest, expected_selected_revision=None) == selection
    assert current.status()["consumers"] == {}
    with pytest.raises(BootMismatch):
        old.status()
    with pytest.raises(BootMismatch):
        old.stage(_projection(2))
    with pytest.raises(BootMismatch):
        _applied(old, projection)
    with pytest.raises(BootMismatch):
        _applied(current, projection, boot_id="boot-a")
    applied = _applied(current, projection, boot_id="boot-b")
    assert applied["boot_generation"] > prior_applied["boot_generation"]
    assert applied["receipt_id"] != prior_applied["receipt_id"]
    assert current.status()["consumers"]["coordinator"]["applied"] == applied


def test_reopen_same_boot_and_select_retry_do_not_erase_current_receipts(open_cache):
    first = open_cache()
    projection = _projection()
    selected = _select(first, projection)
    _applied(first, projection)
    before = first.status()
    first.close()
    reopened = open_cache()
    assert reopened.status() == before
    assert reopened.select(1, projection.digest, expected_selected_revision=None) == selected
    assert reopened.status() == before


def test_asset_publication_failure_cannot_publish_stage_or_change_selection(open_cache, monkeypatch):
    cache = open_cache()
    _select(cache, _projection())
    before = cache.status(), cache.receipts()
    candidate = _projection(2, payload=_plan(offset=12.0))
    put = cache.assets.put

    def uncertain_put(*args, **kwargs):
        put(*args, **kwargs)
        raise OSError("injected durability failure after asset publication")

    monkeypatch.setattr(cache.assets, "put", uncertain_put)
    with pytest.raises(OSError):
        cache.stage(candidate)
    assert (cache.status(), cache.receipts()) == before
    with pytest.raises(KeyError):
        cache.get_staged(2)
    cache.assets.verify(candidate.digest)  # Complete orphan is allowed, no GC.
    monkeypatch.setattr(cache.assets, "put", put)
    assert cache.stage(candidate)["revision"] == 2


def test_stage_database_failure_rolls_back_reference_and_receipt(open_cache):
    cache = open_cache()
    candidate = _projection()
    cache._db.execute("""CREATE TRIGGER injected_stage_failure BEFORE INSERT ON cache_receipts
                      WHEN NEW.phase='staged' BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        cache.stage(candidate)
    assert cache.status()["highest_staged_revision"] is None
    assert cache.receipts() == []
    cache.assets.verify(candidate.digest)
    cache._db.execute("DROP TRIGGER injected_stage_failure")
    assert cache.stage(candidate)["phase"] == "staged"


def test_selection_database_failure_keeps_previous_pointer_and_proof(open_cache):
    cache = open_cache()
    first, second = _projection(), _projection(2, payload=_plan(offset=6.0))
    _select(cache, first)
    _applied(cache, first)
    cache.stage(second)
    before = cache.status(), cache.receipts()
    cache._db.execute("""CREATE TRIGGER injected_selection_failure BEFORE INSERT ON cache_receipts
                      WHEN NEW.phase='selected' BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        cache.select(2, second.digest, expected_selected_revision=1)
    assert (cache.status(), cache.receipts()) == before
    assert cache.load_selected() == first


@pytest.mark.parametrize("failure", ["missing", "corrupt"])
def test_selected_asset_failure_never_falls_back_to_older_or_other_configuration(open_cache, failure):
    cache = open_cache()
    _select(cache, _projection())
    candidate = _projection(2, payload=_plan(offset=6.0))
    _select(cache, candidate, expected=1)
    path = cache.assets.root / "objects" / candidate.digest[:2] / candidate.digest
    if failure == "missing":
        path.unlink()
    else:
        path.chmod(0o600)
        path.write_bytes(b"corrupt")
    error = FileNotFoundError if failure == "missing" else AssetCorruptionError
    with pytest.raises(error):
        cache.load_selected()
    with pytest.raises(error):
        cache.status()
    assert cache.get_staged(1).revision == 1
    assert cache.receipts()[-1]["revision"] == 2


def test_parallel_same_stage_and_selection_have_one_receipt_each(open_cache):
    cache = open_cache()
    projection = _projection()
    with ThreadPoolExecutor(max_workers=4) as executor:
        staged = list(executor.map(lambda _: cache.stage(projection), range(8)))
        selected = list(executor.map(lambda _: cache.select(
            1, projection.digest, expected_selected_revision=None), range(8)))
    assert all(receipt == staged[0] for receipt in staged)
    assert all(receipt == selected[0] for receipt in selected)
    assert cache.receipts() == [staged[0], selected[0]]


def test_receipt_paging_preserves_identity_and_rejects_unbounded_queries(open_cache):
    cache = open_cache()
    projection = _projection()
    _select(cache, projection)
    _applied(cache, projection)
    all_receipts = cache.receipts()
    assert cache.receipts(limit=1) == all_receipts[:1]
    assert cache.receipts(after_id=all_receipts[0]["receipt_id"], limit=2) == all_receipts[1:]
    assert cache.receipts(after_id=all_receipts[-1]["receipt_id"]) == []
    for arguments in ({"after_id": True}, {"after_id": -1}, {"limit": 0},
                      {"limit": True}, {"limit": 1001}):
        with pytest.raises(ValueError):
            cache.receipts(**arguments)


def test_ledger_uses_delete_full_and_refuses_unknown_schema(open_cache, paths):
    cache = open_cache()
    assert cache._db.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert cache._db.execute("PRAGMA synchronous").fetchone()[0] == 2
    cache._db.execute("PRAGMA user_version=999")
    cache.close()
    with pytest.raises(SchemaVersionError):
        open_cache()
    with sqlite3.connect(paths.mode_root / "node" / "config-cache.sqlite3") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 999


@pytest.mark.parametrize("version,tables", [
    (999, ("future_records",)),
    (0, ("unrecognized_records",)),
    (1, ("cache_context", "staged_plans")),
])
def test_unsupported_wal_ledger_is_rejected_without_changing_bytes_or_journal_mode(
    open_cache, paths, version, tables,
):
    path = paths.mode_root / "node" / "config-cache.sqlite3"
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    try:
        original_mode = db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        assert original_mode == "wal"
        db.execute(f"PRAGMA user_version={version}")
        for name in tables:
            # Deliberately no guessed pairing columns or private identity data:
            # version/table guards must reject before reading cache_context.
            db.execute(f"CREATE TABLE {name} (value TEXT)")
        db.commit()
    finally:
        db.close()
    original_bytes = path.read_bytes()

    with pytest.raises(SchemaVersionError):
        open_cache()

    assert path.read_bytes() == original_bytes
    db = sqlite3.connect(path)
    try:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == original_mode
        assert db.execute("PRAGMA user_version").fetchone()[0] == version
        assert {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")} == set(tables)
    finally:
        db.close()
    assert path.read_bytes() == original_bytes


def test_unknown_nonempty_database_and_symlink_paths_are_not_adopted(open_cache, paths, tmp_path):
    directory = paths.mode_root / "node"
    directory.mkdir(parents=True)
    path = directory / "config-cache.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE unrelated (value TEXT)")
    with pytest.raises(SchemaVersionError):
        open_cache()
    path.unlink()
    foreign = tmp_path / "other.sqlite3"
    foreign.touch()
    path.symlink_to(foreign)
    with pytest.raises(ValueError, match="symlink"):
        open_cache()


def test_missing_pairing_record_is_corruption_not_permission_to_adopt_old_cache(open_cache):
    cache = open_cache()
    _select(cache, _projection())
    cache._db.execute("DELETE FROM cache_context")
    with pytest.raises(SchemaVersionError, match="pairing"):
        cache.load_selected()
    cache.close()
    with pytest.raises(SchemaVersionError, match="pairing"):
        open_cache(device_uuid="device-b", boot_id="boot-b")


def test_v2_selected_projection_preserves_typed_additional_fields_across_boot(open_cache):
    plan = _plan()
    plan["fleet"][0]["extensions"] = {"inventory": "rack-1", "active": False, "ports": [2, 4]}
    plan["origin"]["extensions"] = {"survey": 1.5}
    with pytest.raises(ValueError):
        _projection(payload=plan, schema_version=1)
    projection = _projection(payload=plan, schema_version=2)
    _select(open_cache(), projection)
    installed = open_cache(boot_id="boot-b").load_selected()
    assert installed.schema_version == 2
    assert installed.payload["fleet"][1]["extensions"] == plan["fleet"][0]["extensions"]
    assert installed.payload["origin"]["extensions"] == plan["origin"]["extensions"]
    assert installed.digest == projection_digest(plan, schema_version=2)


def test_projection_requires_target_hardware_in_its_fleet():
    with pytest.raises(ValueError, match="fleet"):
        _projection(hw_id=3)


def test_cache_refuses_path_mode_mismatch_even_before_initialization(paths):
    with pytest.raises(PairingMismatch):
        NodeConfigCache(paths, **{**SCOPE, "runtime_mode": "real"}, boot_id="initial")
    assert not paths.root.exists()
