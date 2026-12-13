"""Waive of pending_release skips the fee debit; Friday after July 4 is open.

Unique vs still-open PRs #229/#227/#225/#223/#221/#220/#218/#216/#214/#213/#199:
those locked staff cancel of pending_release (no debit; later reject
not_rejectable), staff cancel of queued, reject of pending_release,
complete/recall of pending_release, staff waive of queued then later staff
originate-with-waive, customer waive_fee ignored, weekday Independence Day
2024 as a holiday (value date Jul 5), and day after weekday Juneteenth /
Christmas / Easter Monday / New Year's Eve / Christmas Eve / Good Friday as
business days. They never locked that staff waive_fee of a still-pending_release
(dual-control) wire zeros the fee with no debit, restamps actor so the
waiving employee is same_approver, and a third employee release_wire
transmits principal-only, or that Friday 2024-07-05 10:00 ET (day after
weekday Independence Day) is a Fedwire business day so originate sends
same-day.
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


class WireWaivePendingReleaseDayAfterJuly4Tests(unittest.TestCase):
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

    def test_staff_waive_of_pending_release_then_release_is_principal_only(self):
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='maker', actor_type='tier1',
            beneficiary_id=bene.beneficiary_id, amount='10000.00', trace_id='pr-waive',
        )
        self.assertEqual(wire.status, 'pending_release')
        self.assertEqual(wire.fee, '25.00')
        self.assertEqual(self.debits, [])

        waived = self.service.waive_fee(
            wire_id=wire.wire_id, actor='checker', actor_type='tier2',
        )
        self.assertEqual(waived.status, 'pending_release')
        self.assertEqual(waived.fee, '0.00')
        self.assertEqual(waived.fee_status, 'waived')
        self.assertEqual(waived.actor, 'checker')
        self.assertEqual(self.debits, [])

        # waive restamps actor, so the waiving employee is now the same_approver.
        with self.assertRaises(WireError) as ctx:
            self.service.release_wire(
                wire_id=wire.wire_id, actor='checker', actor_type='tier2',
            )
        self.assertEqual(ctx.exception.code, 'same_approver')
        self.assertEqual(self.debits, [])

        released = self.service.release_wire(
            wire_id=wire.wire_id, actor='teller', actor_type='tier1',
        )
        self.assertEqual(released.status, 'sent')
        self.assertEqual(released.fee_status, 'waived')
        self.assertEqual(self.debits, [('1001', '10000.00', 'wire to Chase Checking')])
        self.assertEqual(self.credits, [])

        with self.assertRaises(WireError) as ctx:
            self.service.waive_fee(
                wire_id=wire.wire_id, actor='checker', actor_type='tier2',
            )
        self.assertEqual(ctx.exception.code, 'invalid_status')

    def test_day_after_independence_day_morning_sends_same_day(self):
        calendar = WireCalendar(cutoff_hour=17, tz_offset_hours=-4)
        after_july4 = ts(2024, 7, 5, 10, 0)
        self.assertEqual(calendar.value_date(after_july4).isoformat(), '2024-07-05')
        self.assertFalse(calendar.snapshot(after_july4)['after_cutoff'])
        self.assertTrue(calendar.is_business_day(datetime(2024, 7, 5).date()))
        self.assertFalse(calendar.is_business_day(datetime(2024, 7, 4).date()))

        self.now[0] = after_july4
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='40.00', trace_id='jul5-send',
        )
        self.assertEqual(wire.status, 'sent')
        self.assertEqual(wire.value_date, '20240705')
        self.assertEqual(self.debits[0], ('1001', '40.00', 'wire to Chase Checking'))


if __name__ == '__main__':
    unittest.main()
