"""Two shipped, nonsecret registry references for the managed station's upgrade review."""
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from src import __version__
from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, coerce_value, load_env_registry, registry_from_bytes

_MAX_BYTES = 1024 * 1024


@lru_cache(maxsize=8)
def verified_registry(code_root, commit, digest):
    """Resolve immutable local Git objects only. Imported metadata cannot authorize unknown values."""
    if not re.fullmatch(r'[0-9a-f]{40}', commit) or not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ValueError('Invalid registry reference')
    blob = f'{commit}:resources/config/mds_env_registry.json'
    def git(*args):
        return subprocess.check_output(['git', '--no-replace-objects', *args], cwd=code_root,
                                       env={**os.environ, 'GIT_NO_LAZY_FETCH': '1', 'GIT_OPTIONAL_LOCKS': '0'},
                                       timeout=4, stderr=subprocess.DEVNULL)
    try:
        if not 0 < int(git('cat-file', '-s', blob)) <= _MAX_BYTES:
            raise ValueError('Invalid historical registry size')
        raw = git('cat-file', 'blob', blob)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise ValueError('Historical shipped registry unavailable on this installation') from error
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('Historical registry digest mismatch')
    return registry_from_bytes(Path(code_root) / 'resources/config/mds_env_registry.json', raw)


def shipped_reference(commit, registry=None, software_version=__version__):
    registry = registry or load_env_registry(DEFAULT_ENV_REGISTRY_PATH)
    fields = {e.name: {'scope': e.scope, 'title': e.title, 'type': e.value_type,
                       'default': e.default, 'portable': e.project_portable, 'retired': e.deprecated, 'replacement': e.replacement}
              for e in registry.list_entries() if e.scope in {'gcs', 'node'} and not e.secret}
    return {'version': 1, 'software_version': software_version, 'source_commit': commit, 'registry_digest': registry.content_hash,
            'fields': fields}


def record_reference(db, reference):
    """Use the already-held installation update transaction."""
    payload = json.dumps(reference, ensure_ascii=True, separators=(',', ':'), sort_keys=True)
    if len(payload) > _MAX_BYTES:
        raise ValueError('Installation defaults reference is too large')
    db.execute('CREATE TABLE IF NOT EXISTS defaults_reference '
               '(slot INTEGER PRIMARY KEY CHECK(slot IN (1,2)), digest TEXT NOT NULL, payload TEXT NOT NULL)')
    current = db.execute('SELECT digest FROM defaults_reference WHERE slot=2').fetchone()
    if current and current[0] == reference['registry_digest']:
        return
    db.execute('DELETE FROM defaults_reference WHERE slot=1')
    db.execute('UPDATE defaults_reference SET slot=1 WHERE slot=2')
    db.execute('INSERT INTO defaults_reference VALUES (2, ?, ?)', (reference['registry_digest'], payload))


def read_references(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='defaults_reference'").fetchone():
        return None, None
    rows = db.execute('SELECT slot, digest, length(CAST(payload AS BLOB)), '
                      'substr(payload,1,?) FROM defaults_reference ORDER BY slot', (_MAX_BYTES,)).fetchall()
    refs = {}
    for slot, digest, size, payload in rows:
        if size > _MAX_BYTES:
            raise ValueError('Invalid installation defaults reference length')
        ref = json.loads(payload)
        if ref.get('version') != 1 or not isinstance(ref.get('fields'), dict) or ref.get('registry_digest') != digest:
            raise ValueError('Invalid installation defaults reference')
        refs[slot] = ref
    return refs.get(1), refs.get(2)


def upgrade_review(references, scope, overrides, *, registry=None):
    registry = registry or load_env_registry(DEFAULT_ENV_REGISTRY_PATH)
    previous, current = references
    if not current or current['registry_digest'] != registry.content_hash:
        return {'previous': None, 'current': None, 'rows': []}
    before = previous['fields'] if previous else {}
    after = current['fields']
    rows = []
    for name in sorted(set(before) | set(after) | set(overrides)):
        old, new = before.get(name), after.get(name)
        entry = registry.get(name)
        if (entry and entry.secret) or ((new or old) and (new or old)['scope'] != scope):
            continue
        if not (new or old):
            if re.fullmatch(r'[A-Z][A-Z0-9_]{0,127}', name):
                rows.append({'name': name, 'title': name, 'change': 'Unknown', 'before': None, 'after': None,
                             'override_present': True, 'override': None, 'replacement': None})
            continue
        state = 'Unchanged'
        if not previous:
            state = 'Before unavailable'
        elif new and new['retired'] and (not old or not old['retired'] or old['replacement'] != new['replacement']):
            state = 'Renamed' if new['replacement'] else 'Retired'
        elif not new:
            state = 'Unknown'
        elif not old:
            state = 'Added'
        elif old['type'] != new['type']:
            state = 'Incompatible'
        elif old['default'] != new['default']:
            state = 'Changed default'
        override = None
        if name in overrides:
            try:
                public = entry if entry and entry.project_portable else None
                if not public and old and old.get('portable'):
                    historical = verified_registry(DEFAULT_ENV_REGISTRY_PATH.parents[2], previous['source_commit'], previous['registry_digest'])
                    public = historical.get(name)
                if public and public.project_portable and not public.secret and public.scope == scope:
                    override = coerce_value(public, overrides[name], canonical_choices=True)
            except ValueError:
                pass  # The key remains visible while an unverified historical value stays withheld.
        rows.append({'name': name, 'title': (new or old)['title'], 'change': state,
                     'before': old['default'] if old else None, 'after': new['default'] if new else None,
                     'override_present': name in overrides,
                     'override': override,
                     'replacement': new['replacement'] if new and new['retired'] else None})
    rows.sort(key=lambda row: (row['change'] == 'Unchanged', row['name']))
    def identity(ref):
        return {key: ref[key] for key in ('software_version', 'source_commit', 'registry_digest')} if ref else None
    return {'previous': identity(previous), 'current': identity(current), 'rows': rows}


def portable_reference(references, scope):
    from src.project_data.settings_preset import PortableDefaultsReference
    _, current = references
    registry = load_env_registry(DEFAULT_ENV_REGISTRY_PATH)
    if not current or current['registry_digest'] != registry.content_hash:
        return None
    fields = {e.name: {'value_type': e.value_type, 'value': coerce_value(e, e.default, canonical_choices=True)}
              for e in registry.list_entries(scope=scope) if e.project_portable and not e.secret}
    return PortableDefaultsReference(version=1, fields=fields, **{key: current[key] for key in
                                     ('software_version', 'source_commit', 'registry_digest')}).model_dump()
