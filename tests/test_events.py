import unittest

from service.domain import events, strategy
from service.errors import ServiceError
from tests.test_operator import OperatorSetup


class EventsTests(OperatorSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.prepare()
        self.feed()
        self.decision = self.invoke('decide', self.request)
        self.result = {'receipt': self.request['receipt'], 'event': 'accepted-1', 'at': 112, 'received': 114,
                       'label': strategy.LABELS[0]}

    def test_segment_rate_shrinks_to_prior_when_no_segment_labels(self):
        rate, count = events.segment_rate({'all': {'good': 6, 'bad': 2}}, 'other', ('good', 'bad'))
        self.assertEqual(count, 0)
        self.assertAlmostEqual(rate, 7 / 11)

    def test_duplicate_label_cannot_be_rewritten(self):
        result = self.invoke('feedback', self.result)
        self.assertTrue(result['recorded'])
        self.assertFalse(self.invoke('feedback', self.result)['recorded'])
        with self.assertRaises(ServiceError) as raised:
            self.invoke('feedback', {**self.result, 'label': strategy.LABELS[1]})
        self.assertEqual(raised.exception.code, 'outcome_clash')

    def test_feedback_seen_only_after_received_time(self):
        self.invoke('feedback', self.result)
        samples = {'scope': self.request['scope'], 'epoch': 1, 'at': self.result['received']-1}
        self.assertEqual(self.invoke('sample-outcomes', samples)['items'][0]['state'], 'pending')
        samples['at'] += 1
        self.assertEqual(self.invoke('sample-outcomes', samples)['items'][0]['state'], 'labeled')

    def test_late_arrival_is_rejected_at_close(self):
        with self.assertRaises(ServiceError) as raised:
            self.invoke('feedback', {**self.result, 'received': 110 + 2 * strategy.WINDOW})
        self.assertEqual(raised.exception.code, 'ingest_closed')
        record = self.invoke('read-feedback-timeline', {'receipt': self.request['receipt']})
        self.assertIsNone(record['timeline']['event'])

    def test_elapsed_boundary_is_half_open(self):
        at = 110 + strategy.WINDOW
        with self.assertRaises(ServiceError) as raised:
            self.invoke('feedback', {**self.result, 'at': at, 'received': at})
        self.assertEqual(raised.exception.code, 'window_closed')

    def test_pending_late_and_closed_cases_are_distinct_to_operator(self):
        read = lambda at: self.invoke('unresolved-feedback', {'scope': self.request['scope'], 'until': at})['items'][0]['state']
        self.assertEqual(read(111), 'open')
        self.assertEqual(read(110 + strategy.WINDOW), 'late_only')
        self.assertEqual(read(110 + 2*strategy.WINDOW), 'closed_without_label')
