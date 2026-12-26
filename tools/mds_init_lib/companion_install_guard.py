"""Coordinate one local companion setup transaction with PixEagle."""

import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys


SETUP_LOCK = "\0mds-pixeagle-companion-setup-v1"
PIXEAGLE_ROLE = Path("/etc/pixeagle/aircraft-role.json")


def _trusted_camera_assignment(path):
    try:
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            parent = os.fstat(directory)
            if parent.st_uid != 0 or parent.st_mode & 0o022:
                return False
            child = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(child, "rb") as record:
                file = os.fstat(record.fileno())
                if not stat.S_ISREG(file.st_mode) or file.st_uid != 0 or file.st_mode & 0o022:
                    return False
                data = record.read(4097)
                if len(data) > 4096:
                    return False
                assignment = json.loads(data)
                return assignment == {"version": 1, "role": "camera_only"} and type(assignment["version"]) is int
        finally:
            os.close(directory)
    except (OSError, ValueError):
        return False


def _pixeagle_checkout(path):
    return (path / "scripts/service/run.sh").is_file() and (path / "src/classes/runtime_identity.py").is_file()


def _installed_pixeagle():
    try:
        unit = subprocess.run(
            ["systemctl", "--system", "--no-pager", "show", "pixeagle.service", "--property=WorkingDirectory",
             "--property=ExecStart", "--property=FragmentPath"],
            capture_output=True, check=True, text=True, timeout=3,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        if any(path.is_file() or path.is_symlink() for path in (
            Path("/etc/systemd/system/pixeagle.service"),
            Path("/usr/lib/systemd/system/pixeagle.service"),
        )):
            yield None, True
        unit = ""
    properties = dict(line.split("=", 1) for line in unit.splitlines() if "=" in line)
    if properties.get("FragmentPath"):
        checkout = Path(properties.get("WorkingDirectory", ""))
        if (checkout.is_absolute() and _pixeagle_checkout(checkout)
                and str(checkout / "scripts/service/run.sh") in properties.get("ExecStart", "")):
            yield checkout, False
        else:
            yield None, True
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal():
            continue
        try:
            env = dict(item.split(b"=", 1) for item in (process / "environ").read_bytes().split(b"\0") if b"=" in item)
            cmd = (process / "cmdline").read_bytes().split(b"\0")
            cwd = (process / "cwd").resolve(strict=True)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if env.get(b"PIXEAGLE_RUN_ID") and env.get(b"PIXEAGLE_PROJECT_ROOT"):
            checkout = Path(os.fsdecode(env[b"PIXEAGLE_PROJECT_ROOT"]))
            if checkout.is_absolute() and _pixeagle_checkout(checkout):
                yield checkout, False
        for arg in cmd[:3]:
            target = cwd / os.fsdecode(arg)
            if target.name == "main.py" and target.parent.name == "src" and _pixeagle_checkout(target.parent.parent):
                yield target.parent.parent, False
            if target.name in {"mavlink2rest", "mavlink2rest.sh", "mavsdk_server_bin", "mavsdk_server"}:
                yield from ((root, True) for root in (cwd, *target.parents[:3]) if _pixeagle_checkout(root))


def activation_status():
    checkouts = set(_installed_pixeagle())
    if not checkouts:
        return "standalone"
    if _trusted_camera_assignment(PIXEAGLE_ROLE) and all(
        not sidecar and (checkout / "src/classes/aircraft_role.py").is_file() for checkout, sidecar in checkouts
    ):
        return "camera_only"
    return "pending_pixeagle"


def holds_setup_lock(pid):
    endpoint = "@" + SETUP_LOCK[1:]
    socket_inodes = {fields[6] for row in Path("/proc/net/unix").read_text().splitlines()[1:]
                     if len(fields := row.split()) == 8 and fields[7] == endpoint}
    for fd in (Path("/proc") / str(pid) / "fd").iterdir():
        try:
            target = os.readlink(fd)
        except FileNotFoundError:
            continue
        if target.startswith("socket:[") and target[8:-1] in socket_inodes:
            return True
    return False


if __name__ == "__main__":
    args = sys.argv[1:]
    try:
        if args == ["--status"]:
            print(activation_status())
        elif len(args) == 2 and args[0] == "--held-by":
            raise SystemExit(0 if holds_setup_lock(int(args[1])) else 1)
        elif args == ["--hold-setup"]:
            with socket.socket(socket.AF_UNIX) as lock:
                lock.bind(SETUP_LOCK)
                print("locked", flush=True)
                sys.stdin.buffer.read()
        else:
            raise ValueError("Unrecognized companion setup action")
    except (OSError, ValueError) as exc:
        print(f"MDS companion setup: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
