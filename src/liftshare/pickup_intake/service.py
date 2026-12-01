from dataclasses import replace
from ..domain import InputError, make_query, tokens
from .contracts import QueryBudget, operating_context
from .interpretation import diagnostics, interpret


class Intake:
    def __init__(self, release, clock):
        self.release = release
        self.clock = clock
        self.rules = QueryBudget.for_search(release)

    def analyze(self, submitted, operator, prior):
        original = make_query(submitted,operator,self.clock,context_transform=operating_context)
        offsets = [[span.start,span.end] for span in tokens(original.text)]
        reading, loading_requirements = interpret(original,self.release,prior)
        self.rules.enforce(original,reading,len(offsets))
        qualified = replace(original,collection_terms=reading.words,route_notes=reading.route_notes)
        return replace(qualified,loading_requirements=loading_requirements | {'_source_spans':offsets})


def prepare(raw, actor, frame, now, hint=''):
    return Intake(frame,now).analyze(raw,actor,hint)


def inspect(raw, actor, frame, now):
    ready = Intake(frame,now).analyze(raw,actor,'')
    envelope = {'requested_at':ready.at,'edition_digest':frame.pickup_revision.digest}
    envelope.update({'notes':ready.route_notes,'search_terms':ready.collection_terms,'source_spans':ready.loading_requirements['_source_spans']})
    envelope['interpretation'] = diagnostics(ready,frame)
    return envelope


def preflight(raw, actor, frame, now, hint=''):
    subject = Intake(frame,now).analyze(raw,actor,hint)
    if not diagnostics(subject,frame).get('fits_question_budget',True):
        raise InputError('independent question limit exceeded')
    return subject
