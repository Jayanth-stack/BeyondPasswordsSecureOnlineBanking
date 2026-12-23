"""Recall of a sent wire must refund the collected fee, not just the principal.

Unique vs master test_wire / test_wire_routes and still-open dual-control
calendar PRs (#249/#248/#245/#243/#241/#237): those lock originate/release/NSF
principal, complete→OMAD, recall of a second sent wire crediting principal
only (`credits[0][1] == '15.00'`), and waive-before-send. They never locked
that a sent wire with fee_status=collected credits principal AND the $25 fee
on recall, that fee_status=nsf after a successful principal debit refunds
principal only, that a second recall is already_recalled with no extra
credit, or that an HMAC receipt dict from credit_fn is recall_failed after
the principal credit already ran — the same fail-closed-after-side-effect
class as cheque deposit vs fund_transfers receipts.
"""
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import tests  # noqa: F401

from utility.crypto_receipt import generate_receipt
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


class WireRecallRefundsCollectedFeeTests(unittest.TestCase):
    def setUp(self):
        self.now = [ts(2024, 6, 14, 11, 0)]
        self.debits = []
        self.credits = []

        def debit_fn(account, amount, remark):
            self.debits.append((account, amount, remark))
            return "Amount Debited"

        def credit_fn(account, amount, remark):
            self.credits.append((account, amount, remark))
            return "Success"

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
                "checkin": {"Account": 1001, "Balance": 5000},
                "savings": {"Account": 1002, "Balance": 80},
                "credit": {"Account": 1003, "Balance": -20},
            },
            calendar=WireCalendar(cutoff_hour=17, tz_offset_hours=-4),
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

    def test_recall_credits_principal_and_collected_fee(self):
        bene = self._add()
        wire, created = self.service.originate(
            owner_userid="alice",
            actor="alice",
            actor_type="customer",
            beneficiary_id=bene.beneficiary_id,
            amount="60.00",
            trace_id="recall-fee-1",
        )
        self.assertTrue(created)
        self.assertEqual(wire.status, "sent")
        self.assertEqual(wire.fee_status, "collected")
        self.assertEqual(
            self.debits,
            [
                ("1001", "60.00", "wire to Chase Checking"),
                ("1001", "25.00", "wire fee %s" % wire.imad),
            ],
        )

        recalled = self.service.recall_wire(
            wire_id=wire.wire_id, actor="teller", actor_type="tier2"
        )
        self.assertEqual(recalled.status, "recalled")
        self.assertEqual(
            self.credits,
            [
                ("1001", "60.00", "wire recalled from Chase Checking"),
                ("1001", "25.00", "wire fee recalled %s" % wire.imad),
            ],
        )

        with self.assertRaises(WireError) as ctx:
            self.service.recall_wire(
                wire_id=wire.wire_id, actor="teller", actor_type="tier2"
            )
        self.assertEqual(ctx.exception.code, "already_recalled")
        self.assertEqual(len(self.credits), 2)

    def test_recall_skips_fee_credit_when_fee_was_nsf(self):
        calls = {"n": 0}

        def debit_fee_nsf(account, amount, remark):
            self.debits.append((account, amount, remark))
            calls["n"] += 1
            if calls["n"] == 1:
                return "Amount Debited"
            return "Insufficient Balance"

        self.service.debit_fn = debit_fee_nsf
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid="alice",
            actor="alice",
            actor_type="customer",
            beneficiary_id=bene.beneficiary_id,
            amount="40.00",
            trace_id="recall-fee-nsf",
        )
        self.assertEqual(wire.status, "sent")
        self.assertEqual(wire.fee_status, "nsf")

        recalled = self.service.recall_wire(
            wire_id=wire.wire_id, actor="teller", actor_type="tier2"
        )
        self.assertEqual(recalled.status, "recalled")
        self.assertEqual(self.credits, [("1001", "40.00", "wire recalled from Chase Checking")])

    def test_hmac_receipt_from_credit_is_recall_failed_after_principal_credit(self):
        def credit_receipt(account, amount, remark):
            self.credits.append((account, amount, remark))
            return generate_receipt(
                {
                    "from_account": account,
                    "amount": amount,
                    "nonce": "fixed",
                    "timestamp": "unused",
                }
            )

        self.service.credit_fn = credit_receipt
        bene = self._add()
        wire, _ = self.service.originate(
            owner_userid="alice",
            actor="alice",
            actor_type="customer",
            beneficiary_id=bene.beneficiary_id,
            amount="30.00",
            trace_id="recall-receipt",
        )
        with self.assertRaises(WireError) as ctx:
            self.service.recall_wire(
                wire_id=wire.wire_id, actor="teller", actor_type="tier2"
            )
        self.assertEqual(ctx.exception.code, "recall_failed")
        stored = self.service.store.get_wire(wire.wire_id)
        self.assertEqual(stored.status, "sent")
        # Principal credit already ran; fee credit must not.
        self.assertEqual(
            self.credits,
            [("1001", "30.00", "wire recalled from Chase Checking")],
        )


if __name__ == "__main__":
    unittest.main()
