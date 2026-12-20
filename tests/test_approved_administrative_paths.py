"""Approved transport through real managed-sidecar routes and the PX4 job engine."""
import json
from types import SimpleNamespace

import httpx
import pytest
import requests
from fastapi import FastAPI

import api_routes.fleet_sidecars as sidecars
from px4_param_jobs import Px4ParamJobEngine
from px4_param_journal import ParamJobConflict
from src.drone_api_routes import DRONE_PX4_PARAMS_PATCH_APPLY_ROUTE, DRONE_PX4_PARAMS_SNAPSHOT_REFRESH_ROUTE
from src.endpoint_paths import identity_headers
from tests.test_gcs_fleet_sidecars_routes import _make_deps, MUTATION_HEADERS
from tests.test_gcs_px4_param_jobs import FakeVehicleTransport, await_terminal, prepare, request_for
from tests.test_mds_logging.test_log_proxy_approved_paths import proxy  # noqa: F401


@pytest.mark.parametrize("outcome", ["saved", "lost", "changed"])
async def test_real_managed_sidecar_review_and_apply_use_frozen_approved_path(
    proxy, tmp_path, monkeypatch, outcome,
):
    sidecar_dir = tmp_path / "sidecars"
    sidecar_dir.mkdir(mode=0o700)
    for name, value in (("smart-wifi-manager.json", {"profiles": [{"id": "test", "ssid": "Synthetic"}]}),
                        ("smart-wifi-manager.policy.json", {"node_modes": {}})):
        path = sidecar_dir / name
        path.write_text(json.dumps(value))
        path.chmod(0o600)
    monkeypatch.setenv("MDS_FLEET_SIDECAR_DIR", str(sidecar_dir))
    monkeypatch.setenv("MDS_FLEET_OPS_MUTATION_TOKEN", MUTATION_HEADERS["x-fleet-ops-token"])
    monkeypatch.setattr(sidecars, "_jobs", {})
    station_root = tmp_path / "station"
    station_root.mkdir()
    deps = _make_deps(station_root)
    deps.load_config = lambda: [{"hw_id": "1", "pos_id": 1, "ip": proxy.approval.primary_ip}]
    app = FastAPI()
    app.include_router(sidecars.create_fleet_sidecars_router(deps))

    def native(request):
        assert request.url.host == proxy.approval.backup_ip
        assert request.headers["X-MDS-Target-Process"] == proxy.native.process_boot_id
        body = json.loads(request.content)
        assert "/managed-profiles/" in request.url.path
        if request.url.path.endswith("/import"):
            assert body["dry_run"] is True
            response = {"managed_profile": True, "dry_run_id": "synthetic-plan", "confirmation_token": "node-approval"}
        else:
            assert request.url.path.endswith("/apply")
            assert body["dry_run_id"] == "synthetic-plan" and body["confirmation"]["token"] == "node-approval"
            if outcome == "lost":
                raise httpx.ReadTimeout("apply reply lost", request=request)
            response = {"managed_profile": True, "applied": True}
        return httpx.Response(200, json=response, headers=identity_headers(proxy.native))

    proxy.serve = native
    route = "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile"
    async with proxy.real_client(transport=httpx.ASGITransport(app=app), base_url="http://station") as browser:
        review = await browser.post(route + "/dry-run", headers=MUTATION_HEADERS, json={"node_ids": ["1"]})
        assert review.status_code == 200 and review.json()["results"]["1"]["ok"], review.text
        job = sidecars._jobs[review.json()["job_id"]]
        assert job["reviewed_connections"] == {"1": proxy.approval.revision}
        if outcome == "changed":
            proxy.current = proxy.approval.model_copy(update={"revision": "3" * 64})
        payload = {"dry_run_id": job["job_id"], "confirmation": {
            "acknowledged_risks": True, "confirmation_token": review.json()["confirmation_token"]}}
        response = await browser.post(route + "/apply", headers=MUTATION_HEADERS, json=payload)
        assert response.status_code == 200, response.text
        result = response.json()["results"]["1"]
        replay = await browser.post(route + "/apply", headers=MUTATION_HEADERS, json=payload)
        assert replay.status_code == 409
    if outcome == "saved":
        assert result["ok"] and result["result"]["applied"]
    elif outcome == "lost":
        assert not result["ok"] and result["outcome"] == "unknown"
    else:
        assert not result["ok"] and "connection changed" in result["error"]
    assert len(proxy.calls) == (1 if outcome == "changed" else 2)


def test_native_sidecar_dry_run_cannot_be_relabelled_with_a_later_revision(proxy, tmp_path, monkeypatch):
    from fastapi import HTTPException

    native = sidecars._post_sidecar
    def changed_after_reply(*args):
        reply = native(*args)
        proxy.current = proxy.approval.model_copy(update={"revision": "3" * 64})
        return reply

    monkeypatch.setattr(sidecars, "_post_sidecar", changed_after_reply)
    proxy.serve = lambda request: httpx.Response(200, json={"dry_run_id": "ready", "confirmation_token": "one"},
                                                 headers=identity_headers(proxy.native))
    deps = _make_deps(tmp_path)
    with pytest.raises(HTTPException, match="connection changed") as rejected:
        sidecars._review_sidecar(deps, "smart-wifi-manager",
            {"hw_id": "1", "ip": proxy.approval.primary_ip}, {"dry_run": True})
    assert rejected.value.status_code == 409
    assert len(proxy.calls) == 1 and proxy.calls[0].url.host == proxy.approval.backup_ip


@pytest.mark.parametrize("outcome", ["verified", "lost", "changed"])
def test_real_parameter_job_uses_approved_snapshot_and_never_redispatches(
    proxy, tmp_path, outcome,
):
    deps = SimpleNamespace(Params=SimpleNamespace(GCS_COMMAND_STATE_DIR=str(tmp_path / "params"),
        runtime_mode="sitl", sim_mode=True, gcs_api_port=5030, drone_api_port=7070,
        PX4_PARAMETER_DEFAULT_COMPONENT_ID=1, PX4_PARAMETER_HTTP_TIMEOUT_SEC=1),
        load_config=lambda: [{"hw_id": "1", "ip": proxy.approval.primary_ip}], log_system_error=lambda *args: None)
    vehicle = FakeVehicleTransport()
    vehicle.timeout_after_write = outcome == "lost"

    def native(request):
        assert (request.url.host, request.headers["X-MDS-Target-Process"]) == (
            proxy.approval.backup_ip, proxy.native.process_boot_id)
        try:
            result = vehicle(request.method.lower(), str(request.url), timeout_sec=1, payload=json.loads(request.content))
        except requests.Timeout as exc:
            raise httpx.ReadTimeout(str(exc), request=request) from exc
        return httpx.Response(200, json=result, headers=identity_headers(proxy.native))

    proxy.serve = native
    engine = Px4ParamJobEngine(deps)
    try:
        review = prepare(engine)
        assert not review.blocked
        assert engine.journal.get_review(review.review_id)["dispatch"]["1"]["connection_revision"] == proxy.approval.revision
        if outcome == "changed":
            proxy.current = proxy.approval.model_copy(update={"revision": "4" * 64})
            with pytest.raises(ParamJobConflict, match="connection changed"):
                engine.submit(request_for(review))
            assert [request.url.path for request in proxy.calls] == [DRONE_PX4_PARAMS_SNAPSHOT_REFRESH_ROUTE]
            return
        accepted = engine.submit(request_for(review))
        job = await_terminal(engine, accepted.job_id)
        repeat = engine.submit(request_for(review))
        assert repeat.job_id == accepted.job_id
        assert [request.url.path for request in proxy.calls].count(DRONE_PX4_PARAMS_PATCH_APPLY_ROUTE) == 1
        native_patch, = vehicle.patch_calls
        assert native_patch["expected_hw_id"] == "1"
        assert native_patch["entries"][0]["expected_current_value"] == 1
        if outcome == "verified":
            assert job.status == "completed" and job.results[0].outcome == "verified"
        else:
            assert job.results[0].outcome == "unknown" and vehicle.values["1"] == 2
    finally:
        engine.close()
