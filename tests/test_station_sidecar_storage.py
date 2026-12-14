"""Exercise the local Fleet Ops cutover through station CLI and API entry points."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from api_routes import fleet_sidecars
from tests.test_gcs_fleet_sidecars_routes import MUTATION_HEADERS, _client, _make_deps


ROOT = Path(__file__).resolve().parents[1]
API = "/api/v1/fleet/sidecars"
WIFI = "smart-wifi-manager"
MAVLINK = "mavlink-anywhere"
WIFI_SOURCE = f"config/fleet-profiles/{WIFI}/config.json"
WIFI_FALLBACK = f"deployment/connectivity/{WIFI}/profile.json"
MAVLINK_SOURCE = f"deployment/{MAVLINK}/profile.json"
WIFI_POLICY = f"data/fleet-sidecar-policy/{WIFI}.json"
SECRET = "synthetic-sidecar-password-test-value"


def _write_json(root, relative, payload):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    return path


def _digests(root):
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


def _prepare(checkout, data, *flags, succeeds=True):
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools/mds_station_data.py"), "prepare-sidecars",
         "--station-root", str(checkout), "--data-root", str(data), *flags],
        cwd=checkout, capture_output=True, text=True, timeout=30,
    )
    assert (result.returncode == 0) == succeeds, result.stdout + result.stderr
    assert SECRET not in result.stdout + result.stderr


def _get(client, url):
    response = client.get(url)
    assert response.status_code == 200, response.text
    assert SECRET not in response.text
    return response.json()


def _policy_confirmation(client):
    preview = client.post(f"{API}/{WIFI}/policy/dry-run", headers=MUTATION_HEADERS,
                          json={"node_ids": ["1"], "mode": "observe"})
    assert preview.status_code == 200, preview.text
    return {
        "dry_run_id": preview.json()["job_id"],
        "confirmation": {
            "acknowledged_risks": True,
            "confirmation_token": preview.json()["confirmation_token"],
        },
    }


@pytest.fixture(autouse=True)
def isolate_sidecars(monkeypatch):
    def reject_companion_request(*args, **kwargs):
        pytest.fail("Station sidecar storage called a companion")

    monkeypatch.delenv("MDS_FLEET_SIDECAR_DIR", raising=False)
    monkeypatch.setattr(fleet_sidecars, "_post_sidecar", reject_companion_request)


@pytest.fixture
def legacy(tmp_path):
    checkout = tmp_path / "synthetic checkout"
    _write_json(checkout, WIFI_SOURCE, {
        "mode": "fleet-merge", "profiles": [
            {"id": "field", "ssid": "Field", "priority": 90, "password": SECRET},
        ],
    })
    _write_json(checkout, WIFI_FALLBACK, {"profiles": [{"id": "shadowed", "ssid": "Shadowed"}]})
    _write_json(checkout, MAVLINK_SOURCE, {
        "endpoints": [
            {"name": "ground", "type": "UdpEndpoint", "mode": "normal",
             "address": "192.0.2.1", "port": 14550},
        ],
    })
    _write_json(checkout, WIFI_POLICY, {
        "schema": "mds.sidecar_profile.v1", "sidecar": WIFI,
        "node_modes": {"1": {"mode": "local"}, "2": {"mode": "fleet-strict"}},
    })
    _write_json(checkout, "data/unrelated.json", {"private": SECRET})
    return checkout


def test_stopped_cutover_policy_save_and_restore(tmp_path, legacy, monkeypatch):
    data = tmp_path / "station data"
    volume = data / "fleet-sidecars"
    old_files = _digests(legacy)
    old_client = _client(_make_deps(legacy), monkeypatch)
    old_baselines = {sidecar: _get(old_client, f"{API}/{sidecar}/baseline")
                     for sidecar in (WIFI, MAVLINK)}
    assert old_baselines[WIFI]["profiles"][0]["id"] == "field"
    assert old_baselines[MAVLINK]["endpoints"][0]["name"] == "ground"
    old_row = _get(old_client, f"{API}/{WIFI}/nodes/1")
    assert old_row["station_policy_mode"] == "local"

    original_modes = {path: path.stat().st_mode & 0o777 for path in [legacy, *legacy.rglob("*")]}
    for path in original_modes:
        path.chmod(0o555 if path.is_dir() else 0o444)
    try:
        if os.geteuid() != 0:
            with pytest.raises(PermissionError):
                (legacy / "write-probe").touch()
            with pytest.raises(PermissionError):
                (legacy / WIFI_SOURCE).write_bytes(b"write-probe")
        _prepare(legacy, data)
        assert not data.exists()
        assert _digests(legacy) == old_files
        _prepare(legacy, data, "--first-install", succeeds=False)
        assert not volume.exists()
        _prepare(legacy, data, "--services-stopped")
        managed_files = _digests(volume)
        assert managed_files.keys() == {
            f"{WIFI}.json", f"{WIFI}.policy.json", f"{MAVLINK}.json", f"{MAVLINK}.policy.json",
        }
        assert managed_files[f"{WIFI}.json"] == old_files[WIFI_SOURCE]
        assert managed_files[f"{MAVLINK}.json"] == old_files[MAVLINK_SOURCE]
        assert managed_files[f"{WIFI}.policy.json"] == old_files[WIFI_POLICY]
        _prepare(legacy, data, "--services-stopped")
        _prepare(legacy, data, "--first-install")
        assert _digests(volume) == managed_files

        monkeypatch.setenv("MDS_FLEET_SIDECAR_DIR", str(volume))
        client = _client(_make_deps(legacy), monkeypatch)
        for sidecar, baseline in old_baselines.items():
            assert _get(client, f"{API}/{sidecar}/baseline") == {
                **baseline, "path": f"fleet-sidecars/{sidecar}.json", "editable": True,
            }
        assert _get(client, f"{API}/{WIFI}")["rows"][0]["station_policy_mode"] == "local"

        confirmation = _policy_confirmation(client)
        assert _digests(volume) == managed_files
        denied = client.post(f"{API}/{WIFI}/policy/apply", json=confirmation)
        assert denied.status_code == 403
        assert _digests(volume) == managed_files
        saved = client.post(f"{API}/{WIFI}/policy/apply", headers=MUTATION_HEADERS, json=confirmation)
        assert saved.status_code == 200, saved.text
        updated = _digests(volume)
        assert updated.keys() == managed_files.keys()
        assert {file for file in updated if updated[file] != managed_files[file]} == {f"{WIFI}.policy.json"}
        policy = json.loads((volume / f"{WIFI}.policy.json").read_text(encoding="utf-8"))
        assert policy["node_modes"]["1"]["mode"] == "observe"
        assert policy["node_modes"]["2"]["mode"] == "fleet-strict"
        assert _digests(legacy) == old_files
    finally:
        for path, mode in original_modes.items():
            path.chmod(mode)

    restored = tmp_path / "restored data" / "fleet-sidecars"
    shutil.copytree(volume, restored)
    volume.rename(data / "retired-sidecars")
    replacement = tmp_path / "replacement checkout"
    replacement.mkdir()
    monkeypatch.setenv("MDS_FLEET_SIDECAR_DIR", str(restored))
    restarted_client = _client(_make_deps(replacement), monkeypatch)
    restored_sidecars = _get(restarted_client, API)["sidecars"]
    for sidecar, baseline in old_baselines.items():
        assert restored_sidecars[sidecar]["baseline"]["hash"] == baseline["hash"]
    row = _get(restarted_client, f"{API}/{WIFI}/nodes/1")
    assert row["station_policy_mode"] == row["mode"] == "observe"
    assert row["reported_policy_mode"] == old_row["reported_policy_mode"] == "fleet-merge"
    assert _digests(restored) == updated
    assert not list(replacement.iterdir())


def test_first_install_initializes_empty_sidecar_storage(tmp_path, monkeypatch):
    checkout = tmp_path / "fresh"
    checkout.mkdir()
    data = tmp_path / "data"
    _prepare(checkout, data, "--first-install")
    volume = data / "fleet-sidecars"
    monkeypatch.setenv("MDS_FLEET_SIDECAR_DIR", str(volume))
    client = _client(_make_deps(checkout), monkeypatch)
    for sidecar in (WIFI, MAVLINK):
        assert json.loads((volume / f"{sidecar}.json").read_bytes()) is None
        assert json.loads((volume / f"{sidecar}.policy.json").read_bytes())["node_modes"] == {}
        assert _get(client, f"{API}/{sidecar}/baseline")["present"] is False
        assert _get(client, f"{API}/{sidecar}/nodes/1")["station_policy_mode"] is None
    assert not list(checkout.iterdir())


@pytest.mark.parametrize("filename,endpoint", [
    (f"{WIFI}.json", f"{API}/{WIFI}/baseline"),
    (f"{WIFI}.policy.json", f"{API}/{WIFI}/nodes/1"),
])
@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_damaged_managed_storage_never_falls_back(tmp_path, legacy, monkeypatch, filename, endpoint, damage):
    data = tmp_path / "data"
    _prepare(legacy, data, "--services-stopped")
    volume = data / "fleet-sidecars"
    monkeypatch.setenv("MDS_FLEET_SIDECAR_DIR", str(volume))
    client = _client(_make_deps(legacy), monkeypatch)
    assert _get(client, endpoint)
    if damage == "missing":
        (volume / filename).unlink()
    else:
        (volume / filename).write_text('{"broken": "' + SECRET, encoding="utf-8")
    old_files, managed_files = _digests(legacy), _digests(volume)
    response = client.get(endpoint)
    assert response.status_code == 503
    assert str(legacy) not in response.text
    assert str(volume) not in response.text
    assert SECRET not in response.text
    if filename.endswith(".policy.json"):
        response = client.post(f"{API}/{WIFI}/policy/apply", headers=MUTATION_HEADERS,
                               json=_policy_confirmation(client))
        assert response.status_code == 503
        assert SECRET not in response.text
    assert _digests(volume) == managed_files
    assert _digests(legacy) == old_files


@pytest.mark.parametrize("changed", ["source", "destination"])
def test_divergent_cutover_retry_preserves_both_copies(tmp_path, legacy, changed):
    data = tmp_path / "data"
    volume = data / "fleet-sidecars"
    _prepare(legacy, data, "--services-stopped")
    root, relative = (legacy, WIFI_SOURCE) if changed == "source" else (volume, f"{WIFI}.json")
    _write_json(root, relative, {"profiles": [{"id": "changed", "ssid": "Changed", "password": SECRET}]})
    old_files, managed_files = _digests(legacy), _digests(volume)
    _prepare(legacy, data, "--services-stopped", succeeds=False)
    assert _digests(legacy) == old_files
    assert _digests(volume) == managed_files


def test_concurrent_station_policy_saves_preserve_each_row(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from src.fleet_sidecar_store import FleetSidecarStore

    checkout, data = tmp_path / "software", tmp_path / "data"
    checkout.mkdir()
    _prepare(checkout, data, "--first-install")
    monkeypatch.setenv("MDS_FLEET_SIDECAR_DIR", str(data / "fleet-sidecars"))
    rows = {str(n): {"mode": "observe"} for n in range(12)}

    def save(row):
        FleetSidecarStore(checkout).update_policy(WIFI, {row: rows[row]})

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(save, rows))
    assert FleetSidecarStore(checkout).policy(WIFI)["node_modes"] == rows


def test_cutover_refuses_ambiguous_source_and_preserves_old_records(tmp_path, legacy):
    source = legacy / WIFI_SOURCE
    data = tmp_path / "data"
    source.write_text('{"profiles":[],"profiles":[]}')
    _prepare(legacy, data, "--services-stopped", succeeds=False)
    assert not (data / "fleet-sidecars").exists()
    source.unlink()
    source.symlink_to(legacy / WIFI_FALLBACK)
    _prepare(legacy, data, "--services-stopped", succeeds=False)
    assert not (data / "fleet-sidecars").exists()
    assert source.is_symlink()


def test_copy_and_import_reviewed_profiles_use_managed_storage(tmp_path, legacy, monkeypatch):
    data = tmp_path / 'station data'
    _prepare(legacy, data, "--services-stopped")
    volume = data / 'fleet-sidecars'
    monkeypatch.setenv('MDS_FLEET_SIDECAR_DIR', str(volume))
    checkout_before = _digests(legacy)
    client = _client(_make_deps(legacy), monkeypatch)
    calls = []

    def copy_profile(deps, sidecar, node, action, payload):
        calls.append((sidecar, node['hw_id'], action))
        return {'schema': fleet_sidecars.SIDECAR_SCHEMA, 'backend': WIFI, 'profile': {
            'version': 1, 'interface': 'source-radio', 'scan_interval_sec': 15,
            'profiles': [{'id': 'field', 'ssid': 'Field', 'password': 'source-only-secret',
                          'password_file': '/source-only/path', 'priority': 80},
                         {'id': 'guest', 'ssid': 'Guest', 'password': 'source-only-secret'}],
        }}

    monkeypatch.setattr(fleet_sidecars, '_post_sidecar', copy_profile)

    def review(sidecar, **source):
        response = client.post(f'{API}/{sidecar}/baseline/review', headers=MUTATION_HEADERS, json=source)
        assert response.status_code == 200, response.text
        assert all(value not in response.text for value in (SECRET, 'source-only', 'baseline_revision'))
        return response.json()

    def save(sidecar, draft):
        return client.post(f'{API}/{sidecar}/baseline/save', headers=MUTATION_HEADERS, json={
            'dry_run_id': draft['job_id'], 'confirmation': {
                'acknowledged_risks': True, 'confirmation_token': draft['confirmation_token'],
            },
        })

    original = _digests(volume)
    wifi = review(WIFI, node_id='1')
    assert wifi['proposed']['profile_count'] == 2
    assert _digests(volume) == original
    persisted_result = save(WIFI, wifi)
    assert persisted_result.status_code == 200, persisted_result.text
    assert persisted_result.json()['editable']
    saved = volume / f'{WIFI}.json'
    stored = json.loads(saved.read_text())
    assert 'interface' not in stored
    assert stored['profiles'][0]['password'] == SECRET
    assert 'password' not in stored['profiles'][1]
    assert saved.stat().st_mode & 0o777 == 0o600
    assert save(WIFI, wifi).status_code == 409
    portable = _get(client, f'{API}/{WIFI}/baseline/export')
    assert portable['backend'] == WIFI
    assert all('password' not in row and 'password_file' not in row for row in portable['profile']['profiles'])
    assert save(WIFI, review(WIFI, profile=portable)).status_code == 200
    assert json.loads(saved.read_text()) == stored

    mavlink = review(MAVLINK, profile={
        'schemaVersion': '1', 'kind': 'mavlink-anywhere-profile', 'metadata': {'hostname': 'source-board'},
        'endpoints': [{'name': 'serial', 'type': 'UartEndpoint', 'device': '/dev/source-only'},
                      {'name': 'input', 'type': 'UdpEndpoint', 'mode': 'server', 'address': '0.0.0.0', 'port': 14540},
                      {'name': 'ground', 'type': 'UdpEndpoint', 'mode': 'normal', 'address': '192.0.2.1', 'port': 14550}],
    })
    assert [endpoint['name'] for endpoint in mavlink['proposed']['endpoints']] == ['ground']
    assert save(MAVLINK, mavlink).status_code == 200
    assert 'source-board' not in (volume / f'{MAVLINK}.json').read_text()
    stale = review(WIFI, profile={'profiles': [{'id': 'field', 'ssid': 'Field', 'priority': 60}]})
    stored['profiles'][0]['password'] = 'updated-private-value'
    saved.write_text(json.dumps(stored))
    before_conflict = _digests(volume)
    assert save(WIFI, stale).status_code == 409
    assert _digests(volume) == before_conflict
    assert calls == [(WIFI, '1', 'promote-reference-draft')]
    assert _digests(legacy) == checkout_before


def test_baseline_review_rejects_bad_inputs_and_copy_offline(tmp_path, legacy, monkeypatch):
    data = tmp_path / 'station data'
    _prepare(legacy, data, "--services-stopped")
    monkeypatch.setenv('MDS_FLEET_SIDECAR_DIR', str(data / 'fleet-sidecars'))
    deps = _make_deps(legacy)
    deps.get_all_heartbeats = lambda: {'1': {'timestamp': 1}}
    client = _client(deps, monkeypatch)
    route = f'{API}/{WIFI}/baseline/review'
    assert client.post(route, json={'node_id': '1'}).status_code == 403
    assert client.post(route, headers=MUTATION_HEADERS, json={'node_id': '1'}).status_code == 409
    invalid = {'profiles': [{'id': 'a', 'ssid': 'One'}, {'id': 'a', 'ssid': 'Two'}]}
    assert client.post(route, headers=MUTATION_HEADERS, json={'profile': invalid}).status_code == 400


def test_wifi_network_editor_rotates_password_without_reusing_it_for_a_new_ssid(tmp_path, legacy, monkeypatch):
    data = tmp_path / 'station data'
    _prepare(legacy, data, '--services-stopped')
    volume = data / 'fleet-sidecars'
    monkeypatch.setenv('MDS_FLEET_SIDECAR_DIR', str(volume))
    client = _client(_make_deps(legacy), monkeypatch)
    route = f'{API}/{WIFI}/baseline'
    new_password = 'new-fixture-passphrase'

    def edit(ssid, **updates):
        review = client.post(f'{route}/review', headers=MUTATION_HEADERS, json={'wifi_network': {
            'network_id': 'field', 'ssid': ssid, 'priority': 70, 'autoconnect': False, **updates,
        }})
        assert review.status_code == 200, review.text
        draft = review.json()
        assert draft['credential_changed'] == ('password' in updates)
        checked = client.get(f"{API}/jobs/{draft['job_id']}")
        for response in (review, checked):
            assert new_password not in response.text
            assert SECRET not in response.text
        saved = client.post(f'{route}/save', headers=MUTATION_HEADERS, json={
            'dry_run_id': draft['job_id'], 'confirmation': {
                'acknowledged_risks': True, 'confirmation_token': draft['confirmation_token'],
            },
        })
        assert saved.status_code == 200, saved.text
        assert new_password not in saved.text
        return json.loads((volume / f'{WIFI}.json').read_text())['profiles'][0]

    changed = edit('Field', password=new_password)
    assert changed['id'] == 'field' and changed['password'] == new_password
    assert changed['autoconnect'] is False
    assert new_password not in client.get(f'{route}/export').text
    renamed = edit('New field')
    assert renamed['id'] != 'field' and renamed['ssid'] == 'New field' and 'password' not in renamed
