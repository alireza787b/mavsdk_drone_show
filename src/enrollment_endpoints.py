"""IPv4 interface observations reported by a provisioned companion."""
from ipaddress import IPv4Address
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator

from src.network_address import host_address


ConnectionProofMode = Literal["direct", "reported_peer"]


class EndpointIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_uuid: str = Field(pattern=r"^[A-Za-z0-9._-]{1,128}$")
    hw_id: str = Field(pattern=r"^[1-9][0-9]*$", max_length=20)
    runtime_mode: Literal["real", "sitl"]

    def matches_identity(self, *, hw_id, node_uuid, runtime_mode) -> bool:
        return (type(hw_id) in (str, int) and str(hw_id) == self.hw_id
                and node_uuid == self.node_uuid and runtime_mode == self.runtime_mode)


def backup_address(value: str) -> str:
    """Only numeric, assigned unicast IPv4 destinations can be contacted for review."""
    address = IPv4Address(host_address(value))
    if (address.is_loopback or address.is_link_local or address.is_unspecified
            or address.is_multicast or address.is_reserved or address.packed[0] == 0):
        raise ValueError("Expected an assigned unicast IPv4 address")
    return str(address)


class InterfaceAddress(BaseModel):
    model_config = ConfigDict(extra="forbid")

    interface: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,15}$")
    network: Literal["lan", "vpn"]
    ip: str

    @field_validator("ip")
    @classmethod
    def check_unicast_address(cls, value):
        return backup_address(value)


class EndpointReport(EndpointIdentity):
    observed_at_ms: int = Field(gt=0, strict=True)
    addresses: list[InterfaceAddress] = Field(max_length=16)

    @field_validator("addresses")
    @classmethod
    def check_unique_addresses(cls, addresses):
        if len({(entry.interface, entry.ip) for entry in addresses}) != len(addresses):
            raise ValueError("Each address must appear once per interface")
        return addresses


class EndpointReview(EndpointIdentity):
    interface: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,15}$")


class ServiceIdentity(EndpointIdentity):
    process_boot_id: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,128}$")
    native_boot_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9._-]{1,128}$")
    target_guard: bool = False

    @model_serializer(mode="wrap")
    def omit_unmanaged_native_boot(self, serialize):
        value = serialize(self)
        if self.native_boot_id is None:
            value.pop("native_boot_id", None)
        return value


class ControlPolicy(EndpointIdentity):
    """The immutable station approval carried by a consumer through a request."""
    model_config = ConfigDict(extra="forbid", frozen=True)

    incarnation: str = Field(pattern=r"^[a-f0-9]{64}$")
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    primary_ip: str
    backup_ip: str
    proof_mode: ConnectionProofMode = "direct"
    _check_primary = field_validator("primary_ip")(host_address)
    _check_backup = field_validator("backup_ip")(backup_address)

    @model_validator(mode="after")
    def distinct_paths(self):
        if self.primary_ip == self.backup_ip:
            raise ValueError("The preferred and backup addresses must differ")
        return self

    @model_serializer(mode="wrap")
    def omit_legacy_proof_mode(self, serialize):
        value = serialize(self)
        if self.proof_mode == "direct":
            value.pop("proof_mode", None)
        return value


class ConnectionSuggestion(BaseModel):
    address: str
    interface: str
    network: Literal["lan", "vpn"]


class ConnectionObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service: Literal["telemetry"]
    address: str
    path: Literal["preferred", "backup"]
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    observed_at_ms: int = Field(gt=0, strict=True)
    _check_address = field_validator("address")(host_address)


class ConnectionReview(EndpointIdentity):
    candidate_id: str
    incarnation: str
    revision: str
    primary_ip: str
    backup_ip: str | None
    enabled: bool
    suggestions: list[ConnectionSuggestion]
    proof_mode: ConnectionProofMode | None = None
    observation: ConnectionObservation | None = None
    observation_current: bool = False


class ConnectionProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    backup_ip: str
    _check_ip = field_validator("backup_ip")(backup_address)


class ConnectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    backup_ip: str | None
    enabled: bool

    @model_validator(mode="after")
    def check_backup(self):
        if self.backup_ip is not None:
            backup_address(self.backup_ip)
        elif self.enabled:
            raise ValueError("Enter a backup address before enabling it")
        return self


class ConnectionProbeResult(BaseModel):
    address: str
    verified: bool
    reason: str
    proof_mode: ConnectionProofMode | None = None
