"""Installation-local PixEagle camera approvals and resumable receiver work."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from src.network_address import host_address
from src.project_data.active_station import decode_json
from src.settings.env_files import locked_env_target
from src.security.auth import _atomic_write_json


_PENDING_SECONDS = 240
_PREVIEW_SECONDS = 7 * 86400
_RENEW_BEFORE_SECONDS = 86400
_MAX_RECORDS = 1024
_MAX_BYTES = 2 * 1024 * 1024
STATION_SIGN_IN = "/api/v1/fleet/camera/sign-in"
CAMERA_SIGN_IN = "/pixeagle-api/api/v1/integration/sign-in"
SIGN_IN_CLIENT_ENDPOINTS = frozenset(STATION_SIGN_IN + path for path in ("/token", "/introspect", "/revoke"))


class CameraReviewChanged(ValueError):
    """The reviewed pairing, device or operation is no longer current."""


def https_origin(value):
    if not isinstance(value, str) or not value.startswith("https://") or len(value) > 280:
        raise ValueError("An exact HTTPS origin is required")
    parsed = urlsplit(value)
    if (parsed.hostname is None or parsed.username is not None or parsed.password is not None
            or parsed.path or parsed.query or parsed.fragment or parsed.port == 0
            or value != f"https://{parsed.netloc}" or "%" in parsed.netloc or "\\" in parsed.netloc):
        raise ValueError("An exact HTTPS origin is required")
    host = host_address(parsed.hostname)
    authority = f"[{host}]" if ":" in host else host
    expected = f"https://{authority}" + (f":{parsed.port}" if parsed.port is not None else "")
    if expected != value:
        raise ValueError("An exact HTTPS origin is required")
    return parsed


@dataclass(frozen=True)
class CameraScope:
    station_id: str
    station_origin: str
    project_id: str
    workspace_generation: int
    node_uuid: str
    runtime_mode: str
    hw_id: int
    machine_token_id: str

    @property
    def key(self):
        return f"{self.runtime_mode}:{self.hw_id}"

    def binding(self, *, instance_id, camera_origin):
        return {
            "pairing_id": str(uuid4()),
            "station_id": self.station_id, "station_origin": self.station_origin, "project_id": self.project_id,
            "node_uuid": self.node_uuid, "runtime_mode": self.runtime_mode, "hw_id": self.hw_id,
            "instance_id": instance_id, "camera_origin": camera_origin,
        }

    def authority(self):
        return asdict(self)


@dataclass(frozen=True)
class CameraPreviewGrant:
    instance_id: UUID
    origin: str
    pairing_id: str
    revision: int
    secret: str = field(repr=False)


class CameraStationStore:
    """Keep secrets and operation receipts outside the project ZIP and assignment."""

    def __init__(self, path: Path, *, clock=time.time):
        self.path = path.parent.resolve() / path.name
        self.clock = clock

    @contextmanager
    def _transaction(self, *, write=False):
        with locked_env_target(self.path) as path:
            if path != self.path or self.path.is_symlink():
                raise PermissionError("The camera pairing store cannot use an alias")
            directory = path.parent.stat()
            if directory.st_uid != os.geteuid() or directory.st_mode & 0o022:
                raise PermissionError("The camera pairing directory is not protected")
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                records = {}
            else:
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                            or info.st_uid != os.geteuid() or info.st_nlink != 1):
                        raise PermissionError("The camera pairing store is not private")
                    data = stream.read(_MAX_BYTES + 1)
                    if len(data) > _MAX_BYTES:
                        raise ValueError("The camera pairing store exceeds its size limit")
                document = decode_json(data.decode("utf-8"))
                if (not isinstance(document, dict) or type(document.get("version")) is not int
                        or document["version"] != 1 or not isinstance(document.get("aircraft"), dict)):
                    raise ValueError("Unsupported camera pairing store")
                records = document["aircraft"]
            original = json.dumps(records, sort_keys=True) if write else None
            yield records
            if write and json.dumps(records, sort_keys=True) != original:
                updated = {"version": 1, "aircraft": records}
                if len(json.dumps(updated, indent=2, sort_keys=True).encode()) + 1 > _MAX_BYTES:
                    raise ValueError("The camera pairing store exceeds its size limit")
                _atomic_write_json(path, updated, durable=True)

    @staticmethod
    def _current(records, scope):
        row = records.get(scope.key)
        return row if row and row["scope"] == scope.authority() else None

    @staticmethod
    def _same_receiver(row, scope):
        stored = row["scope"]
        return all(stored[field] == getattr(scope, field) for field in (
            "station_id", "station_origin", "node_uuid", "runtime_mode", "hw_id",
        ))

    def _work_row(self, records, scope):
        row = self._current(records, scope)
        if row is not None:
            return row
        prior = records.get(scope.key)
        if prior and prior["state"] == "disconnect" and self._same_receiver(prior, scope):
            return prior
        return None

    def inspect(self, scope):
        with self._transaction() as records:
            row = self._current(records, scope)
            review = self._review(records.get(scope.key), scope)
            if row is None:
                prior = records.get(scope.key)
                state = "review_device" if prior else "off"
                if prior and prior["state"] == "disconnect":
                    state = "disconnect"
                public = {"state": state, "review": review}
                if state == "off" and any(
                    previous["state"] == "retired" and previous["scope"]["runtime_mode"] == scope.runtime_mode
                    and previous["scope"]["hw_id"] == scope.hw_id for previous in records.values()
                ):
                    public["unconfirmed_removal"] = True
                return public
            public = {"state": row["state"], "revision": row.get("revision"), "review": review}
            if row["state"] == "connected" and row["expires_at"] <= self.clock():
                public["state"] = "renew"
            if row.get("binding"):
                public["camera_origin"] = row["binding"]["camera_origin"]
            if row.get("recovery_origin"):
                public["camera_origin"] = row["recovery_origin"]
            if row["state"] == "approve":
                public["comparison"] = UUID(row["proposal"]["operation_id"]).hex[:6].upper()
            return public

    @staticmethod
    def _review(row, scope):
        # A credential rotation keeps the reviewed camera approval in place.
        state = [] if row is None else [
            row["scope"], (row.get("binding") or {}).get("pairing_id"), row["state"] == "disconnect",
            row.get("deadline") if row["state"] == "describe" else None,
            row.get("refusal_id"),
        ]
        data = json.dumps([scope.authority(), state], sort_keys=True).encode()
        return hashlib.sha256(data).hexdigest()

    def _require_review(self, records, scope, review):
        if self._review(records.get(scope.key), scope) != review:
            raise CameraReviewChanged("The camera approval changed")

    def known_aircraft(self, runtime_mode):
        if not self.path.is_file():
            return frozenset()
        with self._transaction() as records:
            return frozenset(str(row["scope"]["hw_id"]) for row in records.values()
                             if row["state"] != "retired" and row["scope"]["runtime_mode"] == runtime_mode)

    def preview(self, scope, *, https_port):
        with self._transaction() as records:
            row = self._current(records, scope)
            if (not row or not row.get("secret") or row["expires_at"] <= self.clock()
                    or row["https_port"] != https_port):
                return None
            binding = row["binding"]
            return CameraPreviewGrant(UUID(binding["instance_id"]), binding["camera_origin"],
                                      binding["pairing_id"], row["revision"], row["secret"])

    def sign_in_aircraft(self, origin, client_id):
        with self._transaction() as records:
            for row in records.values():
                if ((row.get("sign_in") or {}).get("consent") is True and row["scope"]["station_origin"] == origin
                        and row["binding"]["pairing_id"] == client_id):
                    return row["scope"]["hw_id"]
        return None

    def sign_in(self, scope, *, https_port):
        with self._transaction() as records:
            row = self._current(records, scope)
            if (not row or (row.get("sign_in") or {}).get("consent") is not True
                    or row["https_port"] != https_port):
                return None
            return row["binding"], row["sign_in"]

    def preview_aircraft(self, runtime_mode, project_id, generation):
        if not self.path.is_file():
            return frozenset()
        with self._transaction() as records:
            now = self.clock()
            return frozenset(str(row["scope"]["hw_id"]) for row in records.values()
                             if row.get("secret") and row["expires_at"] > now
                             and (row["scope"]["runtime_mode"], row["scope"]["project_id"],
                                  row["scope"]["workspace_generation"]) == (runtime_mode, project_id, generation))

    def has_camera_origin(self, origin):
        if not self.path.is_file():
            return False
        with self._transaction() as records:
            now = self.clock()
            return any(row["scope"]["station_origin"] == origin
                       and (row.get("sign_in") or (row.get("secret") and row["expires_at"] > now))
                       for row in records.values())

    def begin(self, scope, *, https_port, review):
        with self._transaction(write=True) as records:
            self._require_review(records, scope, review)
            row = self._current(records, scope)
            if row is None and scope.key in records:
                raise CameraReviewChanged("Disconnect the previous camera approval first")
            if row and row["state"] in {"describe", "stage", "approve", "verify", "confirm", "connected", "disconnect"}:
                return row["state"]
            if len(records) >= _MAX_RECORDS and scope.key not in records:
                raise ValueError("The camera pairing store is full")
            records[scope.key] = {"scope": scope.authority(), "state": "describe", "https_port": https_port,
                                  "deadline": int(self.clock()) + _PENDING_SECONDS}
            self._queue(records[scope.key], "describe")
            return "describe"

    @staticmethod
    def _queue(row, operation, **fields):
        row["work"] = {"work_id": str(uuid4()), "request": {"version": 1, "operation": operation, **fields}}

    def work(self, scope):
        with self._transaction() as records:
            row = self._work_row(records, scope)
            return row.get("work") if row else None

    def maintain(self, scope, *, enabled):
        """Recover abandoned operations on an already authenticated receiver check-in."""
        with self._transaction(write=True) as records:
            row = self._work_row(records, scope)
            if not row or row["state"] == "disconnect":
                return row.get("work") if row else None
            now = self.clock()
            if not enabled:
                self._disconnect(records, scope, row)
                return row.get("work")
            proposal = row.get("proposal")
            if row["state"] == "describe" and row["deadline"] <= now:
                row.update(state="expired", work=None)
            elif proposal and proposal["expires_at"] <= now:
                if proposal["kind"] == "connect":
                    self._disconnect(records, scope, row)
                elif row["state"] == "confirm":
                    row.update(state="readback", deadline=int(now) + _PENDING_SECONDS)
                    self._queue(row, "receipt", operation_id=proposal["operation_id"])
                elif row["state"] != "readback" or row["deadline"] <= now:
                    row.update(state="renew", work=None)
                    row.pop("replacement", None)
                    row.pop("proposal", None)
            elif row["state"] == "connected" and row["expires_at"] <= now + _RENEW_BEFORE_SECONDS:
                self._prepare(row, "rotate")
            return row.get("work")

    def _prepare(self, row, kind, *, sign_in=None):
        now = int(self.clock())
        token = "pixcam_" + secrets.token_urlsafe(32)
        proposal = {
            "operation_id": str(uuid4()), "expected_revision": row["revision"], "kind": kind,
            "binding": row["binding"], "expires_at": now + _PENDING_SECONDS,
            "preview_expires_at": now + _PREVIEW_SECONDS,
            "verifier": hashlib.sha256(token.encode("ascii")).hexdigest(),
        }
        if sign_in is not None:
            proposal["sign_in"] = sign_in
        row.update(state="stage", proposal=proposal, replacement=token)
        self._queue(row, "stage", proposal=proposal)

    def rotate(self, scope, *, review):
        with self._transaction(write=True) as records:
            self._require_review(records, scope, review)
            row = self._current(records, scope)
            if row and (row.get("proposal") or {}).get("kind") == "rotate":
                return
            if not row or row["state"] not in {"connected", "renew"}:
                raise CameraReviewChanged("The camera approval must be reviewed first")
            self._prepare(row, "rotate")

    def disconnect(self, scope, *, review):
        with self._transaction(write=True) as records:
            self._require_review(records, scope, review)
            row = records.get(scope.key)
            if not row:
                return
            if row["state"] == "disconnect":
                return
            self._disconnect(records, scope, row)

    def retire(self, scope, *, review, actor):
        """Archive an unreachable binding without claiming its approval was removed."""
        with self._transaction(write=True) as records:
            self._require_review(records, scope, review)
            row = records.get(scope.key)
            if not row or row["state"] != "disconnect":
                raise CameraReviewChanged("Review the pending camera disconnection first")
            # Only the live slot can issue work or accept a receipt. Keep the
            # original revocation for audit, never for a replacement receiver.
            key = "retired:" + row["binding"]["pairing_id"]
            records[key] = {
                "state": "retired", "scope": row["scope"], "revocation": row["work"],
                "retired_at": int(self.clock()), "retired_by": actor,
            }
            del records[scope.key]

    def _disconnect(self, records, scope, row):
        row.pop("secret", None)
        row.pop("sign_in", None)
        row.pop("replacement", None)
        row.pop("proposal", None)
        if "binding" not in row:
            records.pop(scope.key)
            row["work"] = None
            return
        row["state"] = "disconnect"
        self._queue(row, "revoke", operation_id=str(uuid4()), binding=row["binding"],
                    expected_revision=row["revision"])

    def accept(self, scope, work_id, result, *, sign_in=None):
        """Return the exact proof request after applying a current receiver reply."""
        with self._transaction(write=True) as records:
            row = self._work_row(records, scope)
            if not row or (row.get("work") or {}).get("work_id") != work_id:
                return None
            request = row["work"]["request"]
            operation = request["operation"]
            if result == {"error": "camera_unavailable"}:
                # Check in again with the same operation ID. A lost reply can
                # have committed the previous request on the board already.
                return None
            if operation == "describe":
                if set(result) != {"instance_id", "camera_origin", "revision"}:
                    raise ValueError("Invalid camera descriptor")
                instance = UUID(result["instance_id"])
                if instance.version != 4 or str(instance) != result["instance_id"]:
                    raise ValueError("Invalid camera installation identity")
                published = https_origin(result["camera_origin"])
                if row["https_port"] is not None and row["https_port"] != (published.port or 443):
                    row.update(state="review_port", work=None)
                    return None
                if any(key != scope.key and (other.get("binding") or {}).get("instance_id") == str(instance)
                       for key, other in records.items()):
                    row.update(state="review_device", work=None)
                    return None
                if type(result["revision"]) is not int or result["revision"] < 0:
                    raise ValueError("Invalid camera approval revision")
                row.update(binding=scope.binding(instance_id=str(instance), camera_origin=result["camera_origin"]),
                           revision=result["revision"])
                self._prepare(row, "connect", sign_in=sign_in)
                return None
            sign_in_approved = "sign_in_approved" in result
            if (set(result) - {"sign_in_approved"} != {"operation_id", "state", "revision"}
                    or type(result["revision"]) is not int or result["revision"] < 0):
                raise ValueError("Invalid camera operation receipt")
            if sign_in_approved and (result["sign_in_approved"] is not True or result["state"] != "approved"
                                     or not (row.get("proposal") or {}).get("sign_in")):
                raise ValueError("Invalid camera sign-in approval receipt")
            if operation == "revoke":
                revoked = result["state"] == "revoked" and result["revision"] > row["revision"]
                if result["operation_id"] == request["operation_id"] and (revoked or result["state"] == "approval_absent"):
                    records.pop(scope.key)
                return None

            proposal = row["proposal"]
            expected = proposal["expected_revision"]
            if result["operation_id"] != proposal["operation_id"]:
                raise CameraReviewChanged("The camera operation receipt changed")
            if result["state"] == "station_in_use":
                if operation != "stage" or proposal["kind"] != "connect" or result["revision"] != expected:
                    raise CameraReviewChanged("Unexpected camera station conflict")
                # The exact proposal was refused before staging. There is no
                # grant to revoke and the other station retains its approval.
                records[scope.key] = {"scope": scope.authority(), "state": "station_in_use",
                                      "refusal_id": proposal["operation_id"],
                                      "recovery_origin": row["binding"]["camera_origin"]}
                return None
            if operation == "stage" and proposal["kind"] == "rotate" and result["state"] == "approval_required":
                # The enrolled companion confirmed that the previous grant is gone.
                records[scope.key] = {"scope": scope.authority(), "state": "reapprove"}
                return None
            if result["state"] in {"expired", "declined"} or (row["state"] == "readback" and result["state"] == "unknown"):
                row.update(state="renew" if row.get("secret") else result["state"],
                           revision=result["revision"], work=None)
                row.pop("replacement", None)
                row.pop("proposal", None)
                return None
            if result["state"] == "pending" and result["revision"] == expected:
                if proposal["kind"] == "connect":
                    row["state"] = "approve"
                    if operation == "stage":
                        self._queue(row, "receipt", operation_id=proposal["operation_id"])
                    return None
            elif result["state"] == "approved" and result["revision"] == expected + 1:
                if proposal["kind"] == "connect" and not sign_in_approved:
                    proposal.pop("sign_in", None)
                if operation == "confirm" or row["state"] == "readback":
                    self._connected(row, result["revision"])
                    return None
            else:
                raise CameraReviewChanged("The camera operation receipt is stale")
            row["state"] = "verify"
            return {"work_id": work_id, "binding": row["binding"], "bearer": row["replacement"]}

    def verified(self, scope, work_id):
        with self._transaction(write=True) as records:
            row = self._current(records, scope)
            if not row or row["state"] != "verify" or row["work"]["work_id"] != work_id:
                return
            if row["proposal"]["kind"] == "rotate":
                row["state"] = "confirm"
                self._queue(row, "confirm", operation_id=row["proposal"]["operation_id"])
            else:
                self._connected(row, row["revision"] + 1)

    @staticmethod
    def _connected(row, revision):
        row.update(state="connected", work=None, revision=revision, secret=row.pop("replacement"),
                   expires_at=row["proposal"]["preview_expires_at"])
        if registration := row["proposal"].get("sign_in"):
            row["sign_in"] = {**registration, "revision": revision, "consent": True}
        row.pop("proposal")
