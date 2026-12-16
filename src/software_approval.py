"""The station's reviewed software target, shared by GCS and companion."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from src.software_source import repository_identity


class SoftwareApproval(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    approval_id: UUID
    repository: str = Field(pattern=r"^[a-zA-Z0-9._-]+(?::[0-9]+)?/[a-zA-Z0-9._/-]+$")
    source_ref: str = Field(pattern=r"^refs/heads/\S+$")
    branch: str = Field(pattern=r"^\S+$")
    commit: str = Field(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")

    @field_validator("repository", "source_ref", "branch", "commit")
    @classmethod
    def canonical_value(cls, value: str) -> str:
        if any(char.isspace() or ord(char) < 32 for char in value):
            raise ValueError("Software approval values must be canonical")
        return value

    @field_serializer("approval_id")
    def serialize_approval_id(self, value: UUID) -> str:
        return str(value)

    def matches_running_report(self, report: dict) -> bool:
        running = report.get("running_software")
        return (
            isinstance(running, dict)
            and running.get("repository") == self.repository
            and running.get("branch") == self.branch
            and running.get("commit") == self.commit
            and running.get("tracked_changes") is False
            and repository_identity(str(report.get("remote_url") or "")) == self.repository
            and report.get("branch") == self.branch
            and report.get("commit") == self.commit
            and report.get("status") == "clean"
            and not report.get("uncommitted_changes")
        )
