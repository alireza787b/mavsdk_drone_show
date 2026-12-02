from src.settings.env_files import persist_env_updates, read_env_assignments


def test_env_files_read_simple_assignments(tmp_path):
    env_file = tmp_path / "local.env"
    env_file.write_text(
        "# comment\nMDS_MODE=real\nMDS_BRANCH='main'\nMDS_GCS_IP=\"10.0.0.5\"\n",
        encoding="utf-8",
    )

    assert read_env_assignments(env_file) == {
        "MDS_MODE": "real",
        "MDS_BRANCH": "main",
        "MDS_GCS_IP": "10.0.0.5",
    }


def test_env_files_persist_updates_preserves_comments_and_appends(tmp_path):
    env_file = tmp_path / "gcs.env"
    env_file.write_text(
        "# MDS GCS Configuration\nMDS_MODE=real\n\n# auth\nMDS_AUTH_ENABLED=false\n",
        encoding="utf-8",
    )

    result = persist_env_updates(
        env_file,
        {
            "MDS_MODE": "sitl",
            "MDS_AUTH_ENABLED": True,
            "MDS_API_AUTH_ENABLED": False,
        },
    )

    assert result.changed is True
    assert result.changed_keys == ("MDS_MODE", "MDS_AUTH_ENABLED", "MDS_API_AUTH_ENABLED")
    assert env_file.read_text(encoding="utf-8").splitlines() == [
        "# MDS GCS Configuration",
        "MDS_MODE=sitl",
        "",
        "# auth",
        "MDS_AUTH_ENABLED=true",
        "",
        "MDS_API_AUTH_ENABLED=false",
    ]


def test_env_files_new_files_are_owner_private(tmp_path):
    env_file = tmp_path / "gcs.env"

    result = persist_env_updates(env_file, {"MDS_MODE": "real"})

    assert result.changed is True
    assert env_file.stat().st_mode & 0o777 == 0o600


def test_env_files_persist_noop_does_not_rewrite(tmp_path):
    env_file = tmp_path / "gcs.env"
    env_file.write_text("MDS_MODE=real\n", encoding="utf-8")

    before = env_file.stat().st_mtime_ns
    result = persist_env_updates(env_file, {"MDS_MODE": "real"})
    after = env_file.stat().st_mtime_ns

    assert result.changed is False
    assert result.changed_keys == ()
    assert before == after


def test_env_writer_preserves_alias_owner_mode_duplicates_and_comments(tmp_path):
    import os
    import subprocess

    target = tmp_path / "station.env"
    target.write_bytes(b'FLAG=old\r\nexport FLAG="active" # station flag\r\nPATH_FIELD="/a \\$dir"\r\nOTHER=stable')
    target.chmod(0o640)
    before = target.stat()
    alias = tmp_path / "gcs.env"
    alias.symlink_to(target)
    assert not persist_env_updates(alias, {"FLAG": "active", "PATH_FIELD": "/a $dir"}).changed
    value = 'a literal $HOME, spaces, and a single quote: \''
    assert persist_env_updates(alias, {"FLAG": value}).changed_keys == ("FLAG",)
    assert alias.is_symlink()
    assert alias.stat().st_mode == before.st_mode
    assert (alias.stat().st_uid, alias.stat().st_gid) == (before.st_uid, before.st_gid)
    assert target.read_bytes().startswith(b"FLAG=old\r\nexport FLAG=")
    assert target.read_bytes().endswith(b' # station flag\r\nPATH_FIELD="/a \\$dir"\r\nOTHER=stable')
    assert read_env_assignments(target)["FLAG"] == value
    readback = subprocess.check_output(["bash", "-c", '. "$1"; printf "%s" "$FLAG"', "test", alias],
                                       env={"HOME": os.fspath(tmp_path)})
    assert readback.decode() == value


def test_env_writer_preserves_unrelated_overlapping_partial_writes(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    target = tmp_path / "station.env"
    target.write_text("# existing\n")
    alias = tmp_path / "gcs.env"
    alias.symlink_to(target)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda i: persist_env_updates(alias if i % 2 else target, {f"KEY_{i}": i}), range(40)))
    assert read_env_assignments(target) == {f"KEY_{i}": str(i) for i in range(40)}


def test_env_writer_fails_without_replacing_protected_or_unsupported_inputs(tmp_path, monkeypatch):
    import os
    import pytest

    target = tmp_path / "station.env"
    broken = tmp_path / "broken.env"
    broken.symlink_to(target)
    with pytest.raises(OSError, match="missing"):
        persist_env_updates(broken, {"KEY": "safe"})
    assert broken.is_symlink() and not target.exists()
    original = b'OTHER="two\nKEY=initial\nlines"\n'
    target.write_bytes(original)
    with pytest.raises(ValueError, match="multiline"):
        persist_env_updates(target, {"KEY": "updated"})
    assert target.read_bytes() == original
    target.write_bytes(b"OTHER=preserved\n")
    with pytest.raises(ValueError, match="single-line"):
        persist_env_updates(target, {"KEY": "two\nlines"})

    def denied(*args):
        raise PermissionError("cannot retain ownership")
    monkeypatch.setattr(os, "fchown", denied)
    with pytest.raises(PermissionError):
        persist_env_updates(target, {"KEY": "safe"})
    assert target.read_bytes() == b"OTHER=preserved\n"
    assert set(tmp_path.iterdir()) == {broken, target}


def test_env_writer_detects_external_edit_while_staging(tmp_path, monkeypatch):
    import os
    import pytest
    from src.settings.env_files import EnvFileBindingError

    env_file = tmp_path / "gcs.env"
    env_file.write_text("OTHER=original\n")
    monkeypatch.setattr(os, "fsync", lambda fd: env_file.write_text("OTHER=manual-edit\n"))
    with pytest.raises(EnvFileBindingError):
        persist_env_updates(env_file, {"KEY": "reviewed"})
    assert env_file.read_text() == "OTHER=manual-edit\n"
