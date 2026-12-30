"""Admin controls for the managed dashboard's public map settings."""

import os
from pathlib import Path
import stat
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from auth_runtime import require_admin_request
from src.settings.env_files import (
    EnvFileBindingError, env_file_revision, locked_env_target, publish_env_text, render_env_updates,
)
from tools.dashboard_public_settings import (
    LAYER, MAP_KEYS, MAP_LAYERS, MAP_STYLES, MAPTILER_KEY, MAPTILER_STYLE, MAPTILER_STYLES, PROVIDER,
    PUBLIC_MAPBOX_TOKEN, PUBLIC_MAPTILER_KEY, STYLE, TOKEN, public_settings_from_text, read_settings_text,
)


MAP_SETTINGS_ROUTE = "/api/v1/system/gcs-config/maps"
MAP_PROVIDER = Literal["auto", "leaflet", "mapbox", "maptiler"]
MAP_LAYER = Literal["esriSatellite", "osm", "openTopoMap", "googleSatellite"]
MAP_STYLE = Literal["satellite-streets-v12", "streets-v12", "outdoors-v12", "light-v11", "dark-v11"]
TILER_STYLE = Literal["hybrid", "streets-v2", "outdoor-v2"]


class MapSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    provider: MAP_PROVIDER
    default_layer: MAP_LAYER
    mapbox_style: MAP_STYLE
    maptiler_style: TILER_STYLE
    mapbox_token: SecretStr | None = Field(default=None, max_length=2048)
    maptiler_key: SecretStr | None = Field(default=None, max_length=128)

    @model_validator(mode="before")
    @classmethod
    def reject_extra_fields(cls, value):
        if isinstance(value, dict) and value.keys() - cls.model_fields.keys():
            raise ValueError("Unsupported map settings field")
        return value

    @field_validator("mapbox_token")
    @classmethod
    def require_public_token(cls, value):
        token = value.get_secret_value() if value is not None else ""
        if token and not PUBLIC_MAPBOX_TOKEN.fullmatch(token):
            raise ValueError("Enter a public Mapbox token starting with pk.")
        return value

    @field_validator("maptiler_key")
    @classmethod
    def require_public_maptiler_key(cls, value):
        key = value.get_secret_value() if value is not None else ""
        if key and not PUBLIC_MAPTILER_KEY.fullmatch(key):
            raise ValueError("Enter a public MapTiler API key")
        return value


class MapSettingsSnapshot(BaseModel):
    revision: str
    provider: MAP_PROVIDER
    default_layer: MAP_LAYER
    mapbox_style: MAP_STYLE
    maptiler_style: TILER_STYLE
    token_configured: bool
    maptiler_key_configured: bool
    writable: bool


def _dashboard_path() -> Path:
    binding = os.environ.get("MDS_DASHBOARD_ENV_FILE")
    if not binding:
        raise HTTPException(404, "This dashboard has no managed settings file.")
    path = Path(binding)
    station_config = Path(os.environ.get("MDS_GCS_SYSTEM_CONFIG") or os.environ.get("MDS_GCS_ENV_FILE")
                          or "/etc/mds/gcs.env")
    if (not path.is_absolute() or path.resolve().is_relative_to(Path(__file__).resolve().parents[2])
            or path.resolve() == station_config.resolve()):
        raise HTTPException(409, "The dashboard settings binding is invalid. Check the station installation.")
    return path


def _writable(path: Path, info: os.stat_result) -> bool:
    # Atomic replacement needs parent access and the ability to preserve ownership.
    owner = os.geteuid()
    return (path == path.resolve() and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and bool(info.st_mode & stat.S_IWUSR) and not os.listxattr(path, follow_symlinks=False)
            and (owner == 0 or (info.st_uid == owner and info.st_gid in {os.getegid(), *os.getgroups()}))
            and os.access(path, os.W_OK, effective_ids=True)
            and os.access(path.parent, os.W_OK | os.X_OK, effective_ids=True))


def _file_identity(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode, info.st_nlink, info.st_ctime_ns)


def _read_snapshot(path: Path):
    target = path.resolve()
    before = _file_identity(target.stat())
    original = read_settings_text(target)
    info = target.stat()
    if before != _file_identity(info) or path.resolve() != target:
        raise EnvFileBindingError("Dashboard settings changed while being read")
    public = public_settings_from_text(original)
    return original, public, info, MapSettingsSnapshot(
        revision=env_file_revision(path, target, original, "", "dashboard-maps", before),
        provider=public.get(PROVIDER) or "auto",
        default_layer=public.get(LAYER) or MAP_LAYERS[0],
        mapbox_style=public.get(STYLE) or MAP_STYLES[0],
        maptiler_style=public.get(MAPTILER_STYLE) or MAPTILER_STYLES[0],
        token_configured=bool(public.get(TOKEN)),
        maptiler_key_configured=bool(public.get(MAPTILER_KEY)),
        writable=_writable(path, info),
    )


def _require_map_admin(request: Request):
    auth = require_admin_request(request, detail="Admin sign-in is required to manage maps.")
    if auth.get("kind") not in {"session", "bearer"}:
        raise HTTPException(403, "Admin sign-in is required to manage maps.")


def create_map_settings_router() -> APIRouter:
    router = APIRouter(tags=["GCS Management"])

    @router.get(MAP_SETTINGS_ROUTE, response_model=MapSettingsSnapshot)
    def get_map_settings(request: Request, response: Response):
        """Read the station's saved map settings without returning the token."""
        _require_map_admin(request)
        try:
            snapshot = _read_snapshot(_dashboard_path())[-1]
        except EnvFileBindingError as exc:
            raise HTTPException(409, "Dashboard settings changed. Reload and review them.") from exc
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, "The dashboard settings could not be read. Check the station installation.") from exc
        response.headers["Cache-Control"] = "no-store"
        return snapshot

    @router.put(MAP_SETTINGS_ROUTE, response_model=MapSettingsSnapshot)
    def save_map_settings(payload: MapSettingsUpdate, request: Request, response: Response):
        """Update only map fields if the station settings still match the reviewed revision."""
        _require_map_admin(request)
        try:
            path = _dashboard_path()
            if not _writable(path, path.lstat()):
                raise HTTPException(409, "The station service cannot update this dashboard settings file.")
            with locked_env_target(path) as target:
                original, public, info, snapshot = _read_snapshot(path)
                if snapshot.revision != payload.revision or not snapshot.writable or target != path:
                    raise EnvFileBindingError("Dashboard settings changed since review")
                updates = {
                    PROVIDER: payload.provider, LAYER: payload.default_layer,
                    STYLE: payload.mapbox_style, MAPTILER_STYLE: payload.maptiler_style,
                }
                if payload.mapbox_token is not None:
                    updates[TOKEN] = payload.mapbox_token.get_secret_value()
                if payload.maptiler_key is not None:
                    updates[MAPTILER_KEY] = payload.maptiler_key.get_secret_value()
                # The dashboard dotenv reader accepts a UTF-8 BOM. Keep it as it was.
                body = original.removeprefix("\ufeff")
                candidate, changed = render_env_updates(body, updates)
                candidate = original[:len(original) - len(body)] + candidate
                readback = public_settings_from_text(candidate)
                if any(readback.get(key) != value for key, value in updates.items()) or any(
                    readback.get(key) != value for key, value in public.items() if key not in MAP_KEYS
                ):
                    raise ValueError("Could not verify the dashboard map settings")

                if changed:
                    def check_binding():
                        if _file_identity(path.lstat()) != _file_identity(info):
                            raise EnvFileBindingError("Dashboard settings changed before publication")

                    publish_env_text(path, target, original, candidate, check_binding=check_binding)
                    snapshot = _read_snapshot(path)[-1]
        except EnvFileBindingError as exc:
            raise HTTPException(409, "Dashboard settings changed. Reload and review them.") from exc
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, "The dashboard settings could not be saved. Check the station installation.") from exc
        response.headers["Cache-Control"] = "no-store"
        return snapshot

    return router
