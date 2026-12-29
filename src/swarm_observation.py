"""One-hop, read-only Smart Swarm observations. No command or dashboard inputs."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
import stat
import time
from typing import Annotated, Literal

import aiohttp
from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.endpoint_paths import matches_payload
from src.network_address import host_address
from src.security.auth import DEFAULT_AUTH_DIR

OBSERVATION_ROUTE = "/api/v1/swarm/observation"
KEY_FILE = DEFAULT_AUTH_DIR / "swarm-observation.json"
REQUEST = "X-MDS-Observation"
SOURCE = "X-MDS-Observation-Source"
RELAY = "X-MDS-Observation-Relay"
MAX_BODY = 16384
HW = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,19}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Route(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    follower: HW
    leader: HW
    via: HW | Literal["gcs"]

    @model_validator(mode="after")
    def distinct(self):
        if len({self.follower, self.leader, self.via}) != 3:
            raise ValueError("A relay requires three distinct participants")
        return self


class Grant(Route):
    source_key: Digest | None = Field(default=None, repr=False)
    relay_key: Digest | None = Field(default=None, repr=False)


def load_grants(identity):
    """Read once at startup. A relay must never possess the source proof key."""
    if identity is None:
        return ()
    try:
        fd = os.open(KEY_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                    or info.st_uid not in (0, os.geteuid()) or info.st_size > 65536):
                raise ValueError
            config = json.load(stream)
        if config["identity"] != identity:
            raise ValueError
        grants = tuple(Grant.model_validate(row) for row in config["routes"])
        entries, keys = set(), set()
        for row in grants:
            entry = (row.follower, row.leader, row.via if row.via == "gcs" else "peer")
            if (identity not in (row.follower, row.leader, row.via) or entry in entries
                    or bool(row.source_key) != (identity != row.via)
                    or bool(row.relay_key) != (identity != row.leader)
                    or row.source_key == row.relay_key or row.source_key in keys or row.relay_key in keys):
                raise ValueError
            entries.add(entry)
            keys.update(key for key in (row.source_key, row.relay_key) if key)
        return grants
    except FileNotFoundError:
        return ()
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        logging.getLogger(__name__).warning("Invalid or unprotected observation credentials, relays disabled")
        return ()


class Challenge(Route):
    nonce: str = Field(pattern=r"^[0-9a-f]{32}$")
    sent_ms: int
    session: str = Field(min_length=1, max_length=256)
    revision: Digest
    approval: Digest
    peer_uuid: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9._-]{1,128}$")


def _proof(key, domain, challenge, body=b""):
    message = b"mds-swarm-observation-v1\0" + domain + b"\0" + challenge.encode("ascii") + b"\0" + body
    return hmac.digest(bytes.fromhex(key), message, "sha256").hex()


def _verify(proof, expected):
    if not isinstance(proof, str) or not proof.isascii() or not hmac.compare_digest(proof, expected):
        raise ValueError("Invalid observation proof")


def observation_url(ip, port):
    host = host_address(ip)
    return f"http://{'[' + host + ']' if ':' in host else host}:{port}{OBSERVATION_ROUTE}"


async def _fetch(client, url, headers, timeout):
    async with client.get(url, headers={**headers, "Accept-Encoding": "identity"},
                          allow_redirects=False, auto_decompress=False,
                          timeout=aiohttp.ClientTimeout(total=timeout)) as response:
        if response.status != 200 or not 0 < (response.content_length or 0) <= MAX_BODY:
            raise ValueError("Observation unavailable")
        return await response.content.readexactly(response.content_length), response.headers


async def read_observation(client, url, grant, *, session, revision, approval, timeout, headers, peer_uuid=None):
    request = Challenge(follower=grant.follower, leader=grant.leader, via=grant.via,
                        nonce=secrets.token_hex(16), sent_ms=time.time_ns() // 1_000_000,
                        session=session, revision=revision, approval=approval, peer_uuid=peer_uuid)
    challenge = json.dumps(request.model_dump(), separators=(",", ":"))
    body, proofs = await _fetch(client, url, {
        **headers, REQUEST: challenge,
        SOURCE: _proof(grant.source_key, b"source-read", challenge),
        RELAY: _proof(grant.relay_key, b"relay-read", challenge),
    }, timeout)
    _verify(proofs.get(RELAY), _proof(grant.relay_key, b"relay-reply", challenge, body))
    _verify(proofs.get(SOURCE), _proof(grant.source_key, b"source-reply", challenge, body))
    return json.loads(body)


def install_observation_route(router, identity, lookup, port, *, sample=None, serving_identity=None):
    """The only outbound destination is the locally approved native leader."""
    grants = load_grants(identity)
    pending = set()
    seen = {}

    def approved(query, policy):
        if not policy or policy.hw_id != query.leader or policy.revision != query.approval:
            return False
        if identity == "gcs":
            return query.peer_uuid is None
        peer = serving_identity() if serving_identity else None
        return (peer is not None and peer.matches_identity(
            hw_id=identity, node_uuid=query.peer_uuid, runtime_mode=policy.runtime_mode))

    @router.get(OBSERVATION_ROUTE)
    async def observation(request: Request):
        if not grants:
            raise HTTPException(404, "Observation route unavailable")
        challenge = request.headers.get(REQUEST, "")
        try:
            if len(challenge) > 1024 or not challenge.isascii():
                raise ValueError
            query = Challenge.model_validate_json(challenge)
            grant = next((g for g in grants if (g.leader, g.follower, g.via)
                          == (query.leader, query.follower, query.via)), None)
            now = time.time_ns() // 1_000_000
            if grant is None or abs(now - query.sent_ms) > 1500:
                raise ValueError
            source = request.headers.get(SOURCE)
            if identity == grant.leader:
                if RELAY in request.headers or sample is None:
                    raise ValueError
                _verify(source, _proof(grant.source_key, b"source-read", challenge))
            elif identity == grant.via and source:
                _verify(request.headers.get(RELAY), _proof(grant.relay_key, b"relay-read", challenge))
            else:
                raise ValueError
            for nonce, expiry in list(seen.items()):
                if expiry < now:
                    del seen[nonce]
            if query.nonce in seen or len(seen) >= 4096:
                raise ValueError
            seen[query.nonce] = query.sent_ms + 1500
        except (ValueError, TypeError):
            raise HTTPException(403, "Invalid observation request") from None

        headers = {"Cache-Control": "no-store"}
        if identity == grant.leader:
            state = sample()
            if (str(state.get("hw_id")) != identity or not state.get("process_boot_id")
                    or state.get("applied_revision") != query.revision):
                raise HTTPException(409, "Leader context changed")
            body = json.dumps(state, allow_nan=False, separators=(",", ":")).encode()
            headers[SOURCE] = _proof(grant.source_key, b"source-reply", challenge, body)
        else:
            if grant in pending:
                raise HTTPException(429, "Observation already in progress")
            pending.add(grant)
            try:
                policy = await asyncio.to_thread(lookup, query.leader)
                if not approved(query, policy):
                    raise ValueError
                async with aiohttp.ClientSession() as client:
                    body, proofs = await _fetch(client, observation_url(policy.primary_ip, port()),
                                                {REQUEST: challenge, SOURCE: source}, 1.0)
                if (not proofs.get(SOURCE) or RELAY in proofs or not matches_payload(policy, json.loads(body))
                        or policy != await asyncio.to_thread(lookup, query.leader) or not approved(query, policy)):
                    raise ValueError
                headers[SOURCE] = proofs[SOURCE]
                headers[RELAY] = _proof(grant.relay_key, b"relay-reply", challenge, body)
            except (aiohttp.ClientError, OSError, EOFError, ValueError, LookupError, TypeError, RecursionError):
                raise HTTPException(503, "Leader observation unavailable") from None
            finally:
                pending.discard(grant)
        return Response(content=body, media_type="application/json", headers=headers)
