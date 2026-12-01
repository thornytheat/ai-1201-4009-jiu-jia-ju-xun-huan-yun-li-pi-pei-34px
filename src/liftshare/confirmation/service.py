"""确认回执的两轮编排：首轮出回执与单一问题，答复轮复核旧选项后签单。"""
import json

from ..domain import InputError, make_query
from .ambiguity import (
    build_confirmation_document,
    current_selection_state,
    refusal_document,
)
from .contracts import ConfirmationRefused, parse_answer


class FacetMatch:
    """按维度取值作答，但该取值下仍有多个具体委托。"""

    def __init__(self, option_ids, dimension, value):
        self.option_ids = tuple(option_ids)
        self.dimension = dimension
        self.value = value


def _match_choice(choice, pending):
    options = pending['options']
    by_id = {option['option_id']: option for option in options}

    if choice.option_id:
        if choice.option_id in by_id:
            return by_id[choice.option_id]
        for option in options:
            if option.get('label') == choice.option_id:
                return option
        raise InputError('confirmation answer is not one of the offered options')

    if choice.value:
        if choice.value in by_id:
            return by_id[choice.value]
        for option in options:
            if option.get('label') == choice.value:
                return option
        dimension = choice.dimension or pending.get('dimension') or ''
        field_name = 'category' if dimension == 'category' else 'building'
        matches = [option for option in options if str(option.get(field_name, '')) == choice.value]
        if not matches and dimension in ('category', 'building'):
            matches = [option for option in options
                       if choice.value in (str(option.get('category', '')), str(option.get('building', '')))]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return FacetMatch([option['option_id'] for option in matches], dimension, choice.value)
        raise InputError('confirmation answer does not match any offered choice')

    raise InputError('confirmation answer must select an offered option')


def start_turn(store, opened, raw, principal):
    """首轮（或无答复的新查询）：能识别含糊指代就落一份确认回执。"""
    document = build_confirmation_document(
        raw=raw,
        actor=principal,
        view=opened.snapshot,
        at=opened.normalized.at,
        session=opened.normalized.session,
        turn=opened.normalized.turn,
    )
    if document is None:
        return None
    store.save_confirmation(
        actor=principal.key,
        session=document['session'],
        confirmation_id=document['receipt'],
        cursor=document['cursor'],
        turn=document['turn'],
        dimension=document['question']['dimension'],
        question=document['question'],
        options=document['options'],
        request_body=json.dumps(raw, ensure_ascii=False, sort_keys=True),
        now=document['issued_at'],
    )
    conversation = (document['session'], document['turn'], opened.partition, document['receipt']) \
        if document['session'] else None
    return store.record(
        principal.key,
        document['receipt'],
        opened.snapshot.pickup_revision,
        document,
        conversation,
    )


def _follow_up(desk, store, pending, raw, principal, match, query):
    """维度级答复仍对应多个委托：只再问一个差别（其余候选收敛到该分支）。"""
    view, _latest = store.frame(query.at)
    document = build_confirmation_document(
        raw=json.loads(pending['request_body']),
        actor=principal,
        view=view,
        at=query.at,
        session=query.session,
        turn=query.turn,
        candidate_ids=match.option_ids,
    )
    if document is None:
        # 收敛后只剩一个可选项：直接按该唯一选项签单。
        chosen_id = match.option_ids[0]
        return _sign_for_choice(desk, store, pending, raw, principal, query, chosen_id)
    store.mark_confirmation(principal.key, pending['session'], pending['confirmation_id'],
                           'superseded')
    store.save_confirmation(
        actor=principal.key,
        session=document['session'],
        confirmation_id=document['receipt'],
        cursor=document['cursor'],
        turn=query.turn,
        dimension=document['question']['dimension'],
        question=document['question'],
        options=document['options'],
        request_body=pending['request_body'],
        now=query.at,
    )
    return store.record(
        principal.key,
        document['receipt'],
        view.pickup_revision,
        document,
        (query.session, query.turn, _partition(principal), document['receipt']),
    )


def _partition(principal):
    from ..domain import fingerprint
    return fingerprint([principal.key, principal.operator, sorted(principal.roles)])


def _sign_for_choice(desk, store, pending, answer_raw, principal, query, chosen_id):
    """复核通过后，把答复收敛为选定委托的作用域查询并走标准签单链路。"""
    from ..engine import SearchSession

    view, _latest = store.frame(query.at)
    stored_request = json.loads(pending['request_body'])
    context = stored_request.get('context')
    zone = context.get('zone', '') if isinstance(context, dict) else ''
    code = current_selection_state(view, principal, query.at, chosen_id, zone=zone)
    if code is not None:
        message = {
            'commission-withdrawn': f'选中的委托 {chosen_id} 已撤回，旧选项失效，系统拒绝签单',
            'commission-not-active': f'选中的委托 {chosen_id} 已不在有效时段，旧选项失效',
            'option-not-visible': f'当前身份无权查看委托 {chosen_id}，旧选项失效',
            'commission-on-hold': f'选中的委托 {chosen_id} 处于执行限制中，旧选项失效',
        }.get(code, f'选中的委托 {chosen_id} 已失效，旧选项拒绝使用')
        document = refusal_document(pending, view, chosen_id, code, message)
        store.mark_confirmation(principal.key, pending['session'], pending['confirmation_id'],
                               'refused', chosen=chosen_id)
        raise ConfirmationRefused(code, document)

    resolved = dict(stored_request)
    resolved.update({'session': query.session, 'turn': query.turn, 'at': query.at})
    opened = SearchSession.begin(store, resolved, principal, desk.clock(), scope_ids=(chosen_id,))
    receipt = opened.document(store, principal)
    store.mark_confirmation(principal.key, pending['session'], pending['confirmation_id'],
                           'accepted', chosen=chosen_id, receipt_id=receipt['receipt'])
    return receipt


def answer_turn(desk, raw, principal, choice=None):
    """处理确认轮答复：校验旧选项 → 撤回则拒绝签单 → 否则出装车单回执。"""
    choice = choice or parse_answer(raw)
    if choice is None:
        raise InputError('confirmation answer missing')
    query = make_query(raw, principal, desk.clock())
    if not query.session or query.turn <= 0:
        raise InputError('confirmation answer requires session and positive turn')
    if query.at != desk.clock() and not principal.operator:
        raise InputError('only operators can replay a historical or future view')
    pending = desk.store.latest_confirmation(principal.key, query.session)
    if pending is None:
        raise InputError('no open confirmation for this session')

    matched = _match_choice(choice, pending)
    if isinstance(matched, FacetMatch):
        return _follow_up(desk, desk.store, pending, raw, principal, matched, query)
    chosen_id = matched['option_id']
    return _sign_for_choice(desk, desk.store, pending, raw, principal, query, chosen_id)
