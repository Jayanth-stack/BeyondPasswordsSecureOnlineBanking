"""Monday release of Friday-after-cutoff pending_release keeps Monday value date and the fee; day before Independence Day is open.

Unique vs still-open PRs #248/#245/#243/#241/#239/#237/#235/#233/#231/#229/#227/#225/#223/#221/#220:
those locked dual-control originate Friday before cutoff (no waive) then
Monday-morning release transmits principal+$25 keeping Friday's value date,
dual-control Friday-before-cutoff then waive then Monday-morning release
principal-only keeping Friday's value date, dual-control before-cutoff then
after-cutoff same-day release with fee, dual-control after-cutoff originate
then waive then same-evening release principal-only, dual-control after-cutoff
originate then same-evening release, weekday Independence Day value date Jul 5,
and day after weekday Independence Day as a business day. They never locked
that dual-control originate Friday after cutoff (no waive) is pending_release
with Monday's value date (dual-control is checked before after_cutoff, so it
is not queued) then Monday-morning release still transmits principal+$25
keeping Monday's value date, or that Wednesday 2024-07-03 10:00 ET (day
before weekday Independence Day) is a Fedwire business day so originate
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


class WirePendingWeekendAfterCutoffReleaseDayBeforeJuly4Tests(unittest.TestCase):
    def setUp(self):
        self.now = [ts(2024, 6, 14, 17, 30)]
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

    def test_monday_release_of_friday_after_cutoff_pending_release_keeps_monday_value_date_and_fee(self):
        # Dual-control is checked before after_cutoff. A $10k originate at
        # Friday 17:30 ET is pending_release (not queued) with Monday's value
        # date — cycle_date already skipped the weekend.
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='maker', actor_type='tier1',
            beneficiary_id=bene.beneficiary_id, amount='10000.00',
            trace_id='pr-friday-after-cutoff-monday-release-with-fee',
        )
        self.assertEqual(wire.status, 'pending_release')
        self.assertEqual(wire.fee, '25.00')
        self.assertEqual(wire.value_date, '20240617')
        self.assertEqual(self.debits, [])

        # Friday evening and Monday morning run_due skip pending_release.
        # Release on Monday morning still transmits with Monday's value date
        # (pending_release is not re-queued or restamped across the weekend)
        # and still collects the $25 fee — unlike the waived-Friday path (#245)
        # and unlike before-cutoff Friday originate which stamps Friday (#248).
        self.now[0] = ts(2024, 6, 14, 18, 0)
        self.assertEqual(self.service.run_due('alice'), [])
        self.assertEqual(self.debits, [])

        self.now[0] = ts(2024, 6, 17, 10, 0)
        self.assertEqual(self.service.run_due('alice'), [])
        self.assertEqual(self.debits, [])

        with self.assertRaises(WireError) as ctx:
            self.service.release_wire(
                wire_id=wire.wire_id, actor='maker', actor_type='tier1',
            )
        self.assertEqual(ctx.exception.code, 'same_approver')
        self.assertEqual(self.debits, [])

        released = self.service.release_wire(
            wire_id=wire.wire_id, actor='checker', actor_type='tier2',
        )
        self.assertEqual(released.status, 'sent')
        self.assertEqual(released.value_date, '20240617')
        self.assertEqual(released.fee, '25.00')
        self.assertTrue(released.imad.startswith('20240617KONOHA01'))
        self.assertEqual(
            self.debits,
            [
                ('1001', '10000.00', 'wire to Chase Checking'),
                ('1001', '25.00', 'wire fee 20240617KONOHA01000001'),
            ],
        )
        self.assertEqual(self.credits, [])

        with self.assertRaises(WireError) as ctx:
            self.service.waive_fee(
                wire_id=wire.wire_id, actor='maker', actor_type='tier1',
            )
        self.assertEqual(ctx.exception.code, 'invalid_status')

    def test_day_before_independence_day_morning_sends_same_day(self):
        calendar = WireCalendar(cutoff_hour=17, tz_offset_hours=-4)
        before_july4 = ts(2024, 7, 3, 10, 0)
        self.assertEqual(calendar.value_date(before_july4).isoformat(), '2024-07-03')
        self.assertFalse(calendar.snapshot(before_july4)['after_cutoff'])
        self.assertTrue(calendar.is_business_day(datetime(2024, 7, 3).date()))
        self.assertFalse(calendar.is_business_day(datetime(2024, 7, 4).date()))

        self.now[0] = before_july4
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='40.00',
            trace_id='july3-send',
        )
        self.assertEqual(wire.status, 'sent')
        self.assertEqual(wire.value_date, '20240703')
        self.assertEqual(self.debits[0], ('1001', '40.00', 'wire to Chase Checking'))


if __name__ == '__main__':
    unittest.main()
