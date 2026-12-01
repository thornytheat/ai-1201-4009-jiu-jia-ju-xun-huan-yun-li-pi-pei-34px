"""M7 含糊指代确认回执的规则测试。

覆盖任务契约：
- “那边的柜子”触发单一差别问题的确认回执，回执带各解读的装车结果与剩余时间；
- 选项只来自当前身份有权查看的家具，越权档案只计数、不出现在任何输出中；
- 品类/楼栋哪一个先问，由装车结果分离度、答案数量与剩余时间决定；
- 解读会派出不同家具时，答复前不出装车单；
- 答复选中的委托已撤回/被限制/越权时，旧选项失效，系统拒绝签单（HTTP 409）。
"""
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

from liftshare.domain import RouteCoordinator, InputError, canonical
from liftshare.engine import LiftDesk
from liftshare.api import server, credentials
from liftshare.confirmation import parse_answer
from liftshare.confirmation.contracts import ConfirmationRefused
from liftshare.confirmation.ambiguity import build_confirmation_document, detect_vague
from liftshare.confirmation.contracts import ConfirmationPolicy

CLOCK = 12000
CONTEXT = {
    'window': [12120, 15600],
    'requested': 1,
    'required': ['blanket'],
    'vehicle_volume': 950,
    'vehicle_mass': 90,
    'door_width_cm': 92,
}


def cabinet(id_, label, group, zone, *, roles=(), slot=(12200, 14000),
            volume=500, mass=50, width=90, side=80, tags=('柜子', '实木')):
    return {
        'id': id_,
        'label': label,
        'group': group,
        'text': label,
        'tags': list(tags),
        'roles': list(roles),
        'begin': 0,
        'until': 10 ** 9,
        'updated': CLOCK - 100,
        'meta': {
            'capacity': 2,
            'reserved': 0,
            'handles': ['blanket'],
            'slot': [slot[0], slot[1]],
            'collection_code': id_.upper().replace('-', '_'),
            'volume_l': volume,
            'mass_kg': mass,
            'lift_width_cm': width,
            'short_side_cm': side,
            'zone': zone,
        },
    }


def wardrobe_3():
    return cabinet('cab-3', '3栋 实木衣柜', 'wardrobe', '3号楼',
                   slot=(12200, 14000), volume=600, mass=60, side=80)


def chest_1_tight():
    # 时段 12100-12250：在 CLOCK=12000 时只剩 250 秒，短于默认一轮 300 秒。
    return cabinet('cab-1', '1栋 实木斗柜', 'chest', '1号楼',
                   slot=(12100, 12250), volume=320, mass=42, side=70)


def secret_3():
    return cabinet('cab-secret', '3栋 涉密书柜', 'bookcase', '3号楼',
                  roles=['backoffice'], slot=(12200, 14000), volume=300, mass=30, side=60)


def make_desk(records=None, config=None, actor_key='dispatch-1', roles=('logistics',)):
    scratch = TemporaryDirectory()
    desk = LiftDesk(Path(scratch.name) / 'confirm.sqlite', lambda: CLOCK)
    patch = {'records': deepcopy(records if records is not None else [wardrobe_3(), chest_1_tight(), secret_3()]),
             'config': config or {}}
    desk.publish({'expected_cursor': 0, 'effective': CLOCK - 400, 'patch': patch})
    actor = RouteCoordinator(actor_key, frozenset(roles), True)
    return scratch, desk, actor


def ticket(session='cab-s1', turn=1, text='那边的柜子', answer=None, at=CLOCK, context=None):
    body = {'text': text, 'session': session, 'turn': turn, 'at': at, 'limit': 5,
            'context': deepcopy(context if context is not None else CONTEXT)}
    if answer is not None:
        body['answer'] = answer
    return body


def publish_withdrawal(desk, target='cab-3', expected_cursor=1, at=CLOCK):
    return desk.publish({'expected_cursor': expected_cursor, 'effective': at,
                         'patch': {'changes': [{'id': target, 'at': at, 'action': 'withdraw'}]}})


class TestVagueDetection(unittest.TestCase):
    def test_detect_deictic_and_head_noun(self):
        policy = ConfirmationPolicy.from_frame(
            type('F', (), {'data': {'config': {}}})())
        vague = detect_vague('  那边的柜子  ', policy)
        self.assertIsNotNone(vague)
        self.assertEqual(vague.marker, '那边')
        self.assertEqual(vague.noun, '柜子')
        self.assertIn('柜', vague.strong_terms)
        self.assertIsNone(detect_vague('solid wood bench', policy))

    def test_parse_answer_aliases(self):
        self.assertEqual(parse_answer({'answer': {'option_id': 'cab-3'}}).option_id, 'cab-3')
        self.assertEqual(parse_answer({'option_id': 'cab-1'}).option_id, 'cab-1')
        self.assertEqual(parse_answer({'choice': 'cab-2'}).value, 'cab-2')
        self.assertEqual(parse_answer({'context': {'answer': 'cab-3'}}).value, 'cab-3')
        self.assertIsNone(parse_answer({'text': '那边的柜子'}))


class TestConfirmationReceipt(unittest.TestCase):
    def test_turn_one_returns_single_question_receipt_with_evidence(self):
        scratch, desk, actor = make_desk()
        self.addCleanup(scratch.cleanup)
        receipt = desk.decide(ticket(), actor)

        self.assertEqual(receipt['status'], 'confirmation-required')
        self.assertEqual(receipt['kind'], 'confirmation-receipt')
        self.assertTrue(receipt['receipt'])
        self.assertEqual(receipt['cursor'], 1)
        question = receipt['question']
        # 一次只问一个差别：只有一个问题、一个维度。
        self.assertEqual(question['dimension'], 'category')
        self.assertEqual(question['single_difference'], 'category')
        self.assertIn('品类', question['prompt'])
        self.assertEqual(question['option_count'], 2)
        self.assertEqual({o['option_id'] for o in question['options']}, {'cab-1', 'cab-3'})
        # 越权档案不计入数量，也不泄漏标识。
        self.assertEqual(receipt['excluded_unauthorized_count'], 1)
        self.assertNotIn('cab-secret', canonical(receipt))
        # 每个意思都有装车结果与剩余时间。
        by_id = {item['option_id']: item for item in receipt['interpretations']}
        self.assertEqual(set(by_id), {'cab-1', 'cab-3'})
        for item in receipt['interpretations']:
            self.assertIn(item['loading']['status'], ('stage-shared-vehicle', 'manual-review'))
            self.assertIsInstance(item['remaining_seconds'], int)
            self.assertIsNotNone(item['deadline_at'])
        strategy = receipt['strategy']
        self.assertTrue(strategy['loading_divergent'])
        self.assertEqual(strategy['min_remaining_seconds'], 250)
        self.assertTrue(strategy['time_pressure'])
        self.assertFalse(strategy['one_round_affordable'])
        axes = {axis['dimension']: axis for axis in strategy['axes']}
        self.assertEqual(axes['category']['distinct_values'], 2)
        self.assertEqual(axes['building']['distinct_values'], 2)
        # 答复前不出装车单：没有签单回执的操作检查与顶层 items。
        self.assertNotIn('operational_checks', receipt)
        self.assertNotIn('shift_readiness', receipt)
        self.assertFalse(receipt['audit']['signable'])
        self.assertTrue(receipt['audit_state']['awaiting_confirmation'])

    def test_only_building_axis_varies_asks_building(self):
        records = [
            cabinet('cab-a', '3栋 实木柜子', 'cabinet', '3号楼'),
            cabinet('cab-b', '1栋 实木柜子', 'cabinet', '1号楼',
                    slot=(12100, 14000)),
        ]
        scratch, desk, actor = make_desk(records)
        self.addCleanup(scratch.cleanup)
        receipt = desk.decide(ticket(), actor)
        self.assertEqual(receipt['question']['dimension'], 'building')
        self.assertEqual([f['value'] for f in receipt['question']['facet_choices']],
                         ['1号楼', '3号楼'])
        axes = {axis['dimension']: axis for axis in receipt['strategy']['axes']}
        self.assertEqual(axes['category']['distinct_values'], 1)
        self.assertEqual(axes['building']['distinct_values'], 2)

    def test_only_category_axis_varies_asks_category(self):
        records = [
            cabinet('cab-a', '3栋 实木衣柜', 'wardrobe', '3号楼'),
            cabinet('cab-b', '3栋 实木斗柜', 'chest', '3号楼',
                    slot=(12100, 14000)),
        ]
        scratch, desk, actor = make_desk(records)
        self.addCleanup(scratch.cleanup)
        receipt = desk.decide(ticket(), actor)
        self.assertEqual(receipt['question']['dimension'], 'category')
        self.assertEqual([f['value'] for f in receipt['question']['facet_choices']],
                         ['chest', 'wardrobe'])

    def test_fewer_answer_values_break_tie_after_loading_separation(self):
        records = [
            cabinet('cab-3', '3栋 实木衣柜', 'wardrobe', '3号楼'),
            cabinet('cab-1', '1栋 实木斗柜', 'chest', '1号楼', slot=(12100, 12200)),
            cabinet('cab-2', '2栋 实木书柜', 'chest', '2号楼', slot=(12300, 15000)),
        ]
        scratch, desk, actor = make_desk(records)
        self.addCleanup(scratch.cleanup)
        receipt = desk.decide(ticket(), actor)
        # 品类只有 2 个取值、楼栋有 3 个；分离度相同时优先“好答”的少选项轴。
        self.assertEqual(receipt['question']['dimension'], 'category')
        self.assertEqual(receipt['strategy']['decision_reason'], 'loading-result-divergence')
        self.assertEqual(receipt['strategy']['min_remaining_seconds'], 200)
        self.assertTrue(receipt['strategy']['time_pressure'])

    def test_round_trip_config_relaxes_time_pressure(self):
        scratch, desk, actor = make_desk(config={'confirmation': {'round_trip_seconds': 100}})
        self.addCleanup(scratch.cleanup)
        receipt = desk.decide(ticket(), actor)
        self.assertFalse(receipt['strategy']['time_pressure'])
        self.assertTrue(receipt['strategy']['one_round_affordable'])

    def test_disabled_confirmation_falls_back_to_normal_plan(self):
        scratch, desk, actor = make_desk(config={'confirmation': {'enabled': False}})
        self.addCleanup(scratch.cleanup)
        receipt = desk.decide(ticket(), actor)
        self.assertNotEqual(receipt['status'], 'confirmation-required')
        self.assertIn(receipt['status'], ('stage-shared-vehicle', 'manual-review'))

    def test_role_scoping_changes_option_set(self):
        records = [
            cabinet('pub-cab', '大厅 公用柜子', 'cabinet', '大堂', roles=[]),
            cabinet('log-cab', '物流 柜子', 'cabinet', '物流区', roles=['logistics']),
            cabinet('back-cab-1', '后台 柜子甲', 'cabinet', '后台A', roles=['backoffice']),
            cabinet('back-cab-2', '后台 柜子乙', 'cabinet', '后台B', roles=['backoffice']),
        ]
        scratch, desk, _actor = make_desk(records, actor_key='log-desk', roles=('logistics',))
        self.addCleanup(scratch.cleanup)
        frame, _ = desk.store.frame(CLOCK)
        logistics = RouteCoordinator('log-desk', frozenset({'logistics'}), True)
        doc_log = build_confirmation_document(
            raw=ticket(), actor=logistics, view=frame, at=CLOCK, session='s', turn=1)
        self.assertEqual({o['option_id'] for o in doc_log['options']}, {'pub-cab', 'log-cab'})
        self.assertEqual(doc_log['excluded_unauthorized_count'], 2)
        backoffice = RouteCoordinator('back-desk', frozenset({'backoffice'}), True)
        doc_back = build_confirmation_document(
            raw=ticket(), actor=backoffice, view=frame, at=CLOCK, session='s', turn=1)
        # roles=[] 是公开档案，对所有身份可见；后台身份还能看到两份后台档案。
        self.assertEqual({o['option_id'] for o in doc_back['options']},
                         {'pub-cab', 'back-cab-1', 'back-cab-2'})
        self.assertEqual(doc_back['excluded_unauthorized_count'], 1)
        self.assertNotIn('log-cab', canonical(doc_back))

    def test_repeat_turn_one_is_idempotent_and_survives_restart(self):
        scratch, desk, actor = make_desk()
        self.addCleanup(scratch.cleanup)
        first = desk.decide(ticket(), actor)
        second = desk.decide(deepcopy(ticket()), actor)
        self.assertEqual(second, first)
        restarted = LiftDesk(desk.store.path, lambda: CLOCK)
        third = restarted.decide(deepcopy(ticket()), actor)
        self.assertEqual(third, first)


class TestConfirmationAnswer(unittest.TestCase):
    def test_valid_option_issues_loading_sheet_for_selected_furniture(self):
        scratch, desk, actor = make_desk()
        self.addCleanup(scratch.cleanup)
        opened = desk.decide(ticket(), actor)
        self.assertEqual(opened['status'], 'confirmation-required')
        plan = desk.decide(ticket(turn=2, answer={'option_id': 'cab-3'}), actor)
        self.assertEqual(plan['status'], 'stage-shared-vehicle')
        self.assertEqual([item['id'] for item in plan['items']], ['cab-3'])
        self.assertTrue(plan['receipt'])
        pending = desk.store.latest_confirmation('dispatch-1', 'cab-s1')
        self.assertEqual(pending['status'], 'accepted')
        self.assertEqual(pending['chosen'], 'cab-3')
        self.assertEqual(pending['receipt_id'], plan['receipt'])

    def test_bare_string_and_top_level_alias_answers(self):
        scratch, desk, actor = make_desk()
        self.addCleanup(scratch.cleanup)
        desk.decide(ticket(session='s-string'), actor)
        plan = desk.decide(ticket(session='s-string', turn=2, answer='cab-1'), actor)
        self.assertEqual([item['id'] for item in plan['items']], ['cab-1'])

        desk.decide(ticket(session='s-alias'), actor)
        alias_body = ticket(session='s-alias', turn=2)
        alias_body['option_id'] = 'cab-3'
        plan2 = desk.decide(alias_body, actor)
        self.assertEqual([item['id'] for item in plan2['items']], ['cab-3'])

    def test_facet_value_answer_with_unique_record_signs_it(self):
        scratch, desk, actor = make_desk()
        self.addCleanup(scratch.cleanup)
        desk.decide(ticket(session='s-facet'), actor)
        plan = desk.decide(ticket(session='s-facet', turn=2,
                                  answer={'dimension': 'building', 'value': '3号楼'}), actor)
        self.assertEqual(plan['status'], 'stage-shared-vehicle')
        self.assertEqual([item['id'] for item in plan['items']], ['cab-3'])

    def test_facet_answer_with_many_matches_asks_one_more_difference(self):
        records = [
            cabinet('cab-w3', '3栋 实木衣柜', 'wardrobe', '3号楼'),
            cabinet('cab-c1', '1栋 实木斗柜', 'chest', '1号楼', slot=(12100, 14000)),
            cabinet('cab-c2', '2栋 实木斗柜', 'chest', '2号楼', slot=(12300, 15000)),
        ]
        scratch, desk, actor = make_desk(records)
        self.addCleanup(scratch.cleanup)
        first = desk.decide(ticket(session='s-two'), actor)
        # 品类 2 个取值 vs 楼栋 3 个：第一轮只问品类，chest 分支含两件委托。
        self.assertEqual(first['question']['dimension'], 'category')
        chest = next(f for f in first['question']['facet_choices'] if f['value'] == 'chest')
        self.assertEqual(set(chest['option_ids']), {'cab-c1', 'cab-c2'})

        followup = desk.decide(ticket(session='s-two', turn=2,
                                      answer={'dimension': 'category', 'value': 'chest'}), actor)
        self.assertEqual(followup['status'], 'confirmation-required')
        self.assertEqual(followup['question']['dimension'], 'building')
        self.assertEqual({o['option_id'] for o in followup['options']}, {'cab-c1', 'cab-c2'})
        old = desk.store.latest_confirmation('dispatch-1', 's-two')
        # 最新一轮是楼栋问题；旧确认被标记为 superseded。
        self.assertEqual(old['dimension'], 'building')

        plan = desk.decide(ticket(session='s-two', turn=3,
                                  answer={'dimension': 'building', 'value': '2号楼'}), actor)
        self.assertEqual(plan['status'], 'stage-shared-vehicle')
        self.assertEqual([item['id'] for item in plan['items']], ['cab-c2'])

    def test_answer_unknown_option_is_rejected(self):
        scratch, desk, actor = make_desk()
        self.addCleanup(scratch.cleanup)
        desk.decide(ticket(session='s-bad'), actor)
        with self.assertRaisesRegex(InputError, 'not one of the offered options'):
            desk.decide(ticket(session='s-bad', turn=2, answer={'option_id': 'ghost'}), actor)

    def test_withdrawn_selected_commission_refuses_signing(self):
        scratch, desk, actor = make_desk()
        self.addCleanup(scratch.cleanup)
        desk.decide(ticket(session='s-wd'), actor)
        publish_withdrawal(desk, 'cab-3', expected_cursor=1)
        with self.assertRaises(ConfirmationRefused) as caught:
            desk.decide(ticket(session='s-wd', turn=2, answer={'option_id': 'cab-3'}), actor)
        refusal = caught.exception
        self.assertEqual(refusal.reason, 'commission-withdrawn')
        self.assertEqual(refusal.document['status'], 'signing-refused')
        self.assertEqual(refusal.document['code'], 'commission-withdrawn')
        self.assertEqual(refusal.document['option_id'], 'cab-3')
        self.assertIn('cab-3', refusal.document['offered_option_ids'])
        pending = desk.store.latest_confirmation('dispatch-1', 's-wd')
        self.assertEqual(pending['status'], 'refused')

    def test_other_still_valid_option_in_same_session_can_sign(self):
        scratch, desk, actor = make_desk()
        self.addCleanup(scratch.cleanup)
        desk.decide(ticket(session='s-mix'), actor)
        publish_withdrawal(desk, 'cab-3', expected_cursor=1)
        with self.assertRaises(ConfirmationRefused):
            desk.decide(ticket(session='s-mix', turn=2, answer={'option_id': 'cab-3'}), actor)
        # 旧回执中的另一个委托仍然有效：按答复逐条复核，不做静默替换。
        plan = desk.decide(ticket(session='s-mix', turn=3, answer={'option_id': 'cab-1'}), actor)
        self.assertEqual(plan['status'], 'stage-shared-vehicle')
        self.assertEqual([item['id'] for item in plan['items']], ['cab-1'])

    def test_active_hold_on_selected_commission_refuses(self):
        scratch, desk, actor = make_desk()
        self.addCleanup(scratch.cleanup)
        desk.decide(ticket(session='s-hold'), actor)
        desk.publish({'expected_cursor': 1, 'effective': CLOCK,
                      'patch': {'holds': [{'id': 'cab-3', 'begin': CLOCK - 1,
                                           'until': CLOCK + 3600, 'reason': 'control desk hold'}]}})
        with self.assertRaises(ConfirmationRefused) as caught:
            desk.decide(ticket(session='s-hold', turn=2, answer={'option_id': 'cab-3'}), actor)
        self.assertEqual(caught.exception.reason, 'commission-on-hold')

    def test_role_revocation_on_selected_commission_refuses(self):
        scratch, desk, actor = make_desk()
        self.addCleanup(scratch.cleanup)
        desk.decide(ticket(session='s-role'), actor)
        updated = wardrobe_3()
        updated['roles'] = ['backoffice']
        desk.publish({'expected_cursor': 1, 'effective': CLOCK,
                      'patch': {'changes': [{'id': 'cab-3', 'at': CLOCK, 'action': 'upsert',
                                             'record': updated}]}})
        with self.assertRaises(ConfirmationRefused) as caught:
            desk.decide(ticket(session='s-role', turn=2, answer={'option_id': 'cab-3'}), actor)
        self.assertEqual(caught.exception.reason, 'option-not-visible')

    def test_answer_without_open_session_is_rejected(self):
        scratch, desk, actor = make_desk()
        self.addCleanup(scratch.cleanup)
        with self.assertRaisesRegex(InputError, 'no open confirmation'):
            desk.decide(ticket(session='s-none', turn=2, answer={'option_id': 'cab-3'}), actor)


class TestHttpConfirmationFlow(unittest.TestCase):
    def start_server(self, desk, demo):
        accounts = credentials({}, demo)
        instance = server(desk, accounts, '127.0.0.1', 0)
        worker = Thread(target=instance.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
        worker.start()
        self.addCleanup(instance.server_close)
        self.addCleanup(worker.join, 3)
        self.addCleanup(instance.shutdown)
        return instance

    def post(self, service, suffix, body, key='field-demo-local'):
        request = Request(f'http://127.0.0.1:{service.server_port}{suffix}',
                          data=json.dumps(body).encode(),
                          headers={'Content-Type': 'application/json',
                                   'Authorization': f'Bearer {key}'})
        opener = build_opener(ProxyHandler({}))
        try:
            response = opener.open(request, timeout=3)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def test_http_receipt_answer_and_withdrawal_conflict(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        desk = LiftDesk(Path(scratch.name) / 'http.sqlite', lambda: CLOCK)
        desk.publish({'expected_cursor': 0, 'effective': CLOCK - 400,
                      'patch': {'records': [wardrobe_3(), chest_1_tight(), secret_3()]}})
        demo = {'actor': 'http-desk', 'roles': ['logistics'], 'clock': CLOCK}
        service = self.start_server(desk, demo)

        status, first = self.post(service, '/load-plan', ticket(session='http-s1'))
        self.assertEqual(status, 200)
        self.assertEqual(first['status'], 'confirmation-required')
        self.assertEqual({o['option_id'] for o in first['options']}, {'cab-1', 'cab-3'})

        # 语义别名端点同样进入确认流程。
        alias_status, alias = self.post(service, '/load-plan/confirm', ticket(session='http-alias'))
        self.assertEqual(alias_status, 200)
        self.assertEqual(alias['status'], 'confirmation-required')

        status, plan = self.post(service, '/load-plan',
                                 ticket(session='http-s1', turn=2, answer={'option_id': 'cab-3'}))
        self.assertEqual(status, 200)
        self.assertEqual(plan['status'], 'stage-shared-vehicle')
        self.assertEqual([i['id'] for i in plan['items']], ['cab-3'])

        pub_status, published = self.post(service, '/publications',
                                          {'expected_cursor': 1, 'effective': CLOCK,
                                           'patch': {'changes': [{'id': 'cab-3', 'at': CLOCK,
                                                                  'action': 'withdraw'}]}})
        self.assertEqual(pub_status, 201, published)
        # 新会话再走一轮：cab-3 已不在档案中；直接对旧会话提交已撤回选项 → 409 拒签。
        status, refusal = self.post(service, '/load-plan',
                                   ticket(session='http-s1', turn=3, answer={'option_id': 'cab-3'}))
        self.assertEqual(status, 409)
        self.assertEqual(refusal['status'], 'signing-refused')
        self.assertEqual(refusal['code'], 'commission-withdrawn')

        status, _unauth = self.post(service, '/load-plan', ticket(session='http-x'), key='bad-token')
        self.assertEqual(status, 401)


if __name__ == '__main__':
    unittest.main()
