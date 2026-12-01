from dataclasses import dataclass
from ..domain import InputError, integer, wording
from .contracts import Expansion, Window, cleaned_words, configured


@dataclass(frozen=True)
class IntakeWindow:
    window: Window
    flexibility: int
    explicit: bool

    @classmethod
    def requested(cls, loading_requirements, at, settings):
        span = integer(settings.get('default_seconds', 3600), 'default duration', 60, 86400)
        raw = loading_requirements.get('window')
        explicit = raw is not None
        pick = Window.parse(raw if explicit else [at, at+span], 'requested window')
        minimum = integer(settings.get('min_seconds', 60), 'minimum duration', 1, 86400)
        maximum = integer(settings.get('max_seconds', 86400), 'maximum duration', minimum, 86400*7)
        if pick.stop - pick.start > maximum or pick.stop - pick.start < minimum:
            raise InputError('requested window has unusable duration')
        flexibility = integer(loading_requirements.get('flex_seconds', 0), 'flex_seconds', 0, maximum)
        return cls(pick, flexibility, explicit)

    def available(self):
        return max(0, self.window.start-self.flexibility), self.window.stop+self.flexibility


def interpret(query, frame, hint):
    config = configured(frame, 'window')
    request = IntakeWindow.requested(query.loading_requirements, query.at, config)
    venue = wording(query.loading_requirements.get('zone', ''), 'zone', 64)
    loading_requirements = query.loading_requirements | {'window': list(request.available()), 'zone': venue}
    loading_requirements['preferred_window'] = [request.window.start, request.window.stop]
    cleaned = cleaned_words(loading_requirements.get('tags', []), 'intake tags')
    plan = Expansion(query.collection_terms, () if request.explicit else ('default-window',))
    return plan.extend(*cleaned), loading_requirements


def compare_windows(values, opening):
    selected = Window.parse(values, 'selected')
    other = Window.parse(opening, 'opening')
    minutes = selected.overlap(other) // 60
    return {'overlap_minutes': minutes, 'fits': selected.intersects(other),
            'starts_before_opening': selected.start < other.start}


def merge_openings(windows):
    merged = []
    for current in sorted(windows, key=lambda span:(span.start,span.stop)):
        if merged and current.start <= merged[-1].stop:
            previous = merged.pop()
            merged.append(Window(previous.start, max(previous.stop, current.stop)))
        else:
            merged.append(current)
    return merged


def free_segments(wanted, occupied):
    edge = wanted.start
    gaps = []
    for slot in merge_openings(occupied):
        if not wanted.intersects(slot):
            continue
        if edge < slot.start:
            gaps.append((edge,slot.start))
        edge = max(edge,slot.stop)
    if edge < wanted.stop:
        gaps.append((edge,wanted.stop))
    return gaps


def diagnostics(query, frame):
    config = configured(frame, 'window')
    active = IntakeWindow.requested(query.loading_requirements, query.at, config)
    occupied = []
    rejects = 0
    for raw in config.get('blocked', []):
        try:
            occupied.append(Window.parse(raw, 'blocked window'))
        except InputError:
            rejects += 1
    available = free_segments(active.window, occupied)
    return {'requested':active.available(), 'unavailable_intervals':len(occupied),
            'free_segments':available,'unreadable_intervals':rejects}
