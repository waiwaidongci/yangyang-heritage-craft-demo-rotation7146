from copy import deepcopy
import unittest

from service.domain import editions
from service.errors import ServiceError
from tests.test_operator import OperatorSetup


class EditionTests(OperatorSetup, unittest.TestCase):
    def setUp(self):
        self.start()

    def test_duplicate_source_is_idempotent_and_quarantine_is_recoverable(self):
        first = self.invoke('stage', self.stage)
        self.assertEqual(first, self.invoke('stage', self.stage))
        row, = first['quarantine']
        visible = self.invoke('edition-quarantine', {'edition': first['edition']})
        self.assertEqual(visible['quarantine'], [row])
        self.assertEqual(first['accepted'], 2)

    def test_edition_name_is_immutable(self):
        self.invoke('stage', self.stage)
        different = deepcopy(self.stage)
        different['entries'][0]['label'] = 'updated label'
        with self.assertRaises(ServiceError) as raised:
            self.invoke('stage', different)
        self.assertEqual(raised.exception.code, 'edition_changed')

    def test_backdated_publication_is_rejected(self):
        self.prepare()
        trial = self.invoke('stage', {**self.stage, 'name': 'evening', 'ttl': 30})
        with self.assertRaises(ServiceError) as raised:
            self.invoke('publish', {'edition': trial['edition'], 'epoch': 1, 'at': 79})
        self.assertEqual(raised.exception.code, 'stale_transition')

    def test_history_survives_an_as_of_query_before_activation(self):
        self.prepare()
        with self.app.storage.connection() as db:
            before = editions.by_time(db, {'at': 79})
        self.assertIsNone(before['transition'])
        current = self.invoke('activation-at', {'at': 80})
        self.assertEqual(current['transition']['event_time'], 80)

    def test_a_never_live_edition_cannot_be_restored(self):
        self.prepare()
        staged = self.invoke('stage', {**self.stage, 'name': 'trial'})
        with self.assertRaises(ServiceError) as raised:
            self.invoke('restore-edition', {'edition': staged['edition'], 'epoch': 1, 'at': 100})
        self.assertEqual(raised.exception.code, 'unpublished_restore')

    def test_baseline_must_survive_validation(self):
        with self.assertRaises(ServiceError) as raised:
            self.invoke('stage', {**self.stage, 'baseline': 'dirty-source'})
        self.assertEqual(raised.exception.status, 422)
