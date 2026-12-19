"""After-cutoff release of waived same-day pending_release is principal-only; Tuesday after Veterans Day is open.

Unique vs still-open PRs #241/#239/#237/#235/#233/#231/#229/#227/#225/#223/#221/#220:
those locked dual-control originate before cutoff then after-cutoff release
transmits principal+$25 fee keeping the same-day value date, dual-control
originate after cutoff then waive then third-employee release transmits
principal-only, staff waive of queued then next-morning run_due
principal-only, staff waive of dual-control OFAC then override stays pending,
staff waive of pending_release during business hours (zeros fee, restamps
actor so waiving employee is same_approver, third employee release
transmits), dual-control same-approver on master, customer waive ignored,
staff cancel of pending_release, reject of pending_release, complete/recall
of pending_release, Sunday Veterans 2018 / Saturday Veterans 2023 observed,
weekday Veterans value-date shift (unmerged #195), and day after weekday
Columbus / Labor / Memorial / Presidents / MLK / Independence Day /
Juneteenth / Christmas / Easter Monday / New Year's Eve / Christmas Eve /
Good Friday as business days. They never locked that dual-control originate
before cutoff then waive then after-cutoff release still transmits
(does not queue) principal-only keeping that same-day value date, or that
Tuesday 2024-11-12 10:00 ET (day after weekday Veterans Day) is a Fedwire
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


class WireWaivePendingAfterCutoffDayAfterVeteransTests(unittest.TestCase):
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

    def test_after_cutoff_release_of_waived_same_day_pending_release_is_principal_only(self):
        # Dual-control is checked before after_cutoff. A $10k originate at
        # 16:00 ET is pending_release with a same-day value date — not queued.
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='maker', actor_type='tier1',
            beneficiary_id=bene.beneficiary_id, amount='10000.00',
            trace_id='pr-before-cutoff-waive-release-after',
        )
        self.assertEqual(wire.status, 'pending_release')
        self.assertEqual(wire.fee, '25.00')
        self.assertEqual(wire.value_date, '20240614')
        self.assertEqual(self.debits, [])

        waived = self.service.waive_fee(
            wire_id=wire.wire_id, actor='teller', actor_type='tier1',
        )
        self.assertEqual(waived.fee, '0.00')
        self.assertEqual(waived.fee_status, 'waived')
        self.assertEqual(waived.actor, 'teller')
        self.assertEqual(self.debits, [])

        # Clock past 17:00 ET. Queued wires would stay queued until run_due;
        # pending_release still transmits (cutoff bypass for dual-control)
        # and keeps the original same-day value date, principal-only.
        self.now[0] = ts(2024, 6, 14, 18, 0)
        still = self.service.run_due('alice')
        self.assertEqual(still, [])
        self.assertEqual(self.debits, [])

        with self.assertRaises(WireError) as ctx:
            self.service.release_wire(
                wire_id=wire.wire_id, actor='teller', actor_type='tier1',
            )
        self.assertEqual(ctx.exception.code, 'same_approver')
        self.assertEqual(self.debits, [])

        released = self.service.release_wire(
            wire_id=wire.wire_id, actor='checker', actor_type='tier2',
        )
        self.assertEqual(released.status, 'sent')
        self.assertEqual(released.value_date, '20240614')
        self.assertTrue(released.imad.startswith('20240614KONOHA01'))
        self.assertEqual(
            self.debits,
            [
                ('1001', '10000.00', 'wire to Chase Checking'),
            ],
        )
        self.assertEqual(self.credits, [])

        with self.assertRaises(WireError) as ctx:
            self.service.waive_fee(
                wire_id=wire.wire_id, actor='maker', actor_type='tier1',
            )
        self.assertEqual(ctx.exception.code, 'invalid_status')

    def test_day_after_veterans_day_morning_sends_same_day(self):
        calendar = WireCalendar(cutoff_hour=17, tz_offset_hours=-4)
        after_veterans = ts(2024, 11, 12, 10, 0)
        self.assertEqual(calendar.value_date(after_veterans).isoformat(), '2024-11-12')
        self.assertFalse(calendar.snapshot(after_veterans)['after_cutoff'])
        self.assertTrue(calendar.is_business_day(datetime(2024, 11, 12).date()))
        self.assertFalse(calendar.is_business_day(datetime(2024, 11, 11).date()))

        self.now[0] = after_veterans
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='40.00',
            trace_id='veterans12-send',
        )
        self.assertEqual(wire.status, 'sent')
        self.assertEqual(wire.value_date, '20241112')
        self.assertEqual(self.debits[0], ('1001', '40.00', 'wire to Chase Checking'))


if __name__ == '__main__':
    unittest.main()
