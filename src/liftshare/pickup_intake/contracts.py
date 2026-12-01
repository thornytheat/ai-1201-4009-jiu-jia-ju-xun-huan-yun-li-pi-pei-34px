from dataclasses import dataclass
from ..domain import InputError, integer, rows, terms, wording


@dataclass(frozen=True)
class Expansion:
    words: tuple[str, ...]
    route_notes: tuple[str, ...]

    @classmethod
    def keep(cls, original, *messages):
        return cls(terms(original), messages)

    def extend(self, *words):
        return Expansion(tuple(dict.fromkeys((*self.words, *words))), self.route_notes)


@dataclass(frozen=True)
class Window:
    start: int
    stop: int

    @classmethod
    def parse(cls, values, label):
        pair = rows(values, label, 2)
        if len(pair) != 2:
            raise InputError(f'{label}: expected two endpoints')
        left, right = (integer(value, label) for value in pair)
        if left >= right:
            raise InputError(f'{label}: start precedes stop')
        return cls(left, right)

    def intersects(self, other):
        return self.start < other.stop and other.start < self.stop

    def overlap(self, other):
        return max(0, min(self.stop, other.stop) - max(self.start, other.start))


def configured(frame, key):
    value = frame.data.get('config', {}).get(key, {})
    if not isinstance(value, dict):
        raise InputError(f'{key}: expected configuration mapping')
    return value


def cleaned_words(items, label):
    return tuple(word for item in rows(items, label, 24) for word in terms(wording(item, label, 100)))


@dataclass(frozen=True)
class QueryBudget:
    text_tokens: int
    expanded_tokens: int
    cross_zone: bool

    @classmethod
    def for_search(cls, frame):
        raw = configured(frame, 'query_budget')
        return cls(integer(raw.get('text_tokens', 100), 'max raw terms', 1, 200),
                   integer(raw.get('expanded_tokens', 180), 'max rewritten terms', 1, 400),
                   raw.get('cross_zone', True) is True)

    def enforce(self, query, expansion, original_count):
        if original_count > self.text_tokens:
            raise InputError('query has too many source terms')
        if len(expansion.words) > self.expanded_tokens:
            raise InputError('rewritten search exceeds term budget')
        zone = query.loading_requirements.get('zone','')
        if not self.cross_zone and zone and f'zone:{zone}' not in query.actor.roles:
            raise InputError('request zone is outside actor scope')


from ..domain import bounded_range, classified_labels, number, working_window


def operating_context(submitted):
    checked = dict(submitted)
    if 'window' in submitted:
        window = submitted['window']
        checked['window'] = working_window(window, 'window', 1, 604800)
    if 'required' in submitted:
        required = submitted['required']
        checked['required'] = classified_labels(required, 'required', 24)
    if 'requested' in submitted:
        requested = submitted['requested']
        checked['requested'] = integer(requested, 'requested', 1, 1000)
    if 'vehicle_volume' in submitted:
        vehicle_volume = submitted['vehicle_volume']
        checked['vehicle_volume'] = integer(vehicle_volume, 'vehicle volume', 1, 100000)
    if 'vehicle_mass' in submitted:
        vehicle_mass = submitted['vehicle_mass']
        checked['vehicle_mass'] = integer(vehicle_mass, 'vehicle mass', 1, 10000)
    if 'door_width_cm' in submitted:
        door_width_cm = submitted['door_width_cm']
        checked['door_width_cm'] = integer(door_width_cm, 'door width cm', 1, 400)
    if 'zone' in submitted:
        zone = submitted['zone']
        checked['zone'] = wording(zone, 'zone', 64)
    if 'flex_seconds' in submitted:
        flex_seconds = submitted['flex_seconds']
        checked['flex_seconds'] = integer(flex_seconds, 'flex seconds', 0, 604800)
    if 'max_stops' in submitted:
        max_stops = submitted['max_stops']
        checked['max_stops'] = integer(max_stops, 'max stops', 1, 40)
    return checked
