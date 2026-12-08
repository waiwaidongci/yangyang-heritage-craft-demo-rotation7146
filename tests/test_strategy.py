from copy import deepcopy
import unittest

from service.domain import strategy
from tests.test_operator import OperatorSetup


class StrategyTests(OperatorSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.dataset = self.preview_data()

    def test_preview_has_concrete_live_candidate(self):
        proof = strategy.preview(self.dataset)
        self.assertEqual(proof['results'][0]['key'], self.alternate)
        self.assertEqual(proof['states'][self.alternate], 'fresh')

    def test_dirty_frame_explicitly_degrades_only_the_affected_source(self):
        dirty = deepcopy(self.dataset)
        dirty['entries'][1]['frame']['schema'] = 77
        proof = strategy.preview(dirty)
        self.assertEqual(proof['states'][self.alternate], 'invalid')
        self.assertEqual(proof['results'][0]['key'], self.base)

    def test_preview_rejects_duplicate_candidate(self):
        repeated = [self.dataset['entries'][0]] * 2
        with self.assertRaises(ValueError):
            strategy.preview({**self.dataset, 'entries': repeated})

    def test_release_threshold_rejects_out_of_range_basis_points(self):
        with self.assertRaises(ValueError):
            strategy.preview({**self.dataset, 'holdout_bp': 10_001})

    def test_publication_labels_are_canonical_unicode(self):
        record = {**self.dataset['entries'][0], 'label': '　ＦＯＯ   Bar  '}
        self.assertEqual(strategy.option(record)['label'], 'foo bar')

    def test_project_specific_filter(self):
        query = {**self.request, **{'previous': ['basket', 'reed-mat']}}
        ranked = strategy.preview({**self.dataset, 'context': query})['results']
        self.assertEqual(ranked[0]['key'] if ranked else None, None)
