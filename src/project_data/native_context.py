"""Immutable installed fleet inputs for one native consumer process.

Loading this context is not a cache selection, enrollment, or an applied receipt.
The cache owner passes one verified selection to its consumers; readers never
open another writable ledger or follow a changing pointer between resources.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import json

from .contracts import MAX_PAYLOAD_BYTES, canonical_bytes, identifier
from .node_cache import FleetPlanProjection


@dataclass(frozen=True)
class SelectedNativeContext:
    process_boot_id: str
    hw_id: int
    mode: str
    _projection_bytes: bytes = field(repr=False)
    _projection: FleetPlanProjection = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        identifier(self.process_boot_id)
        if type(self.hw_id) is not int or self.hw_id <= 0 or self.mode not in {"real", "sitl"}:
            raise ValueError("Expected the native hardware identity and runtime mode")
        if type(self._projection_bytes) is not bytes or len(self._projection_bytes) > MAX_PAYLOAD_BYTES + 8192:
            raise ValueError("Selected configuration exceeds the input limit")
        projection = FleetPlanProjection.model_validate(json.loads(self._projection_bytes))
        if canonical_bytes(projection.model_dump()) != self._projection_bytes:
            raise ValueError("Expected canonical selected configuration bytes")
        if (projection.hw_id, projection.runtime_mode) != (self.hw_id, self.mode):
            raise ValueError("Selected configuration belongs to a different hardware identity or mode")
        object.__setattr__(self, "_projection", projection)

    @classmethod
    def from_projection(cls, projection: FleetPlanProjection, *, process_boot_id: str,
                        hw_id: int, mode: str) -> "SelectedNativeContext":
        return cls(process_boot_id, hw_id, mode, canonical_bytes(projection.model_dump()))

    @property
    def revision(self) -> int:
        return self._projection.revision

    @property
    def digest(self) -> str:
        return self._projection.digest

    @property
    def payload(self) -> dict:
        return deepcopy(self._projection.payload)

    @property
    def node_settings(self) -> dict:
        return dict(self._projection.node_settings.entries) if self._projection.node_settings else {}

    def formation_change_from(self, previous):
        return (isinstance(previous, SelectedNativeContext)
                and self.process_boot_id == previous.process_boot_id
                and self._projection.formation_change_from(previous._projection))

    def mission_asset(self, role: str) -> dict | None:
        """A detached descriptor, not evidence that the object is available."""
        manifest = self._projection.mission_assets
        asset = manifest.assets.get(role) if manifest is not None else None
        return asset.model_dump() if asset is not None else None

    def show_start_positions(self) -> dict:
        manifest = self._projection.mission_assets
        positions = {row['pos_id'] for row in self._projection.payload['fleet']}
        return {int(key): value.model_dump() for key, value in (manifest.show_starts or {}).items()
                if int(key) in positions} if manifest else {}

    def open_mission_asset(self, store, role: str):
        """Verify actual bytes when a consumer opens its pinned input."""
        asset = self.mission_asset(role)
        if asset is None:
            raise LookupError('No selected mission asset for this role')
        stream = store.open(asset['sha256'], expected_size=asset['size_bytes'])
        try:
            import os
            if os.fstat(stream.fileno()).st_size != asset['size_bytes']:
                raise ValueError('Selected mission asset length differs from manifest')
            return stream
        except BaseException:
            stream.close()
            raise

    def fleet_entry(self, hw_id: int | None = None) -> dict:
        wanted = self.hw_id if hw_id is None else hw_id
        if type(wanted) is not int or wanted <= 0:
            raise ValueError("Expected a positive hardware identity")
        for row in self._projection.payload["fleet"]:
            if row["hw_id"] == wanted:
                return deepcopy(row)
        raise LookupError("Hardware identity is absent from the selected fleet")

    def peer_endpoint_policy(self, hw_id: int):
        """Only installation-approved routes from this process's closed ledger."""
        self.fleet_entry(hw_id)
        return next((policy for policy in self._projection.endpoint_policies or ()
                     if policy.hw_id == str(hw_id)), None)

    def swarm_entry(self, hw_id: int) -> dict | None:
        self.fleet_entry(hw_id)
        for row in self._projection.payload["swarm"]:
            if row["hw_id"] == str(hw_id):
                return deepcopy(row)
        return None
