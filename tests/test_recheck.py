from concurrent.futures import ThreadPoolExecutor
import unittest

from service.domain import dispatch, strategy
from service.errors import ServiceError
from tests.test_operator import OperatorSetup


class RecheckTests(OperatorSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.prepare()
        self.feed()
        self.decision = self.invoke('decide', self.request)

    def recheck(self, receipt=None, at=130, **overrides):
        data = {**self.request, 'receipt': receipt or self.request['receipt'], 'at': at, **overrides}
        return self.invoke('recheck', data)

    def leave_early(self, receipt, event):
        return self.invoke('feedback', {'receipt': receipt, 'event': event, 'at': 112, 'received': 114,
                                        'label': strategy.LABELS[1]})

    def disable(self, key, at=109):
        self.invoke('bind', {'scope': self.request['scope'], 'key': key, 'expected_generation': 1,
                             'enabled': False, 'at': at})

    def receipt_count(self):
        with self.app.storage.connection() as db:
            return db.execute('SELECT count(*) FROM dispatch_receipt').fetchone()[0]

    def test_late_feedback_that_only_reranks_keeps_the_standing_continuation(self):
        self.leave_early(self.request['receipt'], 'left-0')
        for number in range(1, 4):
            receipt = f'extra-{number}'
            self.invoke('decide', {**self.request, 'receipt': receipt})
            self.leave_early(receipt, f'left-{number}')
        outcome = self.recheck(at=130)
        self.assertEqual(outcome['status'], 'kept')
        self.assertIsNone(outcome['successor'])
        self.assertEqual(outcome['selected'], self.base)
        self.assertEqual(outcome['results'][0]['key'], self.base)
        self.assertIn(self.alternate, [row['key'] for row in outcome['results']])
        self.assertFalse(outcome['reused'])
        replay = self.recheck(at=130)
        self.assertTrue(replay['reused'])
        self.assertEqual(replay['status'], 'kept')
        view = self.invoke('read-decision-receipt', {'receipt': self.request['receipt']})
        self.assertEqual(view['recheck'], {'status': 'kept', 'successor': None, 'at': 130})
        self.assertEqual(self.receipt_count(), 4)

    def test_unfulfillable_continuation_is_explicitly_reissued_once(self):
        self.disable(self.alternate)
        successor = dispatch.successor_id(self.request['receipt'])
        outcome = self.recheck(at=120)
        self.assertEqual(outcome['status'], 'superseded')
        self.assertEqual(outcome['successor'], successor)
        self.assertEqual(outcome['selected'], self.base)
        self.assertEqual(outcome['sources'][self.alternate]['state'], 'disabled')
        replay = self.recheck(at=120)
        self.assertTrue(replay['reused'])
        self.assertEqual(replay['successor'], successor)
        view = self.invoke('read-decision-receipt', {'receipt': self.request['receipt']})
        self.assertEqual(view['recheck'], {'status': 'superseded', 'successor': successor, 'at': 120})
        reissued = self.invoke('read-decision-receipt', {'receipt': successor})
        self.assertEqual(reissued['receipt']['selected'], self.base)
        self.assertIsNone(reissued['recheck'])
        feedback = self.invoke('feedback', {'receipt': successor, 'event': 'succ-1', 'at': 122,
                                            'received': 123, 'label': strategy.LABELS[0]})
        self.assertTrue(feedback['recorded'])
        self.assertEqual(feedback['item'], self.base)
        chain = self.recheck(receipt=successor, at=125)
        self.assertEqual(chain['status'], 'kept')
        self.assertEqual(self.receipt_count(), 2)
        with self.assertRaises(ServiceError) as raised:
            self.recheck(at=121)
        self.assertEqual(raised.exception.code, 'recheck_closed')

    def test_simultaneous_identical_rechecks_issue_one_successor(self):
        self.disable(self.alternate)
        data = {**self.request, 'at': 120}
        action = strategy.ACTIONS['recheck']
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.app.dispatch(action, data), range(8)))
        self.assertEqual(sum(not result['reused'] for result, _ in results), 1)
        self.assertEqual({result['successor'] for result, _ in results},
                         {dispatch.successor_id(self.request['receipt'])})
        self.assertEqual(self.receipt_count(), 2)

    def test_competing_rechecks_never_create_a_second_continuation(self):
        self.disable(self.alternate)
        action = strategy.ACTIONS['recheck']

        def attempt(at):
            try:
                return self.app.dispatch(action, {**self.request, 'at': at})[0]
            except ServiceError as exc:
                return exc

        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(attempt, [120, 121] * 4))
        errors = [item for item in outcomes if isinstance(item, ServiceError)]
        issued = [item for item in outcomes if not isinstance(item, ServiceError) and not item['reused']]
        self.assertEqual(len(issued), 1)
        self.assertTrue(errors)
        self.assertEqual({exc.code for exc in errors}, {'recheck_closed'})
        self.assertEqual(self.receipt_count(), 2)

    def test_recheck_without_admissible_stop_revokes_without_replacement(self):
        self.disable(self.base)
        self.disable(self.alternate)
        outcome = self.recheck(at=120)
        self.assertEqual(outcome['status'], 'revoked')
        self.assertIsNone(outcome['successor'])
        self.assertIsNone(outcome['selected'])
        self.assertEqual(outcome['results'], [])
        view = self.invoke('read-decision-receipt', {'receipt': self.request['receipt']})
        self.assertEqual(view['recheck'], {'status': 'revoked', 'successor': None, 'at': 120})
        self.assertEqual(self.receipt_count(), 1)

    def test_kept_continuation_can_be_rechecked_again(self):
        first = self.recheck(at=130)
        self.assertEqual(first['status'], 'kept')
        self.assertEqual(first['selected'], self.alternate)
        self.disable(self.alternate, at=135)
        second = self.recheck(at=140)
        self.assertEqual(second['status'], 'superseded')
        view = self.invoke('read-decision-receipt', {'receipt': self.request['receipt']})
        self.assertEqual(view['recheck']['status'], 'superseded')
        replay = self.recheck(at=130)
        self.assertTrue(replay['reused'])
        self.assertEqual(replay['status'], 'kept')

    def test_recheck_guards(self):
        with self.assertRaises(ServiceError) as raised:
            self.recheck(receipt='missing-one')
        self.assertEqual(raised.exception.code, 'unknown_receipt')
        with self.assertRaises(ServiceError) as raised:
            self.recheck(at=120, scope='other-surfaces')
        self.assertEqual(raised.exception.code, 'recheck_scope_mismatch')
        with self.assertRaises(ServiceError) as raised:
            self.recheck(at=100)
        self.assertEqual(raised.exception.code, 'recheck_before_decision')

    def test_unexposed_receipt_has_no_continuation_to_recheck(self):
        self.disable(self.base)
        self.disable(self.alternate)
        self.invoke('decide', {**self.request, 'receipt': 'empty-result'})
        with self.assertRaises(ServiceError) as raised:
            self.recheck(receipt='empty-result', at=120)
        self.assertEqual(raised.exception.code, 'unexposed_receipt')
