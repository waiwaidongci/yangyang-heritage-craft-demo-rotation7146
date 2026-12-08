import unittest

from service.domain import dispatch, strategy
from service.errors import ServiceError
from tests.test_operator import OperatorSetup


class DispatchTests(OperatorSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.prepare()
        self.feed()

    def test_receipt_is_reusable_for_identical_inputs(self):
        got = self.invoke('decide', self.request)
        self.assertFalse(got['reused'])
        self.assertEqual(got['selected'], self.alternate)
        self.assertTrue(self.invoke('decide', self.request)['reused'])

    def test_receipt_cannot_be_reused_by_another_collection_scope(self):
        self.invoke('decide', self.request)
        with self.assertRaises(ServiceError) as raised:
            self.invoke('decide', {**self.request, 'scope': 'other-surfaces'})
        self.assertEqual(raised.exception.code, 'receipt_collision')

    def test_live_state_change_invalidates_selection(self):
        self.invoke('decide', self.request)
        frame = self.frames[1]
        self.invoke('observe', {**frame, 'sequence': 2, 'schema': 77, 'at': 108})
        with self.assertRaises(ServiceError) as raised:
            self.invoke('decide', self.request)
        self.assertEqual(raised.exception.code, 'receipt_invalidated')
        inspect = self.invoke('compare-receipt-inputs', {'receipt': self.request['receipt'], 'at': 112})
        self.assertEqual(inspect['affected_candidates'], [self.alternate])

    def test_receipt_validation_rejects_unscoped_request(self):
        with self.assertRaises(ValueError):
            dispatch.parse({**self.request, 'scope': '*wild*'}, strategy)

    def test_expected_head_time_is_enforced(self):
        with self.assertRaises(ServiceError) as raised:
            self.invoke('decide', {**self.request, 'at': 79})
        self.assertEqual(raised.exception.code, 'request_before_head')

    def test_disabled_sources_return_no_admissible_records(self):
        for key in (self.base, self.alternate):
            self.invoke('bind', {'scope': self.request['scope'], 'key': key, 'expected_generation': 1,
                                 'enabled': False, 'at': 109})
        output = self.invoke('decide', self.request)
        self.assertIsNone(output['selected'])
        self.assertEqual(output['results'], [])
