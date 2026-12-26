"""Bounded, metadata-only view of the existing enrollment journal."""
import json


_ACTIONS = {'accepted', 'recovered', 'replaced', 'rejected', 'ignored', 'superseded', 'first_seen'}
_MAX_BYTES = 1024 * 1024
_MAX_ACTOR_LENGTH = 256


def read_enrollment_history(path, candidates, *, runtime_mode=None, limit=50):
    with path.open('rb') as stream:
        size = stream.seek(0, 2)
        start = max(0, size - _MAX_BYTES)
        stream.seek(start)
        if start:
            stream.readline()  # A tail may begin inside an older record.
        lines = stream.read(_MAX_BYTES).splitlines()
    events = []
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue  # Interrupted appends stay in the journal, never presented as a decision.
        if not isinstance(row, dict):
            continue
        event_type = row.get('event_type')
        if not isinstance(event_type, str):
            continue
        action = event_type.removeprefix('candidate.')
        if action not in _ACTIONS:
            continue
        candidate_id, timestamp = row.get('candidate_id'), row.get('timestamp')
        if (not isinstance(candidate_id, str) or not candidate_id.strip()
                or type(timestamp) is not int or timestamp <= 0):
            continue
        actor = row.get('actor')
        if actor is None:
            actor = row.get('reviewed_by')
        if actor is not None:
            if not isinstance(actor, str) or not actor.strip() or len(actor) > _MAX_ACTOR_LENGTH:
                continue
            actor = actor.strip()
        payload = row.get('payload') if isinstance(row.get('payload'), dict) else {}
        candidate = candidates.get(candidate_id, {})
        mode = payload.get('runtime_mode', candidate.get('runtime_mode'))
        if mode is not None and not isinstance(mode, str):
            continue
        if runtime_mode is not None and mode != runtime_mode:
            continue
        hw_id = payload.get('hw_id', candidate.get('hw_id'))
        if hw_id is not None:
            if type(hw_id) not in (str, int):
                continue
            hw_id = str(hw_id)
        events.append({'timestamp': timestamp, 'action': action,
                       'candidate_id': candidate_id, 'hw_id': hw_id, 'actor': actor})
        if len(events) >= limit:
            break
    return {'events': events, 'limited': bool(start or len(events) >= limit)}
