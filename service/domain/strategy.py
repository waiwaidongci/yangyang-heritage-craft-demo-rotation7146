"""Decision inputs, operator previews, and the service-specific policy."""
from math import exp
import unicodedata
from . import events
from .editions import identifier, identifiers, integer, switch


def text(value, label, limit=120):
    if not isinstance(value, str):
        raise ValueError(f'{label} must be text')
    clean = ' '.join(unicodedata.normalize('NFKC', value).strip().casefold().split())
    if not 1 <= len(clean) <= limit:
        raise ValueError(f'{label} must contain 1–{limit} characters')
    return clean


def integer_field(record, key, maximum, minimum=0):
    return integer(record[key], key, minimum, maximum)


def window(data):
    start = integer_field(data, 'from', 86400)
    end = integer_field(data, 'until', 86400)
    if start >= end:
        raise ValueError('until must follow from')
    return start, end


def settings(data):
    return {'holdout_bp': integer(data.get('holdout_bp', 0), 'holdout_bp', 0, 10000),
            'min_sample': integer(data.get('min_sample', 3), 'min_sample', 1, 500),
            'budget': integer(data.get('budget', 180), 'budget', 1, 3600),
            'scope_floor': integer(data.get('scope_floor', 2), 'scope_floor', 1, 30)}


def assignment_key(request):
    ctx = request['input']
    return request['scope'] + ':' + ctx.get('subject', request['receipt'])


def segment(request):
    return request['segment']


def lease(request, assignment, current):
    return None


def continuation(item, ranked):
    """A standing continuation is honored while its stop remains admissible."""
    return any(row['key'] == item for row in ranked)


def choice(key, score, reason, **details):
    return {'key': key, 'score': round(score, 5), 'reason': reason, **details}


def score_order(options):
    return sorted(options, key=lambda row: (-row['score'], row['key']))


def key_and_label(data):
    return {'key': identifier(data['key'], 'key'), 'label': text(data['label'], 'label')}


def preview(data):
    """Compare inputs without recording real exposures or traffic leases."""
    context_values = context(data['context'])
    options = data['entries']
    if not isinstance(options, list) or not 1 <= len(options) <= 40:
        raise ValueError('entries must contain 1–40 candidate objects')
    candidates, observation_states = {}, {}
    for item in options:
        if not isinstance(item, dict):
            raise ValueError('Each entry must be an object')
        normalized = option(item)
        key = normalized['key']
        if key in candidates:
            raise ValueError('Candidate key is duplicated')
        candidates[key] = normalized
        proposed = item.get('frame')
        if proposed is None:
            observation_states[key] = {'state': 'missing', 'values': {}}
            continue
        if not isinstance(proposed, dict) or not isinstance(proposed.get('payload'), dict):
            raise ValueError('A frame needs a schema version and payload')
        schema = integer(proposed['schema'], 'schema', 1, 99)
        try:
            values = observation(schema, proposed['payload'])
        except (KeyError, TypeError, ValueError):
            observation_states[key] = {'state': 'invalid', 'values': {}}
        else:
            observation_states[key] = {'state': 'fresh', 'values': values, 'schema': schema}
    baseline = identifier(data['baseline'], 'baseline')
    if baseline not in candidates:
        raise ValueError('baseline must identify a candidate')
    config = {'settings': settings(data), 'baseline': baseline, 'entries': candidates}
    order = select(config, context_values, observation_states, {}, integer(data.get('bucket', 0), 'bucket', 0, 9999))
    return {'results': order, 'missing': sorted(set(candidates) - {item['key'] for item in order}),
            'states': {key: frame['state'] for key, frame in observation_states.items()}}


LABELS = ('stayed_for_demo', 'left_early')
WINDOW = 180
SHADOW = False
ACTIONS = dict(stage='stage-craft-rotation', publish='publish-craft-rotation', bind='bind-demo-host',
               observe='ingest-demonstrator-checkin', decide='suggest-next-craft-stop', feedback='record-demo-transfer',
               recheck='recheck-craft-stop')


def option(data):
    start, end = window(data)
    return {**key_and_label(data), 'craft': identifier(data['craft'], 'craft'), 'lanes': identifiers(data['lanes'], 'lanes'),
            'from': start, 'until': end, 'minutes': integer_field(data,'duration_minutes',30,1),
            'capacity': integer_field(data,'capacity',80,1), 'accessible': switch(data['accessible'],'accessible')}


def observation(schema, data):
    if schema == 1:
        return {'ready': switch(data['present'], 'present'), 'headcount': integer_field(data,'visitors',100), 'delay': 0}
    if schema != 2:
        raise ValueError('Unsupported check-in board version')
    return {'ready': switch(data['accepting'], 'accepting'), 'headcount': integer_field(data,'current_people',100),
            'delay': 60 * integer_field(data,'minutes_delayed',30)}


def context(data):
    earlier = data.get('previous', [])
    return {'segment': identifier(data['lane'],'lane'), 'from': integer_field(data,'slot',86399),
            'duration': integer_field(data,'minutes_left',90,1), 'visitors': integer_field(data,'party_size',50,1),
            'accessible': switch(data['accessible'],'accessible'), 'previous': identifiers(earlier,'previous') if earlier else []}


def available(config, status, wanted):
    if status['state'] != 'fresh' or not status['values']['ready']:
        return None
    if wanted['segment'] not in config['lanes'] or wanted['accessible'] and not config['accessible']:
        return None
    if config['craft'] in wanted['previous']:
        return None
    begin = max(wanted['from'], config['from'] + status['values']['delay'])
    end = begin + config['minutes'] * 60
    if end > min(config['until'], wanted['from'] + 60 * wanted['duration']):
        return None
    free = config['capacity'] - status['values']['headcount']
    return (begin, free) if free >= wanted['visitors'] else None


def select(active, wanted, sources, evidence, bucket):
    ranked = []
    exploration = bucket < active['settings']['holdout_bp']
    for key, config in active['entries'].items():
        valid = available(config, sources[key], wanted)
        if valid is None:
            continue
        start, free = valid
        overall = evidence.get(key, {}).get('all', {})
        mature = sum(overall.get(label, 0) for label in LABELS)
        rate = events.rate(overall, LABELS, 2, 2)
        novelty = exp(-mature / 3) * 20 if exploration else 0
        wait = (start - wanted['from']) / 60
        rank = rate * 60 + novelty - wait * 2 + min(5, free - wanted['visitors'])
        ranked.append(choice(key, rank, 'explore_stop' if exploration else 'observed_stop',
                             planned_start=start, craft=config['craft'], seats=free, matured=mature))
    return score_order(ranked)
