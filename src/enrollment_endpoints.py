"""IPv4 interface observations reported by a provisioned companion."""
from ipaddress import IPv4Address
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EndpointIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_uuid: str = Field(pattern=r"^[A-Za-z0-9._-]{1,128}$")
    hw_id: str = Field(pattern=r"^[1-9][0-9]*$", max_length=20)
    runtime_mode: Literal["real", "sitl"]


class InterfaceAddress(BaseModel):
    model_config = ConfigDict(extra="forbid")

    interface: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,15}$")
    network: Literal["lan", "vpn"]
    ip: str

    @field_validator("ip")
    @classmethod
    def check_unicast_address(cls, value):
        address = IPv4Address(value)
        if (address.is_loopback or address.is_link_local or address.is_unspecified
                or address.is_multicast or address.is_reserved):
            raise ValueError("Expected an assigned unicast IPv4 address")
        return str(address)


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
