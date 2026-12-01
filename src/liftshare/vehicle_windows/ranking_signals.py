from math import sqrt
from ..domain import InputError, integer, rows
from .contracts import Evidence, Lexicon


def selected_range(loading_requirements, at):
    span = rows(loading_requirements.get('window', [at, at+1800]), 'candidate interval', 2)
    if len(span) != 2:
        raise InputError('interval needs two endpoints')
    left, right = (integer(edge, 'interval endpoint') for edge in span)
    if right <= left:
        raise InputError('interval must have positive duration')
    return left, right


def operating_window(record):
    span = record.dimensions.get('slot')
    if span is None:
        return record.begin, record.until
    return selected_range({'window':span}, record.begin)


def search(query, source, config):
    start, stop = selected_range(query.loading_requirements, query.at)
    need = integer(config.get('required_overlap', 60), 'minimum overlap', 1, 86400)
    requested = set(query.collection_terms)
    zone = query.loading_requirements.get('zone', '')
    related = []
    for record in source.records:
        try:
            opens, closes = operating_window(record)
        except InputError:
            continue
        overlap = min(stop, closes) - max(start, opens)
        if overlap < need:
            continue
        lattice = Lexicon.build(record)
        matched = lattice.sentence_terms() & requested
        local = not zone or zone == record.dimensions.get('zone')
        if requested and not matched and not local:
            continue
        reach = overlap / (stop - start)
        relevance = len(matched) / sqrt(max(1, len(requested)))
        option = Evidence('overlap-window', reach + relevance + .25 * local,
                          {'overlap_seconds':overlap,'start':max(start, opens),'end':min(stop, closes),
                           'matched':sorted(matched),'local':local})
        related.append(option.offer(record))
    return related


def inspect_recall(query, source, options):
    start, stop = selected_range(query.loading_requirements, query.at)
    histogram = {'invalid':0,'outside':0,'partial':0,'full':0}
    available = 0
    for entry in source.records:
        try:
            begins, ends = operating_window(entry)
        except InputError:
            histogram['invalid'] += 1
            continue
        seconds = min(stop,ends)-max(start,begins)
        available += max(0,seconds)
        bucket = 'full' if seconds==stop-start else 'partial' if seconds>0 else 'outside'
        histogram[bucket] += 1
    return {'request_seconds':stop-start,'coverage_counts':histogram,'offered_seconds':available}


def inspection_depth(release, sample):
    anchor, deadline = selected_range(sample.loading_requirements,sample.at)
    earliest = []
    unfit = 0
    for period in release.records:
        try:
            selected = operating_window(period)
        except InputError:
            unfit += 1
            continue
        start = max(anchor,selected[0])
        if start < min(deadline,selected[1]):
            earliest.append(start)
    return {'earliest_service_time':min(earliest,default=None),'valid_intersections':len(earliest),'unusable_ranges':unfit}
