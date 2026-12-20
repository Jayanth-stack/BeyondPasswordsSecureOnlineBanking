"""Monday release of waived Friday pending_release keeps Friday value date; Tuesday after New Year is open.

Unique vs still-open PRs #243/#241/#239/#237/#235/#233/#231/#229/#227/#225/#223/#221/#220:
those locked dual-control originate before cutoff then waive then after-cutoff
same-day release transmits principal-only keeping that same-day value date,
dual-control originate before cutoff then after-cutoff release with fee,
dual-control originate after cutoff then waive then same-evening release
principal-only, staff waive of pending_release then same-day before-cutoff
release principal-only (waiving employee is same_approver), staff waive of
queued then next-morning run_due principal-only, weekday New Year 2024-01-01
value-date shift, Sunday New Year 2023 observed Monday, year-boundary Saturday
New Year (unmerged #191), and day after weekday Veterans / Columbus / Labor /
Memorial / Presidents / MLK / Independence Day / Juneteenth / Christmas /
Easter Monday / New Year's Eve / Christmas Eve / Good Friday as business days.
They never locked that dual-control originate Friday before cutoff then waive
then Monday-morning release still transmits (does not queue, does not restamp
value date) principal-only keeping Friday's value date, or that Tuesday
2024-01-02 10:00 ET (day after weekday New Year) is a Fedwire business day so
originate sends same-day.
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


class WireWaivePendingWeekendReleaseDayAfterNewYearTests(unittest.TestCase):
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

    def test_monday_release_of_waived_friday_pending_release_keeps_friday_value_date(self):
        # Dual-control is checked before after_cutoff. A $10k originate at
        # Friday 16:00 ET is pending_release with Friday's value date — not queued.
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='maker', actor_type='tier1',
            beneficiary_id=bene.beneficiary_id, amount='10000.00',
            trace_id='pr-friday-waive-monday-release',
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

        # Friday evening and Monday morning run_due skip pending_release.
        # Release on Monday morning still transmits with Friday's value date
        # (pending_release is not re-queued or restamped across the weekend).
        self.now[0] = ts(2024, 6, 14, 18, 0)
        self.assertEqual(self.service.run_due('alice'), [])
        self.assertEqual(self.debits, [])

        self.now[0] = ts(2024, 6, 17, 10, 0)
        self.assertEqual(self.service.run_due('alice'), [])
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

    def test_day_after_new_year_morning_sends_same_day(self):
        calendar = WireCalendar(cutoff_hour=17, tz_offset_hours=-4)
        after_new_year = ts(2024, 1, 2, 10, 0)
        self.assertEqual(calendar.value_date(after_new_year).isoformat(), '2024-01-02')
        self.assertFalse(calendar.snapshot(after_new_year)['after_cutoff'])
        self.assertTrue(calendar.is_business_day(datetime(2024, 1, 2).date()))
        self.assertFalse(calendar.is_business_day(datetime(2024, 1, 1).date()))

        self.now[0] = after_new_year
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='40.00',
            trace_id='newyear02-send',
        )
        self.assertEqual(wire.status, 'sent')
        self.assertEqual(wire.value_date, '20240102')
        self.assertEqual(self.debits[0], ('1001', '40.00', 'wire to Chase Checking'))


if __name__ == '__main__':
    unittest.main()
