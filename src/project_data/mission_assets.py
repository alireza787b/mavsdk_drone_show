"""Bounded installed mission inputs; descriptors are not proof of available bytes."""
from __future__ import annotations

from typing import Literal
import re
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator, model_serializer

from .assets import DEFAULT_MAX_BYTES
from .contracts import MAX_REVISION, digest, identifier, revision_number
from .custom_show_schema import MAX_CUSTOM_SHOW_BYTES
from .show_package_schema import MAX_SHOW_SLOTS

CURRENT_MISSION_ASSETS_VERSION = 2

MissionRole = Literal['standard_show', 'custom_show', 'hover', 'swarm_trajectory']


class MissionAsset(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)
    sha256: str
    size_bytes: int = Field(gt=0, le=DEFAULT_MAX_BYTES)
    source_revision: str
    source_generation: int = Field(ge=0, le=MAX_REVISION)
    selector: int | None = Field(gt=0, le=MAX_REVISION)

    @field_validator('sha256')
    @classmethod
    def valid_digest(cls, value):
        return digest(value)

    @field_validator('source_revision')
    @classmethod
    def valid_source(cls, value):
        # Installed show content hashes and trajectory session UUIDs differ.
        return identifier(value)


class ShowStart(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True, allow_inf_nan=False)
    x: float
    y: float


class MissionAssets(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)
    version: int = Field(ge=1, le=CURRENT_MISSION_ASSETS_VERSION)
    assets: dict[MissionRole, MissionAsset] = Field(max_length=4)
    show_starts: dict[str, ShowStart] | None = Field(default=None, max_length=MAX_SHOW_SLOTS)

    @model_validator(mode='before')
    @classmethod
    def preserve_v1_input(cls, value):
        if isinstance(value, dict) and value.get('version') == 1 and 'show_starts' in value:
            raise ValueError('Legacy mission manifests do not contain show start metadata')
        return value

    @model_serializer(mode='wrap')
    def preserve_v1(self, handler):
        value = handler(self)
        if self.show_starts is None:
            value.pop('show_starts', None)
        return value

    @model_validator(mode='after')
    def consistent_objects(self):
        if (self.version == 1) != (self.show_starts is None):
            raise ValueError('Show start metadata requires the v2 mission input contract')
        for key in self.show_starts or {}:
            if str(revision_number(int(key))) != key:
                raise ValueError('Show positions require canonical positive slot IDs')
        sizes = {}
        for role, asset in self.assets.items():
            length = 32 if role == 'swarm_trajectory' else 64
            if re.fullmatch(r'[0-9a-f]{' + str(length) + '}', asset.source_revision) is None:
                raise ValueError('Mission source revision differs from its role owner')
            if role in {'custom_show', 'hover'}:
                if asset.selector is not None or asset.size_bytes > MAX_CUSTOM_SHOW_BYTES:
                    raise ValueError('Shared CSV input has an invalid selector or size')
            elif asset.selector is None:
                raise ValueError('Per-aircraft input requires its typed selector')
            if asset.sha256 in sizes and sizes[asset.sha256] != asset.size_bytes:
                raise ValueError('One object digest cannot declare different sizes')
            sizes[asset.sha256] = asset.size_bytes
        return self

    def require_receiver(self, *, hw_id, pos_id):
        for role, selector in (('standard_show', pos_id), ('swarm_trajectory', hw_id)):
            if role in self.assets and self.assets[role].selector != selector:
                raise ValueError('Mission asset selector differs from its receiver')
        if self.version == 2 and (('standard_show' in self.assets) != (str(pos_id) in self.show_starts)):
            raise ValueError('Standard Show and its receiver launch position must be present together')

    def verify_objects(self, store):
        """Explicit blocking integrity check; never call from routine status reads."""
        checked = set()
        for asset in self.assets.values():
            if asset.sha256 not in checked:
                if store.verify(asset.sha256, expected_size=asset.size_bytes).size_bytes != asset.size_bytes:
                    raise ValueError('Mission asset length differs from its manifest')
                checked.add(asset.sha256)
