"""Shipped references follow verified source receipts, independently of explicit project data."""
import json
import subprocess

from running_software import capture_running_software
from station_software_update import StationSoftwareUpdates
from src.settings.defaults_history import upgrade_review
from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, load_env_registry, reset_env_registry_cache


def test_verified_install_update_rollback_and_unverified_starts(tmp_path, monkeypatch):
    monkeypatch.delenv('MDS_GCS_RUNTIME_DIR', raising=False)
    code = tmp_path / 'software'
    code.mkdir()
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=code, text=True, stderr=subprocess.PIPE).strip()
    git('init','--initial-branch=main')
    git('config','user.name','Local fixture')
    git('config','user.email','fixture@localhost')
    git('remote','add','origin','https://example.test/fixture/mds.git')
    path = code / 'resources/config/mds_env_registry.json'
    path.parent.mkdir(parents=True)
    (code/'VERSION').write_text('6.0\n')
    raw = json.loads(DEFAULT_ENV_REGISTRY_PATH.read_text())
    key = 'MDS_GCS_FLEET_RPC_CONCURRENCY'
    fields = {e['name']:e for e in raw['entries']}
    old = fields[key]['default']
    path.write_text(json.dumps(raw)); git('add','.'); git('commit','-m','Initial registry')
    a = git('rev-parse','HEAD'); git('update-ref','refs/remotes/origin/main',a); git('branch','--set-upstream-to=origin/main')
    store = StationSoftwareUpdates(tmp_path/'state',code)
    def started():
        reset_env_registry_cache()
        running = capture_running_software(code)
        store.observe_startup(running); store.record_verified_defaults(running)
        return running
    first = started()
    left, right = store.defaults_references()
    assert left is None and right['source_commit'] == a
    assert all(not e.secret or e.name not in right['fields'] for e in load_env_registry(path).entries.values())
    fields[key]['default'] = int(old) + 1
    control = {**fields[key], 'name':'MDS_SYNTHETIC_GCS_REVIEW'}
    raw['entries'].append(control)
    retired = next(k for k in fields if k != key and fields[k]['scope'] == 'gcs' and fields[k].get('project_portable'))
    fields[retired].update(deprecated=True, editable=False, project_portable=False, replacement=control['name'])
    path.write_text(json.dumps(raw)); git('add','.'); git('commit','-m','Updated registry'); b=git('rev-parse','HEAD')
    store.begin(first,b); second = started()
    review = upgrade_review(store.defaults_references(),'gcs',{key:str(old)},registry=load_env_registry(path))
    by_key = {r['name']:r for r in review['rows']}
    assert by_key[key]['change'] == 'Changed default' and by_key[key]['before'] == old
    assert by_key[key]['override_present'] and by_key[key]['override'] == str(old)
    assert by_key[control['name']]['change'] == 'Added'
    assert by_key[retired]['change'] == 'Renamed' and by_key[retired]['replacement'] == control['name']
    assert review['current']['source_commit'] == b and review['previous']['source_commit'] == a
    started(); assert store.defaults_references()[0]['source_commit'] == a
    path.write_text('{}'); assert started().tracked_changes
    assert store.defaults_references()[1]['source_commit'] == b
    git('restore','--',str(path)); store.begin(second,a); git('reset','--hard',a); started()
    assert [r['source_commit'] for r in store.defaults_references()] == [b,a]
    started(); assert [r['source_commit'] for r in store.defaults_references()] == [b,a]
