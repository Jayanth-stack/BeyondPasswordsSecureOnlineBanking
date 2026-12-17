"""Waive of after-cutoff pending_release still transmits; Tuesday after Labor Day is open.

Unique vs still-open PRs #237/#235/#233/#231/#229/#227/#225/#223/#221/#220/#218:
those locked staff waive of queued then next-morning run_due principal-only,
staff waive of dual-control OFAC then override stays pending (principal-only
on third-employee release), staff waive of OFAC then override transmits
(small amount), staff waive of pending_release during business hours (zeros
fee, restamps actor so waiving employee is same_approver, third employee
release transmits), customer waive ignored, staff cancel of pending_release,
reject of pending_release, complete/recall of pending_release, Labor Day /
Columbus Day as holidays (unmerged #199), and day after weekday Memorial /
Presidents / MLK / Independence Day / Juneteenth / Christmas / Easter Monday
/ New Year's Eve / Christmas Eve / Good Friday as business days. They never
locked that dual-control originate after cutoff is pending_release (not
queued), staff waive_fee zeros the fee with no debit, same-evening run_due
does not send, and a third-employee release_wire after cutoff still
transmits principal-only (pending_release is not queued by cutoff), or that
Tuesday 2024-09-03 10:00 ET (day after weekday Labor Day) is a Fedwire
business day so originate sends same-day.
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


class WireWaivePendingReleaseAfterCutoffDayAfterLaborTests(unittest.TestCase):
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

    def test_staff_waive_of_after_cutoff_pending_release_still_transmits(self):
        # Dual-control is checked before after_cutoff, so a $10k originate
        # after 17:00 ET is pending_release — not queued like a small wire.
        self.now[0] = ts(2024, 6, 14, 18, 0)
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='maker', actor_type='tier1',
            beneficiary_id=bene.beneficiary_id, amount='10000.00',
            trace_id='pr-after-cutoff-waive',
        )
        self.assertEqual(wire.status, 'pending_release')
        self.assertEqual(wire.fee, '25.00')
        self.assertEqual(wire.value_date, '20240617')
        self.assertEqual(self.debits, [])

        waived = self.service.waive_fee(
            wire_id=wire.wire_id, actor='teller', actor_type='tier1',
        )
        self.assertEqual(waived.status, 'pending_release')
        self.assertEqual(waived.fee, '0.00')
        self.assertEqual(waived.fee_status, 'waived')
        self.assertEqual(waived.actor, 'teller')
        self.assertEqual(self.debits, [])

        # pending_release is not a queued row; same-evening run_due is a no-op.
        still = self.service.run_due('alice')
        self.assertEqual(still, [])
        self.assertEqual(self.debits, [])

        # waive restamps actor, so the waiving employee is now same_approver.
        with self.assertRaises(WireError) as ctx:
            self.service.release_wire(
                wire_id=wire.wire_id, actor='teller', actor_type='tier1',
            )
        self.assertEqual(ctx.exception.code, 'same_approver')
        self.assertEqual(self.debits, [])

        # release of pending_release after cutoff still transmits (does not
        # queue). Queued wires stay queued until run_due; this is a cutoff
        # bypass for dual-control.
        released = self.service.release_wire(
            wire_id=wire.wire_id, actor='checker', actor_type='tier2',
        )
        self.assertEqual(released.status, 'sent')
        self.assertEqual(released.fee_status, 'waived')
        self.assertEqual(self.debits, [('1001', '10000.00', 'wire to Chase Checking')])
        self.assertEqual(self.credits, [])

        with self.assertRaises(WireError) as ctx:
            self.service.waive_fee(
                wire_id=wire.wire_id, actor='teller', actor_type='tier1',
            )
        self.assertEqual(ctx.exception.code, 'invalid_status')

    def test_day_after_labor_day_morning_sends_same_day(self):
        calendar = WireCalendar(cutoff_hour=17, tz_offset_hours=-4)
        after_labor = ts(2024, 9, 3, 10, 0)
        self.assertEqual(calendar.value_date(after_labor).isoformat(), '2024-09-03')
        self.assertFalse(calendar.snapshot(after_labor)['after_cutoff'])
        self.assertTrue(calendar.is_business_day(datetime(2024, 9, 3).date()))
        self.assertFalse(calendar.is_business_day(datetime(2024, 9, 2).date()))

        self.now[0] = after_labor
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='40.00',
            trace_id='labor3-send',
        )
        self.assertEqual(wire.status, 'sent')
        self.assertEqual(wire.value_date, '20240903')
        self.assertEqual(self.debits[0], ('1001', '40.00', 'wire to Chase Checking'))


if __name__ == '__main__':
    unittest.main()
