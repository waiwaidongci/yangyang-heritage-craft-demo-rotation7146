"""Keep an ordered live feed with quarantined payloads and source binding epochs."""
from itertools import groupby
import json
from ..codec import encode, payload_hash
from ..errors import ServiceError
from .editions import identifier, integer, switch


def configure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS source_binding(
        scope TEXT NOT NULL, item TEXT NOT NULL, generation INTEGER NOT NULL,
        as_of INTEGER NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
        PRIMARY KEY(scope,item,generation)
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS live_frame(
        scope TEXT NOT NULL, item TEXT NOT NULL, generation INTEGER NOT NULL,
        sequence INTEGER NOT NULL, at INTEGER NOT NULL, schema INTEGER NOT NULL,
        status TEXT NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL,
        PRIMARY KEY(scope,item,generation,sequence),
        FOREIGN KEY(scope,item,generation) REFERENCES source_binding(scope,item,generation)
    )''')


def head(db, scope, item, at=None):
    sql = 'SELECT * FROM source_binding WHERE scope=? AND item=?'
    args = (scope, item)
    if at is not None:
        sql += ' AND as_of<=?'
        args += (at,)
    return db.execute(sql + ' ORDER BY generation DESC LIMIT 1', args).fetchone()


def binding(db, data):
    scope = identifier(data['scope'], 'scope')
    item = identifier(data['key'], 'key')
    expected = integer(data['expected_generation'], 'expected_generation')
    at = integer(data['at'], 'at')
    enabled = switch(data.get('enabled', True), 'enabled')
    current = head(db, scope, item)
    generation = current['generation'] if current else 0
    if generation != expected or (current and at < current['as_of']):
        raise ServiceError(409, 'stale_binding', 'Refresh the current source generation')
    db.execute('INSERT INTO source_binding VALUES (?,?,?,?,?)', (scope, item, generation + 1, at, enabled))
    return {'scope': scope, 'key': item, 'generation': generation + 1, 'enabled': enabled}


def ingest(db, data, policy):
    scope = identifier(data['scope'], 'scope')
    key = identifier(data['key'], 'key')
    generation = integer(data['generation'], 'generation', 1)
    sequence = integer(data['sequence'], 'sequence', 1)
    at = integer(data['at'], 'at')
    schema = integer(data['schema'], 'schema', 1, 99)
    raw = data['payload']
    if not isinstance(raw, dict):
        raise ValueError('payload must be an object')
    digest = payload_hash({'at': at, 'schema': schema, 'payload': raw})
    known = db.execute('SELECT status,digest,body FROM live_frame WHERE scope=? AND item=? AND generation=? '
                       'AND sequence=?', (scope, key, generation, sequence)).fetchone()
    if known is not None:
        if known['digest'] != digest:
            raise ServiceError(409, 'reused_frame', 'A frame identifier cannot change payload')
        return {'recorded': known['status'], 'sequence': sequence, 'reused': True}
    current = head(db, scope, key)
    if not current or current['generation'] != generation or not current['enabled'] or at < current['as_of']:
        raise ServiceError(409, 'inactive_binding', 'Frame does not match the current enabled binding')
    prior = db.execute('SELECT at,sequence FROM live_frame WHERE scope=? AND item=? AND generation=? '
                       'ORDER BY sequence DESC LIMIT 1', (scope, key, generation)).fetchone()
    if prior and (prior['sequence'] >= sequence or prior['at'] > at):
        raise ServiceError(409, 'out_of_order', 'The frame would rewind a live binding')
    try:
        values, status = policy.observation(schema, raw), 'usable'
    except (ValueError, TypeError, KeyError) as exc:
        values, status = {'error': str(exc)}, 'quarantined'
    db.execute('INSERT INTO live_frame VALUES(?,?,?,?,?,?,?,?,?)',
               (scope, key, generation, sequence, at, schema, status, encode(values), digest))
    return {'recorded': status, 'sequence': sequence, 'reused': False}


def view(db, scope, key, at, ttl):
    current = head(db, scope, key, at)
    if current is None:
        return {'state': 'unbound', 'generation': None, 'values': {}}
    generation = current['generation']
    state = 'missing' if current['enabled'] else 'disabled'
    result = {'state': state, 'generation': generation, 'values': {}}
    if state == 'disabled':
        return result
    rows = db.execute('''SELECT * FROM live_frame WHERE scope=? AND item=? AND generation=? AND at<=?
        ORDER BY sequence DESC''', (scope, key, generation, at))
    newest = rows.fetchone()
    if newest is None:
        return result
    result.update(sequence=newest['sequence'], schema=newest['schema'], observed_at=newest['at'])
    if newest['status'] == 'quarantined':
        return {**result, 'state': 'invalid'}
    if at - newest['at'] > ttl:
        return {**result, 'state': 'stale'}
    return {**result, 'state': 'fresh', 'values': json.loads(newest['body'])}


def report(db, data):
    scope, key = identifier(data['scope'], 'scope'), identifier(data['key'], 'key')
    limit = integer(data.get('limit', 15), 'limit', 1, 100)
    rows = db.execute('''SELECT f.generation,f.sequence,f.at,f.schema,f.status
        FROM live_frame f WHERE f.scope=? AND f.item=? ORDER BY generation DESC, sequence DESC LIMIT ?''',
        (scope, key, limit))
    grouped = [{'generation': generation, 'frames': [dict(row) for row in group]}
               for generation, group in groupby(rows, key=lambda row: row['generation'])]
    return {'scope': scope, 'key': key, 'generations': grouped}


def watermark(db, scope):
    records = db.execute('''SELECT b.item, b.generation, b.as_of, b.enabled, max(l.sequence) AS sequence
        FROM source_binding b LEFT JOIN live_frame l USING(scope,item,generation)
        WHERE b.scope=? GROUP BY b.item,b.generation,b.as_of,b.enabled ORDER BY b.item,b.generation''', (scope,))
    return payload_hash([dict(row) for row in records])


def readiness(db, data, active):
    scope = identifier(data['scope'], 'scope')
    at = integer(data['at'], 'at')
    states = {}
    for key in sorted(active['entries']):
        record = view(db, scope, key, at, active['ttl'])
        states.setdefault(record['state'], []).append(key)
    orphans = db.execute('SELECT DISTINCT item FROM source_binding WHERE scope=? AND as_of<=? ORDER BY item', (scope, at))
    return {'scope': scope, 'epoch': active['epoch'], 'edition': active['edition'], 'at': at,
            'states': states, 'unlisted': [row['item'] for row in orphans if row['item'] not in active['entries']]}


def frame(db, data):
    scope, key = identifier(data['scope'], 'scope'), identifier(data['key'], 'key')
    generation = integer(data['generation'], 'generation', 1)
    seq = integer(data['sequence'], 'sequence', 1)
    row = db.execute('''SELECT sequence,schema,at,status,body FROM live_frame
        WHERE scope=? AND item=? AND generation=? AND sequence=?''', (scope, key, generation, seq)).fetchone()
    if row is None:
        raise ServiceError(404, 'frame_missing', 'The specified frame was not received')
    return {'generation': generation, 'frame': {**dict(row), 'body': json.loads(row['body'])}}
