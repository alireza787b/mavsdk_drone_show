from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.sitl_control_models import (
    SitlControlCreateInstanceRequest,
    SitlControlImageReleaseRequest,
    SitlControlInstanceActionRequest,
    SitlControlReconcileRequest,
)
from src.sitl_control_service import SitlControlService


class _FakeImage:
    def __init__(self, image_id: str, tags: list[str], *, size: int = 0, labels: dict[str, str] | None = None):
        self.id = image_id
        self.tags = list(tags)
        self.labels = dict(labels or {})
        self.attrs = {
            "Size": size,
            "Created": "2026-04-13T00:00:00Z",
        }


class _FakeContainerCollection:
    def __init__(self, containers):
        self._containers = list(containers)

    def list(self, all=False, sparse=False):  # noqa: A002 - docker SDK signature
        return list(self._containers)

    def get(self, name: str):
        for container in self._containers:
            if container.name == name:
                return container
        raise KeyError(name)


class _FakeImageCollection:
    def __init__(self, images):
        self._images = list(images)

    def list(self):
        return list(self._images)


class _FakeClient:
    def __init__(self, containers, images):
        self.containers = _FakeContainerCollection(containers)
        self.images = _FakeImageCollection(images)
        self.closed = False

    def ping(self):
        return True

    def version(self):
        return {"Version": "28.0.0", "ApiVersion": "1.47"}

    def close(self):
        self.closed = True


class _FakeContainer:
    def __init__(
        self,
        *,
        name: str,
        image: _FakeImage,
        env: dict[str, str] | None = None,
        status: str = "running",
        ip: str = "172.18.0.2",
        logs: str = "",
    ):
        self.name = name
        self.id = f"{name}-long-id"
        self.short_id = f"{name[:12]}-short"
        self.image = image
        self.status = status
        self._logs = logs.encode("utf-8")
        self._file_logs = {}
        self.restart_calls = 0
        self.remove_calls = 0
        env_list = [f"{key}={value}" for key, value in (env or {}).items()]
        self.attrs = {
            "Image": image.id,
            "Created": "2026-04-13T00:00:00Z",
            "Config": {
                "Env": env_list,
                "Labels": dict(image.labels),
            },
            "State": {
                "Status": status,
                "StartedAt": "2026-04-13T00:01:00Z",
                "FinishedAt": "0001-01-01T00:00:00Z",
                "Health": {"Status": "healthy"},
            },
            "HostConfig": {
                "RestartPolicy": {"Name": "unless-stopped"},
            },
            "NetworkSettings": {
                "Networks": {
                    "drone-network": {"IPAddress": ip},
                }
            },
        }

    def logs(self, stdout=True, stderr=True, timestamps=True, tail=200):
        del stdout, stderr, timestamps, tail
        return self._logs

    def exec_run(self, command):
        rendered = " ".join(command) if isinstance(command, (list, tuple)) else str(command)
        for path, content in self._file_logs.items():
            if path in rendered:
                return SimpleNamespace(exit_code=0, output=content.encode("utf-8"))
        return SimpleNamespace(exit_code=1, output=b"")

    def restart(self):
        self.restart_calls += 1
        self.status = "running"
        self.attrs["State"]["Status"] = "running"

    def remove(self, force=True):
        del force
        self.remove_calls += 1

    def reload(self):
        return None


def _make_service(tmp_path: Path, containers=None, images=None, *, sim_mode: bool = True) -> SitlControlService:
    socket_path = tmp_path / "docker.sock"
    socket_path.write_text("", encoding="utf-8")
    fake_client = _FakeClient(containers or [], images or [])
    params = SimpleNamespace(sim_mode=sim_mode)
    return SitlControlService(
        params,
        docker_socket_path=str(socket_path),
        client_factory=lambda: fake_client,
        repo_root=str(tmp_path),
    )


class _ImmediateOperationService(SitlControlService):
    def _launch_background_operation(self, *, target, name, args):
        del name
        target(*args)


def test_build_policy_and_host_summary_report_live_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("MDS_SITL_GIT_SYNC", raising=False)
    monkeypatch.delenv("MDS_SITL_REQUIREMENTS_SYNC", raising=False)
    monkeypatch.delenv("MDS_SITL_USE_HOST_STARTUP_SCRIPT", raising=False)
    service = _make_service(tmp_path)

    policy = service.build_policy()
    host = service.build_host_summary()

    assert policy.sim_mode is True
    assert policy.read_only is False
    assert policy.features.lifecycle_mutations is True
    assert policy.features.cleanup_removals is True
    assert policy.features.image_release is True
    assert policy.docker.daemon_reachable is True
    assert policy.defaults.default_git_sync is False
    assert policy.defaults.default_requirements_sync is False
    assert policy.defaults.default_use_host_startup_script is False
    assert policy.defaults.default_startup_script_source == "image_baked"
    assert host.host.docker.server_version == "28.0.0"
    assert host.host.disk_path == str(tmp_path)
    assert host.host.cpu_count_logical >= 0
    assert host.host.portainer_available is False


def test_build_policy_exposes_cleanup_only_capability_when_runtime_is_real(tmp_path):
    service = _make_service(tmp_path, sim_mode=False)

    policy = service.build_policy()

    assert policy.sim_mode is False
    assert policy.read_only is False
    assert policy.features.lifecycle_mutations is False
    assert policy.features.cleanup_removals is True
    assert policy.features.image_release is False


def test_build_policy_uses_deployment_default_image(tmp_path, monkeypatch):
    profile_file = tmp_path / "deployment.env"
    profile_file.write_text("MDS_DEFAULT_DOCKER_IMAGE=customer-mds-sitl:latest\n", encoding="utf-8")
    monkeypatch.setenv("MDS_DEPLOYMENT_PROFILE_FILE", str(profile_file))
    monkeypatch.delenv("MDS_DOCKER_IMAGE", raising=False)
    monkeypatch.delenv("MDS_DEFAULT_DOCKER_IMAGE", raising=False)
    service = _make_service(tmp_path)

    policy = service.build_policy()

    assert policy.defaults.default_image == "customer-mds-sitl:latest"


def test_list_images_and_instances_filter_to_mds_sitl_runtime(tmp_path):
    official = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        size=1024,
        labels={
            "mds.sitl.image.repo": "mavsdk-drone-show-sitl",
            "mds.sitl.image.version": "latest",
            "mds.sitl.image.branch": "main-candidate",
            "mds.sitl.image.commit": "abc1234",
        },
    )
    unrelated = _FakeImage("sha256:other", ["postgres:16"], size=2048)

    drone = _FakeContainer(
        name="drone-2",
        image=official,
        env={
            "MDS_BASE_DIR": "/root/mavsdk_drone_show",
            "MDS_BRANCH": "main-candidate",
            "MDS_REPO_URL": "https://github.com/alireza787b/mavsdk_drone_show.git",
            "MDS_SITL_GIT_SYNC": "true",
            "MDS_SITL_REQUIREMENTS_SYNC": "false",
            "MDS_SITL_USE_HOST_STARTUP_SCRIPT": "true",
        },
        logs="2026-04-13T01:00:00Z boot ok\n2026-04-13T01:00:02Z ready",
    )
    unrelated_container = _FakeContainer(name="db", image=unrelated, env={}, ip="172.18.0.50")

    service = _make_service(tmp_path, containers=[drone, unrelated_container], images=[official, unrelated])

    images = service.list_images()
    instances = service.list_instances()

    assert images.total_images == 1
    assert images.images[0].repo == "mavsdk-drone-show-sitl"
    assert images.images[0].commit == "abc1234"
    assert images.images[0].in_use_by_instances == 1

    assert instances.total_instances == 1
    assert instances.instances[0].name == "drone-2"
    assert instances.instances[0].hw_id == "2"
    assert instances.instances[0].pos_id_hint == 2
    assert instances.instances[0].git_sync_enabled is True
    assert instances.instances[0].requirements_sync_enabled is False
    assert instances.instances[0].startup_script_source == "host_override"
    assert instances.instances[0].ip_addresses["drone-network"] == "172.18.0.2"


def test_sparse_count_avoids_enriching_labelled_and_unrelated_containers(tmp_path):
    class Sparse:
        def __init__(self, name, labels):
            self.name = name
            self.attrs = {"Names": ["/" + name], "Labels": labels}
            self.reloads = 0

        def reload(self):
            self.reloads += 1
            self.attrs = {"Config": {"Env": ["MDS_BRANCH=main"]}}

        @property
        def image(self):
            raise AssertionError("A known identity does not require a Docker image inspection")

    labelled = Sparse("custom-name", {"mds.sitl.image.repo": "old"})
    other = Sparse("database", {})
    legacy = Sparse("drone-3", {})
    service = _make_service(tmp_path, containers=[labelled, other, legacy])
    assert service.count_instances() == 2
    assert [node.reloads for node in (labelled, other, legacy)] == [0, 0, 1]


def test_build_policy_uses_baked_startup_script_when_git_sync_is_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("MDS_SITL_GIT_SYNC", "false")
    monkeypatch.delenv("MDS_SITL_USE_HOST_STARTUP_SCRIPT", raising=False)
    service = _make_service(tmp_path)

    policy = service.build_policy()

    assert policy.defaults.default_git_sync is False
    assert policy.defaults.default_use_host_startup_script is False
    assert policy.defaults.default_startup_script_source == "image_baked"


def test_build_reconcile_env_defaults_host_startup_script_when_git_sync_enabled(tmp_path, monkeypatch):
    monkeypatch.delenv("MDS_SITL_USE_HOST_STARTUP_SCRIPT", raising=False)
    service = _make_service(tmp_path)

    env = service._build_reconcile_env(
        SitlControlReconcileRequest(
            target_count=4,
            start_id=1,
            start_ip=2,
            git_sync_enabled=True,
            requirements_sync_enabled=True,
        )
    )

    assert env["MDS_SITL_USE_HOST_STARTUP_SCRIPT"] == "true"


def test_build_create_env_keeps_explicit_baked_startup_override(tmp_path, monkeypatch):
    monkeypatch.setenv("MDS_SITL_USE_HOST_STARTUP_SCRIPT", "false")
    service = _make_service(tmp_path)

    env = service._build_create_instance_env(
        SitlControlCreateInstanceRequest(
            instance_id=5,
            ip_last_octet=6,
            git_sync_enabled=True,
            requirements_sync_enabled=True,
        )
    )

    assert env["MDS_SITL_USE_HOST_STARTUP_SCRIPT"] == "false"


def test_build_create_env_inherits_installation_sync_policy_when_omitted(tmp_path, monkeypatch):
    monkeypatch.setenv("MDS_SITL_GIT_SYNC", "false")
    monkeypatch.setenv("MDS_SITL_REQUIREMENTS_SYNC", "false")
    monkeypatch.delenv("MDS_SITL_USE_HOST_STARTUP_SCRIPT", raising=False)
    service = _make_service(tmp_path)

    env = service._build_create_instance_env(SitlControlCreateInstanceRequest())

    assert env["MDS_SITL_GIT_SYNC"] == "false"
    assert env["MDS_SITL_REQUIREMENTS_SYNC"] == "false"
    assert env["MDS_SITL_USE_HOST_STARTUP_SCRIPT"] == "false"


def test_build_create_env_propagates_active_gcs_endpoint_to_sitl_children(tmp_path, monkeypatch):
    monkeypatch.setenv("MDS_GCS_API_PORT", "5030")
    socket_path = tmp_path / "docker.sock"
    socket_path.write_text("", encoding="utf-8")
    service = SitlControlService(
        SimpleNamespace(
            sim_mode=True,
            GCS_IP="172.18.0.1",
            gcs_api_port=5111,
        ),
        docker_socket_path=str(socket_path),
        client_factory=lambda: _FakeClient([], []),
        repo_root=str(tmp_path),
    )

    env = service._build_create_instance_env(SitlControlCreateInstanceRequest())

    assert env["MDS_GCS_IP"] == "172.18.0.1"
    assert env["MDS_GCS_API_PORT"] == "5111"
    assert env["MDS_CONNECTIVITY_IP"] == "172.18.0.1"
    assert env["MDS_CONNECTIVITY_PORT"] == "5111"


def test_instance_inventory_exposes_callback_endpoint_and_detects_mismatch(tmp_path):
    image = _FakeImage("sha256:sitl", ["mavsdk-drone-show-sitl:latest"])
    container = _FakeContainer(
        name="drone-1",
        image=image,
        env={
            "MDS_HW_ID": "1",
            "MDS_GCS_IP": "172.18.0.1",
            "MDS_GCS_API_PORT": "5111",
        },
    )
    socket_path = tmp_path / "docker.sock"
    socket_path.write_text("", encoding="utf-8")
    service = SitlControlService(
        SimpleNamespace(sim_mode=True, GCS_IP="172.18.0.1", gcs_api_port=5030),
        docker_socket_path=str(socket_path),
        client_factory=lambda: _FakeClient([container], [image]),
        repo_root=str(tmp_path),
    )

    inventory = service.list_instances()

    assert inventory.instances[0].callback_gcs_ip == "172.18.0.1"
    assert inventory.instances[0].callback_gcs_api_port == 5111
    assert service.callback_endpoint_mismatches({"1"}) == [{
        "name": "drone-1",
        "hw_id": "1",
        "observed_ip": "172.18.0.1",
        "observed_port": 5111,
        "expected_ip": "172.18.0.1",
        "expected_port": 5030,
    }]


def test_callback_endpoint_mismatch_ignores_matching_target(tmp_path):
    image = _FakeImage("sha256:sitl", ["mavsdk-drone-show-sitl:latest"])
    container = _FakeContainer(
        name="drone-1",
        image=image,
        env={
            "MDS_HW_ID": "1",
            "MDS_GCS_IP": "172.18.0.1",
            "MDS_GCS_API_PORT": "5030",
        },
    )
    socket_path = tmp_path / "docker.sock"
    socket_path.write_text("", encoding="utf-8")
    service = SitlControlService(
        SimpleNamespace(sim_mode=True, GCS_IP="172.18.0.1", gcs_api_port=5030),
        docker_socket_path=str(socket_path),
        client_factory=lambda: _FakeClient([container], [image]),
        repo_root=str(tmp_path),
    )

    assert service.callback_endpoint_mismatches(["1"]) == []


def test_build_host_summary_detects_running_portainer_panel(tmp_path):
    image = _FakeImage("sha256:portainer", ["portainer/portainer-ce:latest"])
    portainer = _FakeContainer(name="portainer", image=image)
    portainer.attrs["NetworkSettings"]["Ports"] = {
        "9000/tcp": [{"HostPort": "9000"}],
    }
    service = _make_service(tmp_path, containers=[portainer], images=[image])

    host = service.build_host_summary()

    assert host.host.portainer_available is True
    assert host.host.portainer_port == 9000
    assert host.host.portainer_scheme == "http"


def test_get_instance_logs_returns_tailed_content_for_relevant_container(tmp_path):
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    drone = _FakeContainer(
        name="drone-1",
        image=image,
        env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"},
        logs="2026-04-13T01:00:00Z boot ok\n2026-04-13T01:00:02Z ready",
    )
    service = _make_service(tmp_path, containers=[drone], images=[image])

    response = service.get_instance_logs("drone-1", tail_lines=100)

    assert response.instance_name == "drone-1"
    assert response.tail_lines == 100
    assert response.lines[-1].endswith("ready")
    assert response.source == "docker"


def test_get_instance_logs_falls_back_to_startup_file_when_docker_logs_are_empty(tmp_path):
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    drone = _FakeContainer(
        name="drone-1",
        image=image,
        env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"},
        logs="",
    )
    drone._file_logs["/root/mavsdk_drone_show/logs/startup_sitl.log"] = (
        "2026-04-13 00:00:01 - Boot\n"
        "2026-04-13 00:00:02 - Ready\n"
    )
    service = _make_service(tmp_path, containers=[drone], images=[image])

    response = service.get_instance_logs("drone-1", tail_lines=20)

    assert response.source == "startup_sitl.log"
    assert response.lines[-1].endswith("Ready")


def test_get_instance_logs_rejects_unknown_container(tmp_path):
    service = _make_service(tmp_path)

    with pytest.raises(KeyError):
        service.get_instance_logs("drone-9")


def test_stopped_managed_instance_reports_actual_startup_failure(tmp_path):
    from tests.test_sitl_log_tail import Container, MANAGED, regular
    image = _FakeImage('sha256:official', ['mavsdk-drone-show-sitl:latest'])
    drone = _FakeContainer(name='drone-1', image=image, status='exited', logs='',
        env={'MDS_DATA_ROOT': '/var/lib/private-slot',
             'MDS_CONTAINER_LAUNCH_FILE': '/run/mds-container/launch.json'})
    archived = Container({MANAGED: regular(b'boot\nfailed before telemetry\n')})
    drone.get_archive = archived.get_archive
    service = _make_service(tmp_path, containers=[drone], images=[image])
    response = service.get_instance_logs('drone-1', tail_lines=1)
    assert response.source == 'startup_sitl.log'
    assert response.lines == ['failed before telemetry']


def test_restart_instance_operation_completes_immediately_with_test_runner(tmp_path, monkeypatch):
    monkeypatch.setenv("MDS_SITL_OPERATION_MONITOR_TIMEOUT_SEC", "123")
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    drone = _FakeContainer(name="drone-1", image=image, env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"})
    service = _ImmediateOperationService(
        params=SimpleNamespace(sim_mode=True),
        docker_socket_path=str(tmp_path / "docker.sock"),
        client_factory=lambda: _FakeClient([drone], [image]),
        repo_root=str(tmp_path),
    )
    Path(service.docker_socket_path).write_text("", encoding="utf-8")

    operation = service.restart_instance("drone-1")

    assert operation.operation_type == "restart_instance"
    result = service.get_operation(operation.operation_id)
    assert result is not None
    assert result.status == "succeeded"
    assert result.metadata["monitor_timeout_seconds"] == 123.0
    assert drone.restart_calls == 1


def test_stop_instance_retains_container_for_restart(tmp_path):
    from unittest.mock import Mock

    image = _FakeImage("sha256:official", ["mavsdk-drone-show-sitl:latest"])
    container = _FakeContainer(name="drone-1", image=image, env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"})
    container.stop = Mock()
    socket_path = tmp_path / "docker.sock"
    socket_path.touch()
    service = _ImmediateOperationService(
        params=SimpleNamespace(sim_mode=True),
        docker_socket_path=str(socket_path),
        client_factory=lambda: _FakeClient([container], [image]),
        repo_root=str(tmp_path),
    )

    operation = service.instance_action(SitlControlInstanceActionRequest(action="stop", instance_names=["drone-1"]))
    receipt = service.get_operation(operation.operation_id)

    assert receipt.status == "succeeded"
    container.stop.assert_called_once_with()
    assert container.remove_calls == 0


@pytest.mark.parametrize('entry,action', [('single', 'restart'), ('single', 'remove'),
                                        ('batch', 'stop'), ('batch', 'restart'),
                                        ('batch', 'remove'), ('prune', 'remove')])
def test_all_lifecycle_entries_share_managed_slot_owner(tmp_path, monkeypatch, entry, action):
    image = _FakeImage('sha256:official', ['mavsdk-drone-show-sitl:latest'])
    container = _FakeContainer(name='drone-1', image=image)
    socket_path = tmp_path / 'docker.sock'; socket_path.touch()
    service = _ImmediateOperationService(params=SimpleNamespace(sim_mode=True),
        docker_socket_path=str(socket_path), client_factory=lambda: _FakeClient([container], [image]),
        repo_root=str(tmp_path))
    seen = []
    def managed(client, target, requested, *, operation_id):
        assert target is container
        assert service.get_operation(operation_id) is not None
        seen.append(requested)
        return True
    monkeypatch.setattr(service, '_managed_instance_action', managed, raising=False)
    if entry == 'single':
        operation = service.restart_instance(container.name) if action == 'restart' else service.remove_instance(container.name)
    else:
        operation = service.instance_action(SitlControlInstanceActionRequest(action=action, instance_names=[container.name]))
    assert service.get_operation(operation.operation_id).status == 'succeeded'
    if entry == 'prune':
        seen.clear()
        assert service._remove_unmanaged_instances(set(), operation_id=operation.operation_id) == [container.name]
    assert seen == [action]
    assert container.restart_calls == container.remove_calls == 0


def test_batch_action_checks_selected_container_ids_before_mutating(tmp_path):
    image = _FakeImage("sha256:official", ["mavsdk-drone-show-sitl:latest"])
    first = _FakeContainer(name="drone-1", image=image)
    replacement = _FakeContainer(name="drone-2", image=image)
    socket_path = tmp_path / "docker.sock"
    socket_path.touch()
    service = _ImmediateOperationService(
        params=SimpleNamespace(sim_mode=True), docker_socket_path=str(socket_path),
        client_factory=lambda: _FakeClient([first, replacement], [image]), repo_root=str(tmp_path),
    )

    operation = service.instance_action(SitlControlInstanceActionRequest(
        action="restart", instance_names=["drone-1", "drone-2"],
        expected_container_ids={"drone-1": first.id, "drone-2": "earlier-container-id"},
    ))

    receipt = service.get_operation(operation.operation_id)
    assert receipt.status == "failed"
    assert "drone-2 changed" in receipt.detail
    assert first.restart_calls == replacement.restart_calls == 0


def test_remove_instance_operation_completes_immediately_with_test_runner(tmp_path):
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    drone = _FakeContainer(name="drone-1", image=image, env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"})
    service = _ImmediateOperationService(
        params=SimpleNamespace(sim_mode=True),
        docker_socket_path=str(tmp_path / "docker.sock"),
        client_factory=lambda: _FakeClient([drone], [image]),
        repo_root=str(tmp_path),
    )
    Path(service.docker_socket_path).write_text("", encoding="utf-8")

    operation = service.remove_instance("drone-1")

    result = service.get_operation(operation.operation_id)
    assert result is not None
    assert result.status == "succeeded"
    assert drone.remove_calls == 1


def test_remove_instance_operation_is_allowed_when_runtime_is_real(tmp_path):
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    drone = _FakeContainer(name="drone-1", image=image, env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"})
    service = _ImmediateOperationService(
        params=SimpleNamespace(sim_mode=False),
        docker_socket_path=str(tmp_path / "docker.sock"),
        client_factory=lambda: _FakeClient([drone], [image]),
        repo_root=str(tmp_path),
    )
    Path(service.docker_socket_path).write_text("", encoding="utf-8")

    operation = service.remove_instance("drone-1")

    result = service.get_operation(operation.operation_id)
    assert result is not None
    assert result.status == "succeeded"
    assert operation.operation_type == "remove_instance"
    assert drone.remove_calls == 1


def test_batch_remove_operation_is_allowed_when_runtime_is_real(tmp_path):
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    drone1 = _FakeContainer(name="drone-1", image=image, env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"})
    drone2 = _FakeContainer(name="drone-2", image=image, env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"})
    service = _ImmediateOperationService(
        params=SimpleNamespace(sim_mode=False),
        docker_socket_path=str(tmp_path / "docker.sock"),
        client_factory=lambda: _FakeClient([drone1, drone2], [image]),
        repo_root=str(tmp_path),
    )
    Path(service.docker_socket_path).write_text("", encoding="utf-8")

    operation = service.instance_action(
        SitlControlInstanceActionRequest(action="remove", instance_names=["drone-1", "drone-2"])
    )

    result = service.get_operation(operation.operation_id)
    assert result is not None
    assert result.status == "succeeded"
    assert result.summary == "Removed 2 instance(s)"
    assert drone1.remove_calls == 1
    assert drone2.remove_calls == 1


def test_restart_instance_is_rejected_when_runtime_is_real(tmp_path):
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    drone = _FakeContainer(name="drone-1", image=image, env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"})
    service = _make_service(tmp_path, containers=[drone], images=[image], sim_mode=False)

    with pytest.raises(RuntimeError, match="only available when GCS is running in simulation mode"):
        service.restart_instance("drone-1")


def test_create_instance_operation_uses_next_available_id_and_ip(tmp_path):
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    drone1 = _FakeContainer(name="drone-1", image=image, env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"}, ip="172.18.0.2")
    drone3 = _FakeContainer(name="drone-3", image=image, env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"}, ip="172.18.0.4")
    service = _make_service(tmp_path, containers=[drone1, drone3], images=[image])

    assert service._resolve_create_instance_id(SitlControlCreateInstanceRequest(instance_id=None)) == 4
    assert service._resolve_create_instance_ip(SitlControlCreateInstanceRequest(ip_last_octet=None), 4) == 5


def test_create_instance_rejects_existing_explicit_id_and_ip(tmp_path):
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    drone = _FakeContainer(
        name="drone-3",
        image=image,
        env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"},
        ip="172.18.0.4",
    )
    service = _make_service(tmp_path, containers=[drone], images=[image])

    with pytest.raises(ValueError, match="drone-3 already exists"):
        service._resolve_create_instance_id(
            SitlControlCreateInstanceRequest(instance_id=3, docker_network_name="another-network"),
        )
    with pytest.raises(ValueError, match="last octet 4 is already in use"):
        service._resolve_create_instance_ip(SitlControlCreateInstanceRequest(ip_last_octet=4), 5)


@pytest.mark.parametrize(("configured_network", "requested_network"), [
    (None, None),
    ("configured-network", None),
    ("configured-network", "requested-network"),
])
def test_create_instance_ip_conflicts_only_on_selected_network(tmp_path, monkeypatch, configured_network, requested_network):
    if configured_network is None:
        monkeypatch.delenv("MDS_SITL_DOCKER_NETWORK", raising=False)
    else:
        monkeypatch.setenv("MDS_SITL_DOCKER_NETWORK", configured_network)
    selected_network = requested_network or configured_network or "drone-network"
    image = _FakeImage("sha256:sitl", ["mavsdk-drone-show-sitl:latest"], labels={"mds.sitl.image.repo": "sitl"})
    other_network_container = _FakeContainer(name="other-sitl", image=image)
    other_network_container.attrs["NetworkSettings"]["Networks"] = {"bridge": {"IPAddress": "172.17.0.3"}}
    request = SitlControlCreateInstanceRequest(ip_last_octet=3, docker_network_name=requested_network)
    service = _make_service(tmp_path, containers=[other_network_container])

    assert service._resolve_create_instance_ip(request, 92) == 3

    same_network_container = _FakeContainer(name="worker", image=_FakeImage("sha256:worker", ["worker:latest"]))
    same_network_container.attrs["NetworkSettings"]["Networks"] = {selected_network: {"IPAddress": "198.18.98.3"}}
    service = _make_service(tmp_path, containers=[other_network_container, same_network_container])
    with pytest.raises(ValueError, match="last octet 3 is already in use"):
        service._resolve_create_instance_ip(request, 92)


def test_add_simulators_uses_an_add_only_range_after_existing_containers(tmp_path, monkeypatch):
    image = _FakeImage("sha256:official", ["mavsdk-drone-show-sitl:latest"])
    existing = _FakeContainer(name="drone-5", image=image, ip="172.18.0.6")
    socket_path = tmp_path / "docker.sock"
    socket_path.touch()
    service = _ImmediateOperationService(
        params=SimpleNamespace(sim_mode=True), docker_socket_path=str(socket_path),
        client_factory=lambda: _FakeClient([existing], [image]), repo_root=str(tmp_path),
    )
    commands = []

    def launch(command, **_):
        commands.append(command)
        return SimpleNamespace(stdout=iter(()), wait=lambda: 0)

    monkeypatch.setattr("src.sitl_control_service.subprocess.Popen", launch)

    operation = service.create_instance(SitlControlCreateInstanceRequest(count=3))
    receipt = service.get_operation(operation.operation_id)

    assert commands == [["bash", "multiple_sitl/create_dockers.sh", "3", "--start-id", "6", "--start-ip", "7", "--add-only"]]
    assert receipt.status == "succeeded"
    assert receipt.affected_instances == ["drone-6", "drone-7", "drone-8"]
    assert existing.remove_calls == 0


def test_add_simulators_does_not_start_a_range_past_the_subnet(tmp_path, monkeypatch):
    image = _FakeImage("sha256:official", ["mavsdk-drone-show-sitl:latest"])
    existing = _FakeContainer(name="drone-5", image=image, ip="172.18.0.253")
    socket_path = tmp_path / "docker.sock"
    socket_path.touch()
    service = _ImmediateOperationService(
        params=SimpleNamespace(sim_mode=True), docker_socket_path=str(socket_path),
        client_factory=lambda: _FakeClient([existing], [image]), repo_root=str(tmp_path),
    )
    monkeypatch.setattr("src.sitl_control_service.subprocess.Popen", lambda *a, **k: pytest.fail("must validate before launching"))

    operation = service.create_instance(SitlControlCreateInstanceRequest(count=2))
    receipt = service.get_operation(operation.operation_id)

    assert receipt.status == "failed"
    assert "IP address" in receipt.detail
    assert receipt.affected_instances == []


def test_create_instance_guard_blocks_mutation_when_inventory_changed(tmp_path):
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    drone = _FakeContainer(
        name="drone-1",
        image=image,
        env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"},
    )
    service = _ImmediateOperationService(
        params=SimpleNamespace(sim_mode=True),
        docker_socket_path=str(tmp_path / "docker.sock"),
        client_factory=lambda: _FakeClient([drone], [image]),
        repo_root=str(tmp_path),
    )
    Path(service.docker_socket_path).write_text("", encoding="utf-8")

    operation = service.create_instance(
        SitlControlCreateInstanceRequest(expected_running_instance_count=0)
    )

    result = service.get_operation(operation.operation_id)
    assert result is not None
    assert result.status == "failed"
    assert result.summary == "SITL action condition changed"
    assert "found 1" in str(result.detail)
    assert result.affected_instances == []


def test_create_instance_failure_preserves_actionable_process_error(tmp_path, monkeypatch):
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    service = _ImmediateOperationService(
        params=SimpleNamespace(sim_mode=True),
        docker_socket_path=str(tmp_path / "docker.sock"),
        client_factory=lambda: _FakeClient([], [image]),
        repo_root=str(tmp_path),
    )
    Path(service.docker_socket_path).write_text("", encoding="utf-8")

    class _FailedProcess:
        stdout = iter(
            (
                "Unable to find image 'private-sitl:latest' locally\n",
                "docker: pull access denied for private-sitl, repository does not exist.\n",
            )
        )

        @staticmethod
        def wait():
            return 1

    monkeypatch.setattr("src.sitl_control_service.subprocess.Popen", lambda *args, **kwargs: _FailedProcess())

    operation = service.create_instance(
        SitlControlCreateInstanceRequest(image_ref="private-sitl:latest")
    )

    result = service.get_operation(operation.operation_id)
    assert result is not None
    assert result.status == "failed"
    assert "create_dockers.sh exited with code 1" in str(result.detail)
    assert "pull access denied for private-sitl" in str(result.detail)


def test_reconcile_guard_blocks_mutation_when_inventory_changed(tmp_path):
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    drone = _FakeContainer(
        name="drone-1",
        image=image,
        env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"},
    )
    service = _ImmediateOperationService(
        params=SimpleNamespace(sim_mode=True),
        docker_socket_path=str(tmp_path / "docker.sock"),
        client_factory=lambda: _FakeClient([drone], [image]),
        repo_root=str(tmp_path),
    )
    Path(service.docker_socket_path).write_text("", encoding="utf-8")

    operation = service.start_reconcile(
        SitlControlReconcileRequest(
            target_count=2,
            expected_running_instance_count=0,
        )
    )

    result = service.get_operation(operation.operation_id)
    assert result is not None
    assert result.status == "failed"
    assert result.summary == "SITL action condition changed"
    assert "found 1" in str(result.detail)


def test_lifecycle_mutations_are_serialized_across_service_instances(tmp_path):
    first_path = tmp_path / "first"
    second_path = tmp_path / "second"
    first_path.mkdir()
    second_path.mkdir()
    first = _make_service(first_path)
    second = _make_service(second_path)
    active = 0
    max_active = 0
    completion_count = 0
    state_lock = threading.Lock()
    completed = threading.Event()

    def worker():
        nonlocal active, completion_count, max_active
        with state_lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.03)
        with state_lock:
            active -= 1
            completion_count += 1
            if completion_count == 2:
                completed.set()

    first._launch_lifecycle_operation(target=worker, name="first", args=())
    second._launch_lifecycle_operation(target=worker, name="second", args=())

    assert completed.wait(timeout=1)
    assert max_active == 1


def test_instance_batch_action_restarts_requested_visible_containers(tmp_path):
    image = _FakeImage(
        "sha256:official",
        ["mavsdk-drone-show-sitl:latest"],
        labels={"mds.sitl.image.repo": "mavsdk-drone-show-sitl"},
    )
    drone1 = _FakeContainer(name="drone-1", image=image, env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"})
    drone2 = _FakeContainer(name="drone-2", image=image, env={"MDS_BASE_DIR": "/root/mavsdk_drone_show"})
    service = _ImmediateOperationService(
        params=SimpleNamespace(sim_mode=True),
        docker_socket_path=str(tmp_path / "docker.sock"),
        client_factory=lambda: _FakeClient([drone1, drone2], [image]),
        repo_root=str(tmp_path),
    )
    Path(service.docker_socket_path).write_text("", encoding="utf-8")

    selected_ids = {row.name: row.container_id for row in service.list_instances().instances}
    operation = service.instance_action(
        SitlControlInstanceActionRequest(
            action="restart", instance_names=list(selected_ids), expected_container_ids=selected_ids,
        )
    )

    result = service.get_operation(operation.operation_id)
    assert result is not None
    assert result.status == "succeeded"
    assert result.summary == "Restarted 2 instance(s)"
    assert drone1.restart_calls == 1
    assert drone2.restart_calls == 1


def test_build_image_release_command_includes_selected_flags(tmp_path):
    service = _make_service(tmp_path)

    command = service._build_image_release_command(
        SitlControlImageReleaseRequest(
            base_image_ref="mavsdk-drone-show-sitl:latest",
            image_repo="mavsdk-drone-show-sitl",
            version_tag="release-demo",
            repo_url="https://github.com/alireza787b/mavsdk_drone_show.git",
            branch="main-candidate",
            tag_latest=False,
            tag_commit=True,
            export_archive=True,
            archive_basename="demo-image",
            output_dir="/tmp/releases",
            compress_archive=False,
        )
    )

    assert command[:4] == ["bash", "tools/release_sitl_image.sh", "--base-image", "mavsdk-drone-show-sitl:latest"]
    assert "--repo-url" in command
    assert "--branch" in command
    assert "--no-tag-latest" in command
    assert "--no-tag-commit" not in command
    assert "--package" in command
    assert "--output-dir" in command
    assert "--archive-basename" in command
    assert "--no-compress" in command


def test_operation_monitor_timeout_rejects_nonfinite(monkeypatch):
    """Non-finite or non-positive env values fall back to 900s."""
    from src import sitl_control_service as scs

    monkeypatch.setenv("MDS_SITL_OPERATION_MONITOR_TIMEOUT_SEC", "nan")
    assert scs._operation_monitor_timeout_seconds() == 900.0
    monkeypatch.setenv("MDS_SITL_OPERATION_MONITOR_TIMEOUT_SEC", "inf")
    assert scs._operation_monitor_timeout_seconds() == 900.0
    monkeypatch.setenv("MDS_SITL_OPERATION_MONITOR_TIMEOUT_SEC", "-1")
    assert scs._operation_monitor_timeout_seconds() == 900.0
    monkeypatch.setenv("MDS_SITL_OPERATION_MONITOR_TIMEOUT_SEC", "120.5")
    assert scs._operation_monitor_timeout_seconds() == 120.5
