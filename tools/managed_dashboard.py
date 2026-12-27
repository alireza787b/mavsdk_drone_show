#!/usr/bin/env python3
"""Select a verified portable artifact or build the dashboard outside the checkout."""

import argparse
import fcntl
import hashlib
from http.client import HTTPConnection
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

if __package__:
    from . import dashboard_build_artifact as artifact
    from .dashboard_public_settings import runtime_script
else:
    import dashboard_build_artifact as artifact
    from dashboard_public_settings import runtime_script


APP = Path("app/dashboard/drone-dashboard")
CONFIG_PATH = "/mds-runtime-config.js"
MAX_SERVED_ASSET_BYTES = 32 * 1024 * 1024


class _Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and "src" in dict(attrs):
            self.scripts.append(dict(attrs))


def require_runtime_support(build):
    scripts = _Scripts()
    scripts.feed((build / "index.html").read_text(encoding="utf-8"))
    ready = False
    for script in scripts.scripts:
        src = script["src"] or ""
        if src == CONFIG_PATH:
            ready = ("async" not in script and "defer" not in script
                     and (script.get("type") or "").lower() in ("", "text/javascript", "application/javascript")
                     and (build / CONFIG_PATH[1:]).is_file())
        elif re.fullmatch(r"/static/js/[^/]+\.js", src):
            if ready and b"__MDS_DASHBOARD_CONFIG__" in (build / src[1:]).read_bytes():
                return
            if not ready:
                break
    raise ValueError("Dashboard bundle must load /mds-runtime-config.js before its runtime-aware application")


def bound_runtime_script(build=None):
    value = os.environ.get("MDS_DASHBOARD_ENV_FILE", "")
    if not value:
        raise ValueError("MDS_DASHBOARD_ENV_FILE must name an absolute settings file")
    path = Path(value)
    if build and path.resolve().is_relative_to(build.resolve()):
        raise ValueError("Dashboard settings must be outside the served build directory")
    return runtime_script(path, os.environ)


def _git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True,
                                   stderr=subprocess.DEVNULL, timeout=5).strip()


def _prebuilt(repo):
    build = repo / APP / "build"
    manifest = build / artifact.MANIFEST_NAME
    if build.is_symlink() or manifest.is_symlink() or not manifest.is_file():
        raise ValueError("Verified prebuilt dashboard manifest missing or symbolic")
    try:
        inputs = json.loads(manifest.read_text())["build"]["compile_inputs"]
        gcs, drone = inputs["gcs_port"], inputs["drone_port"]
        if not all(isinstance(value, str) and re.fullmatch(r"[0-9]{1,5}", value) for value in (gcs, drone)):
            raise ValueError("Invalid artifact port metadata")
        branch = _git(repo, "symbolic-ref", "--short", "HEAD")
        remote = _git(repo, "remote", "get-url", "origin").removesuffix(".git")
        repository = re.sub(r"^(?:git@github\.com:|(?:https://)?github\.com/)", "", remote)
        artifact.verify_manifest(argparse.Namespace(
            build_dir=build, package_lock=repo / APP / "package-lock.json", version_file=repo / "VERSION",
            repository=repository, commit=_git(repo, "rev-parse", "HEAD"), ref=f"refs/heads/{branch}",
            ref_name=branch, gcs_port=gcs, drone_port=drone,
        ))
    except (ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError) as exc:
        # The untrusted manifest or remote URL can contain private values.
        raise ValueError("Prebuilt dashboard failed provenance or integrity verification") from exc
    require_runtime_support(build)
    return build


def _source(repo):
    app = repo / APP
    metadata = ((repo / "VERSION").read_text().strip(), _git(repo, "rev-parse", "HEAD"),
                _git(repo, "rev-parse", "--abbrev-ref", "HEAD"))
    files = [app / "package.json", app / "package-lock.json"]
    for name in ("public", "src"):
        root = app / name
        if not root.is_dir() or root.is_symlink():
            raise ValueError(f"Invalid dashboard source directory: {name}")
        for path in sorted(root.rglob("*")):
            if any(part.startswith(".env") for part in path.relative_to(root).parts):
                continue
            if path.is_symlink():
                raise ValueError(f"Dashboard source contains symbolic link: {path.relative_to(app)}")
            if path.is_file():
                files.append(path)
    digest = hashlib.sha256(json.dumps(metadata).encode())
    for path in files:
        if path.is_symlink():
            raise ValueError("Dashboard source input is a symbolic link")
        digest.update(os.fsencode(path.relative_to(app)) + b"\0" + artifact.sha256_file(path).encode())
    return files, metadata, digest.hexdigest()


def _cache(repo):
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    path = (base / "mds" / "dashboard" / hashlib.sha256(os.fsencode(repo)).hexdigest()[:20]).resolve()
    if not base.is_absolute() or path.is_relative_to(repo):
        raise ValueError("Managed dashboard cache must be absolute and outside the checkout")
    return path


def _cached(cache, fingerprint):
    try:
        digest = (cache / ("source-" + fingerprint)).read_text().strip()
        if not re.fullmatch("[0-9a-f]{64}", digest):
            return None
        build = cache / ("build-" + digest)
        if build.is_symlink() or artifact.build_tree_digest(build)[0] != digest:
            return None
        require_runtime_support(build)
        return build
    except (OSError, ValueError):
        return None


def _build(repo, cache, files, metadata, fingerprint):
    work = cache / "work"
    work.mkdir(exist_ok=True)
    owned = {"package.json", "package-lock.json", "node_modules", ".installed-lock", "src", "public", "build"}
    if work.is_symlink() or any(item.is_symlink() or item.name not in owned for item in work.iterdir()):
        raise ValueError(f"Unexpected files in managed dashboard build workspace. Move {work} aside and retry")
    for name in ("public", "src", "build"):
        directory = work / name
        if directory.exists():
            shutil.rmtree(directory)
    app = repo / APP
    for path in files:
        dest = work / path.relative_to(app)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
    npm = shutil.which("npm")
    if not npm:
        raise ValueError("Source preparation requires npm on PATH or a verified prebuilt dashboard")
    # CRA embeds all REACT_APP_* variables and reads dotenv files in its working directory.
    # This workspace contains only selected source inputs. Pass only toolchain settings.
    env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "LC_ALL", "HTTPS_PROXY", "HTTP_PROXY",
                                             "NO_PROXY", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS") if key in os.environ}
    npm_cache = Path(os.environ.get("npm_config_cache") or Path.home() / ".npm").resolve()
    env["npm_config_cache"] = str(cache / "npm" if npm_cache.is_relative_to(repo) else npm_cache)
    deps = work / ".installed-lock"
    lock = artifact.sha256_file(work / "package-lock.json")
    if not (work / "node_modules/.bin/react-scripts").is_file() or not deps.is_file() or deps.read_text() != lock:
        subprocess.run([npm, "ci", "--include=dev", "--no-audit", "--no-fund"], cwd=work, env=env,
                       stdout=sys.stderr, check=True)
        deps.write_text(lock)
    version, commit, branch = metadata
    env.update(REACT_APP_VERSION=version, REACT_APP_GIT_COMMIT=commit[:12], REACT_APP_GIT_BRANCH=branch,
               GENERATE_SOURCEMAP="false")
    subprocess.run([npm, "run", "build"], cwd=work, env=env, stdout=sys.stderr, check=True)
    staged = work / "build"
    require_runtime_support(staged)
    digest, _ = artifact.build_tree_digest(staged)
    build = cache / ("build-" + digest)
    if build.exists():
        if build.is_symlink() or artifact.build_tree_digest(build)[0] != digest:
            raise ValueError("Existing cached build failed integrity verification")
    else:
        staged.rename(build)
    with tempfile.NamedTemporaryFile(dir=cache, mode="w", delete=False) as receipt:
        receipt.write(digest)
    os.replace(receipt.name, cache / ("source-" + fingerprint))
    return build


def select_build(repo, command, *, require_prebuilt=False, force=False):
    repo = repo.resolve()
    if not force:
        try:
            return _prebuilt(repo)
        except (ValueError, OSError) as exc:
            if require_prebuilt:
                raise
            if (repo / APP / "build" / artifact.MANIFEST_NAME).exists():
                print(f"Ignoring unusable prebuilt dashboard: {exc}", file=sys.stderr)
    cache = _cache(repo)
    files, metadata, fingerprint = _source(repo)
    if command == "locate":
        found = _cached(cache, fingerprint)
        if found is None:
            raise ValueError("No current verified or prepared dashboard build")
        return found
    cache.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (cache / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        found = None if force else _cached(cache, fingerprint)
        return found or _build(repo, cache, files, metadata, fingerprint)


def verify_served_build(repo, port):
    """Compare the local HTTP entry points with the current verified build."""
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("Invalid dashboard port")
    build = select_build(Path(repo), "locate")
    expected_index = (build / "index.html").read_bytes()
    scripts = _Scripts()
    scripts.feed(expected_index.decode("utf-8"))
    paths = [script["src"] for script in scripts.scripts
             if re.fullmatch(r"/static/js/[^/]+\.js", script["src"] or "")]
    expected = {"/index.html": expected_index, CONFIG_PATH: bound_runtime_script(build),
                **{path: (build / path[1:]).read_bytes() for path in paths}}
    hashes = {}
    for path, content in expected.items():
        if len(content) > MAX_SERVED_ASSET_BYTES:
            raise ValueError("Dashboard entry point exceeds the verification limit")
        connection = HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            connection.request("GET", path, headers={"Accept-Encoding": "identity", "Cache-Control": "no-cache"})
            response = connection.getresponse()
            received = response.read(len(content) + 1)
            if response.status != 200 or received != content:
                raise ValueError("Served dashboard differs from the verified build or public settings")
            hashes[path] = hashlib.sha256(received).hexdigest()
        finally:
            connection.close()
    return {"index_sha256": hashes["/index.html"], "runtime_config_sha256": hashes[CONFIG_PATH]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    options = commands.add_parser("prepare").add_mutually_exclusive_group()
    options.add_argument("--force", action="store_true")
    options.add_argument("--require-prebuilt", action="store_true")
    commands.add_parser("locate")
    commands.add_parser("check-config")
    verify = commands.add_parser("verify-served")
    verify.add_argument("--port", type=int, required=True)
    verify.add_argument("--commit", required=True)
    args = parser.parse_args()
    try:
        if args.command == "verify-served":
            repo = Path(__file__).resolve().parents[1]
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", args.commit) or _git(repo, "rev-parse", "HEAD") != args.commit:
                raise ValueError("Dashboard source changed after worker startup")
            hashes = verify_served_build(repo, args.port)
            if _git(repo, "rev-parse", "HEAD") != args.commit:
                raise ValueError("Dashboard source changed during verification")
            print(json.dumps(hashes))
        elif args.command == "check-config":
            bound_runtime_script()
        else:
            print(select_build(Path(__file__).resolve().parents[1], args.command,
                               require_prebuilt=getattr(args, "require_prebuilt", False),
                               force=getattr(args, "force", False)))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Dashboard: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
