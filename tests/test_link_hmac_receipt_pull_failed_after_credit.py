"""HMAC receipt dict from credit_fn fails a linked ACH pull after the credit already ran.

Unique vs master test_link / test_link_contracts and still-open PRs
#253/#251/#249/#248/#245/#243/#241/#239/#237/#235/#233/#231/#229/#227/#223/#221/#220/#218/#216/#203:
those locked _classify_money_result(receipt_dict) == 'failed', HMAC receipt
from debit_fn failing a push after the debit already posted, HMAC receipt
from debit failing pull-return after credit (movement stays sent), NSF push
not counting ytd, and customer/staff push/pull of pending/paused/locked/
expired/closed/rejected. They never locked that move(pull) with credit_fn
returning a signed receipt dict raises `failed` after the credit already
posted, stores status=failed so ytd_pull stays 0.00, settle/return are
not_returnable, and a retry with a new trace_id credits again — the same
fail-closed-after-side-effect class as cheque deposit vs fund_transfers
receipts and wire recall vs credit_fn receipts, on the inbound (pull) path.
"""
import unittest
from decimal import Decimal

import tests  # noqa: F401

from utility.crypto_receipt import generate_receipt
from utility.link import (
    LinkError,
    LinkPolicy,
    LinkService,
    MemoryLinkStore,
)


class LinkHmacReceiptPullFailedAfterCreditTests(unittest.TestCase):
    def setUp(self):
        self.now = [1_718_409_600.0]
        self.debits = []
        self.credits = []
        self.amounts = [(Decimal("0.12"), Decimal("0.47"))]

        def accounts_fn(userid):
            return {
                "checkin": {"Account": 1001, "Balance": 500},
                "savings": {"Account": 1002, "Balance": 80},
                "credit": {"Account": 1003, "Balance": -20},
            }

        def debit_fn(account, amount, remark):
            self.debits.append((account, amount, remark))
            return "Amount Debited"

        def credit_fn(account, amount, remark):
            self.credits.append((account, amount, remark))
            return "Success"

        policy = LinkPolicy(
            challenge_secret="unit-secret",
            pending_ttl_seconds=86400,
            prenote_wait_seconds=86400,
            max_attempts=3,
            max_resends=2,
        )
        self.service = LinkService(
            policy,
            MemoryLinkStore(),
            clock=lambda: self.now[0],
            debit_fn=debit_fn,
            credit_fn=credit_fn,
            accounts_fn=accounts_fn,
            amount_fn=lambda: self.amounts[0],
        )

    def _add(self, **kwargs):
        return self.service.add_link(
            owner_userid="alice",
            actor="alice",
            actor_type="customer",
            nickname=kwargs.pop("nickname", "Chase Checking"),
            default_account=kwargs.pop("default_account", "1001"),
            routing_last4=kwargs.pop("routing_last4", "0210"),
            account_last4=kwargs.pop("account_last4", "7788"),
            **kwargs,
        )

    def _verify(self, link):
        verified = self.service.confirm_micro(
            link_id=link.link_id,
            actor="alice",
            actor_type="customer",
            amount1="0.12",
            amount2="0.47",
        )
        self.assertEqual(verified.status, "verified")
        return verified

    def test_hmac_receipt_from_credit_is_failed_after_pull_credit(self):
        def credit_receipt(account, amount, remark):
            self.credits.append((account, amount, remark))
            return generate_receipt(
                {
                    "to_account": account,
                    "amount": amount,
                    "nonce": "fixed",
                    "timestamp": "unused",
                }
            )

        self.service.credit_fn = credit_receipt
        link = self._add()
        self._verify(link)

        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid="alice",
                actor="alice",
                actor_type="customer",
                link_id=link.link_id,
                amount="25.00",
                direction="pull",
                trace_id="hmac-pull-1",
            )
        self.assertEqual(ctx.exception.code, "failed")
        movement = ctx.exception.extra["movement"]
        self.assertEqual(movement.status, "failed")
        self.assertEqual(self.credits, [("1001", "25.00", "ach from Chase Checking")])
        self.assertEqual(self.debits, [])

        snap = self.service.snapshot("alice")
        self.assertEqual(snap["ytd_pull"], "0.00")

        with self.assertRaises(LinkError) as settle_ctx:
            self.service.settle_movement(
                movement_id=movement.movement_id, actor="teller", actor_type="tier2"
            )
        self.assertEqual(settle_ctx.exception.code, "not_returnable")
        with self.assertRaises(LinkError) as return_ctx:
            self.service.return_movement(
                movement_id=movement.movement_id, actor="teller", actor_type="tier2"
            )
        self.assertEqual(return_ctx.exception.code, "not_returnable")
        self.assertEqual(len(self.credits), 1)

        # Same trace is idempotent (no second credit). A new trace sees a
        # verified link and posts another credit — receipt-as-failure is not a
        # money-rollback.
        again, created_again = self.service.move(
            owner_userid="alice",
            actor="alice",
            actor_type="customer",
            link_id=link.link_id,
            amount="25.00",
            direction="pull",
            trace_id="hmac-pull-1",
        )
        self.assertFalse(created_again)
        self.assertEqual(again.movement_id, movement.movement_id)
        self.assertEqual(len(self.credits), 1)

        with self.assertRaises(LinkError) as retry_ctx:
            self.service.move(
                owner_userid="alice",
                actor="alice",
                actor_type="customer",
                link_id=link.link_id,
                amount="25.00",
                direction="pull",
                trace_id="hmac-pull-2",
            )
        self.assertEqual(retry_ctx.exception.code, "failed")
        self.assertEqual(
            self.credits,
            [
                ("1001", "25.00", "ach from Chase Checking"),
                ("1001", "25.00", "ach from Chase Checking"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
