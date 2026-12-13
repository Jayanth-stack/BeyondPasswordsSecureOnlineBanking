"""Hold/pause of a locked micro is not an unlock bypass.

Unique vs still-open PRs #229/#227/#223/#221/#220/#218/#216/#214/#213/#211/#209
and master test_link / test_link_contracts: those locked staff hold/pause of a
still-pending prenote (link_not_verified), staff activate/unpause of a
still-pending prenote (invalid_status), pause of a pending micro, confirm of
locked with correct amounts (still link_locked), close of locked, resend of
locked (customer link_locked; staff reopens pending), and force_verify of
locked. They never locked that staff hold of a still-locked micro is
link_not_verified and leaves locked (confirm stays link_locked; fingerprint
stays occupied), so pause/resume is not an unlock bypass around resend or
force_verify.
"""
import unittest
from decimal import Decimal

from utility.link import (
    LinkError,
    LinkPolicy,
    LinkService,
    MemoryLinkStore,
)


class LinkHoldLockedTests(unittest.TestCase):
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

    def _lock(self, link):
        for _ in range(3):
            with self.assertRaises(LinkError):
                self.service.confirm_micro(
                    link_id=link.link_id, actor='alice', actor_type='customer',
                    amount1='0.01', amount2='0.02',
                )
        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'locked')
        return stored

    def test_staff_hold_of_locked_does_not_unlock(self):
        link = self._lock(self._add())

        with self.assertRaises(LinkError) as ctx:
            self.service.set_link_status(
                link_id=link.link_id, actor='teller', actor_type='tier1',
                status='hold',
            )
        self.assertEqual(ctx.exception.code, 'link_not_verified')

        with self.assertRaises(LinkError) as ctx:
            self.service.set_link_status(
                link_id=link.link_id, actor='teller', actor_type='tier1',
                status='pause',
            )
        self.assertEqual(ctx.exception.code, 'link_not_verified')

        with self.assertRaises(LinkError) as ctx:
            self.service.set_link_status(
                link_id=link.link_id, actor='teller', actor_type='tier1',
                status='activate',
            )
        self.assertEqual(ctx.exception.code, 'invalid_status')

        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'locked')

        with self.assertRaises(LinkError) as ctx:
            self.service.confirm_micro(
                link_id=link.link_id, actor='alice', actor_type='customer',
                amount1='0.12', amount2='0.47',
            )
        self.assertEqual(ctx.exception.code, 'link_locked')

        with self.assertRaises(LinkError) as ctx:
            self._add(nickname='Chase Dup')
        self.assertEqual(ctx.exception.code, 'link_duplicate')

    def test_customer_pause_of_locked_also_not_verified(self):
        link = self._lock(self._add(nickname='Other Bank', account_last4='9900'))
        with self.assertRaises(LinkError) as ctx:
            self.service.set_link_status(
                link_id=link.link_id, actor='alice', actor_type='customer',
                status='pause',
            )
        self.assertEqual(ctx.exception.code, 'link_not_verified')
        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'locked')


if __name__ == '__main__':
    unittest.main()
