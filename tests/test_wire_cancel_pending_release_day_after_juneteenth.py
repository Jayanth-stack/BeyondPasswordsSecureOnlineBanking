"""Cancel of pending_release kills the send, and the day after Juneteenth is open.

Unique vs still-open PRs #227/#223/#221/#220/#218/#216/#214/#213/#199: those
locked staff cancel of queued (later reject not_rejectable; run_due does not
transmit), staff reject of queued, reject of pending_release, complete/recall
of pending_release, customer cancel of pending_release, staff/customer cancel
of OFAC, weekday Christmas 2024 as a holiday, day after weekday Christmas /
Easter Monday / New Year's Eve / Christmas Eve / Good Friday as business
days, and master dual-control same_approver then release. They never locked
that staff cancel_wire of a still-pending_release (dual-control) wire is
cancelled with no debit (later reject is not_rejectable; later release is
not_releasable), or that Thursday 2024-06-20 10:00 ET (day after weekday
Juneteenth) is a Fedwire business day so originate sends same-day.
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


class WireCancelPendingReleaseDayAfterJuneteenthTests(unittest.TestCase):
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

    def test_staff_cancel_of_pending_release_does_not_debit(self):
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='maker', actor_type='tier1',
            beneficiary_id=bene.beneficiary_id, amount='10000.00', trace_id='pr-cancel',
        )
        self.assertEqual(wire.status, 'pending_release')
        self.assertEqual(self.debits, [])

        cancelled = self.service.cancel_wire(
            wire_id=wire.wire_id, actor='checker', actor_type='tier2',
        )
        self.assertEqual(cancelled.status, 'cancelled')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

        with self.assertRaises(WireError) as ctx:
            self.service.reject_wire(
                wire_id=wire.wire_id, actor='checker', actor_type='tier2',
            )
        self.assertEqual(ctx.exception.code, 'not_rejectable')

        with self.assertRaises(WireError) as ctx:
            self.service.release_wire(
                wire_id=wire.wire_id, actor='checker', actor_type='tier2',
            )
        self.assertEqual(ctx.exception.code, 'not_releasable')
        stored = self.service.store.get_wire(wire.wire_id)
        self.assertEqual(stored.status, 'cancelled')
        self.assertEqual(self.debits, [])

    def test_day_after_juneteenth_morning_sends_same_day(self):
        calendar = WireCalendar(cutoff_hour=17, tz_offset_hours=-4)
        after_juneteenth = ts(2024, 6, 20, 10, 0)
        self.assertEqual(calendar.value_date(after_juneteenth).isoformat(), '2024-06-20')
        self.assertFalse(calendar.snapshot(after_juneteenth)['after_cutoff'])
        self.assertTrue(calendar.is_business_day(datetime(2024, 6, 20).date()))
        self.assertFalse(calendar.is_business_day(datetime(2024, 6, 19).date()))

        self.now[0] = after_juneteenth
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='40.00', trace_id='jun20-send',
        )
        self.assertEqual(wire.status, 'sent')
        self.assertEqual(wire.value_date, '20240620')
        self.assertEqual(self.debits[0], ('1001', '40.00', 'wire to Chase Checking'))


if __name__ == '__main__':
    unittest.main()
