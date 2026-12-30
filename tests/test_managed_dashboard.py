import argparse
from hashlib import sha256
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from functools import partial

import pytest

from tools import dashboard_build_artifact as artifact
from tools import managed_dashboard as dashboard
from tools.dashboard_public_settings import (
    DRONE, GCS, LAYER, MAPTILER_KEY, MAPTILER_STYLE, PROVIDER, STYLE, TOKEN, URL,
    read_legacy_public_settings, read_public_settings,
)
from tools.spa_static_server import SPARequestHandler


HTML = '<script src="/mds-runtime-config.js"></script><script defer src="/static/js/main.hash.js"></script>'


def write_build(build):
    js = build / "static/js/main.hash.js"
    js.parent.mkdir(parents=True)
    js.write_text("console.log(window.__MDS_DASHBOARD_CONFIG__)")
    (build / "mds-runtime-config.js").write_text("// standalone")
    (build / "index.html").write_text(HTML)
    (build / "asset-manifest.json").write_text("{}")
    return js


@pytest.mark.parametrize('fault', [None, 'index', 'script', 'settings'])
def test_served_verifier_checks_actual_http_assets_and_runtime_settings(tmp_path, monkeypatch, fault):
    build = tmp_path / 'build'
    write_build(build)
    monkeypatch.setattr(dashboard, 'select_build', lambda *_args: build)
    monkeypatch.setattr(dashboard, 'bound_runtime_script', lambda *_args: b'window.config="current";')
    wrong = {'index': '/index.html', 'script': '/static/js/main.hash.js', 'settings': '/mds-runtime-config.js'}

    class Handler(SPARequestHandler):
        def do_GET(self):
            if self.path == wrong.get(fault):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'stale')
                return
            super().do_GET()

    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=build,
        runtime_config=b'window.config="current";'))
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        if fault:
            with pytest.raises(ValueError, match='Served dashboard differs'):
                dashboard.verify_served_build(tmp_path, server.server_port)
        else:
            result = dashboard.verify_served_build(tmp_path, server.server_port)
            assert result['index_sha256'] == sha256((build / 'index.html').read_bytes()).hexdigest()
            assert result['runtime_config_sha256'] == sha256(b'window.config="current";').hexdigest()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    repo = tmp_path / "checkout"
    app = repo / dashboard.APP
    (app / "public").mkdir(parents=True)
    (app / "src").mkdir()
    (app / "package.json").write_text("{}")
    (app / "package-lock.json").write_text("{}")
    (app / "public/index.html").write_text(HTML)
    (app / "src/app.js").write_text("window.__MDS_DASHBOARD_CONFIG__")
    (app / "public/mds-runtime-config.js").write_text("// standalone")
    (app / ".env.production.local").write_text("REACT_APP_PRIVATE=hidden")
    (app / "public/.env").write_text("hidden")
    (repo / "VERSION").write_text("4.1")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    subprocess.run(["git", "init", "-qb", "main", repo], check=True)
    for command in (["add", "."], ["-c", "user.name=Test", "-c", "user.email=t@localhost", "commit", "-qm", "test"],
                    ["remote", "add", "origin", "git@github.com:org/test.git"]):
        subprocess.run(["git", "-C", repo, *command], check=True)
    return repo


def test_prebuilt_is_verified_independently_of_settings(checkout, monkeypatch):
    app = checkout / dashboard.APP
    build = app / "build"
    js = write_build(build)
    args = argparse.Namespace(build_dir=build, package_lock=app / "package-lock.json", version_file=checkout / "VERSION",
                              repository="org/test", commit=dashboard._git(checkout, "rev-parse", "HEAD"),
                              ref="refs/heads/main", ref_name="main", display_ref="main", provider="github-actions",
                              run_id="1", run_attempt="1")
    artifact.write_manifest(args)
    monkeypatch.setenv("MDS_GCS_API_PORT", "5200")
    assert dashboard.select_build(checkout, "prepare", require_prebuilt=True) == build
    assert not dashboard._cache(checkout).exists()
    js.write_text("old app")
    with pytest.raises(ValueError, match="verification"):
        dashboard.select_build(checkout, "prepare", require_prebuilt=True)
    artifact.write_manifest(args)
    with pytest.raises(ValueError, match="runtime-aware"):
        dashboard.select_build(checkout, "prepare", require_prebuilt=True)
    js.write_text("window.__MDS_DASHBOARD_CONFIG__")
    (build / "index.html").write_text(HTML.replace("<script src", "<script async src"))
    artifact.write_manifest(args)
    with pytest.raises(ValueError, match="runtime-aware"):
        dashboard.select_build(checkout, "prepare", require_prebuilt=True)


def test_source_build_is_external_and_portable(checkout, tmp_path, monkeypatch):
    npm = tmp_path / "npm"
    npm.write_text("""#!/bin/sh
set -eu
test -z "${REACT_APP_PRIVATE:-}"
test ! -e .env.production.local
test ! -e public/.env
if [ "$1" = ci ]; then
  mkdir -p node_modules/.bin
  touch node_modules/.bin/react-scripts
else
  cp -r public build
  mkdir -p build/static/js
  cp src/app.js build/static/js/main.hash.js
fi
echo "$1" >> "$HOME/calls"
""")
    npm.chmod(0o755)
    monkeypatch.setenv("REACT_APP_PRIVATE", "secret")
    monkeypatch.setenv("REACT_APP_MAPBOX_TOKEN", "sk.secret")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path) + ":/usr/bin:/bin")
    before = dashboard._git(checkout, "status", "--porcelain")
    build = dashboard.select_build(checkout, "prepare")
    assert build.is_relative_to(tmp_path / "cache")
    assert dashboard.select_build(checkout, "locate") == build
    monkeypatch.setenv("MDS_DASHBOARD_ENV_FILE", str(tmp_path / "new-settings"))
    assert dashboard.select_build(checkout, "prepare") == build
    assert (tmp_path / "calls").read_text().splitlines() == ["ci", "run"]
    assert before == dashboard._git(checkout, "status", "--porcelain")
    assert not (checkout / dashboard.APP / "build").exists()
    work = dashboard._cache(checkout) / "work"
    (work / ".env.production.local").write_text("REACT_APP_PRIVATE=hidden")
    with pytest.raises(ValueError, match="Unexpected files"):
        dashboard.select_build(checkout, "prepare", force=True)
    (work / ".env.production.local").unlink()
    app_js = checkout / dashboard.APP / "src/app.js"
    app_js.write_text(app_js.read_text() + "\n// new")
    with pytest.raises(ValueError, match="No current"):
        dashboard.select_build(checkout, "locate")
    updated = dashboard.select_build(checkout, "prepare")
    assert updated != build
    assert build.is_dir()
    assert (tmp_path / "calls").read_text().splitlines() == ["ci", "run", "run"]


def test_canonical_empty_and_legacy_precedence(tmp_path):
    base = tmp_path / ".env"
    local = tmp_path / ".env.local"
    base.write_text(f"{TOKEN}=sk.hidden\n{URL}=\nREACT_APP_MAPBOX_TOKEN=pk.old\nREACT_APP_SERVER_URL=https://stale.example\n")
    local.write_text(f'{TOKEN}=""\nREACT_APP_MAPBOX_TOKEN=pk.valid\nREACT_APP_PRIVATE=hidden\n')
    assert read_legacy_public_settings([base, local]) == {URL: "", TOKEN: "pk.valid"}
    assert read_public_settings(local) == {TOKEN: ""}
    with pytest.raises(ValueError, match="public Mapbox") as exc:
        read_legacy_public_settings([base])
    assert "sk.hidden" not in str(exc.value)


@pytest.mark.parametrize("line", [
    f"{URL}=https://user:password@example.org/", f"{URL}=https://example.org/?token=hidden",
    f"{URL}=https://example.org:0", f"{URL}=javascript:alert(1)", f"{GCS}=65536", f"{TOKEN}=sk.hidden",
])
def test_invalid_public_metadata_fails_without_exposing_values(tmp_path, line):
    path = tmp_path / "settings"
    path.write_text(line)
    with pytest.raises(ValueError) as exc:
        read_public_settings(path)
    assert line.split("=", 1)[1] not in str(exc.value)


def test_runtime_response_reads_public_settings_without_restart_or_static_changes(tmp_path, monkeypatch):
    build = tmp_path / "build"
    js = write_build(build)
    checksum = sha256(js.read_bytes()).digest()
    path = tmp_path / "dashboard.env"
    monkeypatch.setenv("MDS_DASHBOARD_ENV_FILE", str(path))
    monkeypatch.setenv("MDS_GCS_API_PORT", "7600")
    monkeypatch.setenv("MDS_DRONE_API_PORT", "7700")
    path.write_text(f"{URL}=https://station.example:9443\nREACT_APP_MAP_TOKEN=pk.first\nSECRET=hush\n")
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SPARequestHandler, directory=build,
        runtime_config=partial(dashboard.bound_runtime_script, build)))
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        for url, port, token, layer, style, maptiler_key in [
            ("https://station.example:9443", "9443", "pk.first", "", "", ""),
            ("https://station.example:9443", "8080", "", "osm", "streets-v12", "MapFixtureKey"),
            ("", "7600", "", "", "", ""),
        ]:
            conn = http.client.HTTPConnection(*server.server_address)
            conn.request("GET", "/mds-runtime-config.js?v=1", headers={"If-None-Match": "*"})
            result = conn.getresponse()
            body = result.read()
            assert result.status == 200 and result.getheader("Cache-Control") == "no-store"
            assert result.getheader("Content-Type").startswith("application/javascript")
            public = json.loads(body.decode().removeprefix("window.__MDS_DASHBOARD_CONFIG__=").strip().removesuffix(";"))
            assert public == {URL: url, GCS: port, DRONE: "7700", TOKEN: token, PROVIDER: "", LAYER: layer, STYLE: style,
                              MAPTILER_KEY: maptiler_key, MAPTILER_STYLE: "hybrid" if maptiler_key else ""}
            assert b"hush" not in body
            conn.close()
            path.write_text(f"{URL}=https://station.example:9443\n{GCS}=8080\n{TOKEN}=\n{LAYER}=osm\n{STYLE}=streets-v12\n"
                            f"{MAPTILER_KEY}=MapFixtureKey\n{MAPTILER_STYLE}=hybrid\n"
                            if token else f"{URL}=\n")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert sha256(js.read_bytes()).digest() == checksum
    assert (build / "mds-runtime-config.js").read_text() == "// standalone"


def test_launcher_reads_bound_file_and_uses_same_verified_build_in_dev_and_prod(checkout, tmp_path):
    app = checkout / dashboard.APP
    build = app / "build"
    write_build(build)
    artifact.write_manifest(argparse.Namespace(
        build_dir=build, package_lock=app / "package-lock.json", version_file=checkout / "VERSION",
        repository="org/test", commit=dashboard._git(checkout, "rev-parse", "HEAD"), ref="refs/heads/main",
        ref_name="main", display_ref="main", provider="github-actions", run_id="1", run_attempt="1",
    ))
    root = Path(__file__).resolve().parents[1]
    helper_dir = checkout / "tools"
    helper_dir.mkdir()
    for name in ("managed_dashboard.py", "dashboard_public_settings.py", "dashboard_build_artifact.py", "spa_static_server.py"):
        shutil.copyfile(root / "tools" / name, helper_dir / name)
    (checkout / "gcs-server").mkdir()
    launcher = checkout / "app/linux_dashboard_start.sh"
    launcher.write_text((root / "app/linux_dashboard_start.sh").read_text().split("# MAIN EXECUTION", 1)[0])
    config = tmp_path / "dashboard settings.env"
    config.write_text(f"{URL}=\n")
    system_env = tmp_path / "gcs.env"
    system_env.write_text(f'MDS_DASHBOARD_ENV_FILE="{config}"\nMDS_DASHBOARD_PORT=3333\n')
    update = helper_dir / "update_repo_ssh.sh"
    update.write_text("exit 66")
    for mode in ("development", "production"):
        commands = """
        source "$1"
        load_gcs_system_config
        [[ "$MDS_GCS_SYSTEM_CONFIG" == "$PWD/gcs.env" ]] || exit 4
        DEPLOYMENT_MODE="$2"
        if [[ "$2" == production ]]; then REQUIRE_PREBUILT_DASHBOARD=true; fi
        update_repository
        handle_env_file
        prepare_react_runtime
        get_react_command
        """
        env = dict(os.environ, MDS_GCS_ENV_FILE=system_env.name)
        env.pop("MDS_GCS_SYSTEM_CONFIG", None)
        result = subprocess.run(["bash", "-c", commands, "launcher-test", launcher, mode],
                                env=env, cwd=tmp_path, text=True, capture_output=True, check=True)
        assert f"--directory {build} --port 3333" in result.stdout
        assert not (app / ".env").exists()
        assert config.read_text() == f"{URL}=\n"

    env["MDS_GCS_ENV_FILE"] = "first boot.env"
    subprocess.run(
        ["bash", "-c", 'source "$1"; load_gcs_system_config && exit 1; '
         '[[ "$MDS_GCS_SYSTEM_CONFIG" == "$PWD/first boot.env" ]]', "first-boot", launcher],
        cwd=tmp_path, env=env, check=True,
    )
