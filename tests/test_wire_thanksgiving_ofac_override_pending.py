"""Thanksgiving is not a Fedwire business day; OFAC+dual-control override stays pending.

Unique vs still-open PRs #249/#248/#245/#243/#241/#239/#237 and master
test_wire (July 4 + weekend cutoff only): those lock Independence Day → Jul 5,
day-before-July-4 same-day send, Friday-after-cutoff dual-control pending_release
with Monday value date, and OFAC hold of a sub-threshold wire that staff
override transmits immediately. They never locked Thanksgiving 2024-11-28 as
a holiday (value date 2024-11-29, originate queues with no debit) or that
overriding an OFAC hold on a $10k after-cutoff wire is pending_release — dual
control is checked before after_cutoff / transmit — so override does not debit.
"""
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from utility.wire import (
    MemoryWireStore,
    WireCalendar,
    WireError,
    WirePolicy,
    WireService,
    us_fed_holidays,
)

ET = timezone(timedelta(hours=-4))


def ts(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=ET).timestamp()


class WireThanksgivingOfacOverridePendingTests(unittest.TestCase):
    def setUp(self):
        self.now = [ts(2024, 11, 28, 10, 0)]
        self.debits = []
        self.credits = []

        def debit_fn(account, amount, remark):
            self.debits.append((account, amount, remark))
            return "Amount Debited"

        def credit_fn(account, amount, remark):
            self.credits.append((account, amount, remark))
            return "Success"

        self.calendar = WireCalendar(cutoff_hour=17, tz_offset_hours=-4)
        self.service = WireService(
            WirePolicy(
                outbound_fee=Decimal("25.00"),
                dual_control_threshold=Decimal("10000.00"),
            ),
            MemoryWireStore(),
            clock=lambda: self.now[0],
            debit_fn=debit_fn,
            credit_fn=credit_fn,
            accounts_fn=lambda userid: {
                "checkin": {"Account": 1001, "Balance": 50000},
                "savings": {"Account": 1002, "Balance": 80},
                "credit": {"Account": 1003, "Balance": -20},
            },
            calendar=self.calendar,
        )

    def _add(self, nickname="Chase Checking", name="Ada Lovelace", **kwargs):
        return self.service.add_beneficiary(
            owner_userid="alice",
            actor="alice",
            actor_type="customer",
            nickname=nickname,
            legal_name=name,
            aba=kwargs.pop("aba", "021000021"),
            account_number=kwargs.pop("account_number", "77881234"),
            street=kwargs.pop("street", "1 Federal St"),
            city=kwargs.pop("city", "New York"),
            state=kwargs.pop("state", "NY"),
            postal=kwargs.pop("postal", "10004"),
            default_account=kwargs.pop("default_account", "1001"),
            **kwargs,
        )

    def test_thanksgiving_morning_queues_to_friday_with_no_debit(self):
        thanksgiving = date(2024, 11, 28)
        self.assertIn(thanksgiving, us_fed_holidays(2024))
        self.assertFalse(self.calendar.is_business_day(thanksgiving))
        self.assertEqual(
            self.calendar.value_date(ts(2024, 11, 28, 10, 0)).isoformat(),
            "2024-11-29",
        )
        self.assertTrue(self.calendar.snapshot(ts(2024, 11, 28, 10, 0))["after_cutoff"])

        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid="alice",
            actor="alice",
            actor_type="customer",
            beneficiary_id=bene.beneficiary_id,
            amount="40.00",
            trace_id="thanksgiving-queue",
        )
        self.assertEqual(wire.status, "queued")
        self.assertEqual(wire.value_date, "20241129")
        self.assertEqual(self.debits, [])

        # Holiday morning and the evening of Thanksgiving skip the queue.
        self.assertEqual(self.service.run_due("alice"), [])
        self.now[0] = ts(2024, 11, 28, 18, 0)
        self.assertEqual(self.service.run_due("alice"), [])
        self.assertEqual(self.debits, [])

        self.now[0] = ts(2024, 11, 29, 10, 0)
        due = self.service.run_due("alice")
        self.assertEqual(due[0].status, "sent")
        self.assertEqual(due[0].value_date, "20241129")
        self.assertEqual(self.debits[0], ("1001", "40.00", "wire to Chase Checking"))

    def test_ofac_override_of_dual_control_after_cutoff_stays_pending(self):
        # Dual-control is checked before after_cutoff. OFAC is checked first, so
        # a $10k sanctioned name at Friday 17:30 is held (not pending, not queued).
        self.now[0] = ts(2024, 6, 14, 17, 30)
        bene = self._add(nickname="Blocked", name="Blocked Person")
        wire, _ = self.service.originate(
            owner_userid="alice",
            actor="maker",
            actor_type="tier1",
            beneficiary_id=bene.beneficiary_id,
            amount="10000.00",
            trace_id="ofac-dc-after-cutoff",
        )
        self.assertEqual(wire.status, "held")
        self.assertTrue(wire.ofac_hit)
        self.assertEqual(wire.value_date, "20240617")
        self.assertEqual(self.debits, [])

        released = self.service.override_ofac(
            wire_id=wire.wire_id, actor="maker", actor_type="tier1", note="cleared"
        )
        self.assertEqual(released.status, "pending_release")
        self.assertEqual(released.ofac_hit, 0)
        self.assertEqual(released.value_date, "20240617")
        self.assertEqual(self.debits, [])

        # Override author is also the maker — same_approver still applies.
        with self.assertRaises(WireError) as ctx:
            self.service.release_wire(
                wire_id=wire.wire_id, actor="maker", actor_type="tier1"
            )
        self.assertEqual(ctx.exception.code, "same_approver")
        self.assertEqual(self.debits, [])

        sent = self.service.release_wire(
            wire_id=wire.wire_id, actor="checker", actor_type="tier2"
        )
        self.assertEqual(sent.status, "sent")
        self.assertEqual(sent.value_date, "20240617")
        self.assertEqual(
            self.debits,
            [
                ("1001", "10000.00", "wire to Blocked"),
                ("1001", "25.00", "wire fee %s" % sent.imad),
            ],
        )


if __name__ == "__main__":
    unittest.main()
