from dataclasses import dataclass
from ..domain import InputError, CollectionItem, integer, object_value, rows, wording


@dataclass(frozen=True)
class Mutation:
    key: str
    action: str
    recorded: int
    raw: dict

    @classmethod
    def decode(cls, entry):
        item = object_value(entry, 'delta event')
        kind = wording(item.get('action', ''), 'action', 16)
        body = object_value(item.get('record', {}), 'delta record')
        key = wording(item.get('id', body.get('id', '')), 'id', 80)
        if kind not in ('upsert', 'withdraw') or not key:
            raise InputError('delta requires id and upsert or withdraw')
        when = integer(item.get('at', body.get('updated', 0)), 'event time')
        if kind == 'upsert':
            if body.get('id', key) != key:
                raise InputError('event id does not match record id')
            body = body | {'id':key,'updated':when}
            body = validated_record(body)
        return cls(key, kind, when, body)


def catalogue(raw):
    display = []
    errors = []
    for position, item in enumerate(rows(raw, 'source records')):
        try:
            normalized = validated_record(item)
        except InputError as issue:
            errors.append(f'row {position + 1}: {issue}')
        else:
            display.append(normalized)
    return display, errors


def patch_options(current, payload):
    config = object_value(payload.get('config', current.get('config', {})), 'config')
    settings = {'config':config}
    for key in ('rules', 'holds','signals','exposures','campaigns'):
        settings[key] = rows(payload.get(key, current.get(key, [])), key)
    return settings


from ..domain import bounded_range, classified_labels, number, working_window


def catalogue_metadata(submitted):
    checked = {key:value for key,value in submitted.items() if not key.startswith('_')}
    if 'capacity' in submitted:
        capacity = submitted['capacity']
        checked['capacity'] = integer(capacity, 'capacity', 0, 100000)
    if 'reserved' in submitted:
        reserved = submitted['reserved']
        checked['reserved'] = integer(reserved, 'reserved', 0, 100000)
    if 'handles' in submitted:
        handles = submitted['handles']
        checked['handles'] = classified_labels(handles, 'handles', 24)
    if 'slot' in submitted:
        slot = submitted['slot']
        checked['slot'] = working_window(slot, 'slot', 1, 604800)
    if 'collection_code' in submitted:
        collection_code = submitted['collection_code']
        checked['collection_code'] = wording(collection_code, 'collection code', 120)
    if 'volume_l' in submitted:
        volume_l = submitted['volume_l']
        checked['volume_l'] = integer(volume_l, 'volume l', 1, 100000)
    if 'mass_kg' in submitted:
        mass_kg = submitted['mass_kg']
        checked['mass_kg'] = integer(mass_kg, 'mass kg', 1, 100000)
    if 'lift_width_cm' in submitted:
        lift_width_cm = submitted['lift_width_cm']
        checked['lift_width_cm'] = integer(lift_width_cm, 'lift width cm', 1, 400)
    if 'short_side_cm' in submitted:
        short_side_cm = submitted['short_side_cm']
        checked['short_side_cm'] = integer(short_side_cm, 'short side cm', 1, 400)
    if 'zone' in submitted:
        zone = submitted['zone']
        checked['zone'] = wording(zone, 'zone', 64)
    if 'strap_points' in submitted:
        strap_points = submitted['strap_points']
        checked['strap_points'] = integer(strap_points, 'strap points', 0, 64)
    return checked


def validated_record(raw):
    parsed = CollectionItem.parse(raw)
    return dict(raw, **{'meta':catalogue_metadata(parsed.dimensions)})
