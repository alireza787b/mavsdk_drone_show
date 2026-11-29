"""Typed project boundary tests; isolated storage, no runtime adoption."""

from copy import deepcopy
from unittest.mock import Mock

import pytest

from src.project_data.assets import AssetCorruptionError, AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict
from src.project_data.service import ProjectService


@pytest.fixture
def storage(tmp_path):
    catalog = ProjectCatalog(tmp_path / "projects.sqlite3")
    assets = AssetStore(tmp_path / "assets")
    catalog.create_project("Typed project", project_id="project-a")
    yield catalog, assets, ProjectService(catalog, assets)
    catalog.close()


def _fleet():
    return [
        {"hw_id": "1", "pos_id": "1", "ip": "192.0.2.1", "mavlink_port": 14551,
         "serial_port": "/dev/ttyS0", "baudrate": 57600},
        {"hw_id": "2", "pos_id": "2", "ip": "192.0.2.2", "mavlink_port": 14552,
         "serial_port": "/dev/ttyS0", "baudrate": 57600},
    ]


def _swarm():
    return [
        {"hw_id": "1", "follow": "0", "offset_x": 0, "offset_y": 0, "offset_z": 0, "frame": "ned"},
        {"hw_id": "2", "follow": "1", "offset_x": 5, "offset_y": -2, "offset_z": 3, "frame": "body"},
    ]


def _origin():
    return {"lat": 35.7, "lon": 51.3, "alt": 1200.0, "alt_source": "manual"}


def _snapshot(catalog, domain="fleet"):
    return (
        catalog.get_current("project-a", domain),
        catalog.list_revisions("project-a", domain),
        catalog.audit("project-a"),
        catalog.pending_events(),
    )


def _save(service, domain, payload, **kwargs):
    return service.save_resource(
        "project-a", domain, payload, expected_revision=None, actor="operator-a", **kwargs
    )


def test_save_resource_normalizes_fleet_and_persists_versioned_envelope(storage):
    catalog, _, service = storage
    payload = _fleet()
    original = deepcopy(payload)
    saved = _save(service, "fleet", payload)
    assert payload == original
    assert saved["project_id"] == "project-a"
    assert saved["domain"] == "fleet"
    assert saved["revision"] == 1
    assert saved["payload"]["schema_version"] == 1
    normalized = saved["payload"]["data"]
    assert [row["hw_id"] for row in normalized] == [1, 2]
    assert [row["pos_id"] for row in normalized] == [1, 2]
    assert [row["mavlink_port"] for row in normalized] == [14551, 14552]
    assert catalog.get_current("project-a", "fleet") == saved
    assert service.get_resource("project-a", "fleet") == saved
    assert len(catalog.audit("project-a")) == 1
    assert len(catalog.pending_events()) == 1


@pytest.mark.parametrize("domain,payload", [("swarm", _swarm()), ("origin", _origin())])
def test_supported_domain_roundtrip(storage, domain, payload):
    _, _, service = storage
    saved = _save(service, domain, payload)
    assert saved["payload"]["schema_version"] == 1
    assert service.get_resource("project-a", domain) == saved


def test_absent_supported_resource_returns_none(storage):
    _, _, service = storage
    assert service.get_resource("project-a", "fleet") is None


@pytest.mark.parametrize("domain", ["arbitrary-json", "runtime", "commands", "", "../escape"])
def test_unsupported_domain_rejects_without_mutation(storage, domain):
    catalog, _, service = storage
    before = _snapshot(catalog)
    with pytest.raises(ValueError):
        _save(service, domain, {})
    with pytest.raises(ValueError):
        service.get_resource("project-a", domain)
    assert _snapshot(catalog) == before


@pytest.mark.parametrize("schema_version", [0, 3, True, "1", None])
def test_unsupported_schema_version_rejects_without_mutation(storage, schema_version):
    catalog, _, service = storage
    before = _snapshot(catalog)
    with pytest.raises(ValueError):
        _save(service, "fleet", _fleet(), schema_version=schema_version)
    assert _snapshot(catalog) == before


def test_invalid_typed_payload_rejected_before_asset_verification_or_catalog_write(storage, monkeypatch):
    catalog, assets, service = storage
    before = _snapshot(catalog)
    verify = Mock(side_effect=AssertionError("invalid domain data must fail first"))
    monkeypatch.setattr(assets, "verify", verify)
    with pytest.raises(ValueError):
        _save(service, "fleet", [{"hw_id": "not-an-identity"}], asset_digests=("a" * 64,))
    verify.assert_not_called()
    assert _snapshot(catalog) == before


def test_missing_asset_rejects_before_any_catalog_mutation(storage):
    catalog, _, service = storage
    before = _snapshot(catalog)
    with pytest.raises(FileNotFoundError):
        _save(service, "fleet", _fleet(), asset_digests=("a" * 64,))
    assert _snapshot(catalog) == before


def test_verified_asset_references_roundtrip_and_change_revision_digest(storage):
    catalog, assets, service = storage
    first_asset = assets.put(b"first imported source")
    second_asset = assets.put(b"second imported source")
    first = _save(service, "fleet", _fleet(), asset_digests=(first_asset.sha256,))
    second = service.save_resource(
        "project-a", "fleet", _fleet(), expected_revision=1, actor="operator-a",
        asset_digests=(second_asset.sha256,),
    )
    assert first["assets"] == [first_asset.sha256]
    assert second["assets"] == [second_asset.sha256]
    assert first["digest"] != second["digest"]
    assert service.get_resource("project-a", "fleet") == second
    assert len(catalog.list_revisions("project-a", "fleet")) == 2


def test_corrupt_asset_rejected_before_head_or_audit_changes(storage):
    catalog, assets, service = storage
    info = assets.put(b"expected bytes")
    path = assets.root / "objects" / info.sha256[:2] / info.sha256
    path.chmod(0o600)
    path.write_bytes(b"corrupted bytes")
    before = _snapshot(catalog)
    with pytest.raises(AssetCorruptionError):
        _save(service, "fleet", _fleet(), asset_digests=(info.sha256,))
    assert _snapshot(catalog) == before


def test_typed_cas_conflict_preserves_current_audit_and_events(storage):
    catalog, _, service = storage
    _save(service, "fleet", _fleet())
    before = _snapshot(catalog)
    with pytest.raises(RevisionConflict):
        _save(service, "fleet", _fleet())
    assert _snapshot(catalog) == before


def test_configuration_is_one_coherent_revision_with_preserved_follow_links(storage):
    catalog, _, service = storage
    fleet, swarm, origin = _fleet(), _swarm(), _origin()
    original = deepcopy((fleet, swarm, origin))
    saved = service.save_configuration(
        "project-a", fleet, swarm, origin, expected_revision=None, actor="operator-a"
    )
    assert (fleet, swarm, origin) == original
    assert saved["domain"] == "fleet-plan"
    assert saved["payload"]["schema_version"] == 1
    configuration = saved["payload"]["data"]
    assert {row["hw_id"] for row in configuration["fleet"]} == {1, 2}
    assert {row["hw_id"]: row["follow"] for row in configuration["swarm"]} == {"1": "0", "2": "1"}
    assert configuration["origin"]["lat"] == origin["lat"]
    assert service.get_resource("project-a", "fleet-plan") == saved
    assert len(catalog.audit("project-a")) == 1
    assert len(catalog.pending_events()) == 1
    assert catalog.get_current("project-a", "fleet") is None
    assert catalog.get_current("project-a", "swarm") is None
    assert catalog.get_current("project-a", "origin") is None


def test_configuration_accepts_explicit_absent_origin(storage):
    _, _, service = storage
    saved = service.save_configuration(
        "project-a", _fleet(), _swarm(), None, expected_revision=None, actor="operator-a"
    )
    assert saved["payload"]["data"]["origin"] is None


def test_configuration_cross_links_reject_atomically(storage):
    catalog, _, service = storage
    service.save_configuration(
        "project-a", _fleet(), _swarm(), _origin(), expected_revision=None, actor="operator-a"
    )
    before = _snapshot(catalog, "fleet-plan")
    # The remaining swarm contains aircraft 2, which the replacement fleet lacks.
    with pytest.raises(ValueError):
        service.save_configuration(
            "project-a", _fleet()[:1], _swarm(), _origin(), expected_revision=1, actor="operator-a"
        )
    assert _snapshot(catalog, "fleet-plan") == before


def test_configuration_cas_conflict_never_partially_updates_components(storage):
    catalog, _, service = storage
    service.save_configuration(
        "project-a", _fleet(), _swarm(), _origin(), expected_revision=None, actor="operator-a"
    )
    before = _snapshot(catalog, "fleet-plan")
    replacement = _origin() | {"alt": 1300.0}
    with pytest.raises(RevisionConflict):
        service.save_configuration(
            "project-a", _fleet(), _swarm(), replacement, expected_revision=None, actor="operator-a"
        )
    assert _snapshot(catalog, "fleet-plan") == before


@pytest.mark.parametrize("envelope", [
    {"schema_version": 999, "data": []},
    {"schema_version": True, "data": []},
    {"schema_version": 1, "data": [{"hw_id": "invalid"}]},
    {"data": []},
    [],
])
def test_read_rejects_unsupported_or_malformed_persisted_envelope(storage, envelope):
    catalog, _, service = storage
    catalog.save_revision(
        "project-a", "fleet", envelope, expected_revision=None, actor="low-level-writer"
    )
    before = _snapshot(catalog)
    with pytest.raises(ValueError):
        service.get_resource("project-a", "fleet")
    assert _snapshot(catalog) == before


def test_read_rejects_payload_tampering_that_does_not_match_recorded_digest(storage, monkeypatch):
    catalog, _, service = storage
    saved = _save(service, "origin", _origin())
    corrupted = deepcopy(saved)
    corrupted["payload"]["data"]["alt"] += 50
    monkeypatch.setattr(catalog, "get_current", lambda *_, **__: corrupted)
    with pytest.raises(ValueError):
        service.get_resource("project-a", "origin")


def test_read_rejects_valid_but_unnormalized_raw_catalog_payload(storage):
    catalog, _, service = storage
    catalog.save_revision(
        "project-a", "fleet", {"schema_version": 1, "data": _fleet()},
        expected_revision=None, actor="low-level-writer",
    )
    with pytest.raises(ValueError):
        service.get_resource("project-a", "fleet")


def test_read_rejects_asset_corruption_after_successful_save(storage):
    _, assets, service = storage
    info = assets.put(b"source bytes")
    _save(service, "fleet", _fleet(), asset_digests=(info.sha256,))
    path = assets.root / "objects" / info.sha256[:2] / info.sha256
    path.chmod(0o600)
    path.write_bytes(b"modified later")
    with pytest.raises(AssetCorruptionError):
        service.get_resource("project-a", "fleet")


def test_persistence_never_opens_network_or_starts_native_process(storage, monkeypatch):
    import socket
    import subprocess

    _, _, service = storage
    socket_call = Mock(side_effect=AssertionError("project save must not access networking"))
    process_call = Mock(side_effect=AssertionError("project save must not start native commands"))
    monkeypatch.setattr(socket, "socket", socket_call)
    monkeypatch.setattr(subprocess, "Popen", process_call)
    _save(service, "fleet", _fleet())
    service.save_configuration(
        "project-a", _fleet(), _swarm(), _origin(), expected_revision=None, actor="operator-a"
    )
    service.get_resource("project-a", "fleet")
    service.get_resource("project-a", "fleet-plan")
    socket_call.assert_not_called()
    process_call.assert_not_called()


def test_two_named_origins_coexist_with_independent_revisions_and_singleton(storage):
    from uuid import uuid4

    catalog, _, service = storage
    first_id, second_id = str(uuid4()), str(uuid4())
    first = _save(service, "origin", _origin(), resource_id=first_id)
    second = _save(service, "origin", _origin() | {"alt": 1400.0}, resource_id=second_id)
    default = _save(service, "origin", _origin() | {"alt": 1500.0})
    updated = service.save_resource(
        "project-a", "origin", _origin() | {"alt": 1600.0}, expected_revision=1,
        actor="operator-a", resource_id=first_id,
    )
    assert service.get_resource("project-a", "origin", resource_id=first_id) == updated
    assert service.get_resource("project-a", "origin", resource_id=second_id) == second
    assert service.get_resource("project-a", "origin") == default
    assert service.get_revision("project-a", "origin", 1, resource_id=first_id) == first
    snapshot = service.snapshot("project-a")
    assert {head["resource_id"] for head in snapshot["heads"]} == {"default", first_id, second_id}
    assert len(catalog.list_revisions("project-a", "origin", resource_id=first_id)) == 2


def test_current_typed_domains_reject_pinned_references_before_asset_io(storage, monkeypatch):
    from uuid import uuid4

    catalog, assets, service = storage
    before = _snapshot(catalog)
    verify = Mock(side_effect=AssertionError("Reference semantics must be checked before asset I/O"))
    monkeypatch.setattr(assets, "verify", verify)
    with pytest.raises(ValueError):
        _save(service, "origin", _origin(), references=[{
            "domain": "origin", "resource_id": str(uuid4()), "revision": 1,
        }], asset_digests=("a" * 64,))
    verify.assert_not_called()
    assert _snapshot(catalog) == before


def test_no_reference_digest_retains_historical_payload_asset_contract(storage):
    import hashlib
    import json

    _, _, service = storage
    saved = _save(service, "origin", _origin())
    old_bytes = json.dumps({"payload": saved["payload"], "assets": []}, sort_keys=True,
                          separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    assert saved["references"] == []
    assert saved["digest"] == hashlib.sha256(old_bytes).hexdigest()


def test_complete_configuration_save_keeps_reviewed_extensions_version_and_attachments(storage):
    catalog, assets, service = storage
    attachment = assets.put(b"public attachment").sha256
    data = {"fleet": _fleet(), "swarm": _swarm(), "origin": _origin()}
    data["fleet"][0]["extensions"] = {"workshop": True}
    first = service.save_resource("project-a", "fleet-plan", data, expected_revision=None,
                                  actor="test", schema_version=2, asset_digests=(attachment,))
    del data["fleet"][0]["extensions"]
    before = _snapshot(catalog, "fleet-plan")
    with pytest.raises(ValueError, match="Review additional fields"):
        service.save_configuration("project-a", **data, actor="test", expected_revision=first["revision"])
    assert _snapshot(catalog, "fleet-plan") == before
    cleared = service.save_configuration("project-a", **data, actor="test",
                                         expected_revision=first["revision"], schema_version=2)
    assert cleared["payload"]["schema_version"] == 2
    assert cleared["assets"] == [attachment]
