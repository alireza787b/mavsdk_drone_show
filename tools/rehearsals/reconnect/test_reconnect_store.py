"""Offline fixture tests; each case gets an independent catalog and filesystem."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import subprocess
import threading

from fastapi import FastAPI
import httpx
import pytest

from fixture_artifacts import verify_project_bundle
from reconnect_store import Action, Conflict, ReconnectStore, make_reconnect_router


@pytest.fixture
def store(tmp_path):
    return ReconnectStore(tmp_path)


def apply(store, action, **fields):
    return store.apply(Action(action=action, generation=store.snapshot()["generation"], **fields))


def row(store, device="H2"):
    return next(node for node in store.snapshot()["nodes"] if node["id"] == device)


def drain(store, limit=6):
    for _ in range(limit):
        store.tick()


def test_offline_catchup_reports_two_independent_verified_artifacts(store):
    initial = store.snapshot()
    desired = apply(store, "assign", callsign="Équipe 2")["desired"]
    assert initial["desired"]["data"] != desired["data"]
    assert initial["desired"]["software"] != desired["software"]
    drain(store)
    assert row(store)["revision"] == 1
    assert row(store, "H1")["revision"] == 2
    apply(store, "reconnect", node="H2")
    assert row(store)["state"] == "address"
    apply(store, "address", node="H2", choice="reported")
    store.tick()
    assert row(store)["softwareState"] == "verified" and row(store)["data"] == initial["desired"]["data"]
    drain(store)
    assert row(store)["state"] == "failed"
    assert row(store)["dataState"] == "failed"
    assert row(store)["done"] == 2 and not row(store)["faultArmed"]
    apply(store, "retry", node="H2")
    assert row(store)["softwareState"] == "verified" and row(store)["done"] == 1
    drain(store)
    node = row(store)
    assert node["state"] == "verified" and node["callsign"] == "Équipe 2"
    derived = verify_project_bundle(store.artifacts.node_dir("H2") / (node["data"] + ".zip"))
    assert derived["portable_content_digest"] == desired["data"] == node["data"]
    assert store.artifacts.git("rev-parse", "refs/heads/demo-main").decode().strip() == node["software"]
    assert store.artifacts.version_file(node["software"]) == (store.artifacts.node_dir("H2") / node["software"]).read_bytes()


def test_unknown_identity_no_delivery_even_when_ip_and_hardware_match(store):
    apply(store, "assign")
    apply(store, "reconnect", node="H2", unknown=True)
    assert row(store)["state"] == "identity"
    with pytest.raises(Conflict):
        apply(store, "address", node="H2", choice="gcs")
    with pytest.raises(Conflict):
        apply(store, "retry", node="H2")
    drain(store)
    assert row(store)["revision"] == 1
    apply(store, "reconnect", node="H2")
    assert row(store)["state"] == "address"
    assert row(store)["reportedUuid"] == row(store)["enrolledUuid"]


@pytest.mark.parametrize(("choice", "ip", "expected"), [
    ("gcs", None, "192.0.2.22"), ("reported", None, "192.0.2.42"), ("custom", "192.0.2.62", "192.0.2.62"),
])
def test_address_choices_require_observed_bound_peer(store, choice, ip, expected):
    apply(store, "reconnect", node="H2")
    with pytest.raises(Conflict, match="belongs to H1"):
        apply(store, "address", node="H2", choice="custom", ip="192.0.2.21")
    with pytest.raises(Conflict, match="no matching enrolled"):
        apply(store, "address", node="H2", choice="custom", ip="192.0.2.100")
    with pytest.raises(Conflict, match="valid IP"):
        apply(store, "address", node="H2", choice="custom", ip="example.test:9")
    with pytest.raises(Conflict, match="no matching enrolled"):
        apply(store, "address", node="H2", choice="custom", ip="192.0.2.63")
    apply(store, "address", node="H2", choice=choice, ip=ip)
    assert row(store)["configuredIp"] == expected and row(store)["reportedIp"] == "192.0.2.42"


def test_lost_update_race_only_one_revision_committed(store):
    gate = threading.Barrier(2)
    generation = store.snapshot()["generation"]

    def assign(name):
        gate.wait(timeout=4)
        try:
            store.apply(Action(action="assign", generation=generation, callsign=name))
            return name
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(assign, ["Red", "Blue"]))
    desired = store.snapshot()["desired"]
    assert [v for v in results if v] == [desired["callsign"]]
    assert desired["revision"] == 2


def test_reset_never_reuses_command_generation(store):
    prior = store.snapshot()["generation"]
    apply(store, "assign")
    after_reset = apply(store, "reset")
    assert after_reset["desired"]["revision"] == 1
    assert after_reset["generation"] == prior + 2
    with pytest.raises(Conflict):
        store.apply(Action(action="assign", generation=prior))


def test_restart_and_supersession_midtransfer(store):
    second = apply(store, "assign", callsign="Second")["desired"]
    store.tick()
    store.tick()
    assert (store.artifacts.node_dir("H1") / "pending.zip").exists()
    fresh = ReconnectStore(store.root)
    assert row(fresh, "H1")["done"] == 2
    third = apply(fresh, "assign", callsign="Third")["desired"]
    drain(fresh)
    assert third["software"] == second["software"]
    assert row(fresh, "H1")["callsign"] == "Third"
    assert row(fresh, "H1")["data"] == third["data"] != second["data"]
    assert row(fresh, "H2")["revision"] == 1
    apply(fresh, "fault", node="H2", track="none")
    apply(fresh, "reconnect", node="H2")
    apply(fresh, "address", node="H2", choice="reported")
    drain(fresh)
    assert row(fresh)["data"] == third["data"]


def test_restart_after_staging_resumes_and_detects_corruption(store):
    initial = store.snapshot()["desired"]["data"]
    apply(store, "assign")
    store.tick()
    store.tick()
    path = store.artifacts.node_dir("H1")
    (path / "pending.zip").write_bytes(b"damaged")
    restarted = ReconnectStore(store.root)
    drain(restarted)
    assert row(restarted, "H1")["state"] == "failed"
    assert row(restarted, "H1")["data"] == initial
    assert verify_project_bundle(path / (initial + ".zip"))["portable_content_digest"] == initial
    apply(restarted, "retry", node="H1")
    drain(restarted)
    assert row(restarted, "H1")["state"] == "verified"


def test_independent_tracks_and_software_fault(store):
    first = store.snapshot()["desired"]
    data_change = apply(store, "assign", scope="data", callsign="Independent")["desired"]
    assert data_change["software"] == first["software"] and data_change["data"] != first["data"]
    drain(store)
    apply(store, "fault", node="H1", track="software")
    release = apply(store, "assign", scope="software")["desired"]
    assert release["software"] != first["software"] and release["data"] == data_change["data"]
    drain(store)
    assert row(store, "H1")["softwareState"] == "failed" and row(store, "H1")["dataState"] == "verified"
    with pytest.raises(Conflict, match="already assigned"):
        apply(store, "assign", scope="software")
    apply(store, "retry", node="H1")
    drain(store)
    assert row(store, "H1")["state"] == "verified"


def test_git_object_failure_surfaces_per_node_and_worker_remains_usable(store, monkeypatch):
    apply(store, "assign")
    with monkeypatch.context() as patch:
        def missing(_):
            raise subprocess.CalledProcessError(1, ["git", "show"])
        patch.setattr(store.artifacts, "version_file", missing)
        store.tick()
        assert row(store, "H1")["softwareState"] == "failed"
    apply(store, "retry", node="H1")
    drain(store)
    assert row(store, "H1")["state"] == "verified"


def test_api_refuses_stale_actions_and_get_is_observation(store):
    async def run():
        app = FastAPI()
        app.include_router(make_reconnect_router(store))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            url = "/api/rehearsal/reconnect"
            initial = (await client.get(url)).json()
            assert initial == (await client.get(url)).json()
            payload = {"action": "assign", "generation": initial["generation"]}
            assert (await client.post(url + "/actions", json=payload)).status_code == 200
            stale = await client.post(url + "/actions", json=payload)
            assert stale.status_code == 409 and stale.json()["detail"]
            assert (await client.post(url + "/actions", json={"action": "assign"})).status_code == 422
    asyncio.run(run())
