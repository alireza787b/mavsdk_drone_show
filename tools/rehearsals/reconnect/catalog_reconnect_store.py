"""Assign saved setups to three local file-backed readers on a SITL rehearsal station."""
import hashlib
import logging
import subprocess
from uuid import uuid4
import zipfile

from src.project_data.contracts import canonical_bytes

from catalog_bundle import archive_bytes, freeze, inspect_bundle, member_callsign
from fixture_artifacts import BRANCH, publish
from reconnect_store import Conflict, ReconnectStore, hardware, node_uuid, now, pending


def library_id(service):
    paths = (service.catalog.path, service.assets.root)
    mode_root = paths[0].parent.parent
    if (mode_root.name != "sitl" or paths[0] != mode_root / "projects" / "catalog.sqlite3"
            or paths[1] != mode_root / "assets"):
        raise Conflict("This rehearsal requires one mode-scoped SITL catalog and asset store.")
    service.catalog.require_storage_current()
    service.assets.require_storage_current()
    metadata = []
    for path in paths:
        info = path.stat()
        metadata.append([str(path), info.st_dev, info.st_ino])
    return hashlib.sha256(canonical_bytes(metadata)).hexdigest()


def empty_setup(software):
    return {"projectId": None, "projectName": None, "revision": None, "callsign": None,
            "data": None, "packageDigest": None, "jobId": None,
            "software": software, "branch": BRANCH, "source": "Project Setup"}


class CatalogReconnectStore(ReconnectStore):
    def __init__(self, data_root, service):
        self.service = service
        self.library = library_id(service)
        super().__init__(data_root)

    def _check_session(self, session):
        if (not session.get("catalogEnabled") or session.get("mode") != "sitl"
                or session.get("libraryId") != self.library):
            raise Conflict("This reader session belongs to a different project library or rehearsal.")

    def _seed(self, generation):
        sha = self.releases[0]
        nodes = []
        for index in (1, 2, 3):
            device, online = hardware(index), index != 2
            software_path = self.artifacts.node_dir(device) / sha
            marker = self.artifacts.version_file(sha)
            publish(software_path, marker)
            if software_path.read_bytes() != marker:
                raise OSError("Synthetic release failed initial readback")
            address = f"192.0.2.{20 + index}"
            nodes.append({"id": device, "online": online, "identity": "verified",
                          "configuredIp": address, "reportedIp": address,
                          "software": sha, "data": None, "revision": None, "callsign": None,
                          "softwareState": "verified" if online else "unverified",
                          "dataState": "unverified", "state": "unverified" if online else "offline",
                          "phase": "No saved setup assigned" if online else "Waiting for reconnect",
                          "total": 4, "done": 0, "error": None, "lastReportAt": now(),
                          "faultArmed": False, "faultTrack": None,
                          "enrolledUuid": node_uuid(index), "reportedUuid": node_uuid(index),
                          "pairedProject": None, "consumerVersion": 1, "desired": empty_setup(sha),
                          "canCancel": False, "canRollback": False,
                          "lastVerified": None, "previousVerified": None})
        return {"generation": generation, "catalogEnabled": True, "libraryId": self.library,
                "mode": "sitl", "project": "Saved projects", "desired": empty_setup(sha), "nodes": nodes}

    @staticmethod
    def _desired(session, node):
        return node["desired"]

    def _assign(self, session, action):
        if action.scope != "software":
            raise Conflict("Choose a saved revision in Project Setup.")
        sha = self.releases[1]
        if session["desired"]["software"] == sha:
            raise Conflict("Latest rehearsal software is already assigned.")
        session["desired"]["software"] = sha
        for node in session["nodes"]:
            node["desired"]["software"] = sha
            self._schedule(node)

    @staticmethod
    def _schedule(node):
        if node["online"] and node["state"] not in ("address", "identity"):
            pending(node, node["desired"])
            if node["desired"]["revision"] is None and node["softwareState"] == "verified":
                node.update(state="unverified", phase="No saved setup assigned", dataState="unverified")

    def _compatible(self, node, pin):
        self.service.catalog.require_storage_current()
        self.service.assets.require_storage_current()
        if pin.get("libraryId") != self.library or pin.get("mode") != "sitl":
            raise Conflict("The saved package belongs to another library or mode.")
        if node["pairedProject"] is not None and node["pairedProject"] != pin["projectId"]:
            raise Conflict(f"{node['id']} is paired with another saved project.")
        if type(node["consumerVersion"]) is not int or node["consumerVersion"] != 1:
            raise Conflict(f"{node['id']} requires a compatible version 1 synthetic reader.")

    def _queue(self, node, pin):
        desired = {**empty_setup(node["desired"]["software"]), **pin,
                   "software": node["desired"]["software"], "node": node["id"], "jobId": uuid4().hex}
        desired.pop("verifiedAt", None)
        node.update(desired=desired, pairedProject=pin["projectId"], canCancel=True, canRollback=False)
        self._schedule(node)
        if node["online"] and node["state"] == "pending":
            node["dataState"] = "pending"
        self._discard_stage(node)

    def _discard_stage(self, node):
        (self.artifacts.node_dir(node["id"]) / "pending.zip").unlink(missing_ok=True)

    def _saved_action(self, session, action):
        if action.library_id != self.library or action.mode != session["mode"]:
            raise Conflict("This request belongs to another library or mode. Refresh and review again.")
        if action.action == "assign_saved":
            if not action.targets or len(set(action.targets)) != len(action.targets):
                raise Conflict("Choose distinct rehearsal devices.")
            pin, callsigns = freeze(self.service, self.artifacts.packages, action)
            pin.update(libraryId=self.library, mode="sitl")
            targets = [node for node in session["nodes"] if node["id"] in callsigns]
            for node in targets:
                self._compatible(node, pin)
                if node["canCancel"] and not action.replace_pending:
                    raise Conflict(f"Confirm replacement of the pending assignment on {node['id']}.")
            for node in targets:
                self._queue(node, {**pin, "callsign": callsigns[node["id"]]})
            return
        node = next((n for n in session["nodes"] if n["id"] == action.node), None)
        if node is None:
            raise Conflict("Choose a rehearsal device.")
        if action.action == "cancel_saved":
            if not node["canCancel"]:
                raise Conflict("There is no pending saved assignment to cancel.")
            software = node["desired"]["software"]
            last = node["lastVerified"]
            desired = {**last, "software": software, "jobId": uuid4().hex} if last else empty_setup(software)
            desired.pop("verifiedAt", None)
            node.update(desired=desired, pairedProject=last["projectId"] if last else None,
                        canCancel=False, canRollback=node["previousVerified"] is not None)
            self._schedule(node)
            self._discard_stage(node)
        elif action.action == "rollback_saved":
            if not node["canRollback"] or not node["previousVerified"]:
                raise Conflict("There is no earlier verified setup to restore.")
            self._compatible(node, node["previousVerified"])
            self._queue(node, node["previousVerified"])

    def _readback(self, node, pin, path):
        self._compatible(node, pin)
        if pin["node"] != node["id"] or node["reportedUuid"] != node["enrolledUuid"]:
            raise Conflict("The reader identity differs from the reviewed target.")
        project_name, fleet = inspect_bundle(path, pin)
        observed = member_callsign(fleet, node["id"])
        if observed != pin["callsign"]:
            raise Conflict("The reader's saved callsign differs from the assigned member.")
        return {**pin, "projectName": project_name, "callsign": observed, "verifiedAt": now()}

    def _record(self, node, receipt):
        # All worker and operator changes use BEGIN IMMEDIATE. Recheck the
        # immutable work identity even when the same bytes are assigned twice.
        if not node["online"] or node["state"] not in ("syncing", "pending") or node["identity"] != "verified":
            raise Conflict("This reader has no active readback.")
        if any(receipt.get(key) != node["desired"].get(key) for key in
               ("jobId", "node", "projectId", "libraryId", "mode", "revision", "data", "packageDigest", "callsign", "software")):
            raise Conflict("The readback belongs to a superseded assignment.")
        prior = node["lastVerified"]
        if prior and (prior["projectId"], prior["revision"], prior["data"]) != (
                receipt["projectId"], receipt["revision"], receipt["data"]):
            node["previousVerified"] = prior
        changed = node["canCancel"]
        node.update(lastVerified=receipt, data=receipt["data"], revision=receipt["revision"],
                    callsign=receipt["callsign"], canCancel=False, canRollback=node["previousVerified"] is not None,
                    dataState="verified", state="verified", phase="Readback matched",
                    done=4, lastReportAt=receipt["verifiedAt"])
        return changed

    def _step(self, node, desired):
        directory = self.artifacts.node_dir(node["id"])
        track = "software" if node["done"] == 0 else "data"
        try:
            if node["done"] == 0:
                self._software_step(node, desired, directory)
                node["done"] = 1
            elif desired["revision"] is None:
                node.update(state="unverified", phase="No saved setup assigned", dataState="unverified", done=1)
            else:
                self._compatible(node, desired)
                package = desired["packageDigest"] + ".zip"
                staging = directory / "pending.zip"
                installed = directory / package
                # If interruption rolled back SQLite after scratch cleanup,
                # restage from the immutable package before claiming readback.
                if node["done"] in (2, 3) and not staging.exists():
                    node.update(done=1, phase="Restaging saved project")
                    return False
                if node["done"] == 3 or not node["canCancel"]:
                    track = "software"
                    if (directory / desired["software"]).read_bytes() != self.artifacts.version_file(desired["software"]):
                        raise ValueError("Selected release marker differs from assigned software.")
                    track = "data"
                if node["done"] == 1:
                    if not node["canCancel"]:
                        return self._record(node, self._readback(node, desired, installed))
                    payload = archive_bytes(self.artifacts.packages / package)
                    publish(staging, payload[:20] if self._fault(node, track) else payload)
                    node.update(state="syncing", done=2, phase="Saved project staged")
                elif node["done"] == 2:
                    self._readback(node, desired, staging)
                    node.update(state="syncing", done=3, phase="Saved project checked")
                else:
                    self._readback(node, desired, staging)
                    publish(installed, archive_bytes(staging))
                    receipt = self._readback(node, desired, installed)
                    self._discard_stage(node)
                    return self._record(node, receipt)
        except (ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
            logging.getLogger(__name__).warning("Local %s %s readback failed: %s", node["id"], track, exc)
            reason = str(exc) if isinstance(exc, Conflict) else f"{track.capitalize()} verification failed. Retry the local reader."
            node.update(state="failed", phase="Verification failed", error=reason)
            node[track + "State"] = "failed"
        return False
