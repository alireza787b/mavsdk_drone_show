"""GCS-side SITL control inventory and lifecycle service."""

from __future__ import annotations

import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from src.sitl_control_models import (
    SitlControlDockerState,
    SitlControlFeatureFlags,
    SitlControlHostResponse,
    SitlControlHostSummary,
    SitlControlCreateInstanceRequest,
    SitlControlImageReleaseRequest,
    SitlControlImageListResponse,
    SitlControlImageSummary,
    SitlControlInstanceActionRequest,
    SitlControlInstanceListResponse,
    SitlControlInstanceLogResponse,
    SitlControlInstanceSummary,
    SitlControlOperationListResponse,
    SitlControlOperationResponse,
    SitlControlPolicyDefaults,
    SitlControlPolicyResponse,
    SitlControlReconcileRequest,
)
from src.settings.deployment_profile import load_deployment_profile

try:
    import psutil
except Exception:  # pragma: no cover - graceful runtime fallback when dependency is absent
    psutil = None

try:
    import docker
    from docker.errors import DockerException, NotFound
except Exception:  # pragma: no cover - graceful runtime fallback when dependency is absent
    docker = None

    class DockerException(Exception):
        """Fallback docker exception when the SDK is unavailable."""

    class NotFound(Exception):
        """Fallback not-found exception when the SDK is unavailable."""


_CONTAINER_NAME_PATTERN = re.compile(r"^drone-(\d+)$")
_ANSI_ESCAPE_SEQUENCE_PATTERN = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_PROCESS_FAILURE_LOG_PATTERN = re.compile(
    r"\b(error|failed|fatal|denied|not found|unable|invalid)\b",
    re.IGNORECASE,
)
_ACTIVE_OPERATION_STATUSES = {"accepted", "running"}
_DEFAULT_LOG_LIMIT = 200
_DEFAULT_HISTORY_LIMIT = 20
_SITL_LIFECYCLE_LOCK = threading.Lock()


def _operation_monitor_timeout_seconds() -> float:
    try:
        value = float(os.getenv("MDS_SITL_OPERATION_MONITOR_TIMEOUT_SEC", "900"))
    except (TypeError, ValueError):
        return 900.0
    return value if value > 0 else 900.0


def _default_sitl_image() -> str:
    env_image = os.environ.get("MDS_DOCKER_IMAGE") or os.environ.get("MDS_DEFAULT_DOCKER_IMAGE")
    if env_image:
        return env_image
    try:
        return load_deployment_profile().docker_image
    except Exception:
        return "mavsdk-drone-show-sitl:latest"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _env_flag(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _resolve_host_startup_script_mode(env: dict[str, str] | None = None) -> tuple[bool, str]:
    env_map = env or os.environ
    requested = env_map.get("MDS_SITL_USE_HOST_STARTUP_SCRIPT")
    if requested is not None:
        enabled = _env_flag(requested, False)
        return enabled, "host_override" if enabled else "image_baked"

    effective_git_sync = _env_flag(env_map.get("MDS_SITL_GIT_SYNC"), False)
    if effective_git_sync:
        return True, "host_override"
    return False, "image_baked"


def _env_map(env_list: list[str] | None) -> dict[str, str]:
    env: dict[str, str] = {}
    for item in env_list or []:
        if "=" not in item:
            continue
        key, value = item.split("=", 1)
        env[key] = value
    return env


class SitlControlService:
    """Docker-backed SITL inventory and lifecycle control used by the dashboard and tooling."""

    def __init__(
        self,
        params: Any,
        *,
        docker_socket_path: str = "/var/run/docker.sock",
        client_factory: Callable[[], Any] | None = None,
        repo_root: str | None = None,
    ) -> None:
        self.params = params
        self.docker_socket_path = docker_socket_path
        self._client_factory = client_factory or self._default_client_factory
        self.repo_root = repo_root or str(Path(__file__).resolve().parents[1])
        self._operations: dict[str, SitlControlOperationResponse] = {}
        self._operations_lock = threading.Lock()
        self._lifecycle_lock = _SITL_LIFECYCLE_LOCK

    def build_policy(self) -> SitlControlPolicyResponse:
        docker_state = self._get_docker_state()
        use_host_startup_script, startup_script_source = _resolve_host_startup_script_mode()
        sim_mode_enabled = bool(getattr(self.params, "sim_mode", False))
        return SitlControlPolicyResponse(
            sim_mode=sim_mode_enabled,
            read_only=False,
            docs_path="docs/guides/sitl-validation-platform.md",
            features=SitlControlFeatureFlags(
                lifecycle_mutations=sim_mode_enabled,
                cleanup_removals=True,
                operations=True,
                bulk_actions=True,
                image_release=sim_mode_enabled,
                browser_terminal=False,
            ),
            defaults=SitlControlPolicyDefaults(
                default_image=_default_sitl_image(),
                default_network_name=os.environ.get("MDS_SITL_DOCKER_NETWORK", "drone-network"),
                default_git_sync=_env_flag(os.environ.get("MDS_SITL_GIT_SYNC"), False),
                default_requirements_sync=_env_flag(os.environ.get("MDS_SITL_REQUIREMENTS_SYNC"), False),
                default_use_host_startup_script=use_host_startup_script,
                default_startup_script_source=startup_script_source,
                default_log_tail_lines=_DEFAULT_LOG_LIMIT,
            ),
            docker=docker_state,
            timestamp=_now_ms(),
        )

    def build_host_summary(self) -> SitlControlHostResponse:
        client, docker_state = self._get_client()
        disk_path = self.repo_root if os.path.exists(self.repo_root) else "/"
        disk_usage = psutil.disk_usage(disk_path) if psutil is not None else shutil.disk_usage(disk_path)
        memory_total, memory_available = self._memory_snapshot()
        cpu_usage = float(psutil.cpu_percent(interval=None)) if psutil is not None else None
        load_avg = os.getloadavg() if hasattr(os, "getloadavg") else None
        portainer = self._detect_portainer(client) if client is not None else {
            "available": False,
            "port": None,
            "scheme": None,
        }

        try:
            return SitlControlHostResponse(
                host=SitlControlHostSummary(
                    hostname=platform.node(),
                    platform=platform.system(),
                    platform_release=platform.release(),
                    architecture=platform.machine(),
                    python_version=sys.version.split()[0],
                    cpu_count_logical=self._cpu_count(),
                    memory_total_bytes=memory_total,
                    memory_available_bytes=memory_available,
                    disk_path=disk_path,
                    disk_total_bytes=int(disk_usage.total),
                    disk_free_bytes=int(disk_usage.free),
                    cpu_usage_percent=cpu_usage,
                    load_avg_1m=float(load_avg[0]) if load_avg else None,
                    load_avg_5m=float(load_avg[1]) if load_avg else None,
                    load_avg_15m=float(load_avg[2]) if load_avg else None,
                    portainer_available=bool(portainer["available"]),
                    portainer_port=portainer["port"],
                    portainer_scheme=portainer["scheme"],
                    docker=docker_state,
                ),
                timestamp=_now_ms(),
            )
        finally:
            if client is not None:
                self._close_client(client)

    def list_images(self) -> SitlControlImageListResponse:
        client, docker_state = self._get_client()
        if client is None:
            return SitlControlImageListResponse(images=[], total_images=0, docker=docker_state, timestamp=_now_ms())

        try:
            instances = self._list_relevant_containers(client)
            in_use_counts: dict[str, int] = {}
            for container in instances:
                image_id = str((container.attrs.get("Image") or container.image.id or "")).strip()
                if image_id:
                    in_use_counts[image_id] = in_use_counts.get(image_id, 0) + 1

            images: list[SitlControlImageSummary] = []
            for image in self._list_relevant_images(client, instances):
                labels = {str(key): str(value) for key, value in (image.labels or {}).items()}
                repo_tags = sorted(str(tag) for tag in (image.tags or []))
                primary_tag = repo_tags[0] if repo_tags else None
                repo = labels.get("mds.sitl.image.repo")
                version_tag = labels.get("mds.sitl.image.version")
                if primary_tag and not repo and ":" in primary_tag:
                    repo, version_tag = primary_tag.rsplit(":", 1)

                images.append(
                    SitlControlImageSummary(
                        image_id=str(image.id),
                        primary_tag=primary_tag,
                        repo_tags=repo_tags,
                        size_bytes=int(image.attrs.get("Size") or 0),
                        created_at=image.attrs.get("Created"),
                        repo=repo,
                        version_tag=version_tag,
                        branch=labels.get("mds.sitl.image.branch"),
                        commit=labels.get("mds.sitl.image.commit"),
                        prepared_from=labels.get("mds.sitl.image.prepared_from"),
                        in_use_by_instances=in_use_counts.get(str(image.id), 0),
                        labels=labels,
                    )
                )

            images.sort(key=lambda item: (item.primary_tag or "", item.created_at or ""), reverse=True)
            return SitlControlImageListResponse(
                images=images,
                total_images=len(images),
                docker=docker_state,
                timestamp=_now_ms(),
            )
        finally:
            self._close_client(client)

    def count_instances(self) -> int:
        """Read inventory identities without fetching per-instance status, logs or image details."""
        client, _ = self._get_client()
        if client is None:
            return 0
        try:
            return sum(self._is_relevant_container(c) for c in client.containers.list(all=True, sparse=True))
        finally:
            self._close_client(client)

    def list_instances(self) -> SitlControlInstanceListResponse:
        client, docker_state = self._get_client()
        if client is None:
            return SitlControlInstanceListResponse(
                instances=[],
                total_instances=0,
                running_instance_count=None,
                docker=docker_state,
                timestamp=_now_ms(),
            )

        try:
            instances = [self._summarize_container(container) for container in self._list_relevant_containers(client)]
            instances.sort(
                key=lambda item: (
                    item.pos_id_hint if item.pos_id_hint is not None else 10**9,
                    item.hw_id or "",
                    item.name,
                )
            )
            return SitlControlInstanceListResponse(
                instances=instances,
                total_instances=len(instances),
                running_instance_count=sum(
                    1 for instance in instances if str(instance.state or "").strip().casefold() == "running"
                ),
                docker=docker_state,
                timestamp=_now_ms(),
            )
        finally:
            self._close_client(client)

    def callback_endpoint_mismatches(
        self,
        target_hw_ids: set[str] | list[str] | tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        """Return running SITL containers reporting to a different GCS endpoint.

        A command can be accepted by one GCS process while its execution
        callbacks are sent to another process when validation and production
        services share a Docker fleet.  That split is unsafe for tracked
        commands: the command tracker can only see the initial HTTP ACK and
        will eventually time out.  The caller uses this read-only inventory
        check before creating a tracked command.

        Containers from older images may not expose either callback setting.
        They are intentionally omitted here for backwards compatibility; the
        normal heartbeat/command lifecycle remains the source of truth for
        real nodes and legacy SITL images.
        """
        expected_ip = str(
            getattr(self.params, "GCS_IP", None)
            or os.environ.get("MDS_GCS_IP")
            or ""
        ).strip()
        raw_expected_port = (
            getattr(self.params, "gcs_api_port", None)
            or os.environ.get("MDS_GCS_API_PORT")
        )
        try:
            expected_port = int(raw_expected_port) if raw_expected_port is not None else None
        except (TypeError, ValueError):
            expected_port = None

        if not expected_ip or expected_port is None:
            return []

        target_ids = {str(item).strip() for item in (target_hw_ids or ()) if str(item).strip()}
        mismatches: list[dict[str, Any]] = []
        for instance in self.list_instances().instances:
            if str(instance.state or "").strip().casefold() != "running":
                continue
            if target_ids and str(instance.hw_id or "").strip() not in target_ids:
                continue
            observed_ip = str(instance.callback_gcs_ip or "").strip()
            observed_port = instance.callback_gcs_api_port
            if not observed_ip or observed_port is None:
                continue
            if observed_ip == expected_ip and observed_port == expected_port:
                continue
            mismatches.append(
                {
                    "name": instance.name,
                    "hw_id": instance.hw_id,
                    "observed_ip": observed_ip,
                    "observed_port": observed_port,
                    "expected_ip": expected_ip,
                    "expected_port": expected_port,
                }
            )
        return mismatches

    def get_instance_logs(self, instance_name: str, *, tail_lines: int = _DEFAULT_LOG_LIMIT) -> SitlControlInstanceLogResponse:
        client, docker_state = self._get_client()
        if client is None:
            return SitlControlInstanceLogResponse(
                instance_name=str(instance_name),
                tail_lines=int(tail_lines),
                lines=[],
                source=None,
                docker=docker_state,
                timestamp=_now_ms(),
            )

        try:
            try:
                container = client.containers.get(str(instance_name))
            except (NotFound, KeyError) as exc:
                raise KeyError(f"SITL container {instance_name} not found") from exc

            if not self._is_relevant_container(container):
                raise KeyError(f"SITL container {instance_name} not found")

            env = _env_map((((container.attrs or {}).get("Config") or {}).get("Env") or []))
            raw_logs = container.logs(
                stdout=True,
                stderr=True,
                timestamps=True,
                tail=int(tail_lines),
            )
            content = raw_logs.decode("utf-8", errors="replace") if isinstance(raw_logs, (bytes, bytearray)) else str(raw_logs)
            lines = [line for line in content.splitlines() if line]
            source = "docker" if lines else None
            if not lines:
                source, lines = self._read_fallback_instance_logs(container, env, tail_lines=int(tail_lines))
            return SitlControlInstanceLogResponse(
                instance_name=str(instance_name),
                tail_lines=int(tail_lines),
                lines=lines,
                source=source,
                docker=docker_state,
                timestamp=_now_ms(),
            )
        finally:
            self._close_client(client)

    def list_operations(self, *, limit: int = _DEFAULT_HISTORY_LIMIT) -> SitlControlOperationListResponse:
        with self._operations_lock:
            all_operations = sorted(self._operations.values(), key=lambda item: item.created_at, reverse=True)
            operations = list(all_operations)
            if limit > 0:
                operations = operations[: int(limit)]
            active_operations = sum(1 for item in self._operations.values() if item.status in _ACTIVE_OPERATION_STATUSES)

        return SitlControlOperationListResponse(
            operations=operations,
            total_operations=len(all_operations),
            active_operations=active_operations,
            timestamp=_now_ms(),
        )

    def get_operation(self, operation_id: str) -> SitlControlOperationResponse | None:
        with self._operations_lock:
            return self._operations.get(str(operation_id))

    def start_reconcile(self, request: SitlControlReconcileRequest) -> SitlControlOperationResponse:
        self._ensure_mutation_allowed()
        operation = self._create_operation(
            operation_type="reconcile_fleet",
            summary=f"Reconciling SITL fleet to {request.target_count} instance(s)",
            detail="Launching the canonical Docker SITL bootstrap and waiting for readiness.",
            affected_instances=[f"drone-{drone_id}" for drone_id in self._desired_drone_ids(request)],
            metadata=request.model_dump(mode="json"),
        )
        self._launch_lifecycle_operation(
            target=self._run_reconcile_operation,
            name=f"sitl-reconcile-{operation.operation_id[:8]}",
            args=(operation.operation_id, request),
        )
        return operation

    def restart_instance(self, instance_name: str) -> SitlControlOperationResponse:
        self._ensure_mutation_allowed()
        operation = self._create_operation(
            operation_type="restart_instance",
            summary=f"Restarting {instance_name}",
            detail="Restarting the selected SITL container and waiting for Docker to report it healthy again.",
            affected_instances=[str(instance_name)],
        )
        self._launch_lifecycle_operation(
            target=self._run_instance_action,
            name=f"sitl-restart-{operation.operation_id[:8]}",
            args=(operation.operation_id, str(instance_name), "restart"),
        )
        return operation

    def create_instance(self, request: SitlControlCreateInstanceRequest) -> SitlControlOperationResponse:
        self._ensure_mutation_allowed()
        operation = self._create_operation(
            operation_type="create_instance",
            summary="Creating SITL instance",
            detail="Waiting for an atomic instance allocation.",
            affected_instances=[],
            metadata=request.model_dump(mode="json", exclude_none=True),
        )
        self._launch_lifecycle_operation(
            target=self._run_create_instance_operation,
            name=f"sitl-create-{operation.operation_id[:8]}",
            args=(operation.operation_id, request),
        )
        return operation

    def instance_action(self, request: SitlControlInstanceActionRequest) -> SitlControlOperationResponse:
        self._ensure_mutation_allowed(allow_cleanup_when_runtime_disabled=request.action == "remove")
        action_label = {"restart": "Restarting", "stop": "Stopping", "remove": "Removing"}[request.action]
        operation = self._create_operation(
            operation_type=f"{request.action}_instances",
            summary=f"{action_label} {len(request.instance_names)} instance(s)",
            detail=f"Applying {request.action} to the requested SITL containers.",
            affected_instances=list(request.instance_names),
            metadata=request.model_dump(mode="json"),
        )
        self._launch_lifecycle_operation(
            target=self._run_instance_batch_action,
            name=f"sitl-{request.action}-batch-{operation.operation_id[:8]}",
            args=(operation.operation_id, request.action, list(request.instance_names), request.expected_container_ids),
        )
        return operation

    def release_image(self, request: SitlControlImageReleaseRequest) -> SitlControlOperationResponse:
        self._ensure_mutation_allowed()
        operation = self._create_operation(
            operation_type="release_image",
            summary=f"Saving image {request.image_repo}:{request.version_tag}",
            detail="Building a fresh flattened SITL image from the selected base image.",
            affected_instances=[],
            metadata=request.model_dump(mode="json"),
        )
        self._launch_background_operation(
            target=self._run_image_release_operation,
            name=f"sitl-image-release-{operation.operation_id[:8]}",
            args=(operation.operation_id, request),
        )
        return operation

    def remove_instance(self, instance_name: str) -> SitlControlOperationResponse:
        self._ensure_mutation_allowed(allow_cleanup_when_runtime_disabled=True)
        operation = self._create_operation(
            operation_type="remove_instance",
            summary=f"Removing {instance_name}",
            detail="Stopping and removing the selected SITL container with force cleanup.",
            affected_instances=[str(instance_name)],
        )
        self._launch_lifecycle_operation(
            target=self._run_instance_action,
            name=f"sitl-remove-{operation.operation_id[:8]}",
            args=(operation.operation_id, str(instance_name), "remove"),
        )
        return operation

    def _default_client_factory(self):
        if docker is None:
            raise DockerException("python docker SDK is not installed")
        return docker.from_env()

    @staticmethod
    def _cpu_count() -> int:
        if psutil is not None:
            return psutil.cpu_count(logical=True) or 0
        return os.cpu_count() or 0

    @staticmethod
    def _memory_snapshot() -> tuple[int, int]:
        if psutil is not None:
            memory = psutil.virtual_memory()
            return int(memory.total), int(memory.available)
        return 0, 0

    def _get_docker_state(self) -> SitlControlDockerState:
        socket_exists = os.path.exists(self.docker_socket_path)
        if docker is None:
            return SitlControlDockerState(
                available=False,
                socket_path=self.docker_socket_path,
                socket_exists=socket_exists,
                daemon_reachable=False,
                error="python docker SDK is not installed",
            )

        try:
            client = self._client_factory()
            try:
                client.ping()
                version = client.version() or {}
            finally:
                try:
                    client.close()
                except Exception:
                    pass
        except Exception as exc:
            return SitlControlDockerState(
                available=socket_exists,
                socket_path=self.docker_socket_path,
                socket_exists=socket_exists,
                daemon_reachable=False,
                error=str(exc),
            )

        return SitlControlDockerState(
            available=True,
            socket_path=self.docker_socket_path,
            socket_exists=socket_exists,
            daemon_reachable=True,
            server_version=str(version.get("Version") or ""),
            api_version=str(version.get("ApiVersion") or ""),
            error=None,
        )

    def _get_client(self) -> tuple[Any | None, SitlControlDockerState]:
        socket_exists = os.path.exists(self.docker_socket_path)
        if docker is None:
            state = SitlControlDockerState(
                available=False,
                socket_path=self.docker_socket_path,
                socket_exists=socket_exists,
                daemon_reachable=False,
                error="python docker SDK is not installed",
            )
            return None, state

        try:
            client = self._client_factory()
            client.ping()
            version = client.version() or {}
        except Exception as exc:
            state = SitlControlDockerState(
                available=socket_exists,
                socket_path=self.docker_socket_path,
                socket_exists=socket_exists,
                daemon_reachable=False,
                error=str(exc),
            )
            return None, state

        state = SitlControlDockerState(
            available=True,
            socket_path=self.docker_socket_path,
            socket_exists=socket_exists,
            daemon_reachable=True,
            server_version=str(version.get("Version") or ""),
            api_version=str(version.get("ApiVersion") or ""),
            error=None,
        )
        return client, state

    def _list_relevant_containers(self, client: Any) -> list[Any]:
        return [container for container in client.containers.list(all=True) if self._is_relevant_container(container)]

    def _detect_portainer(self, client: Any) -> dict[str, Any]:
        try:
            containers = client.containers.list(all=True)
        except Exception:
            return {"available": False, "port": None, "scheme": None}

        for container in containers:
            name = str(getattr(container, "name", "") or "").lower()
            if "portainer" not in name:
                continue
            if str(getattr(container, "status", "") or "").lower() != "running":
                continue
            ports = (((getattr(container, "attrs", {}) or {}).get("NetworkSettings") or {}).get("Ports") or {})
            for container_port, bindings in ports.items():
                if not bindings:
                    continue
                host_port = bindings[0].get("HostPort")
                if not host_port:
                    continue
                port = int(host_port)
                scheme = "https" if str(container_port).startswith("9443/") else "http"
                return {"available": True, "port": port, "scheme": scheme}

        return {"available": False, "port": None, "scheme": None}

    def _list_relevant_images(self, client: Any, containers: list[Any]) -> list[Any]:
        images = list(client.images.list())
        used_image_ids = {
            str((container.attrs.get("Image") or container.image.id or "")).strip()
            for container in containers
            if str((container.attrs.get("Image") or container.image.id or "")).strip()
        }
        relevant = []
        for image in images:
            if self._is_relevant_image(image) or str(image.id) in used_image_ids:
                relevant.append(image)
        return relevant

    def _is_relevant_image(self, image: Any) -> bool:
        labels = image.labels or {}
        if "mds.sitl.image.repo" in labels:
            return True
        for tag in image.tags or []:
            if "sitl" in str(tag).lower() and ("mds" in str(tag).lower() or "mavsdk-drone-show" in str(tag).lower()):
                return True
        return False

    def _is_relevant_container(self, container: Any) -> bool:
        attrs = container.attrs or {}
        if "Names" in attrs and "Config" not in attrs:
            if "mds.sitl.image.repo" in (attrs.get("Labels") or {}):
                return True
            if not any(_CONTAINER_NAME_PATTERN.fullmatch(name.lstrip("/")) for name in attrs["Names"]):
                return False
            # Old unlabelled drone-N containers require their environment or image tags.
            container.reload()
            attrs = container.attrs
        config = attrs.get("Config") or {}
        if "mds.sitl.image.repo" in (config.get("Labels") or {}):
            return True
        if not _CONTAINER_NAME_PATTERN.fullmatch(str(container.name or "")):
            return False
        env = _env_map(config.get("Env") or [])
        if any(key in env for key in ("MDS_BASE_DIR", "MDS_BRANCH", "MDS_REPO_URL")):
            return True
        image = getattr(container, "image", None)
        return any("sitl" in str(tag).lower() for tag in (image.tags if image else []) or [])

    def _summarize_container(self, container: Any) -> SitlControlInstanceSummary:
        attrs = getattr(container, "attrs", {}) or {}
        config = attrs.get("Config") or {}
        state = attrs.get("State") or {}
        host_config = attrs.get("HostConfig") or {}
        env = _env_map(config.get("Env") or [])
        ip_addresses = {
            network_name: str((network or {}).get("IPAddress") or "")
            for network_name, network in ((attrs.get("NetworkSettings") or {}).get("Networks") or {}).items()
            if str((network or {}).get("IPAddress") or "").strip()
        }

        hw_id = self._derive_hw_id(container.name, env)
        pos_id_hint = int(hw_id) if hw_id and hw_id.isdigit() else None
        image_ref = None
        if getattr(container, "image", None) is not None and container.image.tags:
            image_ref = str(container.image.tags[0])
        startup_script_source = None
        if "MDS_SITL_USE_HOST_STARTUP_SCRIPT" in env:
            startup_script_source = (
                "host_override"
                if _env_flag(env.get("MDS_SITL_USE_HOST_STARTUP_SCRIPT"), False)
                else "image_baked"
            )

        callback_gcs_api_port = None
        raw_callback_port = env.get("MDS_GCS_API_PORT")
        if raw_callback_port:
            try:
                callback_gcs_api_port = int(raw_callback_port)
            except (TypeError, ValueError):
                callback_gcs_api_port = None

        return SitlControlInstanceSummary(
            container_id=str(getattr(container, "id", "")),
            name=str(container.name),
            image_ref=image_ref,
            image_id=str((attrs.get("Image") or getattr(getattr(container, "image", None), "id", ""))),
            status=str(getattr(container, "status", "") or state.get("Status") or "unknown"),
            state=str(state.get("Status") or getattr(container, "status", "") or "unknown"),
            created_at=attrs.get("Created"),
            started_at=state.get("StartedAt"),
            finished_at=state.get("FinishedAt"),
            restart_policy=(host_config.get("RestartPolicy") or {}).get("Name"),
            health_status=((state.get("Health") or {}).get("Status")),
            hw_id=hw_id,
            pos_id_hint=pos_id_hint,
            git_repo_url=env.get("MDS_REPO_URL"),
            git_branch=env.get("MDS_BRANCH"),
            git_sync_enabled=_env_flag(env.get("MDS_SITL_GIT_SYNC"), False) if "MDS_SITL_GIT_SYNC" in env else None,
            requirements_sync_enabled=(
                _env_flag(env.get("MDS_SITL_REQUIREMENTS_SYNC"), False)
                if "MDS_SITL_REQUIREMENTS_SYNC" in env
                else None
            ),
            startup_script_source=startup_script_source,
            callback_gcs_ip=env.get("MDS_GCS_IP"),
            callback_gcs_api_port=callback_gcs_api_port,
            ip_addresses=ip_addresses,
        )

    @staticmethod
    def _derive_hw_id(container_name: str, env: dict[str, str]) -> str | None:
        value = env.get("MDS_HW_ID")
        if value:
            return str(value).strip()
        match = _CONTAINER_NAME_PATTERN.match(str(container_name))
        if match:
            return match.group(1)
        return None

    def _ensure_mutation_allowed(self, *, allow_cleanup_when_runtime_disabled: bool = False) -> None:
        if not bool(getattr(self.params, "sim_mode", False)) and not allow_cleanup_when_runtime_disabled:
            raise RuntimeError(
                "SITL reconcile/create/restart/image workflows are only available when GCS is running in simulation mode"
            )

        docker_state = self._get_docker_state()
        if not docker_state.daemon_reachable:
            raise RuntimeError(docker_state.error or "Docker daemon is not reachable")

    def _desired_drone_ids(self, request: SitlControlReconcileRequest) -> list[int]:
        return list(range(request.start_id, request.start_id + request.target_count))

    def _read_fallback_instance_logs(
        self,
        container: Any,
        env: dict[str, str],
        *,
        tail_lines: int,
    ) -> tuple[str | None, list[str]]:
        base_dir = str(env.get("MDS_BASE_DIR") or "/root/mavsdk_drone_show").strip() or "/root/mavsdk_drone_show"
        candidates = [
            ("startup_sitl.log", f"{base_dir}/logs/startup_sitl.log"),
            ("coordinator.log", f"{base_dir}/logs/coordinator.log"),
            ("sitl_simulation.log", f"{base_dir}/logs/sitl_simulation.log"),
            ("mavlink_router.log", f"{base_dir}/logs/mavlink_router.log"),
        ]
        for source_name, path in candidates:
            lines = self._read_container_file_tail(container, path, tail_lines=tail_lines)
            if lines:
                return source_name, lines
        return None, []

    @staticmethod
    def _read_container_file_tail(container: Any, path: str, *, tail_lines: int) -> list[str]:
        command = [
            "/bin/sh",
            "-lc",
            f"test -f {shlex.quote(path)} && tail -n {int(tail_lines)} {shlex.quote(path)}",
        ]
        try:
            result = container.exec_run(command)
        except Exception:
            return []

        exit_code = getattr(result, "exit_code", None)
        output = getattr(result, "output", b"")
        if exit_code not in (0, None):
            return []
        content = output.decode("utf-8", errors="replace") if isinstance(output, (bytes, bytearray)) else str(output or "")
        return [line for line in content.splitlines() if line]

    def _desired_container_names(self, request: SitlControlReconcileRequest) -> set[str]:
        return {f"drone-{drone_id}" for drone_id in self._desired_drone_ids(request)}

    def _current_instance_ids(self) -> list[int]:
        client, _docker_state = self._get_client()
        if client is None:
            return []
        try:
            instance_ids: list[int] = []
            for container in self._list_relevant_containers(client):
                hw_id = self._derive_hw_id(container.name, _env_map((((container.attrs or {}).get("Config") or {}).get("Env") or []))
                )
                if hw_id and hw_id.isdigit():
                    instance_ids.append(int(hw_id))
            return sorted(set(instance_ids))
        finally:
            self._close_client(client)

    def _current_ip_octets(self) -> list[int]:
        client, _docker_state = self._get_client()
        if client is None:
            return []
        try:
            octets: list[int] = []
            for container in self._list_relevant_containers(client):
                summary = self._summarize_container(container)
                for address in summary.ip_addresses.values():
                    try:
                        octets.append(int(str(address).split(".")[-1]))
                    except Exception:
                        continue
            return sorted(set(octets))
        finally:
            self._close_client(client)

    def _resolve_create_instance_id(self, request: SitlControlCreateInstanceRequest) -> int:
        current = self._current_instance_ids()
        next_id = request.instance_id or (max(current, default=0) + 1)
        end = next_id + request.count
        if end > 1000:
            raise ValueError("No SITL instance id remains in the supported range")
        conflict = next((i for i in current if next_id <= i < end), None)
        if conflict is not None:
            raise ValueError(f"SITL instance drone-{conflict} already exists")
        return next_id

    def _resolve_create_instance_ip(self, request: SitlControlCreateInstanceRequest, instance_id: int) -> int:
        current = self._current_ip_octets()
        next_octet = request.ip_last_octet or (max(current) + 1 if current else max(2, instance_id + 1))
        end = next_octet + request.count
        if end > 255:
            raise ValueError("No SITL IP address remains in the configured /24 range")
        conflict = next((i for i in current if next_octet <= i < end), None)
        if conflict is not None:
            raise ValueError(f"SITL IP last octet {conflict} is already in use")
        return next_octet

    def _build_reconcile_command(self, request: SitlControlReconcileRequest) -> list[str]:
        command = [
            "bash",
            "multiple_sitl/create_dockers.sh",
            str(request.target_count),
            "--start-id",
            str(request.start_id),
            "--start-ip",
            str(request.start_ip),
        ]
        if request.subnet:
            command.extend(["--subnet", request.subnet])
        return command

    def _build_create_instance_command(self, instance_id: int, ip_last_octet: int, request: SitlControlCreateInstanceRequest) -> list[str]:
        command = [
            "bash",
            "multiple_sitl/create_dockers.sh",
            str(request.count),
            "--start-id",
            str(instance_id),
            "--start-ip",
            str(ip_last_octet),
            "--add-only",
        ]
        if request.subnet:
            command.extend(["--subnet", request.subnet])
        return command

    def _build_reconcile_env(self, request: SitlControlReconcileRequest) -> dict[str, str]:
        return self._build_lifecycle_env(request)

    def _build_create_instance_env(self, request: SitlControlCreateInstanceRequest) -> dict[str, str]:
        return self._build_lifecycle_env(request)

    def _build_lifecycle_env(
        self,
        request: SitlControlReconcileRequest | SitlControlCreateInstanceRequest,
    ) -> dict[str, str]:
        env = os.environ.copy()
        git_sync_enabled = (
            request.git_sync_enabled
            if request.git_sync_enabled is not None
            else _env_flag(env.get("MDS_SITL_GIT_SYNC"), False)
        )
        requirements_sync_enabled = (
            request.requirements_sync_enabled
            if request.requirements_sync_enabled is not None
            else _env_flag(env.get("MDS_SITL_REQUIREMENTS_SYNC"), False)
        )
        env["MDS_SITL_GIT_SYNC"] = "true" if git_sync_enabled else "false"
        env["MDS_SITL_REQUIREMENTS_SYNC"] = "true" if requirements_sync_enabled else "false"
        if "MDS_SITL_USE_HOST_STARTUP_SCRIPT" not in env:
            env["MDS_SITL_USE_HOST_STARTUP_SCRIPT"] = "true" if git_sync_enabled else "false"
        if request.image_ref:
            env["MDS_DOCKER_IMAGE"] = request.image_ref
        if request.docker_network_name:
            env["MDS_SITL_DOCKER_NETWORK"] = request.docker_network_name

        # Child SITL processes report command execution and telemetry back to
        # the GCS instance that created them. Derive this endpoint from the
        # active runtime instead of allowing image/profile defaults to point at
        # another GCS process on the host.
        gcs_ip = str(
            getattr(self.params, "GCS_IP", None)
            or env.get("MDS_GCS_IP")
            or ""
        ).strip()
        raw_gcs_port = getattr(self.params, "gcs_api_port", None) or env.get("MDS_GCS_API_PORT")
        try:
            gcs_port = int(raw_gcs_port) if raw_gcs_port is not None else 0
        except (TypeError, ValueError):
            gcs_port = 0
        if gcs_ip:
            env["MDS_GCS_IP"] = gcs_ip
            env["MDS_CONNECTIVITY_IP"] = gcs_ip
        if gcs_port > 0:
            env["MDS_GCS_API_PORT"] = str(gcs_port)
            env["MDS_CONNECTIVITY_PORT"] = str(gcs_port)
        return env

    def _default_release_output_dir(self) -> str:
        return str(Path(self.repo_root) / "release_artifacts")

    def _build_image_release_command(self, request: SitlControlImageReleaseRequest) -> list[str]:
        command = [
            "bash",
            "tools/release_sitl_image.sh",
            "--base-image",
            request.base_image_ref,
            "--image-repo",
            request.image_repo,
            "--version-tag",
            request.version_tag,
        ]
        if request.repo_url:
            command.extend(["--repo-url", request.repo_url])
        if request.branch:
            command.extend(["--branch", request.branch])
        if not request.tag_latest:
            command.append("--no-tag-latest")
        if not request.tag_commit:
            command.append("--no-tag-commit")
        if request.export_archive:
            command.append("--package")
            command.extend(["--output-dir", request.output_dir or self._default_release_output_dir()])
            if request.archive_basename:
                command.extend(["--archive-basename", request.archive_basename])
            if not request.compress_archive:
                command.append("--no-compress")
        return command

    def _launch_background_operation(self, *, target: Callable[..., None], name: str, args: tuple[Any, ...]) -> None:
        thread = threading.Thread(target=target, name=name, args=args, daemon=True)
        thread.start()

    def _launch_lifecycle_operation(
        self,
        *,
        target: Callable[..., None],
        name: str,
        args: tuple[Any, ...],
    ) -> None:
        self._launch_background_operation(
            target=self._run_serialized_lifecycle_operation,
            name=name,
            args=(target, args),
        )

    def _run_serialized_lifecycle_operation(
        self,
        target: Callable[..., None],
        args: tuple[Any, ...],
    ) -> None:
        with self._lifecycle_lock:
            target(*args)

    def _create_operation(
        self,
        *,
        operation_type: str,
        summary: str,
        detail: str | None = None,
        affected_instances: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> SitlControlOperationResponse:
        timestamp = _now_ms()
        operation_metadata = dict(metadata or {})
        operation_metadata.setdefault("monitor_timeout_seconds", _operation_monitor_timeout_seconds())
        operation = SitlControlOperationResponse(
            operation_id=f"sitl-{uuid.uuid4().hex[:12]}",
            operation_type=operation_type,
            status="accepted",
            summary=summary,
            detail=detail,
            affected_instances=list(affected_instances or []),
            metadata=operation_metadata,
            log_lines=[],
            created_at=timestamp,
            updated_at=timestamp,
            completed_at=None,
        )
        with self._operations_lock:
            self._operations[operation.operation_id] = operation
            self._prune_operation_history_locked()
        return operation

    def _update_operation(self, operation_id: str, **updates: Any) -> SitlControlOperationResponse | None:
        with self._operations_lock:
            current = self._operations.get(str(operation_id))
            if current is None:
                return None
            merged = current.model_dump(mode="json")
            merged.update(updates)
            merged["updated_at"] = _now_ms()
            next_operation = SitlControlOperationResponse.model_validate(merged)
            self._operations[operation_id] = next_operation
            return next_operation

    def _append_operation_log(self, operation_id: str, line: str) -> None:
        normalized = str(line).rstrip()
        if not normalized:
            return
        with self._operations_lock:
            current = self._operations.get(str(operation_id))
            if current is None:
                return
            next_lines = list(current.log_lines)
            next_lines.append(normalized)
            next_lines = next_lines[-_DEFAULT_LOG_LIMIT:]
            merged = current.model_dump(mode="json")
            merged["log_lines"] = next_lines
            merged["updated_at"] = _now_ms()
            self._operations[operation_id] = SitlControlOperationResponse.model_validate(merged)

    def _mark_operation_running(self, operation_id: str, *, detail: str | None = None) -> None:
        updates: dict[str, Any] = {"status": "running"}
        if detail is not None:
            updates["detail"] = detail
        self._update_operation(operation_id, **updates)

    def _mark_operation_succeeded(self, operation_id: str, *, summary: str, detail: str | None = None) -> None:
        self._update_operation(
            operation_id,
            status="succeeded",
            summary=summary,
            detail=detail,
            completed_at=_now_ms(),
        )

    def _mark_operation_failed(self, operation_id: str, *, summary: str, detail: str) -> None:
        self._update_operation(
            operation_id,
            status="failed",
            summary=summary,
            detail=detail,
            completed_at=_now_ms(),
        )
        self._append_operation_log(operation_id, f"ERROR: {detail}")

    def _process_failure_detail(
        self,
        operation_id: str,
        *,
        command_name: str,
        return_code: int,
    ) -> str:
        """Return a bounded, operator-actionable process failure summary."""

        with self._operations_lock:
            operation = self._operations.get(str(operation_id))
            log_lines = list(operation.log_lines) if operation is not None else []

        relevant_lines: list[str] = []
        for raw_line in log_lines:
            line = _ANSI_ESCAPE_SEQUENCE_PATTERN.sub("", str(raw_line)).strip()
            if not line or not _PROCESS_FAILURE_LOG_PATTERN.search(line):
                continue
            line = " ".join(line.split())
            if line not in relevant_lines:
                relevant_lines.append(line[:300])

        detail = f"{command_name} exited with code {return_code}"
        if relevant_lines:
            detail += ": " + " | ".join(relevant_lines[-3:])
        return detail[:900]

    def _running_instance_guard_matches(
        self,
        operation_id: str,
        expected_count: int | None,
    ) -> bool:
        """Recheck a narrowing inventory guard while holding the lifecycle lock."""

        if expected_count is None:
            return True
        snapshot = self.list_instances()
        observed_count = snapshot.running_instance_count
        if observed_count is None:
            self._mark_operation_failed(
                operation_id,
                summary="SITL action condition unavailable",
                detail=(
                    "Running SITL instance count could not be verified; "
                    "no lifecycle mutation was started."
                ),
            )
            return False
        if observed_count != expected_count:
            self._mark_operation_failed(
                operation_id,
                summary="SITL action condition changed",
                detail=(
                    f"Expected {expected_count} running SITL instance(s), "
                    f"but found {observed_count}; no lifecycle mutation was started."
                ),
            )
            return False
        return True

    def _prune_operation_history_locked(self) -> None:
        ordered_ids = sorted(self._operations, key=lambda key: self._operations[key].created_at, reverse=True)
        for operation_id in ordered_ids[_DEFAULT_HISTORY_LIMIT:]:
            self._operations.pop(operation_id, None)

    def _run_reconcile_operation(self, operation_id: str, request: SitlControlReconcileRequest) -> None:
        self._mark_operation_running(operation_id)
        if not self._running_instance_guard_matches(
            operation_id,
            request.expected_running_instance_count,
        ):
            return
        command = self._build_reconcile_command(request)
        env = self._build_reconcile_env(request)
        desired_names = self._desired_container_names(request)

        self._append_operation_log(operation_id, f"Command: {' '.join(command)}")
        if request.image_ref:
            self._append_operation_log(operation_id, f"Image: {request.image_ref}")
        self._append_operation_log(
            operation_id,
            "Sync flags: "
            f"git={'on' if _env_flag(env.get('MDS_SITL_GIT_SYNC'), True) else 'off'}, "
            f"requirements={'on' if _env_flag(env.get('MDS_SITL_REQUIREMENTS_SYNC'), True) else 'off'}",
        )
        self._append_operation_log(
            operation_id,
            "Startup script: "
            + (
                "host override from current repo"
                if _env_flag(env.get("MDS_SITL_USE_HOST_STARTUP_SCRIPT"), False)
                else "image-baked script"
            ),
        )
        if env.get("MDS_GCS_IP") and env.get("MDS_GCS_API_PORT"):
            self._append_operation_log(
                operation_id,
                f"Runtime GCS callback endpoint: http://{env['MDS_GCS_IP']}:{env['MDS_GCS_API_PORT']}",
            )

        try:
            process = subprocess.Popen(
                command,
                cwd=self.repo_root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except Exception as exc:
            self._mark_operation_failed(
                operation_id,
                summary="SITL reconcile failed",
                detail=f"Failed to launch create_dockers.sh: {exc}",
            )
            return

        try:
            if process.stdout is not None:
                for line in process.stdout:
                    self._append_operation_log(operation_id, line)
            return_code = process.wait()
        except Exception as exc:
            process.kill()
            process.wait()
            self._mark_operation_failed(
                operation_id,
                summary="SITL reconcile failed",
                detail=f"Reconcile process aborted unexpectedly: {exc}",
            )
            return

        if return_code != 0:
            self._mark_operation_failed(
                operation_id,
                summary="SITL reconcile failed",
                detail=self._process_failure_detail(
                    operation_id,
                    command_name="create_dockers.sh",
                    return_code=return_code,
                ),
            )
            return

        try:
            removed_names = self._remove_unmanaged_instances(desired_names, operation_id=operation_id)
        except Exception as exc:
            self._mark_operation_failed(
                operation_id,
                summary="SITL reconcile incomplete",
                detail=f"Fleet created but extra container cleanup failed: {exc}",
            )
            return

        detail = f"{len(desired_names)} desired container(s) now match the requested fleet."
        if removed_names:
            detail = f"{detail} Removed extras: {', '.join(sorted(removed_names))}."
        self._mark_operation_succeeded(
            operation_id,
            summary=f"SITL fleet reconciled to {len(desired_names)} instance(s)",
            detail=detail,
        )

    def _run_create_instance_operation(
        self,
        operation_id: str,
        request: SitlControlCreateInstanceRequest,
    ) -> None:
        self._mark_operation_running(operation_id)
        if not self._running_instance_guard_matches(
            operation_id,
            request.expected_running_instance_count,
        ):
            return
        try:
            instance_id = self._resolve_create_instance_id(request)
            ip_last_octet = self._resolve_create_instance_ip(request, instance_id)
        except Exception as exc:
            self._mark_operation_failed(
                operation_id,
                summary="SITL create failed",
                detail=f"Instance allocation failed: {exc}",
            )
            return
        command = self._build_create_instance_command(instance_id, ip_last_octet, request)
        env = self._build_create_instance_env(request)
        desired_names = [f"drone-{idx}" for idx in range(instance_id, instance_id + request.count)]
        scope = desired_names[0] if request.count == 1 else f"{desired_names[0]} to {desired_names[-1]}"
        self._update_operation(
            operation_id,
            summary=f"Creating {scope}",
            detail="Adding SITL containers to the existing fleet.",
            affected_instances=desired_names,
            metadata={
                **request.model_dump(mode="json", exclude_none=True),
                "resolved_instance_id": instance_id,
                "resolved_ip_last_octet": ip_last_octet,
                "effective_git_sync_enabled": _env_flag(
                    env.get("MDS_SITL_GIT_SYNC"),
                    True,
                ),
                "effective_requirements_sync_enabled": _env_flag(
                    env.get("MDS_SITL_REQUIREMENTS_SYNC"),
                    True,
                ),
                "effective_gcs_ip": env.get("MDS_GCS_IP"),
                "effective_gcs_api_port": env.get("MDS_GCS_API_PORT"),
            },
        )

        self._append_operation_log(operation_id, f"Command: {' '.join(command)}")
        self._append_operation_log(operation_id, f"Target: {scope} (first address .{ip_last_octet})")
        self._append_operation_log(
            operation_id,
            "Sync flags: "
            f"git={'on' if _env_flag(env.get('MDS_SITL_GIT_SYNC'), True) else 'off'}, "
            f"requirements={'on' if _env_flag(env.get('MDS_SITL_REQUIREMENTS_SYNC'), True) else 'off'}",
        )
        if env.get("MDS_GCS_IP") and env.get("MDS_GCS_API_PORT"):
            self._append_operation_log(
                operation_id,
                f"Runtime GCS callback endpoint: http://{env['MDS_GCS_IP']}:{env['MDS_GCS_API_PORT']}",
            )
        if request.image_ref:
            self._append_operation_log(operation_id, f"Image: {request.image_ref}")

        try:
            process = subprocess.Popen(
                command,
                cwd=self.repo_root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except Exception as exc:
            self._mark_operation_failed(
                operation_id,
                summary="SITL create failed",
                detail=f"Failed to launch create_dockers.sh: {exc}",
            )
            return

        try:
            if process.stdout is not None:
                for line in process.stdout:
                    self._append_operation_log(operation_id, line)
            return_code = process.wait()
        except Exception as exc:
            process.kill()
            process.wait()
            self._mark_operation_failed(
                operation_id,
                summary="SITL create failed",
                detail=f"Create process aborted unexpectedly: {exc}",
            )
            return

        if return_code != 0:
            self._mark_operation_failed(
                operation_id,
                summary="SITL create failed",
                detail=self._process_failure_detail(
                    operation_id,
                    command_name="create_dockers.sh",
                    return_code=return_code,
                ),
            )
            return

        self._mark_operation_succeeded(
            operation_id,
            summary=f"Created {scope}",
            detail=f"Added {scope} to the fleet.",
        )

    def _run_instance_action(self, operation_id: str, instance_name: str, action: str) -> None:
        action = str(action)
        self._mark_operation_running(operation_id)
        client, _docker_state = self._get_client()
        if client is None:
            self._mark_operation_failed(
                operation_id,
                summary=f"SITL {action} failed",
                detail="Docker daemon is unavailable",
            )
            return

        try:
            container = client.containers.get(instance_name)
        except (NotFound, KeyError):
            self._mark_operation_failed(
                operation_id,
                summary=f"SITL {action} failed",
                detail=f"SITL container {instance_name} not found",
            )
            self._close_client(client)
            return

        if not self._is_relevant_container(container):
            self._mark_operation_failed(
                operation_id,
                summary=f"SITL {action} failed",
                detail=f"SITL container {instance_name} not found",
            )
            self._close_client(client)
            return

        try:
            if action == "restart":
                self._append_operation_log(operation_id, f"Restarting {instance_name}")
                if not self._managed_instance_action(client, container, action, operation_id=operation_id):
                    container.restart()
                if hasattr(container, "reload"):
                    container.reload()
                self._mark_operation_succeeded(
                    operation_id,
                    summary=f"Restarted {instance_name}",
                    detail="Docker accepted the restart and refreshed the container state.",
                )
            elif action == "remove":
                self._append_operation_log(operation_id, f"Removing {instance_name}")
                if not self._managed_instance_action(client, container, action, operation_id=operation_id):
                    container.remove(force=True)
                self._mark_operation_succeeded(
                    operation_id,
                    summary=f"Removed {instance_name}",
                    detail="Container removed from the local SITL fleet.",
                )
            else:
                self._mark_operation_failed(
                    operation_id,
                    summary="Unsupported SITL action",
                    detail=f"Unsupported container action: {action}",
                )
        except Exception as exc:
            self._mark_operation_failed(
                operation_id,
                summary=f"SITL {action} failed",
                detail=str(exc),
            )
        finally:
            self._close_client(client)

    def _run_instance_batch_action(self, operation_id: str, action: str, instance_names: list[str], expected_container_ids=None) -> None:
        self._mark_operation_running(operation_id)
        client, _docker_state = self._get_client()
        if client is None:
            self._mark_operation_failed(
                operation_id,
                summary=f"SITL {action} failed",
                detail="Docker daemon is unavailable",
            )
            return

        completed: list[str] = []
        try:
            containers = []
            for instance_name in instance_names:
                try:
                    container = client.containers.get(instance_name)
                except (NotFound, KeyError):
                    if expected_container_ids is not None:
                        raise ValueError(f"{instance_name} disappeared. Select the current simulators again.")
                    self._append_operation_log(operation_id, f"Skipping missing container {instance_name}")
                    continue

                if not self._is_relevant_container(container):
                    if expected_container_ids is not None:
                        raise ValueError(f"{instance_name} changed. Select the current simulators again.")
                    self._append_operation_log(operation_id, f"Skipping unmanaged container {instance_name}")
                    continue

                if expected_container_ids is not None and expected_container_ids.get(instance_name) != container.id:
                    raise ValueError(f"{instance_name} changed. Select the current simulators again.")
                containers.append((instance_name, container))

            for instance_name, container in containers:
                if action == "restart":
                    self._append_operation_log(operation_id, f"Restarting {instance_name}")
                    if not self._managed_instance_action(client, container, action, operation_id=operation_id):
                        container.restart()
                    if hasattr(container, "reload"):
                        container.reload()
                elif action == "stop":
                    self._append_operation_log(operation_id, f"Stopping {instance_name}")
                    if not self._managed_instance_action(client, container, action, operation_id=operation_id):
                        container.stop()
                elif action == "remove":
                    self._append_operation_log(operation_id, f"Removing {instance_name}")
                    if not self._managed_instance_action(client, container, action, operation_id=operation_id):
                        container.remove(force=True)
                else:
                    self._mark_operation_failed(
                        operation_id,
                        summary="Unsupported SITL action",
                        detail=f"Unsupported container action: {action}",
                    )
                    return
                completed.append(instance_name)
        except Exception as exc:
            self._mark_operation_failed(
                operation_id,
                summary=f"SITL {action} failed",
                detail=str(exc),
            )
            return
        finally:
            self._close_client(client)

        verb = {"restart": "Restarted", "stop": "Stopped", "remove": "Removed"}[action]
        detail = f"{verb} {len(completed)} instance(s)."
        if len(completed) != len(instance_names):
            detail = f"{detail} Requested {len(instance_names)}."
        self._mark_operation_succeeded(
            operation_id,
            summary=f"{verb} {len(completed)} instance(s)",
            detail=detail,
        )

    def _run_image_release_operation(self, operation_id: str, request: SitlControlImageReleaseRequest) -> None:
        self._mark_operation_running(operation_id)
        command = self._build_image_release_command(request)
        env = os.environ.copy()
        output_dir = request.output_dir or self._default_release_output_dir()

        self._append_operation_log(operation_id, f"Command: {' '.join(command)}")
        self._append_operation_log(operation_id, f"Base image: {request.base_image_ref}")
        self._append_operation_log(operation_id, f"Target image: {request.image_repo}:{request.version_tag}")
        if request.export_archive:
            self._append_operation_log(operation_id, f"Archive output: {output_dir}")

        try:
            process = subprocess.Popen(
                command,
                cwd=self.repo_root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except Exception as exc:
            self._mark_operation_failed(
                operation_id,
                summary="SITL image save failed",
                detail=f"Failed to launch release_sitl_image.sh: {exc}",
            )
            return

        try:
            if process.stdout is not None:
                for line in process.stdout:
                    self._append_operation_log(operation_id, line)
            return_code = process.wait()
        except Exception as exc:
            process.kill()
            process.wait()
            self._mark_operation_failed(
                operation_id,
                summary="SITL image save failed",
                detail=f"Image release process aborted unexpectedly: {exc}",
            )
            return

        if return_code != 0:
            self._mark_operation_failed(
                operation_id,
                summary="SITL image save failed",
                detail=f"release_sitl_image.sh exited with code {return_code}",
            )
            return

        detail = f"Saved {request.image_repo}:{request.version_tag}"
        if request.export_archive:
            detail = f"{detail} and exported archive artifacts to {output_dir}."
        else:
            detail = f"{detail} with updated Docker tags."
        self._mark_operation_succeeded(
            operation_id,
            summary=f"Saved image {request.image_repo}:{request.version_tag}",
            detail=detail,
        )

    def _remove_unmanaged_instances(self, desired_names: set[str], *, operation_id: str) -> list[str]:
        client, docker_state = self._get_client()
        if client is None:
            raise RuntimeError(docker_state.error or "Docker daemon is unavailable")

        removed_names: list[str] = []
        try:
            for container in sorted(self._list_relevant_containers(client), key=lambda item: item.name):
                if container.name in desired_names:
                    continue
                if not _CONTAINER_NAME_PATTERN.match(str(container.name)):
                    continue
                self._append_operation_log(operation_id, f"Removing extra container {container.name}")
                if not self._managed_instance_action(client, container, "remove", operation_id=operation_id):
                    container.remove(force=True)
                removed_names.append(str(container.name))
        finally:
            self._close_client(client)
        return removed_names

    def _managed_instance_action(self, client, container, action, *, operation_id):
        from src.project_data.sitl_lifecycle import managed_slot_action
        home = os.environ.get("MDS_USER_HOME") or os.environ.get("HOME") or str(Path.home())
        runtime_root = Path(os.environ.get("MDS_SITL_HOST_RUNTIME_ROOT",
                                          str(Path(home) / ".local/share/mavsdk_drone_show/sitl_runtime")))
        code = Path(self.repo_root).resolve()
        readonly = [code, code / "multiple_sitl/startup_sitl.sh", code / "tools/git_token_askpass.sh",
                    Path(os.environ.get("MDS_SITL_HOST_SWARM_TRAJECTORY_DIR", str(code / "shapes_sitl/swarm_trajectory")))]
        for key in ("MDS_GIT_AUTH_TOKEN_FILE", "MDS_GIT_SSH_KEY_FILE", "MDS_SITL_GCS_API_TOKEN_FILE", "MDS_GCS_API_TOKEN_FILE"):
            if os.environ.get(key):
                readonly.append(Path(os.environ[key]).resolve())
        def progress(stage):
            label = f"{stage} {container.name}"
            self._update_operation(operation_id, summary=label)
            self._append_operation_log(operation_id, label)
        return managed_slot_action(client, container, action, runtime_root=runtime_root,
                                   code_root=code, readonly_sources=tuple(map(str, readonly)), progress=progress)

    @staticmethod
    def _close_client(client: Any) -> None:
        try:
            client.close()
        except Exception:
            pass
