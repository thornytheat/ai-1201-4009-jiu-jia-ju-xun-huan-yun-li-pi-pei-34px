from collections import Counter
from dataclasses import replace
from ..domain import InputError
from .contracts import Admission, HoldIndex
from .restrictions import allowed, extra_gate


def filter_records(query, source, frame):
    if source.pickup_revision != frame.pickup_revision:
        raise InputError('gate received a different release')
    windows = HoldIndex.parse(frame.data.get('holds', []))
    adverse = Counter()
    if windows.invalid:
        adverse['invalid-restriction'] = windows.invalid
    accepted = []
    for record in source.records:
        hold = windows.blocked(record, query)
        if hold:
            adverse.update(['active-withdrawal'])
            continue
        try:
            operational_reason = extra_gate(query.loading_requirements,record.dimensions)
            if operational_reason:
                judgment = Admission.deny(record.key,operational_reason)
            else:
                judgment = allowed(record, query, frame.data.get('config', {}))
        except InputError:
            judgment = Admission.deny(record.key, 'invalid-operational-metadata')
        if judgment.allowed:
            accepted.append(replace(record, dimensions=record.dimensions | judgment.enrichment))
        else:
            adverse.update(judgment.diagnostics)
    return tuple(accepted), dict(sorted(adverse.items()))


def inspect_gate(query, source, frame):
    from .restrictions import explain_constraints

    valid, problems = filter_records(query, source, frame)
    return {'admitted':len(valid),'seen':len(source.records),'reason_counts':problems,
            'limits':explain_constraints(query, valid)}


def health_gate(source, admitted, denials):
    denied = len(source.records) - len(admitted)
    if denied < 0:
        raise InputError('gate cannot duplicate records')
    return {'admitted':len(admitted), 'excluded':denied, 'diagnostics':denials}


def exclusion_counts(source, admitted, reasons):
    counts = health_gate(source, admitted, reasons)
    decided = counts['admitted'] + counts['excluded']
    if decided != len(source.records):
        raise InputError('one gate decision required per record')
    return counts | {'eligible_fraction':counts['admitted']/decided if decided else None}


def hold_overview(frame, point):
    indexed = HoldIndex.parse(frame.data.get('holds', ()))
    individual = [item for series in indexed.records.values() for item in series]
    current = [rule for rule in (*indexed.all_records,*individual) if rule.start <= point < rule.end]
    reasons = Counter(rule.reason for rule in current)
    return {'current':len(current),'global':sum(rule.key=='*' for rule in current),
            'reason_counts':dict(sorted(reasons.items())), 'next_expiry':min((rule.end for rule in current),default=None)}
