"""Issue reproducible online decisions, manage leases, and gate shadow promotion."""
from hashlib import blake2s
import json
from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import editions, events, live_sources


def configure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS dispatch_receipt(
        seq INTEGER PRIMARY KEY, receipt TEXT NOT NULL UNIQUE, scope TEXT NOT NULL,
        segment TEXT NOT NULL, epoch INTEGER NOT NULL REFERENCES transition(epoch),
        at INTEGER NOT NULL, item TEXT, request_hash TEXT NOT NULL, result TEXT NOT NULL
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS traffic_lease(
        subject TEXT NOT NULL, family TEXT NOT NULL, scope TEXT NOT NULL,
        started INTEGER NOT NULL, expiry INTEGER NOT NULL,
        PRIMARY KEY(subject,family,started)
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS shadow_observation(
        receipt TEXT PRIMARY KEY, scope TEXT NOT NULL, edition INTEGER NOT NULL REFERENCES edition(number),
        epoch INTEGER NOT NULL REFERENCES transition(epoch), captured INTEGER NOT NULL,
        source_hash TEXT NOT NULL, comparison TEXT NOT NULL
    )''')


def evaluate(db, request, active, policy):
    candidate_status = {}
    for key in active['entries']:
        candidate_status[key] = live_sources.view(db, request['scope'], key, request['at'], active['ttl'])
    history = events.current(db, request['scope'], active['epoch'], request['at'])
    digest = blake2s(f"{active['edition']}:{policy.assignment_key(request)}".encode(), digest_size=8).digest()
    bucket = int.from_bytes(digest, 'big') % 10_000
    ranked = policy.select(active, request['input'], candidate_status, history, bucket)
    return {'edition': active['edition'], 'epoch': active['epoch'], 'bucket': bucket,
            'selected': ranked[0]['key'] if ranked else None, 'results': ranked,
            'sources': {key: {k: v for k, v in state.items() if k != 'values'}
                        for key, state in candidate_status.items()}}


def parse(data, policy):
    return {'receipt': editions.identifier(data['receipt'], 'receipt'),
            'scope': editions.identifier(data['scope'], 'scope'), 'at': editions.integer(data['at'], 'at'),
            'input': policy.context(data)}


def lease(db, request, assignment, current, policy):
    details = policy.lease(request, assignment, current)
    if details is None:
        return
    subject, family, lifetime = details
    started = request['at']
    conflicting = db.execute('''SELECT scope FROM traffic_lease WHERE subject=? AND family=?
        AND started<? AND expiry>? AND scope<>? LIMIT 1''',
        (subject, family, started + lifetime, started, request['scope'])).fetchone()
    if conflicting:
        raise ServiceError(409, 'leased_traffic', 'Another surface already holds this experiment family')
    db.execute('INSERT OR IGNORE INTO traffic_lease VALUES(?,?,?,?,?)',
               (subject, family, request['scope'], started, started+lifetime))

def run(db, data, policy):
    request = parse(data, policy)
    active = editions.active(db)
    if request['at'] < active['event_time']:
        raise ServiceError(409, 'request_before_head', 'The request predates the active edition')
    receipt = request['receipt']
    signature = payload_hash(request)
    previous = db.execute('SELECT * FROM dispatch_receipt WHERE receipt=?', (receipt,)).fetchone()
    if previous and previous['request_hash'] != signature:
        raise ServiceError(409, 'receipt_collision', 'Receipt identifier was already used')
    output = evaluate(db, request, active, policy)
    output['receipt'] = receipt
    if previous:
        if output != json.loads(previous['result']):
            raise ServiceError(409, 'receipt_invalidated', 'Live decision changed since this receipt was issued')
        return {**output, 'reused': True}
    lease(db, request, output, active, policy)
    db.execute('''INSERT INTO dispatch_receipt(receipt,scope,segment,epoch,at,item,request_hash,result)
        VALUES(?,?,?,?,?,?,?,?)''', (receipt, request['scope'], policy.segment(request['input']), active['epoch'],
                                    request['at'], output['selected'], signature, encode(output)))
    return {**output, 'reused': False}


def review(db, data):
    identifier = editions.identifier(data['receipt'], 'receipt')
    row = db.execute('SELECT * FROM dispatch_receipt WHERE receipt=?', (identifier,)).fetchone()
    if row is None:
        raise ServiceError(404, 'unknown_receipt', 'Receipt does not exist')
    active = editions.active(db)
    return {'receipt': json.loads(row['result']), 'is_active_epoch': row['epoch'] == active['epoch']}


def mirror(db, data, policy):
    request = parse(data, policy)
    current = editions.active(db)
    version = editions.integer(data['edition'], 'edition', 1)
    candidate = editions.get(db, version)
    if version <= current['edition'] or request['at'] < current['event_time']:
        raise ServiceError(409, 'unsuitable_shadow', 'Mirror against a future edition and current epoch')
    left = evaluate(db, request, current, policy)['results']
    right = evaluate(db, request, {**candidate, 'epoch': current['epoch']}, policy)['results']
    result = policy.compare(left, right, request['input'])
    record = {'edition': version, 'epoch': current['epoch'], 'input_digest': payload_hash(request), **result}
    checksum = live_sources.watermark(db, request['scope'])
    previous = db.execute('SELECT * FROM shadow_observation WHERE receipt=?', (request['receipt'],)).fetchone()
    if previous:
        if (previous['comparison'], previous['source_hash']) != (encode(record), checksum):
            raise ServiceError(409, 'shadow_collision', 'Use a new receipt for a revised comparison')
    else:
        db.execute('INSERT INTO shadow_observation VALUES(?,?,?,?,?,?,?)', (request['receipt'], request['scope'],
                   version, current['epoch'], request['at'], checksum, encode(record)))
    return record


def gate(db, candidate, current, at):
    accepted = set()
    total = violations = 0
    snapshots = {}
    for row in db.execute('''SELECT * FROM shadow_observation WHERE edition=? AND epoch=?
        AND captured BETWEEN ? AND ?''', (candidate['edition'], current['epoch'], max(0, at-600), at)):
        scope = row['scope']
        if scope not in snapshots:
            snapshots[scope] = live_sources.watermark(db, scope)
        if row['source_hash'] != snapshots[scope]:
            continue
        result = json.loads(row['comparison'])
        accepted.add(result['coverage_key'])
        total += 1
        violations += int(result['unsafe'])
    if len(accepted) < candidate['settings']['scope_floor'] or violations:
        message = f'{len(accepted)} coverage cells and {violations} regressions in {total} fresh comparisons'
        raise ServiceError(409, 'insufficient_shadow_evidence', message)


def changes_since_receipt(db, data):
    identifier = editions.identifier(data['receipt'], 'receipt')
    receipt = db.execute('SELECT * FROM dispatch_receipt WHERE receipt=?', (identifier,)).fetchone()
    if receipt is None:
        raise ServiceError(404, 'unknown_receipt', 'Receipt does not exist')
    active = editions.active(db)
    at = editions.integer(data['at'], 'at', receipt['at'])
    result = json.loads(receipt['result'])
    old = result['sources']
    latest = {key: live_sources.view(db, receipt['scope'], key, at, active['ttl']) for key in active['entries']}
    changed = sorted(key for key in old.keys() | latest.keys()
                     if old.get(key) != {field: val for field, val in latest.get(key, {}).items() if field != 'values'})
    return {'repeatable_inputs': not changed and receipt['epoch'] == active['epoch'],
            'affected_candidates': changed, 'old_epoch': receipt['epoch'], 'current_epoch': active['epoch']}
