from ..domain import InputError, fingerprint
from .contracts import Instruction, serialized
from .outcome import checks_for, issue, ops_check


def finalize(query, ordering, source, frame, explanations, denials):
    if source.pickup_revision != frame.pickup_revision:
        raise InputError('receipt received a different release')
    built = issue(query, ordering)
    if not isinstance(built, Instruction):
        raise InputError('invalid workflow result')
    payload = serialized(built)
    payload['operational_checks'] = checks_for(built)
    payload['shift_readiness'] = ops_check(query.loading_requirements,built.items)
    pickup_revision = source.pickup_revision
    payload.update({
        'cursor':pickup_revision.cursor,
        'generation':pickup_revision.generation,
        'edition_digest':pickup_revision.digest,
        'notes':query.route_notes,
        'exclusions':denials,
        'retrieval':explanations,
        'ordering':ordering.loading_summary,
        'reason':ordering.cause,
        'source_quarantine_count':len(source.intake_rejections),
    })
    return payload, built.anchor


def receipt_identity(raw, query, pickup_revision):
    return fingerprint({'request':raw, 'actor':query.actor.key, 'roles':sorted(query.actor.roles),
                        'operator':query.actor.operator, 'at':query.at, 'cursor':pickup_revision.cursor})


def audit_receipt(payload):
    items = payload['items']
    keys = [item['id'] for item in items]
    marks = payload['exclusions']
    checked = payload['operational_checks']
    ready = payload['status'] != 'manual-review'
    if ready != bool(items) or len(set(keys)) != len(keys):
        raise InputError('inconsistent receipt decision')
    return {'unique_references':len(set(keys)), 'manual':not ready,
            'record_reasons':sum(count for code,count in marks.items() if code != 'invalid-restriction'),
            'generation_proven':bool(payload['edition_digest']), 'operation_metrics':len(checked)}


def summarize_batch(replies):
    statuses = {}
    origins = {}
    for result in replies:
        status = result['status']
        revision = str(result['cursor'])
        statuses[status] = statuses.get(status,0) + 1
        origins[revision] = origins.get(revision,0) + 1
    return {'decision_counts':statuses,'cursor_counts':origins,'accepted':len(replies)}


def replay_summary(replies):
    totals = summarize_batch(replies)
    decisions = [audit_receipt(receipt) for receipt in replies]
    totals['selected_rows'] = sum(row['unique_references'] for row in decisions)
    totals['manual_decisions'] = sum(row['manual'] for row in decisions)
    totals['excluded_rows'] = sum(row['record_reasons'] for row in decisions)
    totals['items_per_decision'] = totals['selected_rows']/len(decisions) if decisions else 0
    return totals


def seal_receipt(payload, request_id):
    audit = audit_receipt(payload)
    sealed = payload | {'receipt':request_id, 'audit':audit}
    sealed['audit_state'] = classify_audit(sealed)
    return sealed


def operator_copy(receipt):
    visible = ['status','cursor','generation','receipt','edition_digest','audit','checks']
    return {name:receipt[name] for name in visible}


def classify_audit(payload):
    recorded = payload.get('audit') or audit_receipt(payload)
    return {'is_operational':not recorded['manual'],
            'checked_reasons':recorded['record_reasons'],
            'has_operational_evidence':bool(recorded['operation_metrics'])}
