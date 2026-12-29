"""Drone-local PX4 parameter access helpers."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
import uuid
from typing import Any, Dict, Iterable, Optional

from grpc import StatusCode
from grpc.aio import AioRpcError

from src.px4_param_models import (
    Px4ParamMetadataSource,
    Px4ParamPatchApplyRequest,
    Px4ParamPatchApplyResponse,
    Px4ParamPatchResult,
    Px4ParamPolicyDocs,
    Px4ParamPolicyMetadata,
    Px4ParamPolicyMutations,
    Px4ParamPolicyResponse,
    Px4ParamRow,
    Px4ParamSetRequest,
    Px4ParamSetResponse,
    Px4ParamSnapshotResponse,
    Px4ParamSnapshotSummary,
    Px4ParamValueResponse,
    Px4ParamValueType,
)
from src.px4_params.catalog import Px4ParamCatalogEntry, load_px4_param_catalog_index
from src.px4_params.operations import Px4ParamOperationStore
from src.px4_param_values import parameter_values_match


_VEHICLE_METADATA_TIMEOUT_SEC = 5.0


class Px4ParamService:
    """Thin service for snapshot/read/write operations against local PX4 parameters."""

    def __init__(self, params: Any, *, hw_id: str) -> None:
        self.params = params
        self.hw_id = str(hw_id)
        self._operation_lock = asyncio.Lock()
        state_directory = getattr(params, "PX4_PARAMETER_OPERATION_STATE_DIR", None)
        if not isinstance(state_directory, (str, os.PathLike)) or not str(state_directory).strip():
            state_directory = os.environ.get(
                "MDS_PX4_PARAMETER_OPERATION_STATE_DIR",
                str(Path(__file__).resolve().parents[2] / "runtime_data" / "px4_params"),
            )
        record_limit = getattr(params, "PX4_PARAMETER_OPERATION_MAX_RECORDS", None)
        if type(record_limit) is not int:
            try:
                record_limit = int(os.environ.get("MDS_PX4_PARAMETER_OPERATION_MAX_RECORDS", "4096"))
            except (TypeError, ValueError):
                record_limit = 4096
        if not 1 <= record_limit <= 100000:
            record_limit = 4096
        byte_limit = getattr(params, "PX4_PARAMETER_OPERATION_MAX_BYTES", None)
        if type(byte_limit) is not int:
            try:
                byte_limit = int(os.environ.get("MDS_PX4_PARAMETER_OPERATION_MAX_BYTES", str(64 * 1024 * 1024)))
            except (TypeError, ValueError):
                byte_limit = 64 * 1024 * 1024
        if not 1024 * 1024 <= byte_limit <= 1024 * 1024 * 1024:
            byte_limit = 64 * 1024 * 1024
        self._operations = Px4ParamOperationStore(
            Path(state_directory).expanduser(), self.hw_id, max_records=record_limit, max_bytes=byte_limit,
        )

    def build_policy(self) -> Px4ParamPolicyResponse:
        docs_version = self._safe_docs_version()
        docs_base = self._build_docs_base_url(docs_version)
        return Px4ParamPolicyResponse(
            docs=Px4ParamPolicyDocs(
                provider="px4_parameter_reference",
                version=docs_version,
                base_url=docs_base,
            ),
            metadata=Px4ParamPolicyMetadata(
                runtime_values="mavsdk_param",
                float_metadata=(
                    "vehicle_component_information_if_available_otherwise_reference_only_"
                    "px4_catalog_or_docs_cache_with_raw_value_fallback"
                ),
                docs_links="px4_parameter_reference_anchor",
                reboot_required="px4_catalog_when_available",
            ),
            mutations=Px4ParamPolicyMutations(
                require_disarmed=self._safe_bool("PX4_PARAMETER_MUTATION_REQUIRE_DISARMED", True),
                # MAVSDK Param addresses the connected autopilot, not arbitrary components.
                supported_component_ids=[1],
            ),
        )

    async def build_snapshot(self, drone: Any, *, component_id: int = 1) -> Px4ParamSnapshotResponse:
        self._assert_component_eligible(component_id)
        float_metadata = await self._load_float_metadata(drone)
        catalog_metadata = await self._load_catalog_metadata_async()
        rows = await self._build_snapshot_rows(
            drone,
            component_id=component_id,
            float_metadata=float_metadata,
            catalog_metadata=catalog_metadata,
        )
        rows.sort(key=lambda row: row.name)

        now_ms = int(time.time() * 1000)
        stale_after_ms = int(self._safe_float("PX4_PARAMETER_SNAPSHOT_MAX_AGE_SEC", 60.0) * 1000)
        metadata_status = self._build_metadata_status(
            rows,
            catalog_metadata=catalog_metadata,
            float_metadata=float_metadata,
        )
        snapshot = Px4ParamSnapshotSummary(
            snapshot_id=f"px4-{self.hw_id}-{uuid.uuid4().hex[:12]}",
            hw_id=self.hw_id,
            component_id=component_id,
            px4_docs_version=self._safe_docs_version(),
            total_params=len(rows),
            created_at=now_ms,
            stale_after_ms=stale_after_ms,
            **metadata_status,
        )
        return Px4ParamSnapshotResponse(snapshot=snapshot, rows=rows)

    async def _build_snapshot_rows(
        self,
        drone: Any,
        *,
        component_id: int,
        float_metadata: Dict[str, Any],
        catalog_metadata: Dict[str, Px4ParamCatalogEntry],
    ) -> list[Px4ParamRow]:
        timeout = self._safe_float("PX4_PARAMETER_MAVLINK_SNAPSHOT_TIMEOUT_SEC", 45.0)
        try:
            all_params = await asyncio.wait_for(drone.param.get_all_params(), timeout=timeout)
        except TimeoutError as exc:
            raise TimeoutError(f"PX4 parameter refresh timed out after {timeout:g} seconds") from exc
        except AioRpcError as exc:
            code = exc.code()
            if code == StatusCode.UNIMPLEMENTED:
                raise RuntimeError(
                    "PX4 parameter refresh requires the supported MAVSDK server with bulk reads. "
                    "Verify the companion's installed MAVSDK client and server versions."
                ) from exc
            raise RuntimeError(f"PX4 parameter refresh failed over MAVSDK ({code.name})") from exc

        rows = []
        rows.extend(
            self._build_rows(
                params=all_params.int_params,
                component_id=component_id,
                value_type=Px4ParamValueType.INT,
                float_metadata=float_metadata,
                catalog_metadata=catalog_metadata,
            )
        )
        rows.extend(
            self._build_rows(
                params=all_params.float_params,
                component_id=component_id,
                value_type=Px4ParamValueType.FLOAT,
                float_metadata=float_metadata,
                catalog_metadata=catalog_metadata,
            )
        )
        rows.extend(
            self._build_rows(
                params=all_params.custom_params,
                component_id=component_id,
                value_type=Px4ParamValueType.CUSTOM,
                float_metadata=float_metadata,
                catalog_metadata=catalog_metadata,
            )
        )
        if not rows:
            raise RuntimeError("MAVSDK returned no parameters. Check the aircraft connection and retry.")
        if len({row.name for row in rows}) != len(rows):
            raise RuntimeError("MAVSDK returned duplicate parameter names. Retry the snapshot read.")
        return rows

    async def get_param_value(
        self,
        drone: Any,
        name: str,
        *,
        component_id: int = 1,
    ) -> Px4ParamValueResponse:
        self._assert_component_eligible(component_id)
        normalized_name = self._normalize_name(name)
        value, value_type = await self._read_param_auto(drone, normalized_name)
        float_metadata = await self._load_float_metadata(drone) if value_type == Px4ParamValueType.FLOAT else {}
        catalog_metadata = await self._load_catalog_metadata_async()
        row = self._compose_row(
            component_id=component_id,
            name=normalized_name,
            value_type=value_type,
            value=value,
            float_meta=float_metadata.get(normalized_name),
            catalog_entry=catalog_metadata.get(normalized_name),
        )
        return Px4ParamValueResponse(row=row, timestamp=int(time.time() * 1000))

    async def set_param_value(
        self,
        drone: Any,
        name: str,
        request: Px4ParamSetRequest,
        *,
        mutation_guard=None,
    ) -> Px4ParamSetResponse:
        normalized_name = self._normalize_name(name)
        response = await self.apply_patch(drone, Px4ParamPatchApplyRequest(
            operation_id=request.operation_id,
            expected_hw_id=request.expected_hw_id,
            verify_readback=request.verify_readback,
            entries=[dict(
                component_id=request.component_id,
                name=normalized_name,
                value_type=request.value_type,
                value=request.value,
                expected_current_value=request.expected_current_value,
            )],
        ), mutation_guard=mutation_guard)
        result = response.results[0]
        return Px4ParamSetResponse(
            **result.model_dump(), timestamp=response.timestamp, operation_id=response.operation_id,
        )

    async def apply_patch(
        self,
        drone: Any,
        request: Px4ParamPatchApplyRequest,
        *,
        mutation_guard=None,
    ) -> Px4ParamPatchApplyResponse:
        async with self._operation_lock:
            if request.expected_hw_id is not None and request.expected_hw_id != self.hw_id:
                raise ValueError("PX4 parameter request aircraft identity does not match this node")
            for entry in request.entries:
                self._assert_component_eligible(entry.component_id)
            fingerprint = hashlib.sha256(json.dumps(
                request.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), allow_nan=False,
            ).encode()).hexdigest()
            if request.operation_id:
                existing = await asyncio.to_thread(self._operations.lookup, request.operation_id, fingerprint)
                if existing is not None:
                    return existing
            results = [Px4ParamPatchResult(
                component_id=entry.component_id, name=entry.name, value_type=entry.value_type,
                requested_value=entry.value, applied=False, verified=False, outcome="not_attempted",
            ) for entry in request.entries]
            receipt_timestamp = int(time.time() * 1000)

            def receipt():
                return Px4ParamPatchApplyResponse(
                    source=request.source, operation_id=request.operation_id,
                    applied_count=sum(item.applied for item in results),
                    failed_count=sum(item.outcome in {"failed", "verification_failed"} for item in results),
                    verified_count=sum(item.verified for item in results), results=results,
                    timestamp=receipt_timestamp,
                )

            async def save():
                if request.operation_id:
                    await asyncio.to_thread(self._operations.save, request.operation_id, receipt())

            if request.operation_id:
                await asyncio.to_thread(self._operations.begin, request.operation_id, fingerprint, receipt())

            try:
                if mutation_guard is not None:
                    await mutation_guard(drone)
                # Check the whole reviewed patch before its first write. Legacy requests
                # without expectations retain per-entry failure semantics.
                for index, entry in enumerate(request.entries):
                    if entry.expected_current_value is not None:
                        await self._check_entry_precondition(drone, entry)
            except Exception as exc:
                for result in results:
                    result.outcome, result.error_phase, result.error = "failed", "precondition", str(exc)[:2048]
                await save()
                return receipt()

            for index, entry in enumerate(request.entries):
                result = results[index]
                try:
                    await self._check_entry_precondition(drone, entry)
                    if mutation_guard is not None:
                        await mutation_guard(drone)
                except Exception as exc:
                    result.outcome, result.error_phase, result.error = "failed", "precondition", str(exc)[:2048]
                    await save()
                    if request.operation_id:
                        break
                    continue
                # Persist uncertainty BEFORE crossing the write boundary. Restart or
                # cancellation returns this receipt and cannot replay the write.
                result.outcome, result.error_phase = "unknown", "write"
                result.error = "Write outcome is unknown; reconcile the actual value before a new reviewed operation."
                await save()
                try:
                    await self._write_param(drone, entry.name, entry.value_type, entry.value)
                except Exception as exc:
                    result.error = str(exc)[:2048] or "Write acknowledgment unavailable"
                    await save()
                    break
                result.applied = result.write_acknowledged = True
                result.outcome, result.error_phase, result.error = "written_unverified", None, None
                result.readback_status = "not_requested"
                if request.verify_readback:
                    try:
                        result.actual_value = await self._read_param_exact(drone, entry.name, entry.value_type)
                        result.verified = self._values_match(entry.value_type, entry.value, result.actual_value)
                        result.readback_status = "matched" if result.verified else "mismatch"
                        result.outcome = "verified" if result.verified else "verification_failed"
                        if not result.verified:
                            result.error_phase, result.error = "readback", "Readback does not match the requested value"
                    except Exception as exc:
                        result.readback_status, result.error_phase, result.error = "unavailable", "readback", str(exc)[:2048]
                await save()
            return receipt()

    async def _check_entry_precondition(self, drone, entry):
        current_value, current_type = await self._read_param_auto(drone, entry.name)
        if current_type != entry.value_type:
            raise ValueError(f"{entry.name}: parameter type changed or does not match")
        if entry.expected_current_value is not None and not self._values_match(
            entry.value_type, entry.expected_current_value, current_value,
        ):
            raise ValueError(f"{entry.name}: actual value changed since review")
        # Only vehicle-served metadata can restrict runtime semantics here. A
        # catalog on disk/docs cache is not proof of this aircraft's firmware.
        if entry.value_type == Px4ParamValueType.FLOAT:
            metadata = (await self._load_float_metadata(drone)).get(entry.name)
            for attribute, compare in (("min_value", lambda value, limit: value < limit),
                                       ("max_value", lambda value, limit: value > limit)):
                limit = getattr(metadata, attribute, None)
                if type(limit) in (int, float) and math.isfinite(limit) and compare(entry.value, limit):
                    raise ValueError(f"{entry.name}: requested value violates vehicle {attribute}")

    @staticmethod
    def _assert_component_eligible(component_id):
        if type(component_id) is not int or component_id != 1:
            raise ValueError("PX4 parameter access supports autopilot component 1 only")

    async def _read_param_auto(self, drone: Any, name: str) -> tuple[int | float | str, Px4ParamValueType]:
        for value_type in (Px4ParamValueType.INT, Px4ParamValueType.FLOAT, Px4ParamValueType.CUSTOM):
            try:
                value = await self._read_param_exact(drone, name, value_type)
                return value, value_type
            except Exception:
                continue
        raise ValueError(f"Unable to read PX4 parameter {name}")

    async def _read_param_exact(
        self,
        drone: Any,
        name: str,
        value_type: Px4ParamValueType,
    ) -> int | float | str:
        if value_type == Px4ParamValueType.INT:
            value = await drone.param.get_param_int(name)
        elif value_type == Px4ParamValueType.FLOAT:
            value = await drone.param.get_param_float(name)
        else:
            value = await drone.param.get_param_custom(name)
        return Px4ParamSetRequest(value_type=value_type, value=value).value

    async def _write_param(
        self,
        drone: Any,
        name: str,
        value_type: Px4ParamValueType,
        value: int | float | str,
    ) -> None:
        if value_type == Px4ParamValueType.INT:
            await drone.param.set_param_int(name, int(value))
            return
        if value_type == Px4ParamValueType.FLOAT:
            await drone.param.set_param_float(name, float(value))
            return
        await drone.param.set_param_custom(name, str(value))

    async def _load_float_metadata(self, drone: Any) -> Dict[str, Any]:
        component_information = getattr(drone, "component_information", None)
        if component_information is None:
            return {}

        try:
            float_params = await asyncio.wait_for(
                component_information.access_float_params(), timeout=_VEHICLE_METADATA_TIMEOUT_SEC,
            )
        except Exception:
            return {}

        return {
            self._normalize_name(item.name): item
            for item in float_params
            if getattr(item, "name", None)
        }

    def _build_rows(
        self,
        *,
        params: Iterable[Any],
        component_id: int,
        value_type: Px4ParamValueType,
        float_metadata: Dict[str, Any],
        catalog_metadata: Dict[str, Px4ParamCatalogEntry],
    ) -> list[Px4ParamRow]:
        rows = []
        for item in params:
            name = self._normalize_name(getattr(item, "name", ""))
            value = getattr(item, "value", None)
            float_meta = float_metadata.get(name) if value_type == Px4ParamValueType.FLOAT else None
            rows.append(
                self._compose_row(
                    component_id=component_id,
                    name=name,
                    value_type=value_type,
                    value=value,
                    float_meta=float_meta,
                    catalog_entry=catalog_metadata.get(name),
                )
            )
        return rows

    def _load_catalog_metadata(self) -> Dict[str, Px4ParamCatalogEntry]:
        return load_px4_param_catalog_index(self.params)

    async def _load_catalog_metadata_async(self) -> Dict[str, Px4ParamCatalogEntry]:
        return await asyncio.to_thread(self._load_catalog_metadata)

    def _compose_row(
        self,
        *,
        component_id: int,
        name: str,
        value_type: Px4ParamValueType,
        value: int | float | str,
        float_meta: Any,
        catalog_entry: Px4ParamCatalogEntry | None,
    ) -> Px4ParamRow:
        metadata_sources = [Px4ParamMetadataSource.VEHICLE]
        if catalog_entry is not None:
            metadata_sources.append(catalog_entry.source)
        if float_meta is not None:
            metadata_sources.append(Px4ParamMetadataSource.COMPONENT_INFORMATION)
        metadata_sources.append(Px4ParamMetadataSource.PX4_DOCS)
        authoritative_fields = [attribute for attribute in (
            "short_description", "long_description", "unit", "decimal_places",
            "default_value", "min_value", "max_value",
        ) if self._pick_metadata_value(getattr(float_meta, attribute, None)) is not None]
        short_description = self._pick_metadata_value(
            getattr(float_meta, "short_description", None),
            self._catalog_attr(catalog_entry, "short_description"),
        )
        long_description = self._dedupe_long_description(
            short_description,
            self._pick_metadata_value(
                getattr(float_meta, "long_description", None),
                self._catalog_attr(catalog_entry, "long_description"),
            ),
        )

        return Px4ParamRow(
            component_id=component_id,
            name=name,
            value_type=value_type,
            value=value,
            docs_url=self._build_docs_url(name),
            short_description=short_description,
            long_description=long_description,
            unit=self._pick_metadata_value(
                getattr(float_meta, "unit", None),
                self._catalog_attr(catalog_entry, "unit"),
            ),
            group=self._catalog_attr(catalog_entry, "group"),
            category=self._catalog_attr(catalog_entry, "category"),
            decimal_places=self._pick_metadata_value(
                getattr(float_meta, "decimal_places", None),
                self._catalog_attr(catalog_entry, "decimal_places"),
            ),
            increment=self._catalog_attr(catalog_entry, "increment"),
            default_value=self._pick_metadata_value(
                getattr(float_meta, "default_value", None),
                self._catalog_attr(catalog_entry, "default_value"),
            ),
            min_value=self._pick_metadata_value(
                getattr(float_meta, "min_value", None),
                self._catalog_attr(catalog_entry, "min_value"),
            ),
            max_value=self._pick_metadata_value(
                getattr(float_meta, "max_value", None),
                self._catalog_attr(catalog_entry, "max_value"),
            ),
            reboot_required=self._catalog_attr(catalog_entry, "reboot_required"),
            enum_values=list(self._catalog_attr(catalog_entry, "enum_values") or []),
            metadata_sources=metadata_sources,
            metadata_authority="vehicle" if authoritative_fields else "reference_only" if catalog_entry else "unavailable",
            authoritative_fields=authoritative_fields,
        )

    def _build_metadata_status(
        self,
        rows: Iterable[Px4ParamRow],
        *,
        catalog_metadata: Dict[str, Px4ParamCatalogEntry],
        float_metadata: Dict[str, Any],
    ) -> dict[str, Any]:
        source_values: set[Px4ParamMetadataSource] = set()
        rich_rows = 0
        total_rows = 0
        for row in rows:
            total_rows += 1
            source_values.update(row.metadata_sources)
            if row.short_description or row.group or row.default_value is not None or row.min_value is not None or row.max_value is not None:
                rich_rows += 1

        catalog_available = any(entry.source == Px4ParamMetadataSource.PX4_BUILD_CATALOG for entry in catalog_metadata.values())
        reference_available = bool(catalog_metadata)
        component_information_available = bool(float_metadata)
        if rich_rows > 0 and component_information_available:
            metadata_quality = "component_information"
            warning = "Vehicle component hints are authoritative only for their declared fields; catalog/docs fields remain reference-only."
        elif reference_available:
            metadata_quality = "reference_only"
            warning = "Live values are vehicle-owned; catalog/docs metadata is reference-only because no firmware match has been established."
        else:
            metadata_quality = "raw_values_only"
            warning = (
                "PX4 parameter values are available, but metadata labels, groups, defaults, and docs require "
                "vehicle component metadata, a matching PX4 parameter catalog, or the optional official PX4 "
                "docs reference cache."
            )

        if not component_information_available and total_rows:
            warning += (
                " The maintained MAVSDK gRPC v4 client does not expose the legacy "
                "component_information float-hints API; component_metadata is not yet "
                "a firmware-bound metadata adapter in MDS. No reference metadata is "
                "promoted to vehicle authority."
            )

        if total_rows == 0:
            metadata_quality = "unavailable"
            warning = "No PX4 parameters were returned by MAVSDK or the MAVLink parameter fallback."

        return {
            "metadata_quality": metadata_quality,
            "metadata_sources": sorted(source_values, key=lambda item: item.value),
            "metadata_warning": warning,
            "metadata_catalog_available": catalog_available,
            "component_information_available": component_information_available,
        }

    @staticmethod
    def _catalog_attr(entry: Px4ParamCatalogEntry | None, attribute: str) -> Any:
        if entry is None:
            return None
        return getattr(entry, attribute, None)

    @staticmethod
    def _dedupe_long_description(short_description: Any, long_description: Any) -> str | None:
        long_text = str(long_description or "").strip()
        short_text = str(short_description or "").strip()
        if not long_text:
            return None
        if not short_text:
            return long_text

        compact_short = re.sub(r"\s+", " ", short_text).strip()
        compact_long = re.sub(r"\s+", " ", long_text).strip()
        if compact_long == compact_short:
            return None
        if not compact_long.startswith(compact_short):
            return long_text

        tokens = [re.escape(token) for token in compact_short.split(" ") if token]
        if not tokens:
            return long_text
        prefix_pattern = r"^\s*" + r"\s+".join(tokens) + r"\s*"
        remainder = re.sub(prefix_pattern, "", long_text, count=1).strip()
        return remainder or None

    @staticmethod
    def _pick_metadata_value(*values: Any) -> Any:
        for value in values:
            if value is not None and not (isinstance(value, float) and not math.isfinite(value)):
                return value
        return None

    @staticmethod
    def _normalize_name(name: Any) -> str:
        normalized = str(name).strip().upper()
        if not isinstance(name, str) or not name.isascii() or not re.fullmatch(r"[A-Z0-9_]{1,16}", normalized):
            raise ValueError("parameter name must contain 1–16 ASCII letters, digits or underscores")
        return normalized

    def _build_docs_base_url(self, version: str) -> str:
        raw_template = getattr(
            self.params,
            "PX4_PARAMETER_DOCS_BASE_TEMPLATE",
            "https://docs.px4.io/{version}/en/advanced_config/parameter_reference.html",
        )
        if isinstance(raw_template, str) and "{version}" in raw_template and raw_template.startswith("http"):
            template = raw_template
        else:
            template = "https://docs.px4.io/{version}/en/advanced_config/parameter_reference.html"
        return template.format(version=version)

    def _build_docs_url(self, name: str) -> str:
        version = self._safe_docs_version()
        return f"{self._build_docs_base_url(version)}#{self._normalize_name(name)}"

    def _values_match(
        self,
        value_type: Px4ParamValueType,
        requested_value: int | float | str,
        actual_value: int | float | str,
    ) -> bool:
        return parameter_values_match(value_type, requested_value, actual_value)

    def _safe_docs_version(self) -> str:
        raw_value = getattr(self.params, "PX4_PARAMETER_DOCS_VERSION", "main")
        if isinstance(raw_value, str):
            normalized = raw_value.strip()
            if normalized:
                return normalized
        return "main"

    def _safe_float(self, attribute: str, default: float) -> float:
        raw_value = getattr(self.params, attribute, default)
        try:
            numeric = float(raw_value)
            return numeric if math.isfinite(numeric) else float(default)
        except (TypeError, ValueError, OverflowError):
            return float(default)

    def _safe_bool(self, attribute: str, default: bool) -> bool:
        raw_value = getattr(self.params, attribute, default)
        if isinstance(raw_value, bool):
            return raw_value
        return bool(default)
