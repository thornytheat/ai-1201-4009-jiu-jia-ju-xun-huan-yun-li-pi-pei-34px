from dataclasses import replace
from ..domain import InputError, fresh, integer, number, object_value, read_records, rows, wording
from .contracts import Mutation, catalogue


def merge_state(current, patch):
    selected_loads, problems = catalogue(patch.get('records', current.get('records', [])))
    observed = {row['id']:row for row in selected_loads}
    for raw in rows(patch.get('changes', []), 'observation deltas'):
        try:
            event = Mutation.decode(raw)
            old = observed.get(event.key)
            if old and old.get('updated', old.get('begin', 0)) >= event.recorded:
                raise InputError('event predates current telemetry binding')
            if event.action == 'upsert':
                observed[event.key] = event.raw
            else:
                observed.pop(event.key, None)
        except InputError as issue:
            problems.append(str(issue))
    return {'records':[observed[key] for key in sorted(observed)]}, problems


def samples(raw, cutoff):
    for signal in raw:
        try:
            sample = object_value(signal, 'sample')
            identity = wording(sample['id'], 'station', 80)
            received = integer(sample['seen'], 'received')
            taken = integer(sample['at'], 'measured')
            metric = number(sample['value'], 'metric')
            schema = integer(sample.get('schema', 1), 'signal schema', 1, 32)
        except (InputError, KeyError):
            continue
        if taken <= received <= cutoff:
            yield identity, received, taken, metric, schema


def choose_source(frame, query):
    newest = {}
    for identity, received, taken, metric, schema in samples(frame.data.get('signals', []), query.at):
        order = (taken, received, schema, metric)
        if order > newest.get(identity, (-1, 0, 0, 0)):
            newest[identity] = order
    default_age = integer(frame.data.get('config', {}).get('max_signal_age', 7200), 'signal horizon', 1)
    selected_loads, _ = read_records(frame.data.get('records', []))
    stamped = []
    for item in fresh(selected_loads, query.at):
        point = newest.get(item.key)
        if point and query.at-point[0] <= default_age:
            bound = item.dimensions | {'signal':point[3], 'signal_schema':point[2], 'signal_at':point[0]}
            item = replace(item, dimensions=bound)
        stamped.append(item)
    return tuple(stamped), {'observed':sum('signal' in entry.dimensions for entry in stamped)}


def release_readiness(frame, at):
    observed = list(samples(frame.data.get('signals', []), at))
    supported = {}
    newest = {}
    for station, seen, taken, value, schema in observed:
        supported[schema] = supported.get(schema, 0) + 1
        if taken > newest.get(station, -1):
            newest[station] = taken
    age = frame.data.get('config', {}).get('max_signal_age', 7200)
    fresh_count = sum(0 <= at-point <= age for point in newest.values())
    return {'sensors':len(newest), 'on_time_samples':len(observed),'fresh_sensors':fresh_count,
            'schema_counts':{str(key):value for key,value in supported.items()}}


def verify_delta_timing(effective, events):
    good = []
    skipped = []
    for raw in events:
        try:
            value = Mutation.decode(raw)
            if value.recorded > effective:
                raise InputError('future telemetry rebinding')
        except InputError as error:
            skipped.append(str(error))
        else:
            good.append(raw)
    return good, skipped
