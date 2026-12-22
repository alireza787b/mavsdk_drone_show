"""Root provisioning keeps the native atomic settings writer usable."""
import os
import subprocess
from pathlib import Path

import pytest

from src.settings import node_env_install as provision
from src.settings.env_files import persist_env_updates


@pytest.fixture
def installation(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    public = tmp_path / 'etc'
    public.mkdir()
    source = public / 'local.env'
    source.write_text('# Keep this comment\nMDS_HW_ID=3\nVALUE=old\n')
    original = provision._runtime_writable
    # The field /etc directory is root-owned. Keep the fixture unprivileged.
    monkeypatch.setattr(provision, '_runtime_writable',
                        lambda target, uid: target.parent != public and original(target, uid))
    return source, home


def prepare(source, home):
    return provision.prepare_node_env(source, home, uid=os.getuid(), gid=os.getgid())


def test_provisioned_settings_survive_native_atomic_save_and_bootstrap_repair(installation):
    source, home = installation
    original = source.read_bytes()
    target = prepare(source, home)
    assert source.is_symlink() and source.resolve() == target
    assert target.read_bytes() == original
    assert target.stat().st_mode & 0o777 == 0o600
    assert target.parent.stat().st_mode & 0o777 == 0o700
    assert persist_env_updates(source, {'VALUE': 'new'}).changed
    assert source.is_symlink() and 'VALUE=new' in target.read_text()
    assert prepare(source, home) == target
    script = Path(__file__).resolve().parents[1] / 'tools/mds_init_lib/identity.sh'
    result = subprocess.run(['bash', '-ec', '''
        source "$1"
        MDS_LOCAL_ENV="$2"
        update_local_env_value VALUE repaired
        remove_local_env_value MDS_HW_ID
        persist_bootstrap_env '' '' MDS_HW_ID=3
    ''', 'fixture', str(script), str(source)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert source.is_symlink()
    assert 'VALUE=repaired' in target.read_text() and 'MDS_HW_ID=3' in target.read_text()
    assert target.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('conflict', ['file', 'symlink'])
def test_existing_different_runtime_target_is_never_overwritten(installation, conflict):
    source, home = installation
    directory = home / '.config/mds'
    directory.mkdir(parents=True, mode=0o700)
    directory.parent.chmod(0o755)
    target = directory / 'local.env'
    if conflict == 'file':
        target.write_text('VALUE=other\n')
    else:
        other = home / 'unrelated'
        other.write_text('VALUE=other\n')
        target.symlink_to(other)
    with pytest.raises(ValueError, match='different contents'):
        prepare(source, home)
    assert not source.is_symlink() and 'VALUE=old' in source.read_text()
    assert target.read_text() == 'VALUE=other\n'


def test_interrupted_copy_can_finish_without_discarding_content(installation):
    source, home = installation
    directory = home / '.config/mds'
    directory.mkdir(parents=True, mode=0o700)
    directory.parent.chmod(0o755)
    target = directory / 'local.env'
    target.write_bytes(source.read_bytes())
    target.chmod(0o600)
    assert prepare(source, home) == target
    assert source.resolve() == target


def test_untrusted_runtime_directory_keeps_original_binding(installation):
    source, home = installation
    (home / '.config').mkdir(mode=0o777)
    (home / '.config').chmod(0o777)
    with pytest.raises(ValueError, match='private'):
        prepare(source, home)
    assert not source.is_symlink() and 'VALUE=old' in source.read_text()
