"""Bounded installed mission inputs; descriptors are not proof of available bytes."""
from __future__ import annotations

from typing import Literal
import re
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .assets import DEFAULT_MAX_BYTES
from .contracts import MAX_REVISION, digest, identifier
from .custom_show_schema import MAX_CUSTOM_SHOW_BYTES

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


class MissionAssets(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)
    version: int = Field(ge=1, le=1)
    assets: dict[MissionRole, MissionAsset] = Field(max_length=4)

    @model_validator(mode='after')
    def consistent_objects(self):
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

    def verify_objects(self, store):
        """Explicit blocking integrity check; never call from routine status reads."""
        checked = set()
        for asset in self.assets.values():
            if asset.sha256 not in checked:
                if store.verify(asset.sha256, expected_size=asset.size_bytes).size_bytes != asset.size_bytes:
                    raise ValueError('Mission asset length differs from its manifest')
                checked.add(asset.sha256)
