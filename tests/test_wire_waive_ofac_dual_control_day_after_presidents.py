"""Waive of dual-control OFAC stays pending on override; Tuesday after Presidents Day is open.

Unique vs still-open PRs #233/#231/#229/#227/#225/#223/#221/#220/#218/#216/#214:
those locked staff waive of an OFAC hold then override transmits (small
amount, principal-only), staff waive of pending_release (zeros fee, restamps
actor so waiving employee is same_approver), staff waive of queued, customer
waive ignored, staff cancel/reject/complete/recall of OFAC, customer cancel
of OFAC, OFAC override of dual-control stays pending_release (unmerged #195),
MLK 2024-01-15 as a holiday, and day after weekday MLK / Independence Day /
Juneteenth / Christmas / Easter Monday / New Year's Eve / Christmas Eve /
Good Friday as business days. They never locked that staff waive_fee of a
still-held dual-control OFAC wire zeros the fee with no debit, later
override_ofac restamps actor and stays pending_release (not sent), the
overriding employee is same_approver, and a third employee release_wire
transmits principal-only, or that Tuesday 2024-02-20 10:00 ET (day after
weekday Presidents Day) is a Fedwire business day so originate sends same-day.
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


class WireWaiveOfacDualControlDayAfterPresidentsTests(unittest.TestCase):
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

    def test_staff_waive_of_dual_control_ofac_then_override_stays_pending(self):
        bene = self._add(nickname='Blocked', name='Blocked Person')
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='10000.00',
            trace_id='ofac-dc-waive',
        )
        self.assertEqual(wire.status, 'held')
        self.assertTrue(wire.ofac_hit)
        self.assertEqual(wire.fee, '25.00')
        self.assertEqual(self.debits, [])

        waived = self.service.waive_fee(
            wire_id=wire.wire_id, actor='teller', actor_type='tier1',
        )
        self.assertEqual(waived.status, 'held')
        self.assertEqual(waived.fee, '0.00')
        self.assertEqual(waived.fee_status, 'waived')
        self.assertEqual(waived.actor, 'teller')
        self.assertTrue(waived.ofac_hit)
        self.assertEqual(self.debits, [])

        with self.assertRaises(WireError) as ctx:
            self.service.release_wire(
                wire_id=wire.wire_id, actor='checker', actor_type='tier2',
            )
        self.assertEqual(ctx.exception.code, 'ofac_hold')
        self.assertEqual(self.debits, [])

        # override restamps actor and stays pending_release (dual-control),
        # unlike small-amount OFAC waive+override which transmits (#233).
        pending = self.service.override_ofac(
            wire_id=wire.wire_id, actor='checker', actor_type='tier2', note='cleared',
        )
        self.assertEqual(pending.status, 'pending_release')
        self.assertEqual(pending.fee_status, 'waived')
        self.assertEqual(pending.fee, '0.00')
        self.assertEqual(pending.actor, 'checker')
        self.assertFalse(pending.ofac_hit)
        self.assertEqual(self.debits, [])

        with self.assertRaises(WireError) as ctx:
            self.service.release_wire(
                wire_id=wire.wire_id, actor='checker', actor_type='tier2',
            )
        self.assertEqual(ctx.exception.code, 'same_approver')
        self.assertEqual(self.debits, [])

        released = self.service.release_wire(
            wire_id=wire.wire_id, actor='emp3', actor_type='tier1',
        )
        self.assertEqual(released.status, 'sent')
        self.assertEqual(released.fee_status, 'waived')
        self.assertEqual(self.debits, [('1001', '10000.00', 'wire to Blocked')])
        self.assertEqual(self.credits, [])

        with self.assertRaises(WireError) as ctx:
            self.service.waive_fee(
                wire_id=wire.wire_id, actor='teller', actor_type='tier1',
            )
        self.assertEqual(ctx.exception.code, 'invalid_status')

    def test_day_after_presidents_day_morning_sends_same_day(self):
        calendar = WireCalendar(cutoff_hour=17, tz_offset_hours=-4)
        after_presidents = ts(2024, 2, 20, 10, 0)
        self.assertEqual(calendar.value_date(after_presidents).isoformat(), '2024-02-20')
        self.assertFalse(calendar.snapshot(after_presidents)['after_cutoff'])
        self.assertTrue(calendar.is_business_day(datetime(2024, 2, 20).date()))
        self.assertFalse(calendar.is_business_day(datetime(2024, 2, 19).date()))

        self.now[0] = after_presidents
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='40.00',
            trace_id='presidents20-send',
        )
        self.assertEqual(wire.status, 'sent')
        self.assertEqual(wire.value_date, '20240220')
        self.assertEqual(self.debits[0], ('1001', '40.00', 'wire to Chase Checking'))


if __name__ == '__main__':
    unittest.main()
