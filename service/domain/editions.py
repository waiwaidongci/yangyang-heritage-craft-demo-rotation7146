"""Prepare an immutable candidate edition and compare-and-swap its active head."""
import json
import re
from ..codec import encode, payload_hash
from ..errors import ServiceError

NAME = re.compile(r'[a-z0-9][a-z0-9._-]{0,63}\Z')


def identifier(value, label):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError(f'{label} must be a lowercase identifier of at most 64 characters')
    return value


def integer(value, label, minimum=0, maximum=2**31 - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f'{label} must be an integer between {minimum} and {maximum}')
    return value


def switch(value, label):
    if type(value) is not bool:
        raise ValueError(f'{label} must be boolean')
    return value


def identifiers(values, label):
    if not isinstance(values, list) or not 1 <= len(values) <= 30:
        raise ValueError(f'{label} must contain 1–30 identifiers')
    clean = [identifier(value, label) for value in values]
    if len(clean) != len(set(clean)):
        raise ValueError(f'{label} requires unique identifiers')
    return clean


def configure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS edition(
        number INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, token TEXT NOT NULL, body TEXT NOT NULL
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS transition(
        epoch INTEGER PRIMARY KEY, edition INTEGER NOT NULL REFERENCES edition(number),
        prior INTEGER REFERENCES transition(epoch), event_time INTEGER NOT NULL, operation TEXT NOT NULL
    )''')


def get(db, number):
    row = db.execute('SELECT * FROM edition WHERE number=?', (number,)).fetchone()
    if row is None:
        raise ServiceError(404, 'unknown_edition', 'Stage the edition before use')
    data = json.loads(row['body'])
    return {**data, 'edition': row['number'], 'name': row['name'], 'token': row['token']}


def stage(db, data, policy):
    name = identifier(data['name'], 'name')
    baseline = identifier(data['baseline'], 'baseline')
    options = data['entries']
    if not isinstance(options, list) or not 2 <= len(options) <= 40:
        raise ValueError('entries must have 2–40 candidate objects')
    accepted, rejected = {}, []
    for position, item in enumerate(options, 1):
        try:
            if not isinstance(item, dict):
                raise ValueError('Candidate must be an object')
            item = policy.option(item)
            key = item['key']
            if key in accepted:
                raise ValueError('Duplicate candidate')
            accepted[key] = item
        except (ValueError, TypeError, KeyError) as exc:
            rejected.append({'row': position, 'reason': str(exc)})
    if baseline not in accepted or len(accepted) < 2:
        raise ValueError('A valid baseline and one additional candidate are required')
    payload = {'baseline': baseline, 'entries': dict(sorted(accepted.items())), 'quarantine': rejected,
               'ttl': integer(data.get('ttl', 90), 'ttl', 1, 86400), 'settings': policy.settings(data)}
    fingerprint = payload_hash({'published': payload, 'source': options})
    existing = db.execute('SELECT * FROM edition WHERE name=?', (name,)).fetchone()
    if existing is not None and existing['token'] != fingerprint:
        raise ServiceError(409, 'edition_changed', 'Stage revised content under a new edition name')
    if existing is None:
        cursor = db.execute('INSERT INTO edition(name,token,body) VALUES(?,?,?)', (name, fingerprint, encode(payload)))
        number = cursor.lastrowid
    else:
        number = existing['number']
    return {'edition': number, 'accepted': len(accepted), 'quarantine': rejected, 'token': fingerprint}


def active(db, *, required=True):
    row = db.execute('SELECT * FROM transition ORDER BY epoch DESC LIMIT 1').fetchone()
    if row is None and required:
        raise ServiceError(409, 'no_active_edition', 'There is no active edition')
    if row is None:
        return {'epoch': 0, 'event_time': 0, 'edition': None}
    return {**get(db, row['edition']), 'epoch': row['epoch'], 'event_time': row['event_time']}


def move(db, data, gate=None, restore=False):
    version = integer(data['edition'], 'edition', 1)
    expected = integer(data['epoch'], 'epoch')
    at = integer(data['at'], 'at')
    current = active(db, required=False)
    candidate = get(db, version)
    if expected != current['epoch'] or at < current['event_time']:
        raise ServiceError(409, 'stale_transition', 'Refresh the active publication and event time')
    if version == current['edition']:
        return {'edition': version, 'epoch': expected, 'changed': False}
    if restore:
        if db.execute('SELECT 1 FROM transition WHERE edition=? LIMIT 1', (version,)).fetchone() is None:
            raise ServiceError(409, 'unpublished_restore', 'Only a previously active edition can be restored')
    elif expected:
        if version <= current['edition']:
            raise ServiceError(409, 'edition_order', 'Restore explicitly to revisit an older edition')
        if gate:
            gate(db, candidate, current, at)
    db.execute('INSERT INTO transition VALUES(?,?,?,?,?)', (expected + 1, version, expected or None, at,
               'restore' if restore else 'publish'))
    return {'edition': version, 'epoch': expected + 1, 'changed': True}


def history(db, data):
    limit = integer(data.get('limit', 20), 'limit', 1, 100)
    observations = db.execute('''SELECT t.*, e.name FROM transition t JOIN edition e ON t.edition=e.number
        ORDER BY epoch DESC LIMIT ?''', (limit,))
    return {'history': [dict(row) for row in observations]}


def changes(db, data):
    left = get(db, integer(data['before'], 'before', 1))
    right = get(db, integer(data['after'], 'after', 1))
    old, new = left['entries'], right['entries']
    return {'added': sorted(new.keys() - old.keys()), 'removed': sorted(old.keys() - new.keys()),
            'updated': sorted(key for key in old.keys() & new.keys() if old[key] != new[key]),
            'baseline_changed': left['baseline'] != right['baseline'],
            'settings_changed': left['settings'] != right['settings']}


def by_time(db, data):
    at = integer(data['at'], 'at')
    row = db.execute('''SELECT t.epoch,t.edition,t.event_time,t.operation,e.name,e.token
        FROM transition t JOIN edition e ON e.number=t.edition
        WHERE t.event_time<=? ORDER BY t.epoch DESC LIMIT 1''', (at,)).fetchone()
    if row is None:
        return {'active_at': at, 'transition': None}
    return {'active_at': at, 'transition': dict(row)}


def quarantine(db, data):
    active = get(db, integer(data['edition'], 'edition', 1))
    return {'edition': active['edition'], 'name': active['name'], 'quarantine': active['quarantine']}
