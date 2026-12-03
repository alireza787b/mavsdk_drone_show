"""Portable, operator-authored parameter files stored with a project."""

from typing import Annotated
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from src.px4_param_models import Px4ParamPatchEntry, Px4ParamProfileScope, _validate_unique_entries

from .contracts import label


PARAMETER_PROFILE_DOMAIN = "px4-parameter-profile"
ProfileId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,79}$")]
_Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class PortableParameterProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile_id: ProfileId
    name: str = Field(min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=4096)
    recommended_scope: Px4ParamProfileScope = Px4ParamProfileScope.FLEET
    tags: list[_Tag] = Field(default_factory=list, max_length=32)
    compatibility: str | None = Field(default=None, max_length=512)
    entries: list[Px4ParamPatchEntry] = Field(min_length=1, max_length=4096)

    _display_name = field_validator("name")(label)
    _unique_entries = field_validator("entries")(_validate_unique_entries)


def validate_parameter_profile(data):
    return PortableParameterProfile.model_validate(data).model_dump(mode="json", exclude_none=True)


def profile_resource_id(profile_id: str) -> str:
    """Map an interchange file's slug to a stable, project-local catalog key."""
    return str(uuid5(NAMESPACE_URL, f"urn:mds:project:px4-parameter-profile:{profile_id}"))
