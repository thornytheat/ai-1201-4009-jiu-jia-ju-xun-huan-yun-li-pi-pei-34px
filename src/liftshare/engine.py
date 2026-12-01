from dataclasses import dataclass, replace
from pathlib import Path
from time import time
import json

from .domain import RouteCoordinator, InputError, RevisionConflict, fingerprint, integer, object_value, rows
from .ledger import DispatchRegister
from .pickup_intake import service as intake
from .lift_events import service as sources
from .vehicle_windows import service as recall
from .vehicle_windows.contracts import Lexicon
from .lift_capacity import service as gate
from .route_diversity import service as order
from .loading_sheet import service as dispatch
from .confirmation import service as confirm


@dataclass
class SearchSession:
    requirements: dict
    point: int
    snapshot: object
    normalized: object
    collection: object
    eligible: tuple
    exclusions: dict
    shortlist: tuple
    partition: str

    @classmethod
    def begin(cls, desk, ticket, principal, now, frame_pair=None, scope_ids=None):
        inquiry = object_value(ticket,'search ticket')
        point = integer(inquiry.get('at',now),'as-of time')
        if point != now and not principal.operator:
            raise InputError('only operators can replay a historical or future view')
        view, latest = frame_pair if frame_pair is not None else desk.frame(point)
        partition = fingerprint([principal.key,principal.operator,sorted(principal.roles)])
        prompt = ''
        session, ordinal = inquiry.get('session'),inquiry.get('turn')
        if latest == view.pickup_revision.cursor and isinstance(session,str) and type(ordinal) is int and ordinal>0:
            prompt = desk.contextual_hint(principal.key,session.strip(),ordinal,latest,partition)
        fitted = intake.preflight(inquiry,principal,view,now,prompt)
        register = sources.resolve(view,fitted)
        if scope_ids:
            wanted = frozenset(scope_ids)
            # 答复已锁定具体委托：把该档案的词项并入检索词，避免含糊原文无法命中。
            scope_terms = tuple(dict.fromkeys(
                term for record in register.records if record.key in wanted
                for term in Lexicon.build(record).sentence_terms()))
            if scope_terms:
                fitted = replace(fitted, collection_terms=tuple(
                    dict.fromkeys((*fitted.collection_terms, *scope_terms))))
        eligible, excluded = gate.filter_records(fitted,register,view)
        if scope_ids:
            wanted = frozenset(scope_ids)
            eligible = tuple(record for record in eligible if record.key in wanted)
        similar = recall.retrieve(fitted,register,eligible,view)
        return cls(inquiry,point,view,fitted,register,eligible,excluded,similar,partition)

    def results(self):
        return order.rank(self.normalized,self.shortlist,self.collection,self.snapshot)

    def document(self, storage, principal):
        traced = recall.compare_recall(self.normalized,self.shortlist)
        traced.update(index_digest=recall.index_identity(self.collection,self.eligible))
        output,next_hint = dispatch.finalize(self.normalized,self.results(),self.collection,self.snapshot,traced,self.exclusions)
        ticket_id = dispatch.receipt_identity(self.requirements,self.normalized,self.snapshot.pickup_revision)
        checkpoint = dispatch.seal_receipt(output,ticket_id)
        dialogue = self.normalized.session
        followup = (dialogue,self.normalized.turn,self.partition,next_hint) if dialogue else None
        return storage.record(principal.key,ticket_id,self.snapshot.pickup_revision,checkpoint,followup)

    def inspect(self, principal):
        operational = gate.inspect_gate(self.normalized,self.collection,self.snapshot)
        operational.update(active_withdrawals=gate.hold_overview(self.snapshot,self.point),
                           totals=gate.exclusion_counts(self.collection,self.eligible,self.exclusions))
        return dict(intake=intake.inspect(self.requirements,principal,self.snapshot,self.point),
                    source=sources.inventory(self.snapshot,self.normalized),gate=operational,
                    recall=recall.diagnose(self.normalized,self.collection,self.eligible,self.snapshot),
                    ranking=order.explain_order(self.shortlist,self.results(),self.normalized.limit),
                    released_cursor=self.snapshot.pickup_revision.cursor)


class LiftDesk:
    def __init__(self, path, clock=None):
        self.store = DispatchRegister(path)
        self.clock = clock or (lambda:int(time()))

    def publish(self, packet):
        amendment = object_value(packet,'release request')
        cursor = integer(amendment.get('expected_cursor'),'expected_cursor')
        date = integer(amendment.get('effective',self.clock()),'effective')
        def document(previous):
            return sources.assemble(previous,amendment.get('patch'),date)
        updated = self.store.publish(cursor,date,document)
        return dict(cursor=updated.pickup_revision.cursor,generation=updated.pickup_revision.generation,digest=updated.pickup_revision.digest,
                    quarantined=sources.quarantine_summary(updated))

    def rollback(self, packet):
        roll = object_value(packet,'restoration request')
        restore = self.store.rollback(roll.get('expected_cursor'),roll.get('effective',self.clock()),roll.get('generation'))
        return dict(cursor=restore.pickup_revision.cursor,generation=restore.pickup_revision.generation,digest=restore.pickup_revision.digest)

    def seed(self, sample):
        lead = self.store.status()
        if lead['cursor']:
            return lead
        try:
            self.publish(dict(expected_cursor=0,effective=sample['effective'],patch=sample['initial']))
        except RevisionConflict:
            lead = self.store.status()
            if lead['cursor'] == 0:
                raise
        return self.store.status()

    def decide(self, request, principal):
        raw = object_value(request, 'query')
        choice = confirm.parse_answer(raw)
        if choice is not None and isinstance(raw.get('session'), str) and raw.get('session'):
            return confirm.answer_turn(self, raw, principal, choice)
        opened = SearchSession.begin(self.store, request, principal, self.clock())
        confirmation = confirm.start_turn(self.store, opened, request, principal)
        if confirmation is not None:
            return confirmation
        return opened.document(self.store, principal)

    def diagnostics(self, request, principal):
        if not principal.operator:
            raise InputError('operator authorization required')
        return SearchSession.begin(self.store,request,principal,self.clock()).inspect(principal)

    def batch(self, tickets, principal):
        independent = [object_value(packet,'independent ticket') for packet in rows(tickets,'batch requests',30)]
        if any(item.get('session') for item in independent):
            raise InputError('batch is only for standalone tickets')
        current = self.clock()
        points = {integer(ticket.get('at',current),'at') for ticket in independent}
        readviews = {point:self.store.frame(point) for point in points}
        if len({head for _,head in readviews.values()}) > 1:
            raise RevisionConflict('batch interrupted by a publication')
        active = [SearchSession.begin(self.store,ticket,principal,current,readviews[ticket.get('at',current)]) for ticket in independent]
        receipts = [session.document(self.store,principal) for session in active]
        return dict(results=receipts,reconciliation=dispatch.replay_summary(receipts))


def fixture_at(source):
    with Path(source).open(encoding='utf-8') as file:
        return object_value(json.load(file),'sample work package')


def sample_actor(fixture):
    return RouteCoordinator(key=fixture['actor'],roles=frozenset(fixture['roles']),operator=True)
