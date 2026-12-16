"""Waive of queued then run_due is principal-only; Tuesday after Memorial Day is open.

Unique vs still-open PRs #235/#233/#231/#229/#227/#225/#223/#221/#220/#218/#216:
those locked staff waive of dual-control OFAC then override stays pending
(principal-only on third-employee release), staff waive of OFAC then
override transmits (small amount), staff waive of pending_release (zeros
fee, restamps actor so waiving employee is same_approver), staff waive of
queued then a later staff originate-with-waive (never settled the queued
row via run_due), customer waive ignored, staff cancel of queued, reject of
queued, Memorial Day 2024-05-27 as a holiday, and day after weekday
Presidents / MLK / Independence Day / Juneteenth / Christmas / Easter Monday
/ New Year's Eve / Christmas Eve / Good Friday as business days. They never
locked that staff waive_fee of a still-queued (after-cutoff) wire zeros the
fee with no debit and next-morning run_due transmits principal-only (no $25
fee debit), or that Tuesday 2024-05-28 10:00 ET (day after weekday Memorial
Day) is a Fedwire business day so originate sends same-day.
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


class WireWaiveQueuedRunDueDayAfterMemorialTests(unittest.TestCase):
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

    def test_staff_waive_of_queued_then_run_due_is_principal_only(self):
        self.now[0] = ts(2024, 6, 14, 18, 0)
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='40.00',
            trace_id='queued-waive',
        )
        self.assertEqual(wire.status, 'queued')
        self.assertEqual(wire.fee, '25.00')
        self.assertEqual(wire.value_date, '20240617')
        self.assertEqual(self.debits, [])

        waived = self.service.waive_fee(
            wire_id=wire.wire_id, actor='teller', actor_type='tier1',
        )
        self.assertEqual(waived.status, 'queued')
        self.assertEqual(waived.fee, '0.00')
        self.assertEqual(waived.fee_status, 'waived')
        self.assertEqual(waived.actor, 'teller')
        self.assertEqual(self.debits, [])

        # still queued after cutoff; waive is not a same-day send bypass.
        still = self.service.run_due('alice')
        self.assertEqual(still, [])
        self.assertEqual(self.debits, [])

        self.now[0] = ts(2024, 6, 17, 10, 0)
        due = self.service.run_due('alice')
        self.assertEqual(due[0].status, 'sent')
        self.assertEqual(due[0].fee_status, 'waived')
        self.assertEqual(self.debits, [('1001', '40.00', 'wire to Chase Checking')])
        self.assertEqual(self.credits, [])

        with self.assertRaises(WireError) as ctx:
            self.service.waive_fee(
                wire_id=wire.wire_id, actor='teller', actor_type='tier1',
            )
        self.assertEqual(ctx.exception.code, 'invalid_status')

    def test_day_after_memorial_day_morning_sends_same_day(self):
        calendar = WireCalendar(cutoff_hour=17, tz_offset_hours=-4)
        after_memorial = ts(2024, 5, 28, 10, 0)
        self.assertEqual(calendar.value_date(after_memorial).isoformat(), '2024-05-28')
        self.assertFalse(calendar.snapshot(after_memorial)['after_cutoff'])
        self.assertTrue(calendar.is_business_day(datetime(2024, 5, 28).date()))
        self.assertFalse(calendar.is_business_day(datetime(2024, 5, 27).date()))

        self.now[0] = after_memorial
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='40.00',
            trace_id='memorial28-send',
        )
        self.assertEqual(wire.status, 'sent')
        self.assertEqual(wire.value_date, '20240528')
        self.assertEqual(self.debits[0], ('1001', '40.00', 'wire to Chase Checking'))


if __name__ == '__main__':
    unittest.main()
