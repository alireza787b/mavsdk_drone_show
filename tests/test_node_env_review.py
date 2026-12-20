"""Reviewed native settings using isolated processes' identity inputs and local ASGI requests."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from src.drone_api_routes import DRONE_ENV_ROUTE
from src.settings.node_env_api import create_node_env_router
from src.settings.runtime import reset_preloaded_local_env_state
from tests.conftest import SyncASGITestClient


LEVEL = "MDS_LOG_LEVEL"
SIZE = "MDS_LOG_MAX_SIZE_MB"
ONLINE_DOCS = "MDS_PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED"


def test_follower_gains_review_save_and_running_readback(companion):
    client, path, _, running = companion
    keys = ('MDS_SMART_SWARM_POSITION_GAIN', 'MDS_SMART_SWARM_VELOCITY_GAIN')
    running['params'] = SimpleNamespace(SMART_SWARM_POSITION_GAIN=0.5, SMART_SWARM_KV=0.35)
    request = review(client, **dict(zip(keys, (0.8, 0))))
    preview = client.patch(DRONE_ENV_ROUTE, json=dict(request, dry_run=True))
    assert preview.status_code == 200 and not path.exists()
    assert preview.json()['restart_required']
    assert client.patch(DRONE_ENV_ROUTE, json=request).status_code == 200
    entries = {item['name']: item for item in client.get(DRONE_ENV_ROUTE).json()['values']}
    assert [float(entries[key]['value']) for key in keys] == [0.8, 0]
    assert [float(entries[key]['effective_value']) for key in keys] == [0.5, 0.35]
    env = {key: value for key, value in os.environ.items() if not key.startswith('MDS_')}
    env.update(MDS_LOCAL_ENV_FILE=str(path), MDS_MODE='sitl', MDS_LOG_DIR=str(path.parent / 'logs'))
    result = subprocess.run([sys.executable, '-c',
        'import json; from src.params import Params; print(json.dumps([Params.SMART_SWARM_POSITION_GAIN, Params.SMART_SWARM_KV]))'],
        env=env, capture_output=True, text=True, check=True, timeout=20)
    assert json.loads(result.stdout) == [0.8, 0]
    running['params'] = SimpleNamespace(SMART_SWARM_POSITION_GAIN=0.8, SMART_SWARM_KV=0)
    entries = {item['name']: item for item in client.get(DRONE_ENV_ROUTE).json()['values']}
    assert [float(entries[key]['effective_value']) for key in keys] == [0.8, 0]
    before = path.read_bytes()
    for bad in (-1, 'nan', 'inf', True):
        req = review(client, **{keys[0]: bad})
        assert client.patch(DRONE_ENV_ROUTE, json=req).status_code == 422
        assert path.read_bytes() == before


@pytest.mark.parametrize('suffix,default,proposed', [
    ('HORIZONTAL_SPEED_M_S', 5.0, 4.0), ('VERTICAL_SPEED_M_S', 0.75, 0.5),
    ('ACCELERATION_M_S2', 1.0, 0.8), ('JERK_M_S3', 2.0, 1.5),
])
def test_follower_motion_envelope_is_portable_validated_and_restart_bound(companion, suffix, default, proposed):
    from src.project_data.settings_preset import preset_settings

    client, path, _, running = companion
    attr = 'SMART_SWARM_MAX_' + suffix
    key = 'MDS_' + attr
    metadata = {entry['name']: entry for entry in preset_settings()}
    assert metadata[key]['exclusive_minimum'] == 0
    assert float(metadata[key]['default']) == default
    running['params'] = SimpleNamespace(**{attr: default})
    request = review(client, **{key: proposed})
    assert client.patch(DRONE_ENV_ROUTE, json=dict(request, dry_run=True)).json()['restart_required']
    assert not path.exists()
    assert client.patch(DRONE_ENV_ROUTE, json=request).status_code == 200
    entry = next(item for item in client.get(DRONE_ENV_ROUTE).json()['values'] if item['name'] == key)
    assert float(entry['value']) == proposed
    assert float(entry['effective_value']) == default
    env = {name: value for name, value in os.environ.items() if not name.startswith('MDS_')}
    env.update(MDS_LOCAL_ENV_FILE=str(path), MDS_MODE='sitl', MDS_LOG_DIR=str(path.parent / 'logs'))
    result = subprocess.run([sys.executable, '-c',
        f'from src.params import Params; print(Params.{attr})'],
        env=env, capture_output=True, text=True, check=True, timeout=20)
    assert float(result.stdout) == proposed
    before = path.read_bytes()
    for bad in (0, -1, 'nan', 'inf', True):
        assert client.patch(DRONE_ENV_ROUTE, json=review(client, **{key: bad})).status_code == 422
        assert path.read_bytes() == before


@pytest.mark.parametrize('method', ['PATCH', 'PUT'])
def test_related_swarm_edits_validate_the_saved_baseline_and_keep_failed_writes_atomic(companion, method):
    client, path, _, _ = companion
    stable = 'MDS_SMART_SWARM_LEADER_RECOVERY_STABLE_SEC'
    wait = 'MDS_SMART_SWARM_LEADER_RECOVERY_WAIT_SEC'
    def send(updates, dry_run=False):
        payload = review(client, **updates) if method == 'PATCH' else {'updates': updates}
        return client.request(method, DRONE_ENV_ROUTE, json=dict(payload, dry_run=dry_run))
    assert send({stable: 3, wait: 12}).status_code == 200
    before = path.read_bytes()
    for dry in (False, True):
        response = send({wait: 2}, dry)
        assert response.status_code == 422
        assert 'Stable recovery' in response.json()['detail']
        assert path.read_bytes() == before
    assert send({stable: 1, wait: 2}, True).status_code == 200
    assert path.read_bytes() == before
    assert send({stable: 1, wait: 2}).status_code == 200
    assert 'MDS_SMART_SWARM_LEADER_RECOVERY_WAIT_SEC=2.0' in path.read_text()


@pytest.mark.parametrize('method', ['PATCH', 'PUT'])
def test_precision_policy_review_uses_saved_baseline_and_rejects_bad_write_atomically(companion, method):
    client, path, _, running = companion
    running['params'] = SimpleNamespace(PRECISION_MOVE_DEFAULT_SPEED_MPS=1.5)
    speed, maximum = 'MDS_PRECISION_MOVE_DEFAULT_SPEED_MPS', 'MDS_PRECISION_MOVE_MAX_SPEED_MPS'
    def send(updates, dry_run=False):
        payload = review(client, **updates) if method == 'PATCH' else {'updates': updates}
        return client.request(method, DRONE_ENV_ROUTE, json=dict(payload, dry_run=dry_run))
    assert send({speed: 3, maximum: 6}).status_code == 200
    before = path.read_bytes()
    for dry in (False, True):
        response = send({maximum: 2}, dry)
        assert response.status_code == 422 and 'default speed' in response.json()['detail']
        assert path.read_bytes() == before
    entries = {item['name']: item for item in client.get(DRONE_ENV_ROUTE).json()['values']}
    assert entries[speed]['value'] == '3.0' and entries[speed]['effective_value'] == '1.5'
    env = {key: value for key, value in os.environ.items() if not key.startswith('MDS_')}
    env.update(MDS_LOCAL_ENV_FILE=str(path), MDS_MODE='sitl', MDS_LOG_DIR=str(path.parent / 'logs'))
    result = subprocess.run([sys.executable, '-c',
        'import json; from src.params import Params; print(json.dumps([Params.PRECISION_MOVE_DEFAULT_SPEED_MPS, Params.PRECISION_MOVE_MAX_SPEED_MPS]))'],
        env=env, capture_output=True, text=True, check=True, timeout=20)
    assert json.loads(result.stdout) == [3, 6]


def test_unrelated_native_edit_can_repair_a_file_containing_old_invalid_swarm_settings(companion):
    client, path, _, _ = companion
    path.write_text('MDS_SMART_SWARM_LEADER_RECOVERY_WAIT_SEC=0\n')
    assert client.patch(DRONE_ENV_ROUTE, json=review(client, MDS_LOG_LEVEL='DEBUG')).status_code == 200


def test_typed_swarm_policy_saved_file_is_read_by_a_fresh_companion(companion):
    client, path, _, running = companion
    running['params'] = SimpleNamespace(SMART_SWARM_STATE_STREAM_RATE_HZ=15, SMART_SWARM_USE_REALTIME_STREAM=True)
    updates = {'MDS_SMART_SWARM_STATE_STREAM_RATE_HZ': 5, 'MDS_SMART_SWARM_USE_REALTIME_STREAM': False,
               'MDS_SMART_SWARM_LEADER_LOSS_STRATEGY': 'HOLD'}
    assert client.patch(DRONE_ENV_ROUTE, json=review(client, **updates)).status_code == 200
    entries = {item['name']: item for item in client.get(DRONE_ENV_ROUTE).json()['values']}
    assert entries['MDS_SMART_SWARM_USE_REALTIME_STREAM']['effective_value'] == 'true'
    assert entries['MDS_SMART_SWARM_USE_REALTIME_STREAM']['value'] == 'false'
    env = {key: value for key, value in os.environ.items() if not key.startswith('MDS_')}
    env.update(MDS_LOCAL_ENV_FILE=str(path), MDS_MODE='sitl', MDS_LOG_DIR=str(path.parent / 'logs'))
    result = subprocess.run([sys.executable, '-c',
        'import json; from src.params import Params; print(json.dumps([Params.SMART_SWARM_STATE_STREAM_RATE_HZ, Params.SMART_SWARM_USE_REALTIME_STREAM, Params.SMART_SWARM_LEADER_LOSS_STRATEGY]))'],
        env=env, capture_output=True, text=True, check=True, timeout=20)
    assert json.loads(result.stdout) == [5, False, 'hold']


def test_shaping_profile_native_save_and_fresh_process_readback(companion):
    client, path, _, running = companion
    proposed = {'LEADER_VELOCITY_FEEDFORWARD': 0, 'MAX_YAW_RATE_DEG_S': 20,
        'CAPTURE_HORIZONTAL_M': 3, 'CAPTURE_VERTICAL_M': 2, 'CAPTURE_STABLE_SEC': 2,
        'TRACKING_HORIZONTAL_M': 8, 'TRACKING_VERTICAL_M': 4,
        'POSITION_DEADBAND_M': 0, 'VERTICAL_DEADBAND_M': 0,
        'POSITION_FILTER_TIME_CONSTANT_SEC': 0.5, 'POSITION_SOFTENING_M': 5,
        'VERTICAL_SOFTENING_M': 3, 'LEADER_ELECTION_COOLDOWN_SEC': 0}
    running['params'] = SimpleNamespace(SMART_SWARM_LEADER_VELOCITY_FEEDFORWARD=1.0)
    updates = {'MDS_SMART_SWARM_' + key: value for key, value in proposed.items()}
    assert client.patch(DRONE_ENV_ROUTE, json=dict(review(client, **updates), dry_run=True)).status_code == 200
    assert not path.exists()
    assert client.patch(DRONE_ENV_ROUTE, json=review(client, **updates)).status_code == 200
    entries = {item['name']: item for item in client.get(DRONE_ENV_ROUTE).json()['values']}
    assert entries['MDS_SMART_SWARM_LEADER_VELOCITY_FEEDFORWARD']['value'] == '0.0'
    assert entries['MDS_SMART_SWARM_LEADER_VELOCITY_FEEDFORWARD']['effective_value'] == '1.0'
    before = path.read_bytes()
    invalid = review(client, MDS_SMART_SWARM_TRACKING_HORIZONTAL_M=2)
    assert client.patch(DRONE_ENV_ROUTE, json=invalid).status_code == 422
    assert path.read_bytes() == before
    env = {key: value for key, value in os.environ.items() if not key.startswith('MDS_')}
    env.update(MDS_LOCAL_ENV_FILE=str(path), MDS_MODE='sitl', MDS_LOG_DIR=str(path.parent / 'logs'))
    script = 'import json; from src.params import Params; names = ' + repr(list(proposed)) + '; print(json.dumps({key: getattr(Params, "SMART_SWARM_" + key) for key in names}))'
    result = subprocess.run([sys.executable, '-c', script], env=env, capture_output=True, text=True, check=True, timeout=20)
    assert json.loads(result.stdout) == proposed


@pytest.fixture
def companion(tmp_path, monkeypatch):
    reset_preloaded_local_env_state()
    path = tmp_path / "local.env"
    manifest = tmp_path / "node_identity.json"
    manifest.write_text(json.dumps({"hw_id": 11, "node_uuid": "test-companion"}))
    monkeypatch.setenv("MDS_HW_ID", "11")
    monkeypatch.setenv("MDS_MODE", "sitl")
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(path))
    monkeypatch.setenv("MDS_NODE_IDENTITY_FILE", str(manifest))
    running = {"hw_id": 11}
    monkeypatch.setattr("src.settings.env_status.running_console_log_level", lambda: running.get("console"))
    app = FastAPI()
    app.include_router(create_node_env_router(lambda: running["hw_id"], running_params=lambda: running.get("params")))
    yield SyncASGITestClient(app), path, manifest, running
    reset_preloaded_local_env_state()


def review(client, **updates):
    snapshot = client.get(DRONE_ENV_ROUTE).json()
    return dict(expected_hw_id=snapshot["hw_id"], expected_revision=snapshot["revision"], updates=updates)


def test_show_choices_review_save_restart_and_running_values(companion):
    client, path, _, running = companion
    correction, climb = 'MDS_SHOW_INITIAL_POSITION_CORRECTION', 'MDS_SHOW_INITIAL_CLIMB_MODE'
    running['params'] = SimpleNamespace(ENABLE_INITIAL_POSITION_CORRECTION=False, INITIAL_CLIMB_MODE='BODY_VELOCITY')
    change = review(client, **{correction: True, climb: 'LOCAL_NED'})
    preview = client.patch(DRONE_ENV_ROUTE, json=dict(change, dry_run=True))
    assert preview.status_code == 200 and preview.json()['restart_required'] and not path.exists()
    assert client.patch(DRONE_ENV_ROUTE, json=change).status_code == 200
    entries = {item['name']: item for item in client.get(DRONE_ENV_ROUTE).json()['values']}
    assert [entries[key]['value'] for key in (correction, climb)] == ['true', 'LOCAL_NED']
    assert [entries[key]['effective_value'] for key in (correction, climb)] == ['false', 'BODY_VELOCITY']
    assert all(entries[key]['group_label'] == 'Drone Show' for key in (correction, climb))
    env = {name: value for name, value in os.environ.items() if not name.startswith('MDS_')}
    env.update(MDS_LOCAL_ENV_FILE=str(path), MDS_MODE='sitl', MDS_LOG_DIR=str(path.parent / 'logs'))
    result = subprocess.run([sys.executable, '-c',
        'import json;from src.params import Params;print(json.dumps(dict('
        'ENABLE_INITIAL_POSITION_CORRECTION=Params.ENABLE_INITIAL_POSITION_CORRECTION,'
        'INITIAL_CLIMB_MODE=Params.INITIAL_CLIMB_MODE)))'],
        env=env, capture_output=True, text=True, check=True, timeout=20)
    running['params'] = SimpleNamespace(**json.loads(result.stdout))
    entries = {item['name']: item for item in client.get(DRONE_ENV_ROUTE).json()['values']}
    assert [entries[key]['effective_value'] for key in (correction, climb)] == ['true', 'LOCAL_NED']
    before = path.read_bytes()
    assert client.patch(DRONE_ENV_ROUTE, json=review(client, **{climb: 'GLOBAL'})).status_code == 422
    assert path.read_bytes() == before
    assert client.patch(DRONE_ENV_ROUTE, json=review(client, **{correction: False})).status_code == 200
    entries = {item['name']: item for item in client.get(DRONE_ENV_ROUTE).json()['values']}
    assert entries[correction]['value'] == 'false' and entries[correction]['effective_value'] == 'true'


def test_operator_view_get_includes_searchable_advanced_settings_for_this_node(companion):
    client, _, _, _ = companion
    response = client.get(DRONE_ENV_ROUTE, params={"include_hidden": "false"})
    assert response.status_code == 200
    entries = {item["name"]: item for item in response.json()["values"]}
    assert entries["MDS_ULOG_DOWNLOAD_MAX_JOBS"]["ui_visibility"] == "advanced"
    assert entries["MDS_ULOG_DOWNLOAD_MAX_JOBS"]["params_attribute"] == "ULOG_DOWNLOAD_MAX_JOBS"
    assert entries["MDS_LOG_LEVEL"]["group_label"] == "Logging"
    assert entries["MDS_PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED"]["group_label"] == "PX4"
    assert entries["MDS_PX4_PARAMETER_METADATA_CACHE_TTL_DAYS"]["params_attribute"] == "PX4_PARAMETER_METADATA_CACHE_TTL_DAYS"
    assert entries["MDS_PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES"]["params_attribute"] == "PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES"
    assert entries["MDS_LOG_LEVEL"].get("params_attribute") is None
    assert all(item["scope"] == "node" and item["ui_visibility"] != "hidden" for item in entries.values())
    assert "MDS_GCS_API_PORT" not in entries
    assert all(item["effective_value"] is None for item in entries.values())


@pytest.mark.parametrize("age, capacity, expected", [
    (0, 0, ("14", "4")),
    (0.01, -1, ("0.041666666666666664", "1")),
    ("bad", 1.5, ("14", "4")),
    (0.5, 2, ("0.5", "2")),
])
def test_docs_cache_readback_uses_serving_params_not_disk(companion, monkeypatch, age, capacity, expected):
    client, path, _, running = companion
    ttl = "MDS_PX4_PARAMETER_METADATA_CACHE_TTL_DAYS"
    maximum = "MDS_PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES"
    running["params"] = SimpleNamespace(
        PX4_PARAMETER_METADATA_CACHE_TTL_DAYS=age,
        PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES=capacity,
    )
    path.write_text(f"{ttl}=50\n{maximum}=8\n")
    monkeypatch.setenv(ttl, "60")
    monkeypatch.setenv(maximum, "9")
    entries = {item["name"]: item for item in client.get(DRONE_ENV_ROUTE).json()["values"]}
    assert (entries[ttl]["value"], entries[maximum]["value"]) == ("50", "8")
    assert (entries[ttl]["effective_value"], entries[maximum]["effective_value"]) == expected
    assert all(entries[key]["effective_source"] == "running_companion" for key in (ttl, maximum))
    assert entries[ONLINE_DOCS]["effective_value"] == "true"
    assert all(entry["effective_value"] is None for key, entry in entries.items() if key not in (ttl, maximum, ONLINE_DOCS))
    running["hw_id"] = 12
    entries = client.get(DRONE_ENV_ROUTE).json()["values"]
    assert all(entry["effective_value"] is None for entry in entries)


def test_console_and_online_docs_readbacks_are_independent_of_saved_values(companion):
    client, path, _, running = companion
    path.write_text(f"{LEVEL}=DEBUG\n{ONLINE_DOCS}=true\n")
    running["console"] = "INFO"

    def values():
        return {row["name"]: row for row in client.get(DRONE_ENV_ROUTE).json()["values"]}

    entries = values()
    assert entries[LEVEL]["effective_value"] == "INFO"
    assert entries[ONLINE_DOCS]["effective_value"] is None
    running["params"] = SimpleNamespace(PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED="off")
    entries = values()
    assert (entries[LEVEL]["value"], entries[LEVEL]["effective_value"]) == ("DEBUG", "INFO")
    assert (entries[ONLINE_DOCS]["value"], entries[ONLINE_DOCS]["effective_value"]) == ("true", "false")
    assert all(entries[key]["effective_source"] == "running_companion" for key in (LEVEL, ONLINE_DOCS))
    del running["console"]
    entries = values()
    assert entries[LEVEL]["effective_value"] is None and entries[ONLINE_DOCS]["effective_value"] == "false"
    running.update(console="DEBUG", hw_id=99)
    assert all(row["effective_value"] is None for row in values().values())


@pytest.mark.parametrize("attribute,old,saved,expected", [
    ("ULOG_DOWNLOAD_MAX_JOBS", 8, 2, "2"),
    ("ULOG_DOWNLOAD_JOB_TTL_SEC", 1800.0, 900.5, "900.5"),
])
def test_ulog_retention_reports_saved_and_running_values(companion, attribute, old, saved, expected):
    client, path, _, running = companion
    key = f"MDS_{attribute}"
    running["params"] = SimpleNamespace(**{attribute: old})
    path.touch()

    def value():
        return next(row for row in client.get(DRONE_ENV_ROUTE).json()["values"] if row["name"] == key)

    request = review(client, **{key: saved})
    assert client.patch(DRONE_ENV_ROUTE, json=dict(request, dry_run=True)).status_code == 200
    assert client.patch(DRONE_ENV_ROUTE, json=request).status_code == 200
    receipt = value()
    assert (receipt["value"], receipt["effective_value"], receipt["effective_source"]) == (
        expected, str(old), "running_companion",
    )
    env = {name: value for name, value in os.environ.items() if not name.startswith("MDS_")}
    env.update(MDS_LOCAL_ENV_FILE=str(path), MDS_MODE="sitl", MDS_LOG_DIR=str(path.parent / "logs"),
               MDS_DEPLOYMENT_PROFILE_FILE=str(path.parent / "deployment.json"))
    result = subprocess.run(
        [sys.executable, "-c", f"from src.params import Params; print(Params.{attribute})"],
        env=env, capture_output=True, text=True, check=True, timeout=20,
    )
    running["params"] = SimpleNamespace(**{attribute: type(old)(result.stdout)})
    assert value()["effective_value"] == expected


def test_native_review_partial_save_keeps_baseline_secret_and_default_distinct(companion):
    client, path, _, _ = companion
    path.write_text(f"# mirror\nMDS_PRIVATE_TEST=test-secret\n{LEVEL}=INFO\nexport {LEVEL}=DEBUG # effective\n")
    original = path.read_bytes()
    req = review(client, **{SIZE: 100, LEVEL: "INFO"})
    preview = client.patch(DRONE_ENV_ROUTE, json=dict(req, dry_run=True))
    assert preview.status_code == 200 and path.read_bytes() == original
    plan = preview.json()
    assert plan["hw_id"] == "11" and plan["revision"] == req["expected_revision"]
    assert plan["changed_keys"] == []
    assert plan["changes"] == [
        dict(name=SIZE, before=None, before_present=False, after="100"),
        dict(name=LEVEL, before="DEBUG", before_present=True, after="INFO"),
    ]
    assert "test-secret" not in str([client.get(DRONE_ENV_ROUTE).json(), plan])
    saved = client.patch(DRONE_ENV_ROUTE, json=dict(req, updates={SIZE: "100"}))
    assert saved.status_code == 200
    assert saved.json()["changed_keys"] == [SIZE]
    assert saved.json()["revision"] == client.get(DRONE_ENV_ROUTE).json()["revision"] != plan["revision"]
    assert path.read_bytes() == original + b"\nMDS_LOG_MAX_SIZE_MB=100\n"
    noop = client.patch(DRONE_ENV_ROUTE, json=review(client, **{SIZE: 100})).json()
    assert noop["changes"] == [] and not noop["restart_required"]


def test_reviewed_docs_cache_preferences_read_back_on_next_start(companion):
    client, path, _, _ = companion
    ttl = "MDS_PX4_PARAMETER_METADATA_CACHE_TTL_DAYS"
    maximum = "MDS_PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES"
    original = "# existing node settings\n"
    path.write_text(original)

    # Import Params in a new process; the running process already imported it.
    env = {key: value for key, value in os.environ.items() if not key.startswith("MDS_")}
    env.update(MDS_LOCAL_ENV_FILE=str(path), MDS_MODE="sitl", MDS_LOG_DIR=str(path.parent / "logs"),
               MDS_DEPLOYMENT_PROFILE_FILE=str(path.parent / "deployment.json"))
    script = (
        "import json; from src.params import Params; "
        "print(json.dumps([Params.PX4_PARAMETER_METADATA_CACHE_TTL_DAYS, "
        "Params.PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES]))"
    )

    def next_start():
        result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True,
                                text=True, check=True, timeout=20)
        return json.loads(result.stdout)

    assert next_start() == [14.0, 4]
    req = review(client, **{ttl: 0.5, maximum: 2})
    for invalid in ({ttl: 0.01, maximum: 2}, {ttl: 0.5, maximum: 0}, {ttl: 0.5, maximum: 1.5}):
        for dry_run in (True, False):
            assert client.patch(DRONE_ENV_ROUTE, json=dict(req, updates=invalid, dry_run=dry_run)).status_code == 422
            assert path.read_text() == original

    preview = client.patch(DRONE_ENV_ROUTE, json=dict(req, dry_run=True))
    assert preview.status_code == 200 and path.read_text() == original
    assert preview.json()["changes"] == [
        dict(name=ttl, before=None, before_present=False, after="0.5"),
        dict(name=maximum, before=None, before_present=False, after="2"),
    ]
    assert preview.json()["apply_actions"] == ["restart_node_service"]
    assert preview.json()["restart_required"]

    saved = client.patch(DRONE_ENV_ROUTE, json=req)
    assert saved.status_code == 200
    assert saved.json()["changed_keys"] == [ttl, maximum]
    assert saved.json()["revision"] != req["expected_revision"]
    assert saved.json()["restart_required"]
    assert path.read_text().startswith(original)
    snapshot = client.get(DRONE_ENV_ROUTE).json()
    assert snapshot["revision"] == saved.json()["revision"]
    entries = {item["name"]: item for item in snapshot["values"]}
    assert [entries[key]["value"] for key in (ttl, maximum)] == ["0.5", "2"]
    assert next_start() == [0.5, 2]


def test_invalid_installed_log_size_can_be_reviewed_and_corrected(companion):
    client, path, _, _ = companion
    path.write_text(f"{SIZE}=-1\n")
    snapshot = client.get(DRONE_ENV_ROUTE).json()
    entry = next(item for item in snapshot["values"] if item["name"] == SIZE)
    assert entry["value"] == "-1" and entry["minimum"] == 0
    for dry_run in (True, False):
        result = client.patch(DRONE_ENV_ROUTE, json=dict(review(client, **{SIZE: -2}), dry_run=dry_run))
        assert result.status_code == 422
        assert path.read_text() == f"{SIZE}=-1\n"
    saved = client.patch(DRONE_ENV_ROUTE, json=review(client, **{SIZE: 0}))
    assert saved.status_code == 200 and saved.json()["changed_keys"] == [SIZE]
    assert path.read_text() == f"{SIZE}=0\n"


def test_retired_logging_key_is_preserved_and_excluded_from_reviewed_writes(companion):
    client, path, _, _ = companion
    legacy = "MDS_LOG_BACKUP_COUNT"
    original = f"{legacy}=20\n{LEVEL}=INFO\n"
    path.write_text(original)
    snapshot = client.get(DRONE_ENV_ROUTE).json()
    assert legacy in snapshot["deprecated_keys"]
    req = review(client, **{SIZE: 120, legacy: 22})
    for dry_run in (True, False):
        assert client.patch(DRONE_ENV_ROUTE, json=dict(req, dry_run=dry_run)).status_code == 422
        assert path.read_text() == original
    assert client.patch(DRONE_ENV_ROUTE, json=dict(req, updates={SIZE: 120})).status_code == 200
    assert path.read_text().startswith(original)


def test_native_patch_requires_guards_and_rejects_stale_file_mode_or_target(companion, monkeypatch):
    client, path, _, _ = companion
    req = review(client, **{SIZE: "101"})
    for key in ("expected_revision", "expected_hw_id"):
        partial = {field: value for field, value in req.items() if field != key}
        assert client.patch(DRONE_ENV_ROUTE, json=partial).status_code == 422
        assert client.patch(DRONE_ENV_ROUTE, json=dict(req, **{key: " "})).status_code == 422
    assert client.put(DRONE_ENV_ROUTE, json=req).status_code == 422
    assert client.patch(DRONE_ENV_ROUTE, json=dict(req, expected_hw_id="12")).status_code == 409
    assert client.patch(DRONE_ENV_ROUTE, json=dict(req, updates={"MDS_HW_ID": 12})).status_code == 422
    assert not path.exists()
    path.write_text("# external edit\n")
    for dry_run in (True, False):
        assert client.patch(DRONE_ENV_ROUTE, json=dict(req, dry_run=dry_run)).status_code == 409
    req = review(client, **{SIZE: "101"})
    monkeypatch.setenv("MDS_MODE", "real")
    assert client.patch(DRONE_ENV_ROUTE, json=req).status_code == 409
    monkeypatch.setenv("MDS_MODE", "sitl")
    second = path.with_name("second.env")
    second.write_bytes(path.read_bytes())
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(second))
    assert client.patch(DRONE_ENV_ROUTE, json=req).status_code == 409
    assert second.read_bytes() == path.read_bytes() == b"# external edit\n"


def test_native_identity_sources_must_identify_the_same_companion(companion, monkeypatch):
    client, path, manifest, running = companion
    req = review(client, **{SIZE: 101})
    manifest.write_text(json.dumps({"hw_id": "12", "node_uuid": "other"}))
    snapshot = client.get(DRONE_ENV_ROUTE).json()
    assert snapshot["hw_id"] is None and snapshot["revision"] is None
    assert client.patch(DRONE_ENV_ROUTE, json=req).status_code == 409
    manifest.write_text("invalid json")
    assert client.get(DRONE_ENV_ROUTE).json()["revision"] is None
    manifest.unlink()
    assert client.get(DRONE_ENV_ROUTE).json()["hw_id"] == "11"
    monkeypatch.delenv("MDS_HW_ID")
    assert client.get(DRONE_ENV_ROUTE).json()["revision"] is None
    assert client.patch(DRONE_ENV_ROUTE, json=req).status_code == 409

    path.write_text("MDS_HW_ID=9\nexport MDS_HW_ID=11\n")
    assert client.get(DRONE_ENV_ROUTE).json()["hw_id"] == "11"
    running["hw_id"] = 0
    assert client.get(DRONE_ENV_ROUTE).json()["revision"] is None


def test_same_config_path_is_bound_to_measured_id_and_manifest_uuid(companion, monkeypatch):
    client, path, manifest, running = companion
    req = review(client, **{SIZE: 102})
    original = manifest.read_text()
    monkeypatch.setenv("MDS_HW_ID", "12")
    running["hw_id"] = 12
    manifest.write_text(json.dumps({"hw_id": 12, "node_uuid": "other"}))
    snap = client.get(DRONE_ENV_ROUTE).json()
    assert snap["hw_id"] == "12" and snap["revision"] != req["expected_revision"]
    assert client.patch(DRONE_ENV_ROUTE, json=dict(req, expected_hw_id="12")).status_code == 409
    assert not path.exists()
    monkeypatch.setenv("MDS_HW_ID", "11")
    running["hw_id"] = 11
    manifest.write_text(original)
    monkeypatch.setattr("os.fsync", lambda fd: manifest.write_text(original.replace("test-companion", "replaced")))
    assert client.patch(DRONE_ENV_ROUTE, json=req).status_code == 409
    assert not path.exists()


def test_only_one_reviewed_node_writer_can_commit_same_revision(companion):
    client, path, _, _ = companion
    req = review(client)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda mb: client.patch(DRONE_ENV_ROUTE, json=dict(req, updates={SIZE: mb})),
                                (102, 103)))
    assert sorted(result.status_code for result in results) == [200, 409]
    winner = next(result.json() for result in results if result.status_code == 200)
    assert f"{SIZE}={winner['changes'][0]['after']}\n" in path.read_text()


def test_staged_receiver_checks_manifest_identity_and_mode_even_for_current_baseline(companion):
    client, path, _, _ = companion
    identity = {"node_uuid": "test-companion", "runtime_mode": "sitl"}
    assert client.get(DRONE_ENV_ROUTE).json()["node_uuid"] == identity["node_uuid"]
    body = review(client, MDS_PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES="8")
    for dry_run in (True, False):
        for changed in ({"node_uuid": "another"}, {"runtime_mode": "real"}):
            result = client.patch(DRONE_ENV_ROUTE, json=dict(body, dry_run=dry_run, expected_identity=identity | changed))
            assert result.status_code == 409 and not path.exists()
    result = client.patch(DRONE_ENV_ROUTE, json=dict(body, expected_identity=identity))
    assert result.status_code == 200
    assert {key: result.json()[key] for key in identity} == identity


def test_px4_access_saved_values_remain_distinct_from_serving_policy(companion):
    from tests.test_px4_access_settings import FIELDS
    client, path, _, running = companion
    running['params'] = SimpleNamespace(**{'PX4_PARAMETER_' + key: values[0] for key, values in FIELDS.items()})
    updates = {'MDS_PX4_PARAMETER_' + key: values[1] for key, values in FIELDS.items()}
    assert client.patch(DRONE_ENV_ROUTE, json=review(client, **updates)).status_code == 200
    before = path.read_bytes()
    invalid = review(client, MDS_PX4_PARAMETER_METADATA_FETCH_TIMEOUT_SEC=0.49)
    assert client.patch(DRONE_ENV_ROUTE, json=invalid).status_code == 422
    assert path.read_bytes() == before
    rows = {row['name']: row for row in client.get(DRONE_ENV_ROUTE).json()['values']}
    for suffix, (default, proposed) in FIELDS.items():
        entry = rows['MDS_PX4_PARAMETER_' + suffix]
        assert float(entry['value']) == proposed and float(entry['effective_value']) == default
        assert entry['effective_source'] == 'running_companion'
