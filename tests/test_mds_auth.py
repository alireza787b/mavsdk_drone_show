import json
import os
import subprocess
import sys
from pathlib import Path
from http.cookies import SimpleCookie

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

from api_routes.auth import create_auth_router
from auth_runtime import MDSAuthMiddleware
from src.gcs_api_routes import GCS_SOFTWARE_APPROVAL_ROUTE
from src.security.auth import AuthService, AuthSettings, hash_password, verify_password

REPO_ROOT = Path(__file__).resolve().parents[1]


def _set_auth_env(monkeypatch, tmp_path, *, dashboard=True, api=False):
    auth_dir = tmp_path / "auth"
    monkeypatch.setenv("MDS_AUTH_ENABLED", "true" if dashboard else "false")
    monkeypatch.setenv("MDS_API_AUTH_ENABLED", "true" if api else "false")
    monkeypatch.setenv("MDS_AUTH_USERS_FILE", str(auth_dir / "users.json"))
    monkeypatch.setenv("MDS_API_TOKENS_FILE", str(auth_dir / "api_tokens.json"))
    monkeypatch.setenv("MDS_AUTH_SESSION_SECRET_FILE", str(auth_dir / "session_secret"))
    monkeypatch.setenv("MDS_AUTH_CSRF_SECRET_FILE", str(auth_dir / "csrf_secret"))
    monkeypatch.setenv("MDS_AUTH_SECURE_COOKIES", "false")
    monkeypatch.setenv("MDS_AUTH_SESSION_TTL_HOURS", "12")


def _make_app():
    app = FastAPI()
    app.add_middleware(MDSAuthMiddleware)
    app.include_router(create_auth_router(None))

    @app.get(GCS_SOFTWARE_APPROVAL_ROUTE)
    async def software_approval():
        return {"ok": True}

    @app.get("/api/protected")
    async def protected_get():
        return {"ok": True}

    @app.post("/api/protected")
    async def protected_post():
        return {"ok": True}

    @app.get("/api/v1/system/env/gcs")
    async def gcs_env_get():
        return {"ok": True}

    @app.put("/api/v1/system/env/gcs")
    async def gcs_env_put():
        return {"ok": True}

    @app.post("/api/v1/system/env/fleet/plan")
    async def fleet_env_plan_post():
        return {"ok": True}

    @app.patch("/api/v1/system/env/fleet/nodes/{hw_id}")
    async def fleet_env_review_patch(hw_id: str):
        return {"hw_id": hw_id}

    @app.get("/api/v1/simurgh/runtime-settings")
    async def simurgh_runtime_settings_get():
        return {"ok": True}

    @app.put("/api/v1/simurgh/runtime-settings")
    async def simurgh_runtime_settings_put():
        return {"ok": True}

    @app.get("/api/v1/simurgh/provider-credentials")
    async def simurgh_provider_credentials_get():
        return {"ok": True}

    @app.put("/api/v1/simurgh/provider-credentials")
    async def simurgh_provider_credentials_put():
        return {"ok": True}

    @app.post("/api/v1/fleet/heartbeats")
    async def heartbeat_post():
        return {"success": True}

    @app.post("/api/v1/fleet/node-boot-status")
    async def node_boot_status_post():
        return {"success": True}

    @app.get("/api/v1/origin/bootstrap")
    async def origin_bootstrap_get():
        return {"lat": 0.0, "lon": 0.0, "alt": 0.0}

    @app.post("/api/sar/mission/{mission_id}/progress")
    async def quickscout_progress_post(mission_id: str):
        return {"success": True, "mission_id": mission_id}

    return app


def test_password_hash_round_trip():
    stored = hash_password("correct horse battery staple")

    assert stored != "correct horse battery staple"
    assert verify_password("correct horse battery staple", stored)
    assert not verify_password("wrong", stored)


def test_auth_store_user_and_token_lifecycle(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=True, api=True)
    service = AuthService(AuthSettings.from_env())

    user = service.store.upsert_user("Admin", password="test-password", role="admin")
    assert user["username"] == "admin"
    assert user["role"] == "admin"
    assert service.store.authenticate_user("admin", "test-password")["role"] == "admin"
    assert service.store.authenticate_user("admin", "wrong") is None

    created = service.store.create_token("debug", scopes=["operator"], ttl_seconds=3600, created_by="admin")
    plaintext = created["token"]
    assert plaintext.startswith("mds_")

    verified = service.store.verify_token(plaintext, source_ip="127.0.0.1")
    assert verified["name"] == "debug"
    assert "token" not in service.store.list_tokens()[0]

    service.store.revoke_token(created["id"])
    assert service.store.verify_token(plaintext) is None


def test_auth_admin_status_redacts_password_hashes(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=True, api=False)
    service = AuthService(AuthSettings.from_env())
    service.store.upsert_user("admin", password="test-password", role="admin")

    env = os.environ.copy()
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "tools" / "mds_auth_admin.py"), "status"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    payload = json.loads(result.stdout)

    assert payload["users"][0]["username"] == "admin"
    assert "password_hash" not in payload["users"][0]


def test_auth_admin_prepare_storage_preserves_configured_paths(tmp_path):
    import shlex

    store = tmp_path / "private $ auth"
    store.mkdir(mode=0o700)
    users = store / "users.json"
    users.write_text('{"users": []}\n', encoding="utf-8")
    users.chmod(0o600)
    config = tmp_path / "gcs.env"
    config.write_text("\n".join(
        f"{key}={shlex.quote(str(store / name))}"
        for key, name in [("MDS_AUTH_USERS_FILE", "users.json"),
                          ("MDS_API_TOKENS_FILE", "tokens.json"),
                          ("MDS_AUTH_SESSION_SECRET_FILE", "session"),
                          ("MDS_AUTH_CSRF_SECRET_FILE", "csrf")]
    ) + "\n", encoding="utf-8")
    env = {"PATH": os.environ["PATH"], "MDS_GCS_SYSTEM_CONFIG": str(config)}
    command = [sys.executable, str(REPO_ROOT / "tools" / "mds_auth_admin.py"), "prepare-storage"]
    subprocess.run(command, env=env, check=True, capture_output=True)
    assert list(store.iterdir()) == [users]
    assert users.read_text() == '{"users": []}\n'
    assert users.stat().st_mode & 0o777 == 0o600
    if os.geteuid() != 0:
        users.chmod(0o000)
        failed = subprocess.run(command, env=env, capture_output=True, text=True)
        assert failed.returncode != 0
        assert "Auth storage is inaccessible" in failed.stderr
        users.chmod(0o600)
        assert users.read_text() == '{"users": []}\n'
    (store / "csrf").mkdir()
    failed = subprocess.run(command, env=env, capture_output=True, text=True)
    assert failed.returncode != 0
    assert "Auth storage is inaccessible" in failed.stderr


def test_auth_admin_manual_root_command_drops_to_installed_account(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from tools import mds_auth_admin as admin

    monkeypatch.setattr(admin.os, "environ", os.environ.copy())
    store = tmp_path / "private $ auth"
    config = tmp_path / "gcs.env"
    password_file = tmp_path / "root-password"
    password_file.write_text("manual-test-password\n", encoding="utf-8")
    password_file.chmod(0o600)
    settings = {
        "MDS_GCS_RUNTIME_USER": "service-user",
        "MDS_AUTH_ENABLED": "false",
        "MDS_AUTH_USERS_FILE": str(store / "users.json"),
        "MDS_API_TOKENS_FILE": str(store / "tokens.json"),
        "MDS_AUTH_SESSION_SECRET_FILE": str(store / "session"),
        "MDS_AUTH_CSRF_SECRET_FILE": str(store / "csrf"),
    }
    config.write_text("".join(f"{key}='{value}'\n" for key, value in settings.items()), encoding="utf-8")
    for key in settings:
        monkeypatch.delenv(key, raising=False)
    for key in ("HOME", "USER", "LOGNAME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(config))
    account = SimpleNamespace(pw_uid=1234, pw_gid=2345, pw_name="service-user", pw_dir=str(tmp_path))
    events = []
    monkeypatch.setattr(admin.pwd, "getpwnam", lambda name: account)
    monkeypatch.setattr(admin.os, "geteuid", lambda: 1234 if ("uid", 1234) in events else 0)
    monkeypatch.setattr(admin.os, "initgroups", lambda user, gid: events.append((user, gid)))
    monkeypatch.setattr(admin.os, "setgid", lambda gid: events.append(("gid", gid)))
    monkeypatch.setattr(admin.os, "setuid", lambda uid: events.append(("uid", uid)))
    monkeypatch.setattr(admin.os, "umask", lambda mode: None)
    original_read = Path.read_text

    def read_text(path, *args, **kwargs):
        if path == password_file:
            assert admin.os.geteuid() == 0
            events.append("password-read")
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    assert admin.main(["enable-dashboard"]) == 0
    assert not events
    assert "MDS_AUTH_ENABLED=true" in config.read_text()
    assert admin.main(["add-user", "admin", "--role", "admin", "--password-file", str(password_file)]) == 0
    assert events == ["password-read", ("service-user", 2345), ("gid", 2345), ("uid", 1234)]
    users = json.loads((store / "users.json").read_text())["users"]
    assert verify_password("manual-test-password", users[0]["password_hash"])


def test_auth_admin_accepts_read_only_signing_keys_and_checks_atomic_parent(tmp_path):
    import pwd
    import shlex

    records = tmp_path / "records"
    signing = tmp_path / "external-keys"
    signing.mkdir()
    for name in ("session", "csrf"):
        key = signing / name
        key.write_text("externally supplied test key\n", encoding="utf-8")
        key.chmod(0o400)
    signing.chmod(0o500)
    config = tmp_path / "gcs.env"
    settings = {
        "MDS_GCS_RUNTIME_USER": pwd.getpwuid(os.getuid()).pw_name,
        "MDS_AUTH_USERS_FILE": str(records / "users.json"),
        "MDS_API_TOKENS_FILE": str(records / "tokens.json"),
        "MDS_AUTH_SESSION_SECRET_FILE": str(signing / "session"),
        "MDS_AUTH_CSRF_SECRET_FILE": str(signing / "csrf"),
    }
    config.write_text("".join(f"{key}={shlex.quote(value)}\n" for key, value in settings.items()), encoding="utf-8")
    env = {"PATH": os.environ["PATH"], "MDS_GCS_SYSTEM_CONFIG": str(config)}
    command = [sys.executable, str(REPO_ROOT / "tools" / "mds_auth_admin.py")]
    try:
        subprocess.run([*command, "status"], env=env, check=True, capture_output=True)
        assert not records.exists()
        subprocess.run([*command, "prepare-storage"], env=env, check=True, capture_output=True)
        users_file = records / "users.json"
        users_file.write_text('{"users": []}\n', encoding="utf-8")
        users_file.chmod(0o400)
        add = [*command, "add-user", "admin", "--password-stdin"]
        subprocess.run(add, env=env, check=True, capture_output=True, text=True, input="test-password\n")
        users = users_file.read_bytes()
        assert json.loads(users)["users"][0]["username"] == "admin"
        assert signing.stat().st_mode & 0o777 == 0o500
        assert (signing / "session").stat().st_mode & 0o777 == 0o400
        assert (signing / "session").read_text() == "externally supplied test key\n"
        if os.geteuid() != 0:
            records.chmod(0o500)
            subprocess.run([*command, "status"], env=env, check=True, capture_output=True)
            failed = subprocess.run(add, env=env, capture_output=True, text=True, input="new-password\n")
            assert failed.returncode != 0
            assert "Auth storage is inaccessible" in failed.stderr
            assert users_file.read_bytes() == users
    finally:
        signing.chmod(0o700)
        if records.exists():
            records.chmod(0o700)


def test_auth_disabled_keeps_existing_api_open(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=False, api=False)
    client = TestClient(_make_app())

    assert client.get("/api/protected").status_code == 200
    assert client.post("/api/protected").status_code == 200


def test_dashboard_auth_requires_login_and_csrf(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=True, api=False)
    service = AuthService(AuthSettings.from_env())
    service.store.upsert_user("admin", password="test-password", role="admin")
    client = TestClient(_make_app())

    assert client.get("/api/protected").status_code == 401

    login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password"})
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]

    assert client.get("/api/protected").status_code == 200
    assert client.post("/api/protected").status_code == 403
    assert client.post("/api/protected", headers={"X-MDS-CSRF-Token": csrf}).status_code == 200


def test_api_auth_only_allows_dashboard_session_login(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=False, api=True)
    service = AuthService(AuthSettings.from_env())
    service.store.upsert_user("admin", password="test-password", role="admin")
    client = TestClient(_make_app())

    assert client.get("/api/protected").status_code == 401

    login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password"})
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]

    assert client.get("/api/protected").status_code == 200
    assert client.post("/api/protected").status_code == 403
    assert client.post("/api/protected", headers={"X-MDS-CSRF-Token": csrf}).status_code == 200


def test_api_auth_only_reports_setup_required_without_users(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=False, api=True)
    client = TestClient(_make_app())

    status = client.get("/api/v1/auth/status")
    assert status.status_code == 200
    assert status.json()["setup_required"] is True

    login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password"})
    assert login.status_code == 503
    assert login.json()["detail"]["error"] == "setup_required"


@pytest.mark.parametrize(("raw", "hours"), [(None, 12), ("bad", 12), ("1", 1), ("7", 7), ("720", 720), ("0", 1), ("721", 720), ("008", 8)])
def test_sign_in_duration_compatibility(monkeypatch, tmp_path, raw, hours):
    _set_auth_env(monkeypatch, tmp_path)
    if raw is None:
        monkeypatch.delenv("MDS_AUTH_SESSION_TTL_HOURS")
    else:
        monkeypatch.setenv("MDS_AUTH_SESSION_TTL_HOURS", raw)
    assert AuthSettings.from_env().session_ttl_hours == hours
    assert TestClient(_make_app()).get("/api/v1/auth/status").json()["session_ttl_hours"] == hours


def test_shorter_sign_in_duration_applies_to_existing_session(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path)
    service = AuthService(AuthSettings.from_env())
    service.store.upsert_user("review", password="test-password", role="admin")
    now = 1_800_000_000
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda self: now)
    with TestClient(_make_app()) as client:
        login = client.post("/api/v1/auth/login", json={"username": "review", "password": "test-password"})
        assert login.status_code == 200
        cookies = SimpleCookie()
        for header in login.headers.get_list("set-cookie"):
            cookies.load(header)
        for name in ("mds_session", "mds_csrf"):
            assert cookies[name]["max-age"] == "43200"
        now += 2 * 3600
        assert client.get("/api/protected").status_code == 200
        monkeypatch.setenv("MDS_AUTH_SESSION_TTL_HOURS", "1")
        assert client.get("/api/protected").status_code == 401
        assert client.get("/api/v1/auth/status").json()["session_ttl_hours"] == 1
        login = client.post("/api/v1/auth/login", json={"username": "review", "password": "test-password"})
        assert login.status_code == 200
        cookies = SimpleCookie()
        for header in login.headers.get_list("set-cookie"):
            cookies.load(header)
        assert all(cookies[name]["max-age"] == "3600" for name in ("mds_session", "mds_csrf"))
        assert client.get("/api/protected").status_code == 200


def test_logout_remains_available_to_clear_stale_sessions(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=True, api=False)
    client = TestClient(_make_app())

    response = client.post("/api/v1/auth/logout")

    assert response.status_code == 200
    assert response.json()["authenticated"] is False


def test_logout_revokes_only_the_browser_session_and_survives_restart(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MDS_AUTH_CSRF_ENABLED", "false")
    service = AuthService()
    user = service.store.upsert_user("admin", password="test-password", role="admin")
    peer_session, _ = service.create_session(user)
    with TestClient(_make_app()) as client:
        login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password"})
        csrf = login.json()["csrf_token"]
        session = client.cookies["mds_session"]
        assert client.post("/api/v1/auth/logout").status_code == 403
        assert client.post("/api/v1/auth/logout", headers={
            "X-MDS-CSRF-Token": csrf, "Origin": "http://untrusted.example",
        }).status_code == 403
        assert client.get("/api/protected").status_code == 200
        assert client.post("/api/v1/auth/logout", headers={"X-MDS-CSRF-Token": csrf}).status_code == 200

    restarted = AuthService()
    assert restarted.verify_session(session) is None
    assert restarted.verify_session(peer_session)["account_id"] == user["account_id"]


def test_legacy_account_gets_stable_identity_and_state_changes_invalidate_old_sessions(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path)
    service = AuthService()
    service.settings.users_file.parent.mkdir(parents=True)
    service.settings.users_file.write_text(json.dumps({"version": 1, "users": [{
        "username": "operator", "role": "operator", "password_hash": hash_password("test-password"),
    }]}))
    legacy, _ = service.create_session({"username": "operator", "role": "operator"})
    assert service.verify_session(legacy)["account_id"] is None

    account = service.store.authenticate_user("operator", "test-password")
    current, _ = service.create_session(account)
    assert AuthService().verify_session(current)["account_id"] == account["account_id"]
    assert service.verify_session(legacy)["account_id"] is None

    service.store.set_user_state("operator", disabled=True)
    restored = AuthService().store.set_user_state("operator", disabled=False)
    assert restored["account_id"] == account["account_id"]
    assert service.verify_session(legacy) is None
    assert service.verify_session(current) is None
    restarted_session, _ = service.create_session(restored)
    assert service.verify_session(restarted_session)["account_id"] == account["account_id"]


def test_invalid_stored_account_identity_fails_closed(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path)
    service = AuthService()
    user = service.store.upsert_user("admin", password="test-password", role="admin")
    session, _ = service.create_session(user)
    path = service.settings.users_file
    data = json.loads(path.read_text())
    del data["users"][0]["session_version"]
    path.write_text(json.dumps(data))

    assert service.verify_session(session) is None
    assert service.store.authenticate_user("admin", "test-password") is None
    with pytest.raises(ValueError):
        service.store.upsert_user("admin", password="test-password", role="admin")
    assert json.loads(path.read_text()) == data


def test_logout_reports_unavailable_store_and_keeps_cookie_for_retry(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path)
    service = AuthService()
    service.store.upsert_user("admin", password="test-password", role="admin")
    client = TestClient(_make_app())
    login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password"})
    headers = {"X-MDS-CSRF-Token": login.json()["csrf_token"]}
    session = client.cookies["mds_session"]
    path = service.settings.users_file
    data = path.read_bytes()
    path.unlink()
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 503
    assert client.cookies["mds_session"] == session
    path.write_bytes(data)
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 200
    assert service.verify_session(session) is None


def test_viewer_role_is_read_only(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=True, api=False)
    service = AuthService(AuthSettings.from_env())
    service.store.upsert_user("viewer", password="test-password", role="viewer")
    client = TestClient(_make_app())
    login = client.post("/api/v1/auth/login", json={"username": "viewer", "password": "test-password"})
    csrf = login.json()["csrf_token"]

    assert client.get("/api/protected").status_code == 200
    response = client.post("/api/protected", headers={"X-MDS-CSRF-Token": csrf})
    assert response.status_code == 403
    assert response.json()["error"] == "permission_denied"


def test_runtime_env_mutation_requires_admin(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=True, api=False)
    service = AuthService(AuthSettings.from_env())
    service.store.upsert_user("operator", password="test-password", role="operator")
    service.store.upsert_user("admin", password="test-password", role="admin")
    client = TestClient(_make_app())

    operator_login = client.post("/api/v1/auth/login", json={"username": "operator", "password": "test-password"})
    operator_csrf = operator_login.json()["csrf_token"]

    assert client.get("/api/v1/system/env/gcs").status_code == 403
    assert client.put("/api/v1/system/env/gcs", headers={"X-MDS-CSRF-Token": operator_csrf}).status_code == 403
    assert client.post("/api/v1/system/env/fleet/plan", headers={"X-MDS-CSRF-Token": operator_csrf}).status_code == 403
    settings_url = "/api/v1/system/env/fleet/nodes/2"
    assert client.patch(settings_url, headers={"X-MDS-CSRF-Token": operator_csrf}).status_code == 403

    assert client.post("/api/v1/auth/logout", headers={"X-MDS-CSRF-Token": operator_csrf}).status_code == 200
    admin_login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password"})
    admin_csrf = admin_login.json()["csrf_token"]

    assert client.get("/api/v1/system/env/gcs").status_code == 200
    assert client.put("/api/v1/system/env/gcs", headers={"X-MDS-CSRF-Token": admin_csrf}).status_code == 200
    assert client.patch(settings_url).status_code == 403
    assert client.patch(settings_url, headers={"X-MDS-CSRF-Token": admin_csrf}).status_code == 200


def test_simurgh_runtime_and_provider_settings_require_admin(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=True, api=False)
    service = AuthService(AuthSettings.from_env())
    service.store.upsert_user("operator", password="test-password", role="operator")
    service.store.upsert_user("admin", password="test-password", role="admin")
    client = TestClient(_make_app())

    operator_login = client.post("/api/v1/auth/login", json={"username": "operator", "password": "test-password"})
    operator_csrf = operator_login.json()["csrf_token"]

    assert client.get("/api/v1/simurgh/runtime-settings").status_code == 403
    assert client.put("/api/v1/simurgh/runtime-settings", headers={"X-MDS-CSRF-Token": operator_csrf}).status_code == 403
    assert client.get("/api/v1/simurgh/provider-credentials").status_code == 403
    assert client.put("/api/v1/simurgh/provider-credentials", headers={"X-MDS-CSRF-Token": operator_csrf}).status_code == 403

    assert client.post("/api/v1/auth/logout", headers={"X-MDS-CSRF-Token": operator_csrf}).status_code == 200
    admin_login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password"})
    admin_csrf = admin_login.json()["csrf_token"]

    assert client.get("/api/v1/simurgh/runtime-settings").status_code == 200
    assert client.put("/api/v1/simurgh/runtime-settings", headers={"X-MDS-CSRF-Token": admin_csrf}).status_code == 200
    assert client.get("/api/v1/simurgh/provider-credentials").status_code == 200
    assert client.put("/api/v1/simurgh/provider-credentials", headers={"X-MDS-CSRF-Token": admin_csrf}).status_code == 200


def test_signed_in_user_can_change_own_password(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=True, api=False)
    service = AuthService(AuthSettings.from_env())
    service.store.upsert_user("viewer", password="old-password", role="viewer")
    client = TestClient(_make_app())
    login = client.post("/api/v1/auth/login", json={"username": "viewer", "password": "old-password"})
    csrf = login.json()["csrf_token"]
    previous_session = client.cookies["mds_session"]

    response = client.patch(
        "/api/v1/auth/me/password",
        json={"current_password": "old-password", "new_password": "new-password"},
        headers={"X-MDS-CSRF-Token": csrf},
    )

    assert response.status_code == 200
    assert client.cookies["mds_session"] != previous_session
    assert client.get("/api/protected").status_code == 200
    assert service.verify_session(previous_session) is None
    assert service.store.authenticate_user("viewer", "old-password") is None
    assert service.store.authenticate_user("viewer", "new-password")["username"] == "viewer"


def test_machine_endpoint_open_until_api_auth_enabled(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=True, api=False)
    client = TestClient(_make_app())

    assert client.post("/api/v1/fleet/heartbeats").status_code == 200
    assert client.post("/api/v1/fleet/node-boot-status").status_code == 200
    assert client.get("/api/v1/origin/bootstrap").status_code == 200
    assert client.get(GCS_SOFTWARE_APPROVAL_ROUTE).status_code == 200
    assert client.post("/api/sar/mission/mission-1/progress").status_code == 200


def test_machine_endpoint_requires_bearer_when_api_auth_enabled(monkeypatch, tmp_path):
    _set_auth_env(monkeypatch, tmp_path, dashboard=True, api=True)
    service = AuthService(AuthSettings.from_env())
    service.store.upsert_user("admin", password="test-password", role="admin")
    token = service.store.create_token("drone", scopes=["drone"], ttl_seconds=3600)["token"]
    client = TestClient(_make_app())

    assert client.post("/api/v1/fleet/heartbeats").status_code == 401
    assert client.post("/api/v1/fleet/node-boot-status").status_code == 401
    assert client.get("/api/v1/origin/bootstrap").status_code == 401
    assert client.get(GCS_SOFTWARE_APPROVAL_ROUTE).status_code == 401
    assert client.post("/api/sar/mission/mission-1/progress").status_code == 401
    response = client.post("/api/v1/fleet/heartbeats", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    response = client.post("/api/v1/fleet/node-boot-status", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    response = client.get("/api/v1/origin/bootstrap", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert client.get(GCS_SOFTWARE_APPROVAL_ROUTE, headers={"Authorization": f"Bearer {token}"}).status_code == 200
    response = client.post("/api/sar/mission/mission-1/progress", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
