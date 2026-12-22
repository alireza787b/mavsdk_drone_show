"""Native companion settings API. The running companion supplies its own hardware ID."""

from contextlib import nullcontext
from typing import Any, Callable, Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from src.drone_api_routes import DRONE_ENV_ROUTE, DRONE_IDENTITY_ROUTE
from src.enrollment_endpoints import ServiceIdentity
from src.settings.identity import bind_service_identity
from src.settings.env_files import (
    EnvFileBindingError, env_assignments, locked_env_target, persist_env_updates, publish_env_text,
    read_env_text, render_env_updates, resolve_env_target,
)
from src.settings.env_registry import EnvRegistryError, load_env_registry
from src.settings.env_status import build_node_env_response, node_env_binding, validate_node_env_candidate, validate_node_env_updates
from src.settings.runtime import get_local_env_path


class DroneEnvRuntimeResponse(BaseModel):
    status_source: str = "unknown"
    registry_version: int = 0
    registry_hash: str = ""
    local_env_path: str = ""
    local_env_present: bool = False
    node_identity_path: str = ""
    node_identity_present: bool = False
    runtime_mode: str = "unknown"
    runtime_mode_source: str = "unknown"
    hw_id: Optional[int] = None
    hw_id_source: str = "unknown"
    configured_key_count: int = 0
    configured_node_key_count: int = 0
    registered_node_key_count: int = 0
    unknown_keys: List[str] = Field(default_factory=list)
    deprecated_keys: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class DroneEnvEntryResponse(BaseModel):
    group_label: Optional[str] = None
    name: str
    title: str
    scope: str
    domain: str
    source_of_truth: str
    value_type: str
    value: Optional[Any] = None
    effective_value: Optional[str] = None
    effective_source: Optional[str] = None
    value_present: bool
    secret: bool
    secret_configured: bool = False
    default: Optional[Any] = None
    inherited_value: str | None = None
    editable: bool
    ui_visibility: str
    restart_required: str
    apply_action: str
    params_attribute: Optional[str] = None
    minimum: Optional[float] = None
    exclusive_minimum: Optional[float] = None
    maximum: Optional[float] = None
    allowed_values: List[Any] = Field(default_factory=list)
    docs: str
    deprecated: bool = False
    replacement: Optional[str] = None
    notes: str = ""


class DroneEnvResponse(BaseModel):
    node_uuid: str | None = None
    process_boot_id: str | None = None
    hw_id: str | None
    revision: str | None
    config_path: str
    config_present: bool
    registry_version: int
    registry_hash: str
    values: List[DroneEnvEntryResponse] = Field(default_factory=list)
    unknown_keys: List[str] = Field(default_factory=list)
    deprecated_keys: List[str] = Field(default_factory=list)
    summary: DroneEnvRuntimeResponse
    warnings: List[str] = Field(default_factory=list)


class DroneEnvUpdateRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    updates: Dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = False


class DroneEnvUpdateResponse(BaseModel):
    success: bool
    dry_run: bool
    config_path: str
    updated_keys: List[str] = Field(default_factory=list)
    changed_keys: List[str] = Field(default_factory=list)
    restart_required: bool
    apply_actions: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class DroneEnvReviewRequest(DroneEnvUpdateRequest):
    expected_hw_id: str = Field(pattern=r"^[1-9][0-9]*$", coerce_numbers_to_str=True)
    expected_revision: str = Field(min_length=1, pattern=r"\S")


class ExpectedNodeIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    node_uuid: str = Field(min_length=1, max_length=256)
    runtime_mode: Literal["real", "sitl"]


class NativeDroneEnvReviewRequest(DroneEnvReviewRequest):
    expected_identity: ExpectedNodeIdentity | None = None


class DroneEnvChange(BaseModel):
    name: str
    before: str | None
    before_present: bool
    after: str


class DroneEnvReviewResponse(DroneEnvUpdateResponse):
    node_uuid: str | None = None
    runtime_mode: str | None = None
    hw_id: str
    revision: str
    changes: list[DroneEnvChange]


def create_node_env_router(running_hw_id: Callable[[], int | str | None], *, running_params: Callable[[], Any] | None = None,
                           serving_identity: Callable[[], ServiceIdentity | None] | None = None) -> APIRouter:
    router = APIRouter()
    serving_identity = serving_identity or bind_service_identity(running_hw_id)

    @router.get(DRONE_IDENTITY_ROUTE, response_model=ServiceIdentity)
    def get_service_identity(response: Response):
        response.headers["Cache-Control"] = "no-store"
        identity = serving_identity()
        if identity is None:
            raise HTTPException(409, "Serving process and installed board identity could not be verified.")
        return identity

    @router.get(DRONE_ENV_ROUTE, response_model=DroneEnvResponse)
    def get_node_env(response: Response, include_hidden: bool = False):
        """Inspect the settings and measured identity on this companion."""
        try:
            response.headers["Cache-Control"] = "no-store"
            body = build_node_env_response(
                running_hw_id=running_hw_id(), include_hidden=include_hidden,
                running_params=running_params() if running_params else None,
            )
            identity = serving_identity()
            if identity and identity.matches_identity(hw_id=body.get("hw_id"), node_uuid=body.get("node_uuid"),
                                                     runtime_mode=body["summary"].get("runtime_mode")):
                body["process_boot_id"] = identity.process_boot_id
            return body
        except (EnvRegistryError, OSError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.put(DRONE_ENV_ROUTE, response_model=DroneEnvUpdateResponse)
    def update_node_env(payload: DroneEnvUpdateRequest):
        """Legacy direct update of registry-approved node-local env keys."""
        try:
            registry = load_env_registry()
            validated, warnings, actions, restart = validate_node_env_updates(payload.updates, registry)
            path = get_local_env_path()

            def validate_candidate(current, updates):
                validate_node_env_candidate(current, updates, registry)

            if payload.dry_run:
                validate_candidate(env_assignments(read_env_text(resolve_env_target(path))), validated)
            keys = [] if payload.dry_run or not validated else list(
                persist_env_updates(path, validated, validate_candidate=validate_candidate).changed_keys)
            return DroneEnvUpdateResponse(
                success=True, dry_run=payload.dry_run, config_path=str(path), updated_keys=list(validated),
                changed_keys=keys, restart_required=bool(restart and (payload.dry_run or keys)),
                apply_actions=actions, warnings=warnings,
            )
        except (EnvRegistryError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.patch(DRONE_ENV_ROUTE, response_model=DroneEnvReviewResponse)
    def review_node_env(payload: NativeDroneEnvReviewRequest):
        """Review or save a change against this exact companion and its settings baseline."""
        path = get_local_env_path()
        try:
            registry = load_env_registry()
            validated, warnings, _, _ = validate_node_env_updates(payload.updates, registry)
            write = not payload.dry_run and bool(validated)

            def check_binding(target, text, values):
                if get_local_env_path() != path or load_env_registry().content_hash != registry.content_hash:
                    raise HTTPException(409, "Companion settings binding changed. Reload and review again.")
                binding = node_env_binding(running_hw_id(), values)
                if (binding is None or binding.hw_id != payload.expected_hw_id
                        or (payload.expected_identity is not None and
                            (binding.node_uuid, binding.mode) != (payload.expected_identity.node_uuid,
                                                                 payload.expected_identity.runtime_mode))
                        or binding.revision(path, target, text, registry) != payload.expected_revision):
                    raise HTTPException(409, "Companion identity or settings changed. Reload this companion and review again.")
                return binding

            if write and not path.parent.exists():
                check_binding(resolve_env_target(path), None, {})
            with locked_env_target(path) if write else nullcontext(resolve_env_target(path)) as target:
                original = read_env_text(target)
                values = env_assignments(original)
                binding = check_binding(target, original, values)
                validate_node_env_candidate(values, validated, registry)
                revision = payload.expected_revision
                updated, keys = render_env_updates(original, validated)
                changes = [DroneEnvChange(name=key, before=values.get(key), before_present=key in values,
                                          after=validated[key]) for key in keys]
                actions = sorted({registry.require(key).apply_action for key in keys} - {"none"})
                if write and keys:
                    publish_env_text(path, target, original, updated,
                                     check_binding=lambda: check_binding(target, original, values))
                    revision = binding.revision(path, target, updated, registry)
            return DroneEnvReviewResponse(
                success=True, dry_run=payload.dry_run, config_path=str(path), hw_id=binding.hw_id, revision=revision,
                node_uuid=binding.node_uuid, runtime_mode=binding.mode,
                updated_keys=list(validated), changed_keys=list(keys) if write else [], changes=changes,
                apply_actions=actions, warnings=warnings,
                restart_required=bool(actions or any(registry.require(key).restart_required != "none" for key in keys)),
            )
        except EnvFileBindingError as exc:
            raise HTTPException(409, "Companion settings binding changed. Reload and review again.") from exc
        except (EnvRegistryError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    return router
