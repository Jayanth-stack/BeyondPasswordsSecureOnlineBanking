"""High-risk Fedwire contracts missing from the original PR #73 tests.

IDOR, global trace replay, HMAC-receipt classification, staff fee waiver,
weekend-observed holidays, principal-then-fee NSF, and OFAC+dual-control.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import unittest

import tests  # noqa: F401

from utility.crypto_receipt import generate_receipt
from utility.wire import (
    MemoryWireStore,
    WireCalendar,
    WireError,
    WirePolicy,
    WireService,
    _classify_money_result,
    compose_omad,
    us_fed_holidays,
)


ET = timezone(timedelta(hours=-4))


def ts(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=ET).timestamp()


class HolidayAndOmadTests(unittest.TestCase):
    def test_remaining_2024_fed_holidays(self):
        days = us_fed_holidays(2024)
        self.assertIn(date(2024, 1, 1), days)
        self.assertIn(date(2024, 1, 15), days)
        self.assertIn(date(2024, 2, 19), days)
        self.assertIn(date(2024, 5, 27), days)
        self.assertIn(date(2024, 6, 19), days)
        self.assertIn(date(2024, 9, 2), days)
        self.assertIn(date(2024, 10, 14), days)
        self.assertIn(date(2024, 11, 11), days)
        self.assertIn(date(2024, 11, 28), days)
        self.assertIn(date(2024, 12, 25), days)

    def test_saturday_and_sunday_observed(self):
        # July 4 2026 is Saturday -> Friday observed. Jan 1 2023 is Sunday -> Monday.
        self.assertIn(date(2026, 7, 3), us_fed_holidays(2026))
        self.assertNotIn(date(2026, 7, 4), us_fed_holidays(2026))
        self.assertIn(date(2023, 1, 2), us_fed_holidays(2023))
        self.assertNotIn(date(2023, 1, 1), us_fed_holidays(2023))
        self.assertIn(date(2023, 11, 10), us_fed_holidays(2023))
        self.assertIn(date(2022, 6, 20), us_fed_holidays(2022))
        self.assertIn(date(2022, 12, 26), us_fed_holidays(2022))

    def test_extra_holiday_and_juneteenth_cutoff(self):
        calendar = WireCalendar(
            cutoff_hour=17,
            tz_offset_hours=-4,
            extra_holidays=("2024-06-18",),
        )
        juneteenth = ts(2024, 6, 19, 10, 0)
        self.assertEqual(calendar.value_date(juneteenth).isoformat(), "2024-06-20")
        extra = ts(2024, 6, 18, 10, 0)
        self.assertEqual(calendar.value_date(extra).isoformat(), "2024-06-20")

    def test_omad_layout(self):
        self.assertEqual(compose_omad("20240614", 7), "20240614FRBNY001000007")
        with self.assertRaises(WireError) as ctx:
            compose_omad("2024-06-14", 1)
        self.assertEqual(ctx.exception.code, "invalid_imad")


class WireIntegrityContractTests(unittest.TestCase):
    def setUp(self):
        self.now = [ts(2024, 6, 14, 11, 0)]
        self.debits = []
        self.credits = []
        self.accounts = {
            "alice": {
                "checkin": {"Account": 1001, "Balance": 5000},
                "savings": {"Account": 1002, "Balance": 80},
                "credit": {"Account": 1003, "Balance": -20},
            },
            "bob": {
                "checkin": {"Account": 2001, "Balance": 2000},
                "savings": {"Account": 2002, "Balance": 10},
                "credit": "None",
            },
        }

        def debit_fn(account, amount, remark):
            self.debits.append((account, amount, remark))
            return "Amount Debited"

        def credit_fn(account, amount, remark):
            self.credits.append((account, amount, remark))
            return "Success"

        self.service = WireService(
            WirePolicy(outbound_fee=Decimal("25.00"), dual_control_threshold=Decimal("10000.00")),
            MemoryWireStore(),
            clock=lambda: self.now[0],
            debit_fn=debit_fn,
            credit_fn=credit_fn,
            accounts_fn=lambda userid: self.accounts.get(userid, {}),
            calendar=WireCalendar(cutoff_hour=17, tz_offset_hours=-4),
        )

    def _add(self, owner="alice", actor=None, actor_type="customer", **kwargs):
        return self.service.add_beneficiary(
            owner_userid=owner,
            actor=actor or owner,
            actor_type=actor_type,
            nickname=kwargs.pop("nickname", "Chase Checking"),
            legal_name=kwargs.pop("legal_name", "Ada Lovelace"),
            aba=kwargs.pop("aba", "021000021"),
            account_number=kwargs.pop("account_number", "77881234"),
            street=kwargs.pop("street", "1 Federal St"),
            city=kwargs.pop("city", "New York"),
            state=kwargs.pop("state", "NY"),
            postal=kwargs.pop("postal", "10004"),
            default_account=kwargs.pop("default_account", "1001" if owner == "alice" else "2001"),
        )

    def test_customer_cannot_view_or_send_someone_elses_wire(self):
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid="alice", actor="alice", actor_type="customer",
            beneficiary_id=bene.beneficiary_id, amount="40.00", trace_id="alice-1",
        )
        with self.assertRaises(WireError) as ctx:
            self.service.get_wire(wire_id=wire.wire_id, actor="bob", actor_type="customer")
        self.assertEqual(ctx.exception.code, "wire_forbidden")
        with self.assertRaises(WireError) as ctx:
            self.service.get_beneficiary(
                beneficiary_id=bene.beneficiary_id, actor="bob", actor_type="customer",
            )
        self.assertEqual(ctx.exception.code, "wire_forbidden")
        with self.assertRaises(WireError) as ctx:
            self.service.originate(
                owner_userid="alice", actor="bob", actor_type="customer",
                beneficiary_id=bene.beneficiary_id, amount="40.00",
            )
        self.assertEqual(ctx.exception.code, "wire_forbidden")
        with self.assertRaises(WireError) as ctx:
            self.service.originate(
                owner_userid="bob", actor="bob", actor_type="customer",
                beneficiary_id=bene.beneficiary_id, amount="40.00",
            )
        self.assertEqual(ctx.exception.code, "wire_forbidden")
        self.assertEqual(len([row for row in self.debits if row[1] == "40.00"]), 1)
        staff = self.service.get_wire(wire_id=wire.wire_id, actor="teller", actor_type="tier1")
        self.assertEqual(staff.userid, "alice")

    def test_trace_id_is_global_so_bob_can_replay_alices_wire(self):
        alice = self._add()
        bob = self._add(owner="bob", nickname="Ally", account_number="99001122")
        first, created = self.service.originate(
            owner_userid="alice", actor="alice", actor_type="customer",
            beneficiary_id=alice.beneficiary_id, amount="40.00", trace_id="wire-shared",
        )
        self.assertTrue(created)
        replay, created_again = self.service.originate(
            owner_userid="bob", actor="bob", actor_type="customer",
            beneficiary_id=bob.beneficiary_id, amount="80.00", trace_id="wire-shared",
        )
        self.assertFalse(created_again)
        self.assertEqual(replay.wire_id, first.wire_id)
        self.assertEqual(replay.userid, "alice")
        self.assertEqual(len([row for row in self.debits if row[1] == "40.00"]), 1)
        self.assertEqual(self.debits[0][0], "1001")

    def test_hmac_receipt_from_debit_is_treated_as_failed_wire(self):
        self.assertEqual(_classify_money_result("Amount Debited"), "ok")
        receipt = generate_receipt({"from_account": 10, "amount": 40.0, "status": "done"})
        self.assertEqual(_classify_money_result(receipt), "failed")
        bene = self._add()
        self.service.debit_fn = lambda account, amount, remark: generate_receipt({
            "from_account": account, "amount": amount, "status": "done",
        })
        with self.assertRaises(WireError) as ctx:
            self.service.originate(
                owner_userid="alice", actor="alice", actor_type="customer",
                beneficiary_id=bene.beneficiary_id, amount="40.00", trace_id="rcpt-1",
            )
        self.assertEqual(ctx.exception.code, "failed")
        stored = self.service.store.get_wire_by_trace("rcpt-1")
        self.assertEqual(stored.status, "failed")
        self.assertEqual(stored.imad, "")

    def test_customer_waive_is_ignored_staff_waive_zeros_fee(self):
        bene = self._add()
        charged, _ = self.service.originate(
            owner_userid="alice", actor="alice", actor_type="customer",
            beneficiary_id=bene.beneficiary_id, amount="40.00",
            trace_id="fee-1", waive_fee=True,
        )
        self.assertEqual(charged.fee, "25.00")
        self.assertEqual(charged.fee_status, "collected")
        self.assertEqual(self.debits[1][1], "25.00")
        with self.assertRaises(WireError) as ctx:
            self.service.waive_fee(wire_id=charged.wire_id, actor="alice", actor_type="customer")
        self.assertEqual(ctx.exception.code, "wire_forbidden")

        queued_bene = self._add(nickname="Wells", account_number="55667788")
        self.now[0] = ts(2024, 6, 14, 18, 0)
        queued, _ = self.service.originate(
            owner_userid="alice", actor="alice", actor_type="customer",
            beneficiary_id=queued_bene.beneficiary_id, amount="33.00", trace_id="fee-q",
        )
        self.assertEqual(queued.status, "queued")
        waived = self.service.waive_fee(
            wire_id=queued.wire_id, actor="teller", actor_type="tier2",
        )
        self.assertEqual(waived.fee, "0.00")
        self.assertEqual(waived.fee_status, "waived")

        self.now[0] = ts(2024, 6, 17, 11, 0)
        staff_sent, _ = self.service.originate(
            owner_userid="alice", actor="teller", actor_type="tier1",
            beneficiary_id=queued_bene.beneficiary_id, amount="40.00",
            trace_id="fee-staff", waive_fee=True,
        )
        self.assertEqual(staff_sent.status, "sent")
        self.assertEqual(staff_sent.fee, "0.00")
        self.assertEqual(staff_sent.fee_status, "waived")
        with self.assertRaises(WireError) as ctx:
            self.service.waive_fee(wire_id=staff_sent.wire_id, actor="teller", actor_type="tier2")
        self.assertEqual(ctx.exception.code, "invalid_status")

    def test_fee_nsf_keeps_principal_imad(self):
        def debit(account, amount, remark):
            self.debits.append((account, amount, remark))
            if "wire fee" in remark:
                return "Insufficient Balance"
            return "Amount Debited"

        self.service.debit_fn = debit
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid="alice", actor="alice", actor_type="customer",
            beneficiary_id=bene.beneficiary_id, amount="40.00", trace_id="fee-nsf",
        )
        self.assertEqual(wire.status, "sent")
        self.assertEqual(wire.fee_status, "nsf")
        self.assertTrue(wire.imad.startswith("20240614KONOHA01"))
        self.assertEqual(self.debits[0][1], "40.00")
        self.assertEqual(self.debits[1][1], "25.00")

    def test_recall_refunds_collected_fee(self):
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid="alice", actor="alice", actor_type="customer",
            beneficiary_id=bene.beneficiary_id, amount="60.00", trace_id="recall-fee",
        )
        self.assertEqual(wire.fee_status, "collected")
        recalled = self.service.recall_wire(
            wire_id=wire.wire_id, actor="teller", actor_type="tier2",
        )
        self.assertEqual(recalled.status, "recalled")
        self.assertEqual(self.credits[0][1], "60.00")
        self.assertEqual(self.credits[1][1], "25.00")
        self.assertIn("wire fee recalled", self.credits[1][2])

    def test_ofac_override_of_high_value_goes_to_dual_control(self):
        bene = self._add(nickname="Blocked", legal_name="Blocked Person")
        wire, _ = self.service.originate(
            owner_userid="alice", actor="maker", actor_type="tier1",
            beneficiary_id=bene.beneficiary_id, amount="10000.00", trace_id="ofac-hv",
        )
        self.assertEqual(wire.status, "held")
        self.assertEqual(self.debits, [])
        pending = self.service.override_ofac(
            wire_id=wire.wire_id, actor="maker", actor_type="tier1", note="cleared",
        )
        self.assertEqual(pending.status, "pending_release")
        self.assertEqual(self.debits, [])
        with self.assertRaises(WireError) as ctx:
            self.service.release_wire(wire_id=wire.wire_id, actor="maker", actor_type="tier1")
        self.assertEqual(ctx.exception.code, "same_approver")

    def test_staff_can_add_for_customer_customer_cannot_add_for_other(self):
        staff_bene = self._add(actor="teller", actor_type="tier1", nickname="StaffAdded")
        self.assertEqual(staff_bene.userid, "alice")
        self.assertEqual(staff_bene.actor, "teller")
        with self.assertRaises(WireError) as ctx:
            self._add(owner="bob", actor="alice", actor_type="customer", nickname="Stolen")
        self.assertEqual(ctx.exception.code, "wire_forbidden")


if __name__ == "__main__":
    unittest.main()
