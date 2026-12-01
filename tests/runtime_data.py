from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from liftshare.domain import RouteCoordinator, SalvageSnapshot, CollectionEdition, canonical
from liftshare.engine import LiftDesk, fixture_at, sample_actor
from liftshare.pickup_intake.service import prepare
from liftshare.lift_events.service import resolve
from liftshare.vehicle_windows.service import retrieve
from liftshare.lift_capacity.service import filter_records
from liftshare.route_diversity.service import rank


class CaseData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = Path(__file__).resolve().parents[1] / 'sample_data' / 'salvage_pickups.json'
        cls.demo = fixture_at(fixture)

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / 'ops.sqlite'
        self.desk = LiftDesk(self.path, lambda:self.demo['clock'])
        self.desk.seed(self.demo)
        self.actor = sample_actor(self.demo)
        self.request = deepcopy(self.demo['request'])
        self.frame, _ = self.desk.store.frame(self.demo['clock'])
        self.query = prepare(self.request,self.actor,self.frame,self.demo['clock'])
        self.source = resolve(self.frame,self.query)
        self.admitted, self.denials = filter_records(self.query,self.source,self.frame)
        self.offers = retrieve(self.query,self.source,self.admitted,self.frame)
        self.choice = rank(self.query,self.offers,self.source,self.frame)

    def with_state(self, **settings):
        original = self.frame
        state = deepcopy(original.data)
        state.update(settings)
        return SalvageSnapshot(CollectionEdition(original.pickup_revision.cursor,original.pickup_revision.generation,original.pickup_revision.digest),state)

    def public_json(self, value):
        return canonical(value)
