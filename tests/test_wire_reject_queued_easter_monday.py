"""Reject of queued kills the send, and Easter Monday is a business day.

Unique vs still-open PRs #221/#220/#218/#216/#214/#213/#199: those locked
reject of pending_release (later release not_releasable), complete/recall of
pending_release, complete/recall of an OFAC hold, customer cancel of
pending_release, staff reject of OFAC, staff/customer cancel of OFAC, reject
of sent, New Year's Eve as a business day, Christmas Eve as a business day,
and Good Friday as a business day. They never locked that staff reject_wire
of a still-queued (after-cutoff) wire is rejected with no debit (later
release is not_releasable), or that Easter Monday 2024-04-01 10:00 ET is a
Fedwire business day so originate sends same-day.
"""
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from utility.wire import (
    MemoryWireStore,
    WireCalendar,
    WireError,
    WirePolicy,
    WireService,
)

ET = timezone(timedelta(hours=-4))


def ts(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=ET).timestamp()


class WireRejectQueuedEasterMondayTests(unittest.TestCase):
    def setUp(self):
        self.now = [ts(2024, 6, 14, 16, 0)]
        self.debits = []
        self.credits = []

        def debit_fn(account, amount, remark):
            self.debits.append((account, amount, remark))
            return 'Amount Debited'

        def credit_fn(account, amount, remark):
            self.credits.append((account, amount, remark))
            return 'Success'

        def accounts_fn(userid):
            return {
                'checkin': {'Account': 1001, 'Balance': 50000},
                'savings': {'Account': 1002, 'Balance': 80},
                'credit': {'Account': 1003, 'Balance': -20},
            }

        policy = WirePolicy(outbound_fee=Decimal('25.00'), dual_control_threshold=Decimal('10000.00'))
        self.service = WireService(
            policy,
            MemoryWireStore(),
            clock=lambda: self.now[0],
            debit_fn=debit_fn,
            credit_fn=credit_fn,
            accounts_fn=accounts_fn,
            calendar=WireCalendar(cutoff_hour=17, tz_offset_hours=-4),
        )

    def _add(self, nickname='Chase Checking', name='Ada Lovelace', **kwargs):
        return self.service.add_beneficiary(
            owner_userid='alice',
            actor='alice',
            actor_type='customer',
            nickname=nickname,
            legal_name=name,
            aba=kwargs.pop('aba', '021000021'),
            account_number=kwargs.pop('account_number', '77881234'),
            street=kwargs.pop('street', '1 Federal St'),
            city=kwargs.pop('city', 'New York'),
            state=kwargs.pop('state', 'NY'),
            postal=kwargs.pop('postal', '10004'),
            default_account=kwargs.pop('default_account', '1001'),
            **kwargs,
        )

    def test_reject_of_queued_does_not_debit(self):
        self.now[0] = ts(2024, 6, 14, 17, 30)
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='50.00', trace_id='q-reject',
        )
        self.assertEqual(wire.status, 'queued')
        self.assertEqual(self.debits, [])

        rejected = self.service.reject_wire(
            wire_id=wire.wire_id, actor='checker', actor_type='tier2',
        )
        self.assertEqual(rejected.status, 'rejected')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

        with self.assertRaises(WireError) as ctx:
            self.service.release_wire(
                wire_id=wire.wire_id, actor='checker', actor_type='tier2',
            )
        self.assertEqual(ctx.exception.code, 'not_releasable')
        stored = self.service.store.get_wire(wire.wire_id)
        self.assertEqual(stored.status, 'rejected')
        self.assertEqual(self.debits, [])

        self.now[0] = ts(2024, 6, 17, 10, 0)
        due = self.service.run_due('alice')
        self.assertEqual(due, [])
        stored = self.service.store.get_wire(wire.wire_id)
        self.assertEqual(stored.status, 'rejected')
        self.assertEqual(self.debits, [])

    def test_easter_monday_morning_sends_same_day(self):
        calendar = WireCalendar(cutoff_hour=17, tz_offset_hours=-4)
        easter_monday = ts(2024, 4, 1, 10, 0)
        self.assertEqual(calendar.value_date(easter_monday).isoformat(), '2024-04-01')
        self.assertFalse(calendar.snapshot(easter_monday)['after_cutoff'])
        self.assertTrue(calendar.is_business_day(datetime(2024, 4, 1).date()))

        self.now[0] = easter_monday
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='40.00', trace_id='easter-send',
        )
        self.assertEqual(wire.status, 'sent')
        self.assertEqual(wire.value_date, '20240401')
        self.assertEqual(self.debits[0], ('1001', '40.00', 'wire to Chase Checking'))


if __name__ == '__main__':
    unittest.main()
