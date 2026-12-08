"""Reject of pending_release kills dual-control, and New Year's Eve is a business day.

Unique vs still-open PRs #220/#218/#216/#214/#213/#199: those locked
complete/recall of pending_release (checker can still release),
complete/recall of an OFAC hold, customer cancel of pending_release, staff
reject of OFAC, staff/customer cancel of OFAC, reject of sent, Christmas
Eve as a business day, and weekday New Year 2024-01-01 as a holiday. They
never locked that staff reject_wire of a still-pending dual-control wire
is rejected with no debit (later release is not_releasable), or that New
Year's Eve 2024-12-31 10:00 ET is a Fedwire business day so originate
sends same-day.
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


class WireRejectPendingReleaseNewYearsEveTests(unittest.TestCase):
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

    def test_reject_of_pending_release_does_not_debit(self):
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='maker', actor_type='tier1',
            beneficiary_id=bene.beneficiary_id, amount='10000.00', trace_id='dc-reject',
        )
        self.assertEqual(wire.status, 'pending_release')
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

    def test_new_years_eve_morning_sends_same_day(self):
        calendar = WireCalendar(cutoff_hour=17, tz_offset_hours=-4)
        nye = ts(2024, 12, 31, 10, 0)
        self.assertEqual(calendar.value_date(nye).isoformat(), '2024-12-31')
        self.assertFalse(calendar.snapshot(nye)['after_cutoff'])
        self.assertTrue(calendar.is_business_day(datetime(2024, 12, 31).date()))

        self.now[0] = nye
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='40.00', trace_id='nye-send',
        )
        self.assertEqual(wire.status, 'sent')
        self.assertEqual(wire.value_date, '20241231')
        self.assertEqual(self.debits[0], ('1001', '40.00', 'wire to Chase Checking'))


if __name__ == '__main__':
    unittest.main()
