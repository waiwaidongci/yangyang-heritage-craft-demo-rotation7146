import unittest

from service.domain import live_sources
from service.errors import ServiceError
from tests.test_operator import OperatorSetup


class SourcesTests(OperatorSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.prepare()
        self.feed()
        self.scope = self.request['scope']
        self.original = self.frames[1]

    def status(self, at):
        with self.app.storage.connection() as db:
            return live_sources.view(db, self.scope, self.alternate, at, 60)

    def test_source_snapshot_uses_latest_binding_at_requested_time(self):
        self.invoke('bind', {'scope': self.scope, 'key': self.alternate, 'expected_generation': 1, 'at': 120})
        self.assertEqual(self.status(119)['generation'], 1)
        self.assertEqual((self.status(120)['generation'], self.status(120)['state']), (2, 'missing'))

    def test_non_finite_or_unrecognized_protocol_is_quarantined(self):
        result = self.invoke('observe', {**self.original, 'sequence': 2, 'schema': 17})
        self.assertEqual(result['recorded'], 'quarantined')
        self.assertEqual(self.status(100)['state'], 'invalid')
        self.assertEqual(self.status(100)['values'], {})

    def test_real_frame_cannot_rewind_source_at(self):
        with self.assertRaises(ServiceError) as raised:
            self.invoke('observe', {**self.original, 'sequence': 2, 'at': 99})
        self.assertEqual(raised.exception.code, 'out_of_order')

    def test_same_sequence_replays_but_changed_schema_conflicts(self):
        self.assertTrue(self.invoke('observe', self.original)['reused'])
        with self.assertRaises(ServiceError) as raised:
            self.invoke('observe', {**self.original, 'schema': 17})
        self.assertEqual(raised.exception.code, 'reused_frame')

    def test_legacy_observation_expiry_is_inclusive_at_ttl(self):
        self.assertEqual(self.status(160)['state'], 'fresh')
        self.assertEqual(self.status(161)['state'], 'stale')

    def test_unlisted_source_binding_stays_visible_only_in_coverage(self):
        self.invoke('bind', {'scope': self.scope, 'key': 'spare', 'expected_generation': 0, 'at': 120})
        stats = self.invoke('source-readiness', {'scope': self.scope, 'at': 121})
        self.assertEqual(stats['unlisted'], ['spare'])
        self.assertEqual(set(stats['states']['fresh']), {self.base, self.alternate})
