"""Monday third-employee release after Friday-after-cutoff waive is principal-only; Columbus Day is a holiday.

Unique vs still-open PRs #253/#251/#249/#248/#245/#243/#241/#239/#237/#235/#233/#231/#229/#227/#225/#223/#221/#220:
those locked dual-control originate Friday after cutoff then waive then
Monday-morning *maker* release principal-only, dual-control Friday after
cutoff (no waive) then Monday-morning third-employee release with fee,
dual-control Friday-before-cutoff then waive then Monday-morning
third-employee release principal-only keeping Friday's value date,
dual-control after-cutoff originate then waive then same-evening release
principal-only, day after weekday Columbus Day as a business day, and
weekday Independence Day / Christmas / New Year / MLK as holidays. They
never locked that dual-control originate Friday after cutoff then staff
waive_fee zeros the fee and restamps actor so the waiving employee is
same_approver while a third employee (not the original maker) Monday-morning
release_wire transmits principal-only keeping Monday's value date
(pending_release is not queued or restamped across the weekend; waive is a
dual-control actor bypass that does not bind the original maker), or that
Monday 2024-10-14 (Columbus Day) is not a Fedwire business day so originate
queues until 2024-10-15.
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
    us_fed_holidays,
)

ET = timezone(timedelta(hours=-4))


def ts(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=ET).timestamp()


class WirePendingWeekendAfterCutoffWaiveThirdColumbusTests(unittest.TestCase):
    def setUp(self):
        self.now = [ts(2024, 6, 14, 17, 30)]
        self.debits = []
        self.credits = []

        def debit_fn(account, amount, remark):
            self.debits.append((account, amount, remark))
            return "Amount Debited"

        def credit_fn(account, amount, remark):
            self.credits.append((account, amount, remark))
            return "Success"

        def accounts_fn(userid):
            return {
                "checkin": {"Account": 1001, "Balance": 50000},
                "savings": {"Account": 1002, "Balance": 80},
                "credit": {"Account": 1003, "Balance": -20},
            }

        policy = WirePolicy(
            outbound_fee=Decimal("25.00"),
            dual_control_threshold=Decimal("10000.00"),
        )
        self.calendar = WireCalendar(cutoff_hour=17, tz_offset_hours=-4)
        self.service = WireService(
            policy,
            MemoryWireStore(),
            clock=lambda: self.now[0],
            debit_fn=debit_fn,
            credit_fn=credit_fn,
            accounts_fn=accounts_fn,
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

    def test_monday_third_employee_release_after_friday_after_cutoff_waive_is_principal_only(self):
        # Dual-control is checked before after_cutoff. A $10k originate at
        # Friday 17:30 ET is pending_release (not queued) with Monday's value
        # date — cycle_date already skipped the weekend.
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid="alice",
            actor="maker",
            actor_type="tier1",
            beneficiary_id=bene.beneficiary_id,
            amount="10000.00",
            trace_id="pr-friday-after-cutoff-waive-monday-third-release",
        )
        self.assertEqual(wire.status, "pending_release")
        self.assertEqual(wire.fee, "25.00")
        self.assertEqual(wire.value_date, "20240617")
        self.assertEqual(wire.actor, "maker")
        self.assertEqual(self.debits, [])

        waived = self.service.waive_fee(
            wire_id=wire.wire_id, actor="teller", actor_type="tier1"
        )
        self.assertEqual(waived.status, "pending_release")
        self.assertEqual(waived.fee, "0.00")
        self.assertEqual(waived.fee_status, "waived")
        self.assertEqual(waived.actor, "teller")
        self.assertEqual(waived.value_date, "20240617")
        self.assertEqual(self.debits, [])

        # Waive restamps actor, so the waiving teller is same_approver. The
        # original maker is unbound; a third employee is also not the current
        # actor — dual-control is bound to current actor, not the originating
        # employee or a maker/checker pair.
        with self.assertRaises(WireError) as ctx:
            self.service.release_wire(
                wire_id=wire.wire_id, actor="teller", actor_type="tier1"
            )
        self.assertEqual(ctx.exception.code, "same_approver")
        self.assertEqual(self.debits, [])

        # Friday evening and Monday morning run_due skip pending_release.
        self.now[0] = ts(2024, 6, 14, 18, 0)
        self.assertEqual(self.service.run_due("alice"), [])
        self.assertEqual(self.debits, [])

        self.now[0] = ts(2024, 6, 17, 10, 0)
        self.assertEqual(self.service.run_due("alice"), [])
        self.assertEqual(self.debits, [])

        released = self.service.release_wire(
            wire_id=wire.wire_id, actor="checker", actor_type="tier2"
        )
        self.assertEqual(released.status, "sent")
        self.assertEqual(released.releaser, "checker")
        self.assertEqual(released.value_date, "20240617")
        self.assertEqual(released.fee, "0.00")
        self.assertTrue(released.imad.startswith("20240617KONOHA01"))
        self.assertEqual(
            self.debits,
            [("1001", "10000.00", "wire to Chase Checking")],
        )
        self.assertEqual(self.credits, [])

    def test_columbus_day_morning_queues_to_tuesday_with_no_debit(self):
        columbus = datetime(2024, 10, 14).date()
        self.assertIn(columbus, us_fed_holidays(2024))
        self.assertFalse(self.calendar.is_business_day(columbus))
        self.assertEqual(
            self.calendar.value_date(ts(2024, 10, 14, 10, 0)).isoformat(),
            "2024-10-15",
        )
        self.assertTrue(self.calendar.snapshot(ts(2024, 10, 14, 10, 0))["after_cutoff"])
        self.assertTrue(self.calendar.is_business_day(datetime(2024, 10, 15).date()))

        self.now[0] = ts(2024, 10, 14, 10, 0)
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid="alice",
            actor="alice",
            actor_type="customer",
            beneficiary_id=bene.beneficiary_id,
            amount="40.00",
            trace_id="columbus-queue",
        )
        self.assertEqual(wire.status, "queued")
        self.assertEqual(wire.value_date, "20241015")
        self.assertEqual(self.debits, [])

        self.assertEqual(self.service.run_due("alice"), [])
        self.now[0] = ts(2024, 10, 14, 18, 0)
        self.assertEqual(self.service.run_due("alice"), [])
        self.assertEqual(self.debits, [])

        self.now[0] = ts(2024, 10, 15, 10, 0)
        due = self.service.run_due("alice")
        self.assertEqual(due[0].status, "sent")
        self.assertEqual(due[0].value_date, "20241015")
        self.assertEqual(self.debits[0], ("1001", "40.00", "wire to Chase Checking"))


if __name__ == "__main__":
    unittest.main()
