"""Loopback maintenance rehearsal; uses fixture files exclusively and never calls aircraft."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from ipaddress import ip_address
import json
import logging
from pathlib import Path
import sqlite3
import subprocess
import threading
from typing import Literal
import zipfile

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from src.network_address import address_conflict_owner, host_address
from fixture_artifacts import Artifacts, BRANCH, publish


class Conflict(ValueError):
    """Operator request no longer applies to the current rehearsal."""


Device = Literal["H1", "H2", "H3"]


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["assign", "disconnect", "reconnect", "retry", "address", "fault", "reset",
                    "assign_saved", "cancel_saved", "rollback_saved"]
    generation: int = Field(ge=1, strict=True)
    node: Device | None = None
    library_id: str | None = Field(default=None, max_length=64)
    mode: Literal["sitl", "real"] | None = None
    project_id: str | None = Field(default=None, min_length=1, max_length=80)
    revision: int | None = Field(default=None, strict=True, ge=1, le=2**63 - 1)
    digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    targets: list[Device] | None = Field(default=None, min_length=1, max_length=3)
    replace_pending: bool = Field(default=False, strict=True)
    choice: Literal["gcs", "reported", "custom"] | None = None
    ip: str | None = Field(default=None, max_length=64)
    callsign: str | None = Field(default=None, max_length=64)
    scope: Literal["both", "software", "data"] = "both"
    track: Literal["software", "data", "none"] | None = None
    unknown: bool = False


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def hardware(index):
    return f"H{index}"


def node_uuid(index):
    return f"00000000-0000-4000-8000-{index:012d}"


def endpoint_index(address):
    # These are endpoints in the fixed local scenario, never network probes.
    for index in (1, 2, 3):
        if address in [f"192.0.2.{base + index}" for base in (20, 40, 60)]:
            return index
    return None


def pending(node, desired, *, reason="Waiting to compare"):
    software_ok = node["softwareState"] == "verified" and node["software"] == desired["software"]
    data_ok = node["dataState"] == "verified" and node["data"] == desired["data"]
    node.update(state="pending", phase=reason, done=1 if software_ok else 0, error=None,
                softwareState="verified" if software_ok else "pending",
                dataState="verified" if data_ok else "pending")


class ReconnectStore:
    """A small single-station fixture. SQLite serializes actions and worker progress."""
    def __init__(self, data_root: Path):
        self.root = Path(data_root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "rehearsal.sqlite3"
        self.artifacts = Artifacts(self.root)
        with self._connection(write=True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS session(id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
            self.releases = self.artifacts.releases()
            if db.execute("SELECT 1 FROM session").fetchone():
                self._check_session(self._load(db))
            else:
                self._save(db, self._seed(1))

    def _check_session(self, session):
        if session.get("catalogEnabled"):
            raise Conflict("Open this reader session with its saved-project library.")

    @contextmanager
    def _connection(self, *, write=False):
        db = sqlite3.connect(self.db, timeout=8)
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()

    @staticmethod
    def _load(db):
        return json.loads(db.execute("SELECT value FROM session WHERE id=1").fetchone()[0])

    @staticmethod
    def _save(db, session):
        db.execute("INSERT OR REPLACE INTO session VALUES(1,?)", (json.dumps(session),))

    def _seed(self, generation):
        digest = self.artifacts.package("SITL-02", 1)
        sha = self.releases[0]
        desired = {"revision": 1, "callsign": "SITL-02", "data": digest, "software": sha,
                   "branch": BRANCH, "source": "Local rehearsal"}
        nodes = []
        for index in (1, 2, 3):
            device = hardware(index)
            directory = self.artifacts.node_dir(device)
            local_zip = directory / (digest + ".zip")
            local_version = directory / sha
            publish(local_zip, (self.artifacts.packages / (digest + ".zip")).read_bytes())
            publish(local_version, self.artifacts.version_file(sha))
            self.artifacts.verify_data(local_zip, digest)
            revision, callsign = self.artifacts.read_project(local_zip)
            online = index != 2
            fault = None if online else "data"
            nodes.append({"id": device, "online": online, "identity": "verified",
                          "configuredIp": f"192.0.2.{20 + index}", "reportedIp": f"192.0.2.{20 + index}",
                          "software": sha, "data": digest, "revision": revision, "callsign": callsign,
                          "state": "verified" if online else "offline", "total": 4, "done": 4,
                          "phase": "Readback matched" if online else "Waiting for reconnect",
                          "error": None, "softwareState": "verified" if online else "unverified",
                          "dataState": "verified" if online else "unverified", "lastReportAt": now(),
                          "faultArmed": bool(fault), "faultTrack": fault,
                          "enrolledUuid": node_uuid(index), "reportedUuid": node_uuid(index)})
        return {"generation": generation, "project": "Public Demo", "desired": desired, "nodes": nodes}

    def snapshot(self):
        with self._connection() as db:
            return self._load(db)

    @staticmethod
    def _desired(session, node):
        return session["desired"]

    def _address(self, session, node, action):
        if node["state"] != "address" or not node["online"] or node["identity"] != "verified":
            raise Conflict("Address review is no longer available.")
        if action.choice == "gcs":
            address = node["configuredIp"]
        elif action.choice == "reported":
            address = node["reportedIp"]
        elif action.choice == "custom" and action.ip:
            try:
                address = str(ip_address(host_address(action.ip.strip())))
            except ValueError:
                raise Conflict("Enter a valid IP address.") from None
        else:
            raise Conflict("Choose the GCS, reported, or custom address.")
        addresses = []
        for other in session["nodes"]:
            addresses.append({"hw_id": other["id"], "ip": other["configuredIp"]})
            if other["online"]:
                addresses.append({"hw_id": other["id"], "ip": other["reportedIp"]})
        owner = address_conflict_owner(address, addresses, exclude_hw_id=node["id"])
        if owner is not None:
            raise Conflict(f"Address belongs to {owner}. Choose a different address.")
        peer = endpoint_index(address)
        if peer is None or node_uuid(peer) != node["enrolledUuid"] or node["reportedUuid"] != node["enrolledUuid"]:
            raise Conflict("This address has no matching enrolled device in the rehearsal.")
        node["configuredIp"] = address
        pending(node, self._desired(session, node), reason="Address verified")

    def _change_node(self, session, action):
        node = next((row for row in session["nodes"] if row["id"] == action.node), None)
        if node is None:
            raise Conflict("Choose a rehearsal device.")
        if action.action == "address":
            self._address(session, node, action)
        elif action.action == "disconnect":
            if not node["online"]:
                raise Conflict("Device is already offline.")
            node.update(online=False, state="offline", done=0, error=None, phase="Waiting for reconnect",
                        softwareState="unverified", dataState="unverified")
        elif action.action == "reconnect":
            if node["online"] and node["state"] != "identity":
                raise Conflict("Device is already online.")
            index = int(node["id"][1:])
            node.update(online=True, reportedIp=f"192.0.2.{40 + index}",
                        reportedUuid=node_uuid(999 if action.unknown else index),
                        lastReportAt=now(), done=0, error=None)
            if node["reportedUuid"] != node["enrolledUuid"]:
                node.update(identity="unknown", state="identity", phase="Check device enrollment",
                            softwareState="unverified", dataState="unverified")
            elif node["reportedIp"] != node["configuredIp"]:
                node.update(identity="verified", state="address", phase="Review address",
                            softwareState="unverified", dataState="unverified")
            else:
                node["identity"] = "verified"
                pending(node, self._desired(session, node))
        elif action.action == "fault":
            track = action.track or "data"
            node.update(faultArmed=track != "none", faultTrack=None if track == "none" else track)
        elif action.action == "retry":
            if node["state"] != "failed" or not node["online"] or node["identity"] != "verified":
                raise Conflict("Retry is available for a failed online device.")
            pending(node, self._desired(session, node), reason="Retry queued")

    def _assign(self, session, action):
        desired = session["desired"]
        if action.scope == "software" and desired["software"] == self.releases[1]:
            raise Conflict("Latest rehearsal software is already assigned.")
        if action.scope != "software":
            revision = desired["revision"] + 1
            callsign = (action.callsign if action.callsign is not None else f"Atlas {revision:02d}").strip()
            if not callsign or any(not character.isprintable() for character in callsign):
                raise Conflict("Enter a callsign with 1–64 printable characters.")
            if callsign == desired["callsign"]:
                raise Conflict("Change the H2 callsign before assigning another revision.")
            digest = self.artifacts.package(callsign, revision)
            desired.update(callsign=callsign, data=digest, revision=revision)
        if action.scope != "data":
            desired["software"] = self.releases[1]
        for node in session["nodes"]:
            if node["online"] and node["state"] not in ("address", "identity"):
                pending(node, desired)

    def _saved_action(self, session, action):
        raise Conflict("Saved assignments require the catalog rehearsal.")

    def apply(self, action: Action):
        with self._connection(write=True) as db:
            session = self._load(db)
            if session["generation"] != action.generation:
                raise Conflict("The rehearsal changed. Refresh and review the current state.")
            if action.action == "reset":
                session = self._seed(session["generation"])
            elif action.action.endswith("_saved"):
                self._saved_action(session, action)
            elif action.action == "assign":
                self._assign(session, action)
            else:
                self._change_node(session, action)
            session["generation"] += 1
            self._save(db, session)
            return session

    @staticmethod
    def _fault(node, track):
        if node["faultTrack"] != track:
            return False
        node.update(faultTrack=None, faultArmed=False)
        return True

    def _software_step(self, node, desired, directory):
        expected_version = self.artifacts.version_file(desired["software"])
        trial = directory / "release.pending"
        publish(trial, b"corrupt\n" if self._fault(node, "software") else expected_version)
        if trial.read_bytes() != expected_version:
            raise ValueError("Release mismatch")
        selected = directory / desired["software"]
        publish(selected, trial.read_bytes())
        if selected.read_bytes() != expected_version:
            raise ValueError("Selected release differs")
        node.update(software=desired["software"], softwareState="verified",
                    phase="Software verified", state="syncing", lastReportAt=now())

    def _step(self, node, desired):
        done = node["done"]
        directory = self.artifacts.node_dir(node["id"])
        staging = directory / "pending.zip"
        installed = directory / (desired["data"] + ".zip")
        track = "software" if done == 0 else "data"
        try:
            if done == 0:
                self._software_step(node, desired, directory)
            elif done == 1:
                if node["dataState"] == "verified" and node["data"] == desired["data"]:
                    self.artifacts.verify_data(installed, desired["data"])
                    node.update(phase="Installed project checked", done=2, state="syncing")
                else:
                    payload = (self.artifacts.packages / (desired["data"] + ".zip")).read_bytes()
                    publish(staging, payload[:20] if self._fault(node, track) else payload)
                    node.update(phase="Project staged", state="syncing")
            elif done == 2:
                self.artifacts.verify_data(staging, desired["data"])
                node.update(phase="Project content checked", state="syncing")
            else:
                # Verify again before publication. A partial transfer cannot replace
                # the previously selected snapshot, even on restart between steps.
                if node["dataState"] != "verified" or node["data"] != desired["data"]:
                    self.artifacts.verify_data(staging, desired["data"])
                    publish(installed, staging.read_bytes())
                self.artifacts.verify_data(installed, desired["data"])
                revision, callsign = self.artifacts.read_project(installed)
                if revision != desired["revision"] or callsign != desired["callsign"]:
                    raise ValueError("Installed project differs from the assigned revision")
                track = "software"
                if (directory / desired["software"]).read_bytes() != self.artifacts.version_file(desired["software"]):
                    raise ValueError("Installed software differs from the assigned release")
                node.update(data=desired["data"], revision=revision, callsign=callsign,
                            phase="Readback matched", state="verified", dataState="verified",
                            lastReportAt=now())
            node["done"] += 1
        except (ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
            logging.getLogger(__name__).warning("Fixture %s %s readback failed: %s", node["id"], track, exc)
            message = ("Software verification failed. Retry the local release." if track == "software" else
                       "Project verification failed. Retry the transfer.")
            node.update(state="failed", phase="Verification failed", error=message)
            node[track + "State"] = "failed"

    def tick(self):
        with self._connection(write=True) as db:
            session = self._load(db)
            changed = False
            for node in session["nodes"]:
                if node["online"] and node["identity"] == "verified" and node["state"] in ("pending", "syncing"):
                    if self._step(node, self._desired(session, node)):
                        # A new receipt changes the reviewed cancel/rollback options.
                        session["generation"] += 1
                    changed = True
            if changed:
                self._save(db, session)

    @contextmanager
    def running(self):
        stop = threading.Event()

        def work():
            while not stop.wait(0.85):
                try:
                    self.tick()
                except (OSError, sqlite3.Error):
                    logging.getLogger(__name__).exception("Rehearsal worker cannot access local storage")

        thread = threading.Thread(target=work, name="mds-offline-rehearsal", daemon=True)
        thread.start()
        try:
            yield self
        finally:
            stop.set()
            thread.join()


def make_reconnect_router(store: ReconnectStore) -> APIRouter:
    """Attach to the isolated host; the caller scopes host/origin and worker lifetime."""
    router = APIRouter(prefix="/api/rehearsal/reconnect")

    @router.get("")
    def snapshot():
        return store.snapshot()

    @router.post("/actions")
    def update(action: Action):
        try:
            return store.apply(action)
        except Conflict as exc:
            raise HTTPException(409, detail=str(exc)) from exc
        except (OSError, sqlite3.Error, subprocess.SubprocessError, ValueError, zipfile.BadZipFile) as exc:
            raise HTTPException(503, detail="Rehearsal storage unavailable. Retry shortly.") from exc

    return router
