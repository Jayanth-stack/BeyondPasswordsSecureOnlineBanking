"""Resend of a paused verified link demotes it back to pending.

Unique vs still-open PRs #218/#216/#214/#205 and master test_link /
test_link_contracts: those locked confirm of paused as invalid_status,
resend of verified as already_verified, customer resend of expired
reopening pending, expired+quota-exhausted resend_limit, staff resend of
locked, and force_verify of paused unpausing. They never locked that
resend_challenge of a paused verified link reissues a digest and sets
status back to pending for customer and staff (old amounts
amounts_incorrect; new amounts confirm), which is a verified-link bypass
around resume.
"""
import unittest
from decimal import Decimal

from utility.link import (
    LinkError,
    LinkPolicy,
    LinkService,
    MemoryLinkStore,
)


class LinkPausedResendTests(unittest.TestCase):
    def setUp(self):
        self.now = [1_718_409_600.0]
        self.amounts = [(Decimal('0.12'), Decimal('0.47'))]

        def accounts_fn(userid):
            return {
                'checkin': {'Account': 1001, 'Balance': 500},
                'savings': {'Account': 1002, 'Balance': 80},
                'credit': {'Account': 1003, 'Balance': -20},
            }

        policy = LinkPolicy(
            challenge_secret='unit-secret',
            pending_ttl_seconds=86400,
            prenote_wait_seconds=86400,
            max_attempts=3,
            max_resends=2,
        )
        self.service = LinkService(
            policy,
            MemoryLinkStore(),
            clock=lambda: self.now[0],
            debit_fn=lambda account, amount, remark: 'Amount Debited',
            credit_fn=lambda account, amount, remark: 'Success',
            accounts_fn=accounts_fn,
            amount_fn=lambda: self.amounts[0],
        )

    def _add(self, **kwargs):
        return self.service.add_link(
            owner_userid='alice',
            actor='alice',
            actor_type='customer',
            nickname=kwargs.pop('nickname', 'Chase Checking'),
            default_account=kwargs.pop('default_account', '1001'),
            routing_last4=kwargs.pop('routing_last4', '0210'),
            account_last4=kwargs.pop('account_last4', '7788'),
            **kwargs,
        )

    def _verify_and_pause(self, link):
        verified = self.service.confirm_micro(
            link_id=link.link_id, actor='alice', actor_type='customer',
            amount1='0.12', amount2='0.47',
        )
        self.assertEqual(verified.status, 'verified')
        paused = self.service.set_link_status(
            link_id=link.link_id, actor='alice', actor_type='customer',
            status='pause',
        )
        self.assertEqual(paused.status, 'paused')
        return paused

    def test_customer_resend_of_paused_reopens_pending(self):
        link = self._add()
        old = link.challenge_digest
        self._verify_and_pause(link)

        with self.assertRaises(LinkError) as ctx:
            self.service.confirm_micro(
                link_id=link.link_id, actor='alice', actor_type='customer',
                amount1='0.12', amount2='0.47',
            )
        self.assertEqual(ctx.exception.code, 'invalid_status')

        self.amounts[0] = (Decimal('0.03'), Decimal('0.88'))
        resent = self.service.resend_challenge(
            link_id=link.link_id, actor='alice', actor_type='customer',
        )
        self.assertEqual(resent.status, 'pending')
        self.assertNotEqual(resent.challenge_digest, old)
        self.assertEqual(resent.resends, 1)

        with self.assertRaises(LinkError) as ctx:
            self.service.confirm_micro(
                link_id=link.link_id, actor='alice', actor_type='customer',
                amount1='0.12', amount2='0.47',
            )
        self.assertEqual(ctx.exception.code, 'amounts_incorrect')

        verified = self.service.confirm_micro(
            link_id=link.link_id, actor='alice', actor_type='customer',
            amount1='0.03', amount2='0.88',
        )
        self.assertEqual(verified.status, 'verified')

    def test_staff_resend_of_paused_also_reopens_pending(self):
        link = self._add(nickname='Other Bank', account_last4='9900')
        self._verify_and_pause(link)
        self.amounts[0] = (Decimal('0.21'), Decimal('0.34'))
        resent = self.service.resend_challenge(
            link_id=link.link_id, actor='teller', actor_type='tier1',
        )
        self.assertEqual(resent.status, 'pending')
        verified = self.service.confirm_micro(
            link_id=link.link_id, actor='teller', actor_type='tier1',
            amount1='0.21', amount2='0.34',
        )
        self.assertEqual(verified.status, 'verified')


if __name__ == '__main__':
    unittest.main()
