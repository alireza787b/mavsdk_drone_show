"""File-backed catalog and synthetic node integration, including restart and stale work."""
from contextlib import contextmanager
import zipfile

import pytest

from catalog_bundle import inspect_bundle
from catalog_reconnect_store import CatalogReconnectStore
from fixture_artifacts import SAMPLE
from reconnect_store import Action, Conflict, ReconnectStore
from src.project_data.assets import AssetStore
from src.project_data.bundles import import_project, verify_project_bundle
from src.project_data.catalog import ProjectCatalog
from src.project_data.library_review import review_saved_project, set_saved_project_archive
from src.project_data.service import ProjectService


@contextmanager
def library(root, mode="sitl"):
    catalog = ProjectCatalog(root / mode / "projects" / "catalog.sqlite3")
    try:
        yield ProjectService(catalog, AssetStore(root / mode / "assets"))
    finally:
        catalog.close()


@pytest.fixture
def station(tmp_path):
    with library(tmp_path / "library") as service:
        import_project(service, SAMPLE, actor="test", new_project_id="alpha")
        yield CatalogReconnectStore(tmp_path / "station", service)


def act(store, action, **fields):
    state = store.snapshot()
    if action.endswith("_saved") and state.get("catalogEnabled"):
        fields = {"mode": state["mode"], "library_id": state["libraryId"], **fields}
    return store.apply(Action(action=action, generation=state["generation"], **fields))


def node(store, device="H1"):
    return next(n for n in store.snapshot()["nodes"] if n["id"] == device)


def head(store, project="alpha"):
    return store.service.get_resource(project, "fleet-plan")


def assign(store, targets=("H1",), *, record=None, **options):
    row = record if record is not None else head(store)
    return act(store, "assign_saved", project_id=row["project_id"], revision=row["revision"],
               digest=row["digest"], targets=list(targets), **options)


def edit(store, callsign, *, remove_third=False):
    row = head(store)
    payload = row["payload"]["data"]
    for item in payload["fleet"]:
        item["callsign"] = f"{callsign}-{item['hw_id']}"
    if remove_third:
        payload.update(fleet=payload["fleet"][:2], swarm=payload["swarm"][:2])
    return store.service.save_resource("alpha", "fleet-plan", payload,
        actor="test", expected_revision=row["revision"], asset_digests=tuple(row["assets"]))


def finish(store):
    for _ in range(5):
        store.tick()


def test_selected_members_receive_pinned_content_after_newer_edit_and_restart(station):
    initial = head(station)
    accepted = assign(station, ("H1", "H2"))
    assert accepted["nodes"][1]["state"] == "offline"
    assert node(station, "H3")["desired"]["revision"] is None
    stage = station.artifacts.node_dir("H1") / "pending.zip"
    station.tick()
    assert stage.exists()
    edit(station, "newer")
    fresh = CatalogReconnectStore(station.root, station.service)
    finish(fresh)
    assert not stage.exists()
    one = node(fresh)["lastVerified"]
    assert one["callsign"] == "SITL-01" and one["data"] == initial["digest"]
    assert node(fresh, "H2")["lastVerified"] is None
    act(fresh, "reconnect", node="H2", unknown=True)
    finish(fresh)
    assert node(fresh, "H2")["lastVerified"] is None
    act(fresh, "reconnect", node="H2")
    act(fresh, "address", node="H2", choice="reported")
    finish(fresh)
    two = node(fresh, "H2")["lastVerified"]
    assert two["projectId"] == "alpha" and two["revision"] == 1 and two["callsign"] == "SITL-02"
    assert two["packageDigest"] == one["packageDigest"] and two["jobId"] != one["jobId"]
    path = station.artifacts.node_dir("H2") / (two["packageDigest"] + ".zip")
    assert verify_project_bundle(path, expected_snapshot_digest=two["packageDigest"])["asset_count"] == 1
    with zipfile.ZipFile(path) as archive:
        assert archive.read("objects/" + initial["assets"][0])
    assert node(fresh, "H3")["lastVerified"] is None


def test_stale_request_replacement_cancel_and_delayed_receipt(station):
    old = head(station)
    assign(station, ("H1", "H2"))
    station.tick()
    scratch = station.artifacts.node_dir("H1") / "pending.zip"
    assert scratch.is_file()
    late = station._readback(node(station), node(station)["desired"], scratch)
    edit(station, "next")
    before = station.snapshot()
    with pytest.raises(Conflict, match="changed"):
        assign(station, record=old, replace_pending=True)
    with pytest.raises(Conflict, match="Confirm replacement"):
        assign(station, ("H1", "H2"))
    assert station.snapshot() == before and scratch.is_file()

    # Reassign the *same* bytes after cancellation. Both commands and
    # delayed proof must still refer to the particular reviewed job.
    stale_command = Action(action="cancel_saved", node="H1", generation=before["generation"])
    assign(station, ("H1", "H2"), replace_pending=True)
    assert not scratch.exists()
    with pytest.raises(Conflict, match="changed"):
        station.apply(stale_command)
    station.tick()
    with pytest.raises(Conflict, match="superseded"):
        station._record(node(station), late)
    current = node(station)
    same_revision_receipt = station._readback(current, current["desired"], scratch)
    act(station, "cancel_saved", node="H1")
    assert node(station)["state"] == "unverified" and not scratch.exists()
    assign(station)
    with pytest.raises(Conflict, match="superseded"):
        station._record(node(station), same_revision_receipt)
    assert node(station, "H2")["canCancel"]


def test_failed_stage_cancel_rollback_and_software_are_independent(station):
    assign(station)
    finish(station)
    first = node(station)["lastVerified"]
    edit(station, "second")
    act(station, "fault", node="H1", track="data")
    assign(station)
    finish(station)
    assert node(station)["state"] == "failed"
    assert node(station)["lastVerified"] == first
    act(station, "cancel_saved", node="H1")
    finish(station)
    assert node(station)["state"] == "verified" and not node(station)["canRollback"]
    assign(station)
    finish(station)
    second = node(station)["lastVerified"]
    assert second["revision"] == 2 and node(station)["previousVerified"]["revision"] == 1
    edit(station, "third")
    act(station, "assign", scope="software")
    act(station, "rollback_saved", node="H1")
    finish(station)
    restored = node(station)
    assert restored["software"] == station.releases[1]
    assert restored["lastVerified"]["data"] == first["data"] and restored["previousVerified"] == second
    assert restored["lastVerified"]["jobId"] != first["jobId"]
    assert head(station)["revision"] == 3


def test_membership_visibility_and_additional_unreviewed_head(station, monkeypatch):
    edit(station, "trimmed", remove_third=True)
    before = station.snapshot()
    with pytest.raises(Conflict, match="absent"):
        assign(station, ("H1", "H3"))
    assert station.snapshot() == before
    import catalog_bundle
    export = catalog_bundle.export_project

    def archive_during_export(*args, **kwargs):
        result = export(*args, **kwargs)
        _, tag = review_saved_project(station.service.catalog, "alpha")
        set_saved_project_archive(station.service.catalog, "alpha", True, expected_tag=tag, actor="test")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(catalog_bundle, "export_project", archive_during_export)
        with pytest.raises(Conflict, match="visibility"):
            assign(station)
    with pytest.raises(Conflict, match="archived"):
        assign(station)
    _, tag = review_saved_project(station.service.catalog, "alpha")
    set_saved_project_archive(station.service.catalog, "alpha", False, expected_tag=tag, actor="test")
    station.service.save_resource("alpha", "fleet", [], expected_revision=None, actor="test")
    with pytest.raises(Conflict, match="one default fleet-plan head"):
        assign(station)
    assert station.snapshot() == before


def test_same_bytes_other_project_wrong_reader_and_wrong_library(station, tmp_path):
    assign(station)
    finish(station)
    import_project(station.service, SAMPLE, actor="test", new_project_id="beta")
    copy = head(station, "beta")
    assert copy["digest"] == head(station)["digest"]
    before = station.snapshot()
    with pytest.raises(Conflict, match="another saved project"):
        assign(station, ("H1", "H2"), record=copy)
    assert before == station.snapshot()
    assign(station, ("H3",), record=copy)
    finish(station)
    three = node(station, "H3")["lastVerified"]
    with pytest.raises(ValueError, match="another project"):
        inspect_bundle(station.artifacts.node_dir("H3") / (three["packageDigest"] + ".zip"),
                       {**three, "projectId": "alpha"})
    with station._connection(write=True) as db:
        session = station._load(db)
        session["nodes"][1]["consumerVersion"] = 2
        station._save(db, session)
    with pytest.raises(Conflict, match="compatible version"):
        assign(station, ("H2",))
    with library(tmp_path / "other") as service, pytest.raises(Conflict, match="different project library"):
        CatalogReconnectStore(station.root, service)
    with library(tmp_path / "other", "real") as service, pytest.raises(Conflict, match="SITL"):
        CatalogReconnectStore(tmp_path / "fresh", service)


def test_bad_schema_limit_and_legacy_isolation(station, tmp_path, monkeypatch):
    import catalog_bundle
    with monkeypatch.context() as patch:
        patch.setattr(catalog_bundle, "MAX_ARCHIVE_BYTES", 512)
        with pytest.raises(Conflict, match="size limit"):
            assign(station)
    row = head(station)
    row["payload"]["schema_version"] = 2
    record = station.service.catalog.save_revision("alpha", "fleet-plan", row["payload"],
                                                   expected_revision=1, actor="test")
    with pytest.raises(Conflict, match="schema version"):
        assign(station, record=record)
    with pytest.raises(Conflict, match="catalog rehearsal"):
        act(ReconnectStore(tmp_path / "legacy"), "assign_saved", targets=["H1"])


def test_wrong_review_scope_never_exports_or_cancels(station, monkeypatch):
    import catalog_reconnect_store

    assign(station)
    state = station.snapshot()

    def unexpected(*_):
        pytest.fail("Cross-library request reached project export")

    monkeypatch.setattr(catalog_reconnect_store, "freeze", unexpected)
    for action in ("assign_saved", "cancel_saved", "rollback_saved"):
        with pytest.raises(Conflict, match="library or mode"):
            act(station, action, library_id="f" * 64, node="H1")
        with pytest.raises(Conflict, match="library or mode"):
            act(station, action, mode="real", node="H1")
    assert station.snapshot() == state
    with pytest.raises(Conflict, match="saved-project library"):
        ReconnectStore(station.root)


def test_lost_scratch_recovers_and_corrupt_release_fails_before_final_readback(station):
    assign(station)
    station.tick()
    scratch = station.artifacts.node_dir("H1") / "pending.zip"
    scratch.unlink()
    fresh = CatalogReconnectStore(station.root, station.service)
    fresh.tick()
    assert node(fresh)["done"] == 1
    fresh.tick()
    fresh.tick()
    before = node(fresh)
    assert before["done"] == 3
    (fresh.artifacts.node_dir("H1") / before["software"]).write_bytes(b"wrong marker")
    fresh.tick()
    failed = node(fresh)
    assert failed["lastVerified"] is None and failed["softwareState"] == "failed"
    act(fresh, "retry", node="H1")
    finish(fresh)
    assert node(fresh)["lastVerified"]["data"] == head(fresh)["digest"]
