"""Portable bundle contracts with isolated catalogs and immutable objects."""

from copy import deepcopy
from contextlib import nullcontext
import hashlib
import json
import os
import stat
import struct
import zipfile

import pytest

from src.project_data import bundles, workspace
from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict, content_digest
from src.project_data.service import ProjectService


FLEET = [{"hw_id": 1, "pos_id": 1, "ip": "192.0.2.11", "mavlink_port": 14551,
          "serial_port": "", "baudrate": 0}]
ORIGIN = {"lat": 0.0, "lon": 0.0, "alt": 100.0, "alt_source": "manual"}


@pytest.fixture
def service_factory(tmp_path):
    catalogs = []

    def create(name):
        root = tmp_path / name
        root.mkdir()
        catalog = ProjectCatalog(root / "catalog.sqlite3")
        catalogs.append(catalog)
        return ProjectService(catalog, AssetStore(root / "assets"))

    yield create
    for catalog in catalogs:
        catalog.close()


def _seed(service):
    service.catalog.create_project("Portable demo", project_id="source-project")
    service.catalog.create_project("Other project", project_id="other-project")
    old = service.assets.put(b"old revision only")
    active = service.assets.put(b"current mission artifact\x00\xff")
    empty = service.assets.put(b"")
    private = service.assets.put(b"other project artifact")
    service.save_resource("source-project", "fleet", FLEET, expected_revision=None,
                          actor="author", asset_digests=(old.sha256,))
    service.save_resource("source-project", "fleet", FLEET, expected_revision=1,
                          actor="author", asset_digests=(active.sha256, empty.sha256))
    service.save_resource("source-project", "origin", ORIGIN, expected_revision=None,
                          actor="author", asset_digests=(empty.sha256,))
    service.save_resource("other-project", "fleet", FLEET, expected_revision=None,
                          actor="author", asset_digests=(private.sha256,))
    return active, empty, old, private


def test_camera_preferences_transfer_without_changing_the_fleet(tmp_path, service_factory):
    source = service_factory("source")
    project_id = source.catalog.create_project("Camera demo")["project_id"]
    fleet = [{**FLEET[0], "extensions": {"pixeagle": "Existing custom note"}}]
    original_plan = source.save_configuration(project_id, fleet, [], None, expected_revision=None,
                                              actor="operator")
    assert source.get_resource(project_id, "pixeagle") is None
    active = workspace.choose_workspace(
        source, project_id, actor="operator", candidate_etag=None,
        expected_tag=workspace.read_workspace(source.catalog)["etag"],
    )
    data = [{"hw_id": 1, "enabled": True, "https_port": 8443}]
    source.save_resource(project_id, "pixeagle", data, actor="operator", expected_revision=None,
                         expected_workspace_generation=active["generation"])
    assert source.get_resource(project_id, "fleet-plan") == original_plan
    current = workspace.read_workspace(source.catalog)
    assert current["generation"] == active["generation"]
    assert current["project"]["project_id"] == project_id

    archive = tmp_path / "camera-demo.zip"
    bundles.export_project(source, project_id, archive)
    destination = service_factory("destination")
    imported = bundles.import_project(destination, archive, actor="operator")["project"]["project_id"]
    assert imported != project_id
    assert destination.get_resource(imported, "pixeagle")["payload"]["data"] == data
    assert destination.get_resource(imported, "fleet-plan")["digest"] == original_plan["digest"]
    assert workspace.read_workspace(destination.catalog)["project"] is None


def test_camera_preferences_use_revision_and_current_workspace(service_factory):
    service = service_factory("station")
    project_id = service.catalog.create_project("Camera demo")["project_id"]
    service.save_configuration(project_id, FLEET, [], None, expected_revision=None, actor="operator")
    workspace.choose_workspace(
        service, project_id, actor="operator", candidate_etag=None,
        expected_tag=workspace.read_workspace(service.catalog)["etag"],
    )
    generation = workspace.read_workspace(service.catalog)["generation"]
    data = [{"hw_id": 1, "enabled": True}]

    with pytest.raises(RevisionConflict):
        service.save_resource(project_id, "pixeagle", data, actor="operator", expected_revision=None)
    with pytest.raises(RevisionConflict):
        service.save_resource(project_id, "pixeagle", data, actor="operator", expected_revision=None,
                              expected_workspace_generation=generation + 1)
    with pytest.raises(ValueError):
        service.save_resource(project_id, "pixeagle", data, actor="operator", expected_revision=None,
                              expected_workspace_generation=generation, resource_id="camera-other")

    saved = service.save_resource(project_id, "pixeagle", data, actor="operator", expected_revision=None,
                                  expected_workspace_generation=generation)
    with pytest.raises(RevisionConflict):
        service.save_resource(project_id, "pixeagle", [], actor="operator", expected_revision=None,
                              expected_workspace_generation=generation)
    assert service.get_resource(project_id, "pixeagle") == saved


@pytest.mark.parametrize("data", [
    [{"hw_id": 1, "enabled": True}, {"hw_id": 1, "enabled": False}],
    [{"hw_id": 1, "enabled": 1}],
    [{"hw_id": "1", "enabled": True}],
    [{"hw_id": 0, "enabled": True}],
    [{"hw_id": 1, "enabled": True, "https_port": True}],
    [{"hw_id": 1, "enabled": True, "https_port": 65536}],
    [{"hw_id": 1, "enabled": True, "https_port": 0}],
    [{"hw_id": 1, "enabled": True, "hostname": "example.test"}],
    [{"hw_id": 1, "enabled": True, "token": "synthetic"}],
])
def test_invalid_camera_preferences_are_refused(data):
    with pytest.raises(ValueError):
        ProjectService.validate_resource_payload("pixeagle", data, 1)


@pytest.mark.parametrize('entries', [{},
    {'MDS_SMART_SWARM_POSITION_GAIN': 0.8, 'MDS_SMART_SWARM_VELOCITY_GAIN': 0},
    {'MDS_SMART_SWARM_MAX_HORIZONTAL_SPEED_M_S': 4.0, 'MDS_SMART_SWARM_MAX_VERTICAL_SPEED_M_S': 0.5,
     'MDS_SMART_SWARM_MAX_ACCELERATION_M_S2': 0.8, 'MDS_SMART_SWARM_MAX_JERK_M_S3': 1.5},
    {'MDS_SMART_SWARM_LEADER_RECOVERY_WAIT_SEC': 15, 'MDS_SMART_SWARM_LEADER_RECOVERY_STABLE_SEC': 12,
     'MDS_SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC': 20,
     'MDS_SMART_SWARM_USE_REALTIME_STREAM': False, 'MDS_SMART_SWARM_STATE_STREAM_RATE_HZ': 5},
    {'MDS_SMART_SWARM_LEADER_VELOCITY_FEEDFORWARD': 0, 'MDS_SMART_SWARM_MAX_YAW_RATE_DEG_S': 20,
     'MDS_SMART_SWARM_CAPTURE_HORIZONTAL_M': 3, 'MDS_SMART_SWARM_TRACKING_HORIZONTAL_M': 8,
     'MDS_SMART_SWARM_POSITION_DEADBAND_M': 0, 'MDS_SMART_SWARM_LEADER_ELECTION_COOLDOWN_SEC': 0},
])
def test_follower_gain_preset_transfers_without_materializing_inherited_values(tmp_path, service_factory, entries):
    from src.project_data.settings_preset import empty_settings_preset, preset_settings
    source = service_factory('source')
    source.catalog.create_project('Gain transfer', project_id='gain-project')
    source.save_configuration('gain-project', FLEET, [{'hw_id': 1}], ORIGIN,
                              expected_revision=None, actor='operator')
    selected = workspace.choose_workspace(source, 'gain-project',
        expected_tag=workspace.read_workspace(source.catalog)['etag'], candidate_etag=None, actor='operator')
    saved = source.save_resource('gain-project', 'settings-preset',
        {**empty_settings_preset(), 'entries': entries}, expected_revision=None, actor='operator',
        expected_workspace_generation=selected['generation'])
    archive = tmp_path / 'project.zip'
    bundles.export_project(source, 'gain-project', archive)
    destination = service_factory('destination')
    imported = bundles.import_project(destination, archive, actor='operator')
    restored = destination.get_resource(imported['project']['project_id'], 'settings-preset')
    assert restored['payload']['data'] == saved['payload']['data']
    assert set(restored['payload']['data']['entries']) == set(entries)
    metadata = {entry['name']: entry for entry in preset_settings()}
    assert float(metadata['MDS_SMART_SWARM_POSITION_GAIN']['default']) == 0.5
    assert float(metadata['MDS_SMART_SWARM_VELOCITY_GAIN']['default']) == 0.35


def _manifest(service, *, data=b"artifact"):
    checksum = hashlib.sha256(data).hexdigest()
    payload = {"schema_version": 1,
               "data": service.validate_resource_payload("fleet", FLEET, 1)}
    return {
        "format": "mds-project", "format_version": 1,
        "project": {"project_id": "source-project", "name": "Portable demo"},
        "resources": [{"domain": "fleet", "payload": payload, "assets": [checksum],
                       "source_revision": 3, "source_digest": content_digest(payload, (checksum,))}],
        "assets": [{"sha256": checksum, "size_bytes": len(data)}],
    }


def _write_archive(path, manifest, *, data=b"artifact", extra=(), compression=zipfile.ZIP_STORED,
                   raw_manifest=None, object_name=None, omit_object=False):
    raw = json.dumps(manifest, indent=2).encode() if raw_manifest is None else raw_manifest
    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        archive.writestr("manifest.json", raw)
        if not omit_object and manifest.get("assets"):
            archive.writestr(object_name or f"objects/{manifest['assets'][0]['sha256']}", data)
        for name, value in extra:
            archive.writestr(name, value)
    return raw


def _state(service):
    projects = service.catalog.list_projects()
    return (projects, [service.catalog.snapshot(project["project_id"]) for project in projects],
            service.catalog.pending_events())


def _reject_import(service, path):
    before = _state(service)
    with pytest.raises((ValueError, OSError)):
        bundles.import_project(service, path, actor="reviewer")
    assert _state(service) == before


def _reject(service, path):
    with pytest.raises((ValueError, OSError)):
        bundles.verify_project_bundle(path)
    _reject_import(service, path)


def test_inline_bundle_preserves_byte_export_when_requesting_a_review_tag(tmp_path):
    plan = {"fleet": FLEET, "swarm": [{"hw_id": "1", "follow": "0"}], "origin": ORIGIN}
    payload = {"schema_version": 1, "data": ProjectService.validate_resource_payload("fleet-plan", plan, 1)}
    archive = tmp_path / "inline.zip"
    archive.write_bytes(bundles.inline_resource_bundle("source-project", "Portable demo", "fleet-plan", payload))
    reviewed, tag = bundles.inline_resource_bundle(
        "source-project", "Portable demo", "fleet-plan", payload, with_review_tag=True,
    )
    assert reviewed == archive.read_bytes()
    preview = bundles.verify_project_bundle(archive, workspace_preview=True)
    assert tag == preview["candidate_etag"]
    assert preview["swarm_trajectory_count"] == 0
    assert "swarm_trajectory" not in preview


@pytest.mark.parametrize("route_id", ["default", "8595a6bf-e50e-41f0-81de-95df65d6ecdf"])
def test_workspace_preview_counts_waypoints_from_the_saved_route(tmp_path, service_factory, route_id):
    service = service_factory("source")
    project_id = "source-project"
    service.catalog.create_project("Portable demo", project_id=project_id)
    plan = {"fleet": FLEET, "swarm": [{"hw_id": "1", "follow": "0"}], "origin": ORIGIN}
    service.save_resource(project_id, "fleet-plan", plan, expected_revision=None, actor="author")
    selected = workspace.choose_workspace(
        service, project_id, expected_tag=workspace.read_workspace(service.catalog)["etag"],
        candidate_etag=None, actor="author",
    )
    route = {"format": "test", "waypoints": [
        {"latitude": 0.0, "longitude": 0.0, "altitude": 30.0, "timeFromStart": 0.0},
        {"latitude": 0.0, "longitude": 0.001, "altitude": 30.0, "timeFromStart": 5.0},
    ]}
    service.save_resource(project_id, "swarm-trajectory", {
        "name": "Evening route", "route": route, "layout": None, "source": None,
        "outputs": {"processed": [], "plots": [], "session": None},
        "summary": {"waypoint_count": 999},
    }, expected_revision=None, expected_workspace_generation=selected["generation"], actor="author", resource_id=route_id)
    archive = tmp_path / "portable.zip"
    bundles.export_project(service, project_id, archive)

    preview = bundles.verify_project_bundle(archive, workspace_preview=True)
    assert preview["swarm_trajectory_count"] == 1
    assert preview["swarm_trajectory"] == {"name": "Evening route", "waypoint_count": 2}
    restored_service = service_factory("target")
    restored = bundles.import_project(restored_service, archive, actor="editor")
    reopened = restored_service.get_resource(restored["project"]["project_id"], "swarm-trajectory", resource_id=route_id)
    assert reopened["payload"]["data"]["route"] == route



def test_scoped_roundtrip_transports_current_artifacts_not_other_projects_or_history(
    tmp_path, service_factory,
):
    source, target = service_factory("source"), service_factory("target")
    active, empty, old, private = _seed(source)
    before = _state(source)
    destination = tmp_path / "portable.zip"
    summary = bundles.export_project(source, "source-project", destination)
    original_bytes = destination.read_bytes()
    assert summary["resource_count"] == 2
    assert summary["asset_count"] == 2
    assert summary["size_bytes"] == len(original_bytes)
    assert bundles.verify_project_bundle(destination, expected_snapshot_digest=summary["source_snapshot_digest"]) == {
        "format_version": 2, "head_count": 2, "resource_count": 2, "asset_count": 2,
        "asset_bytes": active.size_bytes, "source_snapshot_digest": summary["source_snapshot_digest"],
        "portable_content_digest": summary["portable_content_digest"],
    }
    assert _state(source) == before
    assert _state(target) == ([], [], [])
    with zipfile.ZipFile(destination) as archive:
        assert set(archive.namelist()) == {"manifest.json", f"objects/{active.sha256}",
                                           f"objects/{empty.sha256}"}
        raw = archive.read("manifest.json")
        manifest = json.loads(raw)
        assert set(manifest["project"]) == {"project_id", "name"}
        assert manifest["format_version"] == 2
        assert {row["revision"] for row in manifest["resources"]} == {1, 2}
        assert {row["resource_id"] for row in manifest["resources"]} == {"default"}
        assert old.sha256 not in archive.namelist()
        assert private.sha256 not in archive.namelist()
    receipt = bundles.import_project(target, destination, actor="reviewer", name="Imported copy")
    new_id = receipt["project"]["project_id"]
    assert new_id != "source-project"
    assert receipt["project"]["name"] == "Imported copy"
    assert {row["revision"] for row in receipt["resources"]} == {1, 2}
    assert target.assets.verify(active.sha256) == active
    assert target.assets.verify(empty.sha256) == empty
    lineage = target.snapshot(new_id)
    assert lineage["source_project_id"] == "source-project"
    assert lineage["source_snapshot_digest"] == hashlib.sha256(raw).hexdigest()
    assert summary["source_snapshot_digest"] == hashlib.sha256(raw).hexdigest()
    restored = tmp_path / "restored.zip"
    reexported = bundles.export_project(target, new_id, restored)
    assert reexported["source_snapshot_digest"] != summary["source_snapshot_digest"]
    assert reexported["portable_content_digest"] == summary["portable_content_digest"]
    reordered = tmp_path / "reordered.zip"
    for collection in ("heads", "resources", "assets"):
        manifest[collection].reverse()
    manifest["project"]["name"] = "Renamed portable demo"
    with zipfile.ZipFile(reordered, "w", compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr("manifest.json", json.dumps(manifest))
        with zipfile.ZipFile(destination) as original:
            for entry in reversed(original.namelist()):
                if entry != "manifest.json":
                    output.writestr(entry, original.read(entry))
    reordered_check = bundles.verify_project_bundle(reordered)
    assert reordered_check["portable_content_digest"] == summary["portable_content_digest"]
    assert reordered_check["source_snapshot_digest"] != summary["source_snapshot_digest"]
    with pytest.raises(bundles.BundleSnapshotMismatch):
        bundles.verify_project_bundle(reordered, expected_snapshot_digest=summary["source_snapshot_digest"])
    assert _state(source) == before
    assert destination.read_bytes() == original_bytes
    assert not list(tmp_path.glob(".mds-bundle-*"))
    assert not list((target.assets.root / ".staging").iterdir())


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_supported_compression_and_exact_raw_manifest_provenance(tmp_path, service_factory, compression):
    target = service_factory("target")
    manifest = _manifest(target)
    path = tmp_path / "portable.zip"
    raw = _write_archive(path, manifest, compression=compression)
    verified = bundles.verify_project_bundle(path)
    assert verified == {
        "format_version": 1, "head_count": 1, "resource_count": 1, "asset_count": 1,
        "asset_bytes": len(b"artifact"), "source_snapshot_digest": hashlib.sha256(raw).hexdigest(),
        "portable_content_digest": verified["portable_content_digest"],
    }
    receipt = bundles.import_project(target, path, actor="reviewer")
    assert receipt["project"]["name"] == "Portable demo"
    assert target.snapshot(receipt["project"]["project_id"])["source_snapshot_digest"] == (
        hashlib.sha256(raw).hexdigest()
    )
    reexported = bundles.export_project(target, receipt["project"]["project_id"], tmp_path / "v2.zip")
    assert reexported["portable_content_digest"] == verified["portable_content_digest"]


@pytest.mark.parametrize("change", ["payload", "object", "revision"])
def test_portable_content_digest_detects_same_count_edits(tmp_path, service_factory, change):
    service = service_factory("scratch")
    before, after = tmp_path / "before.zip", tmp_path / "after.zip"
    manifest = _manifest(service)
    _write_archive(before, manifest)
    data = b"modified" if change == "object" else b"artifact"
    changed = _manifest(service, data=data)
    resource = changed["resources"][0]
    if change == "payload":
        resource["payload"]["data"][0]["pos_id"] = 2
    if change == "revision":
        resource["source_revision"] += 1
    resource["source_digest"] = content_digest(resource["payload"], tuple(resource["assets"]))
    _write_archive(after, changed, data=data)
    reference, proposed = bundles.verify_project_bundle(before), bundles.verify_project_bundle(after)
    for key in ("head_count", "resource_count", "asset_count", "asset_bytes"):
        assert reference[key] == proposed[key]
    assert reference["portable_content_digest"] != proposed["portable_content_digest"]


@pytest.mark.parametrize("expected", ["0" * 64, "not-a-digest"])
def test_snapshot_pin_refuses_wrong_bundle_before_asset_storage(tmp_path, service_factory, monkeypatch, expected):
    target = service_factory("target")
    path = tmp_path / "portable.zip"
    _write_archive(path, _manifest(target))

    def unexpected_store(*args, **kwargs):
        pytest.fail("A wrong or invalid snapshot pin must be rejected before writing objects")

    monkeypatch.setattr(target.assets, "put", unexpected_store)
    with pytest.raises(ValueError):
        bundles.verify_project_bundle(path, expected_snapshot_digest=expected)
    with pytest.raises(ValueError):
        bundles.import_project(target, path, actor="reviewer", expected_snapshot_digest=expected)
    assert _state(target) == ([], [], [])


def test_import_twice_always_new_project_id_even_when_source_id_exists(tmp_path, service_factory):
    target = service_factory("target")
    target.catalog.create_project("Existing identity", project_id="source-project")
    path = tmp_path / "portable.zip"
    _write_archive(path, _manifest(target))
    first = bundles.import_project(target, path, actor="reviewer")
    second = bundles.import_project(target, path, actor="reviewer")
    assert len({"source-project", first["project"]["project_id"], second["project"]["project_id"]}) == 3
    assert target.catalog.get_current("source-project", "fleet") is None


def test_resource_without_assets_is_portable(tmp_path, service_factory):
    source, target = service_factory("source"), service_factory("target")
    source.catalog.create_project("Fleet only", project_id="source-project")
    source.save_resource("source-project", "fleet", FLEET, expected_revision=None, actor="author")
    destination = tmp_path / "fleet-only.zip"
    summary = bundles.export_project(source, "source-project", destination)
    assert summary["asset_count"] == 0
    with zipfile.ZipFile(destination) as archive:
        assert archive.namelist() == ["manifest.json"]
    receipt = bundles.import_project(target, destination, actor="reviewer")
    assert receipt["resources"][0]["assets"] == []


@pytest.mark.parametrize("mutate", [
    lambda m: m.update(format="other"),
    lambda m: m.update(format_version=3),
    lambda m: m.update(format_version=True),
    lambda m: m.update(secret="not-permitted"),
    lambda m: m["project"].update(active=True),
    lambda m: m["project"].update(project_id="../bad"),
    lambda m: m["project"].update(name=" padded "),
    lambda m: m["resources"][0].update(source_revision=0),
    lambda m: m["resources"][0].update(source_revision=True),
    lambda m: m["resources"][0].update(source_digest="0" * 64),
    lambda m: m["resources"][0].update(actor="forged-authority"),
    lambda m: m["resources"][0]["payload"].update(extra=True),
    lambda m: m["resources"].append(deepcopy(m["resources"][0])),
    lambda m: m["assets"].append(deepcopy(m["assets"][0])),
    lambda m: m["assets"][0].update(size_bytes=True),
    lambda m: m["assets"][0].update(size_bytes=-1),
    lambda m: m["assets"][0].update(secret="forbidden"),
])
def test_invalid_manifest_contracts_have_no_project_or_head_writes(tmp_path, service_factory, mutate):
    target = service_factory("target")
    manifest = _manifest(target)
    mutate(manifest)
    path = tmp_path / "invalid.zip"
    _write_archive(path, manifest)
    _reject(target, path)


@pytest.mark.parametrize("domain,data,version", [
    ("commands", {"command": "takeoff"}, 1),
    ("runtime", {"armed": True}, 1),
    ("credentials", {"private_key": "forbidden"}, 1),
    ("fleet", [{**FLEET[0], "api_key": "forbidden"}], 1),
    ("fleet", FLEET, 3),
    ("fleet", FLEET, True),
    ("fleet", [{**FLEET[0], "hw_id": "1"}], 1),
])
def test_typed_resource_preflight_rejects_authority_secrets_and_noncanonical_payload_before_objects(
    tmp_path, service_factory, monkeypatch, domain, data, version,
):
    target = service_factory("target")
    manifest = _manifest(target)
    resource = manifest["resources"][0]
    resource["domain"] = domain
    resource["payload"] = {"schema_version": version, "data": data}
    resource["source_digest"] = content_digest(resource["payload"], tuple(resource["assets"]))
    path = tmp_path / "invalid.zip"
    _write_archive(path, manifest)

    def no_objects(*args, **kwargs):
        raise AssertionError("Typed validation must precede object persistence")

    monkeypatch.setattr(target.assets, "put", no_objects)
    _reject(target, path)


def test_invalid_typed_resource_errors_do_not_echo_secret_input(tmp_path, service_factory):
    target = service_factory("target")
    manifest = _manifest(target)
    resource = manifest["resources"][0]
    resource["payload"]["data"][0]["api_key"] = "DO-NOT-EXPOSE"
    resource["source_digest"] = content_digest(resource["payload"], tuple(resource["assets"]))
    path = tmp_path / "invalid.zip"
    _write_archive(path, manifest)
    with pytest.raises(ValueError) as failure:
        bundles.import_project(target, path, actor="reviewer")
    assert "DO-NOT-EXPOSE" not in str(failure.value)
    assert target.catalog.list_projects() == []


@pytest.mark.parametrize("raw", [
    b'{"format":"mds-project","format":"mds-project"}',
    b'{"format_version":NaN}', b'{"format_version":Infinity}', b'{"format_version":1e9999}',
    b'[' * 80 + b'0' + b']' * 80, b'not json', b'\xff',
])
def test_strict_manifest_json_rejects_ambiguity_and_nonfinite_data(tmp_path, service_factory, raw):
    target = service_factory("target")
    path = tmp_path / "invalid.zip"
    _write_archive(path, _manifest(target), raw_manifest=raw)
    _reject(target, path)


@pytest.mark.parametrize("extra_name", [
    "../escape", "/absolute", "objects/../escape", "objects/" + "A" * 64,
    "objects/" + "a" * 64 + "/child", "objects\\" + "a" * 64,
    "manifest.json", "MANIFEST.JSON", "objects/" + "b" * 64,
])
def test_exact_member_names_and_no_extra_unreferenced_data(tmp_path, service_factory, extra_name):
    target = service_factory("target")
    path = tmp_path / "invalid.zip"
    with pytest.warns(UserWarning) if extra_name == "manifest.json" else nullcontext():
        _write_archive(path, _manifest(target), extra=[(extra_name, b"unexpected")])
    _reject(target, path)
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("kind", [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFDIR, stat.S_IFSOCK])
def test_nonregular_zip_members_rejected(tmp_path, service_factory, kind):
    target = service_factory("target")
    manifest = _manifest(target)
    item = zipfile.ZipInfo(f"objects/{manifest['assets'][0]['sha256']}")
    item.create_system = 3
    item.external_attr = (kind | 0o600) << 16
    path = tmp_path / "invalid.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr(item, b"artifact")
    _reject(target, path)


def test_unsupported_compression_rejected(tmp_path, service_factory):
    target = service_factory("target")
    path = tmp_path / "invalid.zip"
    _write_archive(path, _manifest(target), compression=zipfile.ZIP_BZIP2)
    _reject(target, path)


def test_encryption_flag_rejected_before_member_open(tmp_path, service_factory):
    target = service_factory("target")
    path = tmp_path / "invalid.zip"
    _write_archive(path, _manifest(target))
    raw = bytearray(path.read_bytes())
    for signature, flag_offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        offset = 0
        while (offset := raw.find(signature, offset)) >= 0:
            flags = struct.unpack_from("<H", raw, offset + flag_offset)[0]
            struct.pack_into("<H", raw, offset + flag_offset, flags | 1)
            offset += 4
    path.write_bytes(raw)
    _reject(target, path)


@pytest.mark.parametrize("change", ["missing", "wrong-size", "wrong-hash", "unreferenced", "duplicate-ref"])
def test_exact_object_union_digest_and_sizes(tmp_path, service_factory, change):
    target = service_factory("target")
    manifest = _manifest(target)
    data = b"artifact"
    if change == "wrong-size":
        manifest["assets"][0]["size_bytes"] += 1
    elif change == "wrong-hash":
        data = b"ARTIFACT"
    elif change == "unreferenced":
        manifest["resources"][0]["assets"] = []
        resource = manifest["resources"][0]
        resource["source_digest"] = content_digest(resource["payload"], ())
    elif change == "duplicate-ref":
        resource = manifest["resources"][0]
        resource["assets"] *= 2
        resource["source_digest"] = content_digest(resource["payload"], tuple(resource["assets"]))
    path = tmp_path / "invalid.zip"
    _write_archive(path, manifest, data=data, omit_object=change == "missing")
    _reject(target, path)


@pytest.mark.parametrize("change", ["truncated", "crc", "not-zip", "central-count", "underreported-count"])
def test_malformed_or_truncated_zip_never_creates_project(tmp_path, service_factory, change):
    target = service_factory("target")
    path = tmp_path / "invalid.zip"
    _write_archive(path, _manifest(target))
    raw = bytearray(path.read_bytes())
    if change == "truncated":
        raw = raw[:-15]
    elif change == "crc":
        start = raw.index(b"artifact")
        raw[start] ^= 0x01
    elif change == "not-zip":
        raw = bytearray(b"not a zip file")
    elif change == "central-count":
        start = raw.rfind(b"PK\x05\x06")
        struct.pack_into("<HH", raw, start + 8, 65535, 65535)
    else:
        start = raw.rfind(b"PK\x05\x06")
        struct.pack_into("<HH", raw, start + 8, 1, 1)
    path.write_bytes(raw)
    _reject(target, path)


@pytest.mark.parametrize("limit,value", [
    ("MAX_MANIFEST_BYTES", 10), ("MAX_ASSET_BYTES", 3),
    ("MAX_TOTAL_ASSET_BYTES", 3), ("MAX_OBJECTS", 0), ("MAX_RESOURCES", 0),
])
def test_import_limits_are_enforced_before_database_writes(tmp_path, service_factory, monkeypatch, limit, value):
    target = service_factory("target")
    path = tmp_path / "invalid.zip"
    _write_archive(path, _manifest(target))
    monkeypatch.setattr(bundles, limit, value)
    _reject(target, path)


@pytest.mark.parametrize("kind", ["symlink", "fifo", "directory"])
def test_source_files_must_be_regular_and_never_follow_symlinks(tmp_path, service_factory, kind):
    target = service_factory("target")
    external = tmp_path / "external.zip"
    _write_archive(external, _manifest(target))
    source = tmp_path / "source.zip"
    if kind == "symlink":
        source.symlink_to(external)
    elif kind == "fifo":
        os.mkfifo(source)
    else:
        source.mkdir()
    before = external.read_bytes()
    _reject(target, source)
    assert external.read_bytes() == before


def test_export_no_clobber_preserves_existing_file_or_symlink_and_cleans_stage(tmp_path, service_factory):
    source = service_factory("source")
    _seed(source)
    destination = tmp_path / "portable.zip"
    destination.write_bytes(b"preserve")
    with pytest.raises(FileExistsError):
        bundles.export_project(source, "source-project", destination)
    assert destination.read_bytes() == b"preserve"
    link = tmp_path / "link.zip"
    link.symlink_to(destination)
    with pytest.raises(FileExistsError):
        bundles.export_project(source, "source-project", link)
    assert link.is_symlink()
    assert not list(tmp_path.glob(".mds-bundle-*"))


def test_export_fsync_failure_has_no_successful_publication_and_cleans_stage(tmp_path, service_factory, monkeypatch):
    source = service_factory("source")
    _seed(source)
    destination = tmp_path / "portable.zip"
    real_fsync = os.fsync
    failed = False

    def fail_once(descriptor):
        nonlocal failed
        if not failed and stat.S_ISREG(os.fstat(descriptor).st_mode):
            failed = True
            raise OSError("injected bundle fsync failure")
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", fail_once)
    with pytest.raises(OSError, match="bundle fsync failure"):
        bundles.export_project(source, "source-project", destination)
    assert not destination.exists()
    assert not list(tmp_path.glob(".mds-bundle-*"))


def test_export_postpublication_sync_failure_preserves_complete_archive_without_receipt(
    tmp_path, service_factory, monkeypatch,
):
    source = service_factory("source")
    _seed(source)
    destination = tmp_path / "portable.zip"
    real_link, real_fsync = os.link, os.fsync
    published, failed = False, False

    def record_link(*args, **kwargs):
        nonlocal published
        real_link(*args, **kwargs)
        published = True

    def fail_once(descriptor):
        nonlocal failed
        if published and not failed:
            failed = True
            raise OSError("injected post-publication failure")
        real_fsync(descriptor)

    monkeypatch.setattr(os, "link", record_link)
    monkeypatch.setattr(os, "fsync", fail_once)
    with pytest.raises(OSError, match="post-publication failure"):
        bundles.export_project(source, "source-project", destination)
    with zipfile.ZipFile(destination) as archive:
        assert archive.testzip() is None
    assert not list(tmp_path.glob(".mds-bundle-*"))


def test_import_asset_failure_does_not_create_any_project_or_heads(tmp_path, service_factory, monkeypatch):
    target = service_factory("target")
    path = tmp_path / "portable.zip"
    _write_archive(path, _manifest(target))

    def fail_put(*args, **kwargs):
        raise OSError("injected asset I/O failure")

    monkeypatch.setattr(target.assets, "put", fail_put)
    assert bundles.verify_project_bundle(path)["asset_count"] == 1
    _reject_import(target, path)


def test_source_archive_mutation_before_commit_is_rejected(tmp_path, service_factory, monkeypatch):
    target = service_factory("target")
    path = tmp_path / "portable.zip"
    _write_archive(path, _manifest(target))
    real_put = target.assets.put

    def changing_source(*args, **kwargs):
        result = real_put(*args, **kwargs)
        with path.open("ab") as writer:
            writer.write(b"changed")
        return result

    monkeypatch.setattr(target.assets, "put", changing_source)
    _reject_import(target, path)


def test_read_only_verification_rejects_archive_mutation(tmp_path, service_factory, monkeypatch):
    path = tmp_path / "portable.zip"
    _write_archive(path, _manifest(service_factory("source")))
    real_verify = bundles._verify_object

    def changing_source(*args):
        real_verify(*args)
        with path.open("ab") as writer:
            writer.write(b"changed")

    monkeypatch.setattr(bundles, "_verify_object", changing_source)
    with pytest.raises(bundles.BundleError, match="source changed"):
        bundles.verify_project_bundle(path)


def test_aggregate_limit_counts_multiple_distinct_objects(tmp_path, service_factory, monkeypatch):
    target = service_factory("target")
    manifest = _manifest(target, data=b"aaaa")
    second_data = b"bbbb"
    second = hashlib.sha256(second_data).hexdigest()
    manifest["assets"].append({"sha256": second, "size_bytes": len(second_data)})
    resource = manifest["resources"][0]
    resource["assets"].append(second)
    resource["source_digest"] = content_digest(resource["payload"], tuple(sorted(resource["assets"])))
    path = tmp_path / "invalid.zip"
    _write_archive(path, manifest, data=b"aaaa", extra=[(f"objects/{second}", second_data)])
    monkeypatch.setattr(bundles, "MAX_ASSET_BYTES", 4)
    monkeypatch.setattr(bundles, "MAX_TOTAL_ASSET_BYTES", 6)
    _reject(target, path)


def test_missing_manifest_and_empty_project_export_are_rejected(tmp_path, service_factory):
    target = service_factory("target")
    path = tmp_path / "invalid.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("objects/" + "a" * 64, b"artifact")
    _reject(target, path)
    target.catalog.create_project("No saved resources", project_id="empty")
    destination = tmp_path / "empty.zip"
    with pytest.raises(ValueError):
        bundles.export_project(target, "empty", destination)
    assert not destination.exists()
