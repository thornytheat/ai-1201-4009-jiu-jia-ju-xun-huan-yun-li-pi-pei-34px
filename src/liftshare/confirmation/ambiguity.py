"""含糊指代解析：枚举解读、计算每种解读的装车结果与剩余时间，并决定先问哪一个差别。

所有候选都来自 ``lift_events.resolve`` 已经按凭证角色过滤后的可见档案；
越权档案只计数、不进入选项，也不参与任何数量统计。
"""
from dataclasses import dataclass
from dataclasses import replace as dc_replace
from types import SimpleNamespace
from unicodedata import normalize

from ..domain import (
    InputError,
    fingerprint,
    fresh,
    is_visible,
    read_records,
    terms,
)
from ..pickup_intake import service as intake
from ..lift_events import service as sources
from ..vehicle_windows import service as recall
from ..vehicle_windows.contracts import Lexicon
from ..vehicle_windows.ranking_signals import operating_window
from ..lift_capacity import service as gate
from ..lift_capacity.contracts import HoldIndex
from ..route_diversity import service as order
from ..loading_sheet import service as dispatch
from .contracts import (
    AXES,
    AXIS_LABELS,
    BUILDING_FIELDS,
    CATEGORY_FIELDS,
    GRAMMAR_CHARS,
    NOUN_SUFFIX_CHARS,
    ConfirmationPolicy,
)


@dataclass(frozen=True)
class VagueReference:
    marker: str
    noun: str
    strong_terms: tuple[str, ...]
    hay: str


@dataclass(frozen=True)
class MeaningPlan:
    key: str
    status: str
    item_ids: tuple[str, ...]
    items: tuple[dict, ...]
    remaining_seconds: int | None
    deadline_at: int | None
    denials: dict


def detect_vague(text, policy):
    """识别指示词 + 家具中心词；返回 None 表示不是“那边的柜子”这类说法。"""
    original = text if isinstance(text, str) else ''
    hay = normalize('NFKC', original).casefold()
    marker = ''
    for phrase in sorted(policy.deictic_phrases, key=len, reverse=True):
        if phrase.casefold() in hay:
            marker = phrase
            break
    noun = ''
    for candidate in sorted(policy.nouns, key=len, reverse=True):
        if candidate.casefold() in hay:
            noun = candidate
            break
    if not marker:
        return None
    if not noun:
        # 有指示词但没有词表中心词时，仍按原文内容字做宽松匹配。
        strong = tuple(token for token in terms(original)
                       if not (len(token) == 1 and token in GRAMMAR_CHARS))
        return VagueReference(marker, '', strong, hay)
    root = noun
    while len(root) > 1 and root[-1] in NOUN_SUFFIX_CHARS:
        root = root[:-1]
    strong = tuple(dict.fromkeys(
        token for token in terms(root)
        if not (len(token) == 1 and token in NOUN_SUFFIX_CHARS)))
    return VagueReference(marker, noun, strong, hay)


def facet_value(record, fields, fallback=''):
    dimensions = record.dimensions or {}
    for key in fields:
        value = dimensions.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    if fallback:
        return fallback
    return 'unknown'


def category_of(record):
    return facet_value(record, CATEGORY_FIELDS, record.group or 'general')


def building_of(record):
    return facet_value(record, BUILDING_FIELDS, '') or 'unknown'


def _is_relevant(record, vague):
    lexicon = Lexicon.build(record).sentence_terms()
    if vague.strong_terms and set(vague.strong_terms) & lexicon:
        return True
    content = {token for token in terms(vague.hay if vague.hay else '')} - GRAMMAR_CHARS
    return bool(content & lexicon)


def enumerate_candidates(frame, actor, at, vague, policy):
    """返回 (可见且相关的候选记录, 越权相关档案数)。"""
    parsed, _rejected = read_records(frame.data.get('records', []))
    live_records = fresh(parsed, at)
    visible = [record for record in live_records if is_visible(record, actor)]
    candidates = [record for record in visible if _is_relevant(record, vague)]
    candidates.sort(key=lambda record: record.key)
    unauthorized = sum(
        1 for record in live_records
        if not is_visible(record, actor) and _is_relevant(record, vague))
    return tuple(candidates[:policy.max_options]), unauthorized


def remaining_time(query, record):
    """该解读下距最晚可上门时刻的秒数（请求窗口/档案时段/委托有效期取最早）。"""
    now = query.at
    deadlines = []
    requirements = query.loading_requirements or {}
    window = requirements.get('preferred_window') or requirements.get('window')
    if isinstance(window, (list, tuple)) and len(window) == 2:
        try:
            deadlines.append(int(window[1]))
        except (TypeError, ValueError):
            pass
    try:
        _opens, closes = operating_window(record)
        deadlines.append(int(closes))
    except InputError:
        pass
    deadlines.append(int(record.until))
    deadline = min(deadlines)
    return max(0, deadline - now), deadline


def evaluate_meaning(raw_request, actor, view, at, record):
    """对单个可能的委托跑完整装车链路，得到该意思对应的装车结果与剩余时间。"""
    fitted = intake.preflight(raw_request, actor, view, at)
    scope_terms = tuple(Lexicon.build(record).sentence_terms())
    narrowed = dc_replace(
        fitted,
        collection_terms=tuple(dict.fromkeys((*fitted.collection_terms, *scope_terms))),
    )
    register = sources.resolve(view, narrowed)
    admitted, denials = gate.filter_records(narrowed, register, view)
    allowed = tuple(item for item in admitted if item.key == record.key)
    offers = recall.retrieve(narrowed, register, allowed, view)
    choice = order.rank(narrowed, offers, register, view)
    traced = recall.compare_recall(narrowed, offers)
    payload, _anchor = dispatch.finalize(narrowed, choice, register, view, traced, denials)
    items = tuple(payload.get('items', []))
    remaining, deadline = remaining_time(narrowed, record)
    return MeaningPlan(record.key, payload['status'],
                       tuple(item['id'] for item in items), items,
                       remaining, deadline, dict(sorted(denials.items())))


@dataclass(frozen=True)
class AxisAnalysis:
    axis: str
    label: str
    values: tuple[str, ...]
    buckets: dict
    separation: float
    tightest_remaining: int | None


def analyze_axis(axis, records, plans):
    getter = category_of if axis == 'category' else building_of
    buckets = {}
    for record in records:
        buckets.setdefault(getter(record), []).append(record.key)
    values = tuple(sorted(buckets))
    differing = pairs = 0
    for index, first in enumerate(values):
        for second in values[index + 1:]:
            for key_a in buckets[first]:
                for key_b in buckets[second]:
                    pairs += 1
                    if (plans[key_a].status, plans[key_a].item_ids) != \
                       (plans[key_b].status, plans[key_b].item_ids):
                        differing += 1
    separation = round(differing / pairs, 6) if pairs else 0.0
    remaining = [plan.remaining_seconds for plan in plans.values()
                 if plan.remaining_seconds is not None]
    return AxisAnalysis(axis, AXIS_LABELS[axis], values,
                        {value: tuple(keys) for value, keys in buckets.items()},
                        separation, min(remaining, default=None))


def choose_dimension(axes, policy):
    """决定这一轮只问哪一个差别。

    优先级：能把不同装车结果分开的轴 → 分离度更高 → 答案取值更少（好答）
    → 配置的轴顺序 → 轴名。只有一个轴实际分叉时自然落到该轴。
    """
    open_axes = [axis for axis in axes if len(axis.values) > 1]
    if not open_axes:
        return 'furniture', 'concrete-option-only'
    order_index = {name: index for index, name in enumerate(policy.axis_order)}

    def rank_key(axis):
        return (0 if axis.separation > 0 else 1,
                -axis.separation,
                len(axis.values),
                order_index.get(axis.axis, 99),
                axis.axis)

    chosen = min(open_axes, key=rank_key)
    if chosen.separation > 0:
        reason = 'loading-result-divergence'
    elif len(chosen.values) == min(len(axis.values) for axis in open_axes):
        reason = 'fewest-choices-easiest-answer'
    else:
        reason = 'configured-axis-order'
    return chosen.axis, reason


def _option_document(record, plan):
    return {
        'option_id': record.key,
        'id': record.key,
        'label': record.label,
        'group': record.group,
        'category': category_of(record),
        'building': building_of(record),
        'roles': sorted(record.roles),
        'loading': {
            'status': plan.status,
            'item_ids': list(plan.item_ids),
            'items': [dict(item) for item in plan.items],
        },
        'remaining_seconds': plan.remaining_seconds,
        'deadline_at': plan.deadline_at,
    }


def build_question(dimension, vague, records, plans, axes):
    phrase = (vague.hay or vague.noun or '柜子').strip()
    if dimension == 'category':
        prompt = f'确认一下：您说的“{phrase}”具体是哪一个品类？请选择对应的家具。'
    elif dimension == 'building':
        prompt = f'确认一下：您说的“{phrase}”是在哪一栋楼？请选择对应的家具。'
    else:
        prompt = f'确认一下：您说的“{phrase}”具体是哪一件家具？请选择选项。'
    options = [_option_document(record, plans[record.key])
               for record in sorted(records,
                                   key=lambda item: (category_of(item), building_of(item), item.key))]
    axis = next((item for item in axes if item.axis == dimension), None)
    if axis is not None:
        facet_choices = [
            {'value': value,
             'label': f'{axis.label}：{value}',
             'count': len(axis.buckets[value]),
             'option_ids': list(axis.buckets[value])}
            for value in axis.values
        ]
    else:
        facet_choices = [{'value': record.key, 'label': record.label,
                          'count': 1, 'option_ids': [record.key]}
                         for record in options]
    question_id = 'q-' + fingerprint({
        'dimension': dimension,
        'prompt': prompt,
        'option_ids': [option['option_id'] for option in options],
    })[:16]
    return {
        'question_id': question_id,
        'dimension': dimension,
        'axis': dimension,
        'field': dimension,
        'dimension_label': AXIS_LABELS.get(dimension, '家具'),
        'prompt': prompt,
        'question': prompt,
        'single_difference': dimension,
        'options': options,
        'choices': options,
        'facet_choices': facet_choices,
        'option_count': len(options),
    }


def _meaning_document(record, plan):
    return {
        'key': record.key,
        'option_id': record.key,
        'label': record.label,
        'category': category_of(record),
        'building': building_of(record),
        'record_ids': [record.key],
        'loading': {
            'status': plan.status,
            'item_ids': list(plan.item_ids),
            'items': [dict(item) for item in plan.items],
        },
        'dispatch_signature': [plan.status, list(plan.item_ids)],
        'remaining_seconds': plan.remaining_seconds,
        'deadline_at': plan.deadline_at,
        'gate_reasons': plan.denials,
    }


def build_confirmation_document(*, raw, actor, view, at, session, turn,
                                candidate_ids=None):
    """生成确认回执文档；不存在需要澄清的含糊指代时返回 None。"""
    policy = ConfirmationPolicy.from_frame(view)
    if not policy.enabled:
        return None
    vague = detect_vague(raw.get('text', ''), policy)
    if vague is None:
        return None
    records, unauthorized_count = enumerate_candidates(view, actor, at, vague, policy)
    if candidate_ids is not None:
        wanted = frozenset(candidate_ids)
        records = tuple(record for record in records if record.key in wanted)
    if len(records) < 2:
        return None
    plans = {record.key: evaluate_meaning(raw, actor, view, at, record) for record in records}
    axes = [analyze_axis(axis, records, plans) for axis in AXES]
    dimension, reason = choose_dimension(axes, policy)
    question = build_question(dimension, vague, records, plans, axes)
    meanings = [_meaning_document(record, plans[record.key]) for record in records]
    remaining_values = [plan.remaining_seconds for plan in plans.values()
                       if plan.remaining_seconds is not None]
    min_remaining = min(remaining_values, default=None)
    time_pressure = min_remaining is not None and min_remaining < policy.round_trip_seconds
    divergent = len({(plan.status, plan.item_ids) for plan in plans.values()}) > 1
    open_axis_count = sum(len(axis.values) > 1 for axis in axes)
    cid = fingerprint({
        'kind': 'confirmation-receipt',
        'request': raw,
        'actor': actor.key,
        'roles': sorted(actor.roles),
        'operator': actor.operator,
        'at': at,
        'cursor': view.pickup_revision.cursor,
        'option_ids': [record.key for record in records],
    })
    strategy = {
        'ask_dimension': dimension,
        'decision_reason': reason,
        'loading_divergent': divergent,
        'min_remaining_seconds': min_remaining,
        'round_trip_seconds': policy.round_trip_seconds,
        'time_pressure': time_pressure,
        'one_round_affordable': min_remaining is None or min_remaining >= policy.round_trip_seconds,
        'facet_rounds_required': open_axis_count,
        'axes': [
            {
                'dimension': axis.axis,
                'label': axis.label,
                'values': list(axis.values),
                'distinct_values': len(axis.values),
                'dispatch_separation': axis.separation,
                'tightest_remaining_seconds': axis.tightest_remaining,
                'value_counts': {value: len(axis.buckets[value]) for value in axis.values},
            }
            for axis in axes
        ],
    }
    document = {
        'status': 'confirmation-required',
        'kind': 'confirmation-receipt',
        'receipt': cid,
        'confirmation_id': cid,
        'session': session or '',
        'turn': turn or 0,
        'cursor': view.pickup_revision.cursor,
        'generation': view.pickup_revision.generation,
        'edition_digest': view.pickup_revision.digest,
        'vague_reference': {
            'marker': vague.marker,
            'noun': vague.noun,
            'text': raw.get('text', ''),
        },
        'question': question,
        'options': question['options'],
        'interpretations': meanings,
        'strategy': strategy,
        'policy': {
            'one_question_per_turn': True,
            'round_trip_seconds': policy.round_trip_seconds,
            'max_options': policy.max_options,
            'options_are_visible_furniture_only': True,
        },
        'excluded_unauthorized_count': unauthorized_count,
        'issued_at': at,
        'audit': {
            'confirmation_options': len(records),
            'unauthorized_records_excluded': unauthorized_count,
            'asked_dimension': dimension,
            'loading_divergent': divergent,
            'signable': False,
        },
        'audit_state': {
            'is_operational': False,
            'awaiting_confirmation': True,
            'has_single_question': True,
        },
    }
    document['confirmation'] = {
        'confirmation_id': cid,
        'question': question,
        'options': question['options'],
        'interpretations': meanings,
        'strategy': strategy,
        'policy': document['policy'],
        'excluded_unauthorized_count': unauthorized_count,
    }
    # 契约别名：部分调用方按 clarification/decision 读取同一份确认块。
    document['clarification'] = document['confirmation']
    document['decision'] = strategy
    return document


def current_selection_state(view, actor, at, option_id, zone=''):
    """答复时按当前读视图复核选中委托；返回拒绝原因码或 None。"""
    parsed, _rejected = read_records(view.data.get('records', []))
    record = next((item for item in parsed if item.key == option_id), None)
    if record is None:
        return 'commission-withdrawn'
    if not fresh((record,), at):
        return 'commission-not-active'
    if not is_visible(record, actor):
        return 'option-not-visible'
    holds = HoldIndex.parse(view.data.get('holds', []))
    probe = SimpleNamespace(at=at, loading_requirements={'zone': zone or ''})
    blocked = holds.blocked(record, probe)
    if blocked:
        return 'commission-on-hold'
    return None


def refusal_document(pending, view, option_id, code, message):
    return {
        'status': 'signing-refused',
        'kind': 'confirmation-refusal',
        'code': code,
        'error': message,
        'confirmation_id': pending['confirmation_id'],
        'session': pending['session'],
        'turn': pending.get('turn', 0),
        'option_id': option_id,
        'offered_option_ids': [option['option_id'] for option in pending['options']],
        'cursor': view.pickup_revision.cursor,
        'generation': view.pickup_revision.generation,
        'edition_digest': view.pickup_revision.digest,
        'action': 'refuse-signing',
        'signed': False,
    }
