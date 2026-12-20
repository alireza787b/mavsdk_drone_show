#!/usr/bin/env python3
"""Installed recovery worker for the stopped, systemd-owned GCS."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
import errno
import json
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from urllib.request import build_opener, ProxyHandler

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))

from src.project_data import station_recovery as recovery
from src.project_data.station_files import station_storage_lease, sync_directory
from src.project_data.station_recovery_inventory import installation_inventory
from src.settings.env_files import env_assignments, read_env_text, render_env_updates
from src.settings.env_registry import load_env_registry

UNIT = "mds-gcs.service"
SYSTEMCTL = "/usr/bin/systemctl"
HEALTH = "/api/v1/system/health"
BINDING = CODE / "station.json"


@dataclass(frozen=True)
class Installation:
    config: Path
    uid: int
    gid: int
    env: dict
    items: list
    external: list
    software: dict
    owner_store: Path | None = None

    @property
    def mailbox(self):
        return recovery.RecoveryMailbox(recovery.spool_for(self.config), uid=self.uid, gid=self.gid,
                                        owner_path=self.owner_store)


def trusted_config(config):
    if not config.is_absolute() or config != config.resolve(strict=True):
        raise recovery.RecoveryError("Use the installed root-owned GCS configuration path.")
    for path in (config, *config.parents):
        metadata = path.stat()
        if metadata.st_uid != 0 or metadata.st_mode & 0o022:
            raise recovery.RecoveryError("The GCS configuration and its parents must be controlled by root.")
    if not config.is_file():
        raise recovery.RecoveryError("The installed GCS configuration is unavailable.")
    return config


def station_git(account, checkout, *args):
    command = ["/usr/bin/git", "-c", "safe.directory=" + str(checkout), *args]
    if account.pw_uid != 0:
        command = ["/usr/sbin/runuser", "-u", account.pw_name, "--", *command]
    return subprocess.check_output(command, cwd=checkout, env={"PATH": "/usr/bin:/bin", "HOME": account.pw_dir,
                                    "GIT_OPTIONAL_LOCKS": "0", "GIT_CONFIG_NOSYSTEM": "1"},
                                   text=True, timeout=5, stderr=subprocess.DEVNULL).strip()


def installed(config):
    config = trusted_config(config)
    binding = recovery.read_json(BINDING)
    checkout = Path(binding["checkout"])
    if config != Path(binding["config"]):
        raise recovery.RecoveryError("Use the configuration bound by the station recovery installer.")
    unit = subprocess.check_output([SYSTEMCTL, "show", UNIT, "-p", "User", "-p", "ExecStart",
                                    "-p", "Environment", "-p", "LoadState"], text=True, timeout=10)
    props = dict(line.split("=", 1) for line in unit.splitlines())
    if (props.get("LoadState") != "loaded" or str(checkout / "app/linux_dashboard_start.sh") not in props.get("ExecStart", "")
            or f"MDS_GCS_SYSTEM_CONFIG={config}" not in props.get("Environment", "")):
        raise recovery.RecoveryError("This checkout does not own the installed GCS service.")
    account = pwd.getpwnam(props.get("User") or "root")
    env, items, external = installation_inventory(checkout, config, home=account.pw_dir)
    if account.pw_name != env.get("MDS_GCS_RUNTIME_USER", "root"):
        raise recovery.RecoveryError("The installed GCS service account differs from its settings.")
    commit = station_git(account, checkout, "rev-parse", "HEAD")
    if not commit or station_git(account, checkout, "status", "--porcelain", "--untracked-files=no"):
        raise recovery.RecoveryError("Run recovery from a verified clean installed revision.")
    software = {"commit": commit, "version": station_git(account, checkout, "show", f"{commit}:VERSION")}
    return Installation(config, account.pw_uid, account.pw_gid, env, items, external, software,
                        recovery.owner_spool_for(config))


def manager(action):
    subprocess.run([SYSTEMCTL, action, UNIT], check=True, timeout=120,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def active():
    return subprocess.run([SYSTEMCTL, "is-active", "--quiet", UNIT], timeout=10).returncode == 0


def wait_running(installation):
    port = int(installation.env.get("MDS_GCS_API_PORT", "5030"))
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            if active():
                with opener.open(f"http://127.0.0.1:{port}{HEALTH}", timeout=1) as response:
                    state = json.loads(response.read(65536))
                    if (response.status == 200 and state.get("status") == "ok"
                            and (state.get("running_software") or {}).get("commit") == installation.software["commit"]):
                        return
        except (OSError, ValueError, AttributeError):
            pass
        time.sleep(0.5)
    raise recovery.RecoveryError("The GCS did not return its running health response.")


@contextmanager
def station_leases(project_roots):
    with ExitStack() as locks:
        for project in project_roots:
            for mode in ("real", "sitl"):
                mode_root = project / mode
                if mode_root.is_dir():
                    locks.enter_context(station_storage_lease(mode_root, maintenance=True))
        yield


@contextmanager
def stopped(installation):
    manager("stop")
    try:
        roots = {item.name: item.path for item in installation.items}
        with station_leases([roots["project_data"]]):
            yield
    finally:
        manager("start")
        wait_running(installation)


def generate_key(path):
    subprocess.run(["age-keygen", "--output", str(path)], timeout=15, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    path.chmod(0o600)
    result = subprocess.check_output(["age-keygen", "-y", str(path)], timeout=15,
                                     stderr=subprocess.DEVNULL, text=True)
    return recovery.recipient_key(result.strip())


def _publish_artifact(source, target, owner):
    if os.geteuid() == 0:
        os.chown(source, *owner)
    try:
        os.replace(source, target)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".archive-", delete=False) as copy:
            partial = Path(copy.name)
            try:
                with source.open("rb") as stream:
                    shutil.copyfileobj(stream, copy)
                if os.geteuid() == 0:
                    os.fchown(copy.fileno(), *owner)
                copy.flush()
                os.fsync(copy.fileno())
                os.replace(partial, target)
            finally:
                partial.unlink(missing_ok=True)
    sync_directory(target.parent)


def capture(installation, ident, recipient=None):
    box = installation.mailbox
    key = box.key(ident)
    generated = recipient is None
    try:
        roots, _ = recovery.inventory_roots(installation.items, capture=True)
        recovery.check_capture_space(roots, box.owner_path, box.path)
        with tempfile.TemporaryDirectory(dir=box.owner_path, prefix=".capture-") as directory:
            private = Path(directory)
            snapshot = private / "source"
            snapshot.mkdir(mode=0o700)
            if generated:
                identity = private / "identity"
                recipient = generate_key(identity)
            box.update("running", stage="Stopping station writers")
            with stopped(installation):
                box.update("running", stage="Capturing a consistent stopped snapshot")
                roots, _ = recovery.inventory_roots(installation.items, capture=True)
                for name, path in roots.items():
                    if path.exists():
                        subprocess.run(["cp", "-a", "--reflink=auto", "--", str(path), str(snapshot / name)],
                                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            box.update("running", stage="Verifying and encrypting the stopped snapshot")
            manifest, roots = recovery.build_manifest(installation.items, uid=installation.uid,
                gid=installation.gid, software=installation.software, source_mode=installation.env.get("MDS_MODE", "real"),
                external=installation.external, snapshot=snapshot)
            archive = private / "archive.tar.age"
            recovery.encode_archive(archive, manifest, roots, recipient)
            digest = recovery.digest_file(archive)
            _publish_artifact(archive, box.artifact(ident), box.owner)
            if generated:
                recovery.atomic_bytes(key, identity.read_bytes(), owner=box.owner)
    except BaseException:
        box.artifact(ident).unlink(missing_ok=True)
        if generated:
            key.unlink(missing_ok=True)
        raise
    return {"sha256": digest, "key_available": generated,
            "detail": "Protected station backup is ready."}


def _read_mailbox_file(path, owner):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(fd, "rb")
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1 or info.st_mode & 0o077:
        stream.close()
        raise recovery.RecoveryError("The recovery mailbox contains an unsafe transfer file.")
    return stream


def verify(installation, ident, digest):
    box = installation.mailbox
    _, locations = recovery.inventory_roots(installation.items, capture=False)
    target = box.stage(ident)
    key = box.key(ident)
    if os.path.lexists(target):
        raise recovery.RecoveryError("Recovery staging or the private key is unavailable.")
    try:
        box.update("running", stage="Decrypting and verifying the staged backup")
        with tempfile.TemporaryDirectory(dir=box.owner_path, prefix=".verify-") as directory:
            wrapper = Path(directory)
            with _read_mailbox_file(key, box.owner[0]) as supplied:
                identity = wrapper / "key"
                recovery.atomic_bytes(identity, recovery.private_identity(supplied.read(2049).decode("ascii")))
            encrypted = wrapper / "archive.tar.age"
            with _read_mailbox_file(box.artifact(ident), box.owner[0]) as supplied:
                size = os.fstat(supplied.fileno()).st_size
                if size > min(recovery.MAX_ARCHIVE_BYTES, shutil.disk_usage(wrapper).free):
                    raise recovery.RecoveryError("Insufficient protected staging space for the encrypted archive.")
                with encrypted.open("xb") as target_file:
                    shutil.copyfileobj(supplied, target_file)
            stage = wrapper / "contents"
            stage.mkdir(mode=0o700)
            try:
                manifest = recovery.decode_archive(encrypted, digest, identity, stage,
                                                  locations=locations, software=installation.software)
            finally:
                identity.unlink(missing_ok=True)
                encrypted.unlink(missing_ok=True)
            for item in installation.items:
                # The manifest already requires the journal for its source mode.
                if item.name in {"commands_real", "commands_sitl"}:
                    continue
                loc = locations[item.name]
                if item.required and not (stage / loc["root"] / loc["relative"]).exists():
                    raise recovery.RecoveryError(f"Backup is missing {item.label.lower()}.")
            for mode in ("real", "sitl"):
                loc = locations["project_data"]
                restored = stage / loc["root"] / loc["relative"] / mode
                if any(not (restored / path).is_file()
                       for path in ("station/active.sqlite3", "projects/catalog.sqlite3")):
                    raise recovery.RecoveryError(f"Backup is missing the managed {mode.upper()} station databases.")
            recovery.atomic_json(wrapper / "manifest.json", manifest)
            os.rename(wrapper, target)
            sync_directory(box.owner_path)
    finally:
        key.unlink(missing_ok=True)
    return {"sha256": digest, "detail": "Archive and station databases verified. Review the isolated replacement before applying."}


def _strip_or_restore_gcs_settings(staged, destination):
    # The installer owns paths, executable bindings and environment variables
    # used by the launcher. Restore only registered GCS scalars from the archive;
    # all launcher, OS and path bindings remain those of the receiving station.
    if staged.stat().st_size > 256 * 1024:
        raise recovery.RecoveryError("The backed up GCS configuration is too large.")
    registry = load_env_registry()
    saved = env_assignments(read_env_text(staged))
    editable = {entry.name for entry in registry.list_entries(scope="gcs")
                if entry.project_portable}
    overrides = {name: saved[name] for name in editable if name in saved}
    config, _ = render_env_updates(read_env_text(destination), overrides)
    recovery.atomic_bytes(staged, config.encode())


def _stage_swaps(installation, ident, selected, swaps):
    roots, locations = recovery.inventory_roots(installation.items, capture=False)
    manifest = recovery.read_json(selected / "manifest.json", recovery.MAX_MANIFEST_BYTES)
    recovery.verify_manifest(manifest, locations, expected_software=installation.software)
    source = selected / "contents"
    actual = set(source.iterdir())
    if any(path.name not in roots for path in actual):
        raise recovery.RecoveryError("Staged recovery contains an unexpected group.")
    for group, target in roots.items():
        # The installed dashboard file binds the browser to the receiving site.
        # Its original values remain available in the encrypted inventory.
        if group == "dashboard":
            continue
        incoming = source / group
        have_stage = incoming.exists()
        if not have_stage and not os.path.lexists(target):
            continue
        if not target.parent.is_dir() or target.parent != target.parent.resolve() or os.path.ismount(target):
            raise recovery.RecoveryError("Prepare a writable isolated destination beside each recovery root.")
        stage = target.parent / f".mds-recover-{ident}-{group}.new"
        previous = target.parent / f".mds-recover-{ident}-{group}.previous"
        if os.path.lexists(stage) or os.path.lexists(previous):
            raise recovery.RecoveryError("An earlier recovery staging location still exists.")
        swaps.append({"target": str(target), "stage": str(stage), "previous": str(previous),
                      "had_target": os.path.lexists(target), "has_stage": have_stage,
                      "keep_path": group == "host_config", "station_root": group == "project_data"})
        if not have_stage:
            continue
        if incoming.is_dir():
            shutil.copytree(incoming, stage)
        else:
            shutil.copyfile(incoming, stage)
        if group == "host_config":
            owner = target.stat()
            _strip_or_restore_gcs_settings(stage, target)
        for name, entry in manifest["entries"].items():
            prefix, _, relative = name.partition("/")
            if prefix != group:
                continue
            path = stage / relative
            if entry["kind"] == "file" and group != "host_config" and recovery.digest_file(path) != entry["digest"]:
                raise recovery.RecoveryError("The verified backup staging contents changed.")
            uid = installation.uid if entry["uid"] == manifest["uid"] else 0
            gid = installation.gid if entry["gid"] == manifest["gid"] else 0
            os.chown(path, owner.st_uid if group == "host_config" else uid,
                     owner.st_gid if group == "host_config" else gid, follow_symlinks=False)
            path.chmod(stat.S_IMODE(owner.st_mode) if group == "host_config" else entry["mode"])
            if path.is_file():
                with path.open("rb") as stream:
                    os.fsync(stream.fileno())
            else:
                sync_directory(path)
        sync_directory(target.parent)


def _remove(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _rollback(swaps):
    with station_leases(_swap_station_roots(swaps)):
        _rollback_locked(swaps)


def _swap_station_roots(swaps):
    return [Path(item[key]) for item in swaps if item.get("station_root") for key in ("target", "stage", "previous")]


def _rollback_locked(swaps):
    for item in reversed(swaps):
        target, stage, previous = (Path(item[key]) for key in ("target", "stage", "previous"))
        if item.get("keep_path"):
            # The root trust anchor remains present even if recovery loses power.
            if previous.exists():
                os.replace(previous, target)
                sync_directory(target.parent)
            continue
        if os.path.lexists(previous):
            if os.path.lexists(target):
                os.rename(target, stage)
            os.rename(previous, target)
        elif not item["had_target"] and not os.path.lexists(stage) and os.path.lexists(target):
            os.rename(target, stage)
        sync_directory(target.parent)


def _save_host_binding(target, previous):
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".recovery-settings-", delete=False) as copy:
        temporary = Path(copy.name)
        try:
            with target.open("rb") as source:
                shutil.copyfileobj(source, copy)
                metadata = os.fstat(source.fileno())
            os.fchown(copy.fileno(), metadata.st_uid, metadata.st_gid)
            os.fchmod(copy.fileno(), stat.S_IMODE(metadata.st_mode))
            copy.flush()
            os.fsync(copy.fileno())
            os.replace(temporary, previous)
            sync_directory(target.parent)
        finally:
            temporary.unlink(missing_ok=True)


def apply(installation, ident):
    box = installation.mailbox
    selected = box.stage(ident)
    if not selected.is_dir() or box.transaction.exists():
        raise recovery.RecoveryError("Verify the replacement or finish the previous recovery first.")
    swaps = []
    did_stop = False
    try:
        box.update("running", stage="Preparing replacement files")
        _stage_swaps(installation, ident, selected, swaps)
        box.update("running", stage="Stopping station writers")
        manager("stop")
        did_stop = True
        with station_leases(_swap_station_roots(swaps)):
            recovery.atomic_json(box.transaction, {"id": ident, "phase": "swapping", "swaps": swaps})
            for item in swaps:
                target, stage, previous = (Path(item[key]) for key in ("target", "stage", "previous"))
                if item.get("keep_path"):
                    # The verified previous file and selected file share this filesystem.
                    _save_host_binding(target, previous)
                    os.replace(stage, target)
                else:
                    if item["had_target"]:
                        os.rename(target, previous)
                    if item["has_stage"]:
                        os.rename(stage, target)
                sync_directory(target.parent)
            recovery.atomic_json(box.transaction, {"id": ident, "phase": "selected", "swaps": swaps})
        box.update("running", stage="Starting and checking the restored station")
        manager("start")
        wait_running(installation)
    except BaseException:
        if box.transaction.exists():
            manager("stop")
            recovery.atomic_json(box.transaction, {"id": ident, "phase": "swapping", "swaps": swaps})
            _rollback(swaps)
            box.transaction.unlink()
            sync_directory(box.owner_path)
            manager("start")
            wait_running(installation)
            did_stop = False
        for item in swaps:
            _remove(Path(item["stage"]))
        if did_stop and not active():
            manager("start")
            wait_running(installation)
        raise
    result = {"detail": "The replacement started and reported healthy. Sign in with the restored account and verify the fleet before cutover."}
    box.update("restored", stage=None, **result)
    box.transaction.unlink()
    sync_directory(box.owner_path)
    shutil.rmtree(selected)
    return result


def rollback_interrupted(installation):
    box = installation.mailbox
    if not box.transaction.exists():
        raise recovery.RecoveryError("No interrupted station restore to recover.")
    journal = recovery.read_json(box.transaction, recovery.MAX_MANIFEST_BYTES)
    manager("stop")
    _rollback(journal["swaps"])
    box.transaction.unlink()
    sync_directory(box.owner_path)
    manager("start")
    wait_running(installation)
    return box.update("failed", detail="Interrupted restore rolled back. The previous station is running.")


def discard(installation, ident):
    box = installation.mailbox
    if box.transaction.exists():
        raise recovery.RecoveryError("Roll back interrupted activation before discarding the restore.")
    _remove(box.stage(ident))
    box.artifact(ident).unlink(missing_ok=True)
    box.key(ident).unlink(missing_ok=True)
    return {"detail": "The unapplied recovery files were removed."}


def run(installation):
    box = installation.mailbox
    with box.locked("worker"):
        with box.locked(wait=True):
            if not box.queue.exists():
                return
            with _read_mailbox_file(box.queue, box.owner[0]) as supplied:
                request = recovery.decode_json(supplied.read(16385), 16384)
            ident = recovery.operation_id(request.get("id"))
            current = box.state()
            if not current or ident != current["id"]:
                raise recovery.RecoveryError("Queued recovery request differs from the current receipt.")
            if ((current["kind"], request.get("action")) not in
                    {("backup", "capture"), ("restore", "verify"), ("restore", "apply"), ("restore", "discard")}):
                raise recovery.RecoveryError("Queued recovery request has an invalid operation.")
            if current["phase"] in {"ready", "verified", "restored", "failed", "discarded"} and current.get("action") == request.get("action"):
                if current["phase"] == "restored" and box.transaction.exists():
                    selected = recovery.read_json(box.transaction, recovery.MAX_MANIFEST_BYTES)
                    if selected.get("id") == ident and selected.get("phase") == "selected":
                        box.transaction.unlink()
                        sync_directory(box.owner_path)
                box.queue.unlink()
                sync_directory(box.path)
                return
            interrupted = current["phase"] == "running"
            box.update("running", action=request.get("action"))
        operations = {"capture": (capture, "ready"), "verify": (verify, "verified"), "apply": (apply, "restored"),
                      "discard": (discard, "discarded")}
        try:
            if interrupted:
                if box.transaction.exists():
                    rollback_interrupted(installation)
                elif not active():
                    manager("start")
                    wait_running(installation)
                if request["action"] in {"capture", "verify"}:
                    box.key(ident).unlink(missing_ok=True)
                raise recovery.RecoveryError("The previous recovery was interrupted. Check the station and review again.")
            action, phase = operations[request["action"]]
            result = action(installation, ident, **{key: value for key, value in request.items() if key not in {"id", "action"}})
            box.update(phase, stage=None, **result)
        except Exception as exc:
            detail = str(exc) if isinstance(exc, recovery.RecoveryError) else "The installed recovery operation failed. Check the service and storage."
            box.update("failed", stage=None, detail=detail)
            raise recovery.RecoveryError(detail) from exc
        finally:
            with box.locked(wait=True):
                box.queue.unlink(missing_ok=True)
                sync_directory(box.path)


def install_snapshot(config, checkout):
    link = recovery.INSTALLED_BUNDLE
    if CODE.parent != link.parent or not CODE.name.startswith(".station-recovery."):
        raise recovery.RecoveryError("Run the GCS installer to publish the recovery worker.")
    env = env_assignments(read_env_text(config))
    account = pwd.getpwnam(env.get("MDS_GCS_RUNTIME_USER", "root"))
    box = recovery.RecoveryMailbox(recovery.spool_for(config), uid=account.pw_uid, gid=account.pw_gid,
                                   owner_path=recovery.owner_spool_for(config))
    box.initialize()
    with box.locked("worker"), box.locked():
        if box.queue.exists() or box.transaction.exists():
            raise recovery.RecoveryError("Finish the current station recovery before updating its worker.")
        recovery.atomic_json(BINDING, {"config": str(config), "checkout": str(checkout.resolve(strict=True))})
        receipt = CODE / recovery.BUNDLE_RECEIPT
        recovery.atomic_bytes(receipt, (recovery.bundle_fingerprint(CODE) + "\n").encode("ascii"))
        receipt.chmod(0o644)
        CODE.chmod(0o755)
        sync_directory(CODE)
        pending = CODE.with_name(CODE.name + ".current")
        try:
            pending.symlink_to(CODE.name)
            os.replace(pending, link)
            sync_directory(link.parent)
        finally:
            pending.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--checkout", type=Path)
    parser.add_argument("command", choices=["install", "guard", "run", "rollback", "restore"])
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--identity", type=Path)
    parser.add_argument("--sha256")
    args = parser.parse_args()
    try:
        if os.geteuid() != 0:
            raise recovery.RecoveryError("Run installed station recovery with sudo.")
        if args.command == "install":
            config = trusted_config(args.config or Path("/etc/mds/gcs.env"))
            if not args.checkout or not args.checkout.is_absolute():
                raise recovery.RecoveryError("Supply the installed GCS checkout path.")
            install_snapshot(config, args.checkout)
        else:
            config = Path(recovery.read_json(BINDING)["config"])
            if args.config is not None and args.config != config:
                raise recovery.RecoveryError("Use the configuration bound by the station recovery installer.")
            if args.command == "guard":
                trusted_config(config)
                box = recovery.RecoveryMailbox(recovery.spool_for(config), owner_path=recovery.owner_spool_for(config))
                if box.transaction.exists() and recovery.read_json(box.transaction, recovery.MAX_MANIFEST_BYTES)["phase"] != "selected":
                    raise recovery.RecoveryError("Finish or roll back interrupted station recovery before starting the GCS.")
                return
            owner = installed(config)
            if args.command == "run":
                run(owner)
            elif args.command == "rollback":
                with owner.mailbox.locked("worker"):
                    print(json.dumps(rollback_interrupted(owner)))
            else:
                if not args.archive or not args.identity:
                    raise recovery.RecoveryError("Supply the protected archive and the separately saved age identity.")
                identity_text = read_env_text(args.identity)
                stated = recovery.identity_digest(identity_text)
                digest = recovery.archive_digest(args.sha256 or stated)
                if stated is not None and stated != digest:
                    raise recovery.RecoveryError("The checksum does not match the saved recovery key.")
                print(json.dumps(restore_from_files(owner, args.archive, identity_text, digest)))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        detail = str(exc) if isinstance(exc, recovery.RecoveryError) else "Installed station recovery failed."
        parser.exit(1, f"{detail}\n")


def restore_from_files(owner, archive, identity_text, digest):
    identity = recovery.private_identity(identity_text)
    box = owner.mailbox
    with archive.open("rb") as source, box.locked("worker"), box.locked(wait=True):
        current = box.new("restore", "running")
        ident = current["id"]
        try:
            with box.artifact(ident).open("xb") as target:
                os.fchmod(target.fileno(), 0o600)
                os.fchown(target.fileno(), *box.owner)
                shutil.copyfileobj(source, target)
                target.flush()
                os.fsync(target.fileno())
            recovery.atomic_bytes(box.key(ident), identity, owner=box.owner)
            box.update("verified", **verify(owner, ident, digest))
            return box.update("restored", **apply(owner, ident))
        except Exception:
            box.artifact(ident).unlink(missing_ok=True)
            box.key(ident).unlink(missing_ok=True)
            box.update("failed", detail="Local recovery failed. Check the archive and installed bindings.")
            raise


if __name__ == "__main__":
    main()
