"""Hold/pause of a still-pending prenote is not a wait bypass.

Unique vs still-open PRs #227/#223/#221/#220/#216/#214/#213/#211/#209 and
master test_link: those locked staff activate/unpause of a still-pending
prenote (invalid_status), customer resume of pending prenote, customer close
of a still-pending prenote, staff archive of a pending prenote, pause of a
pending micro (link_not_verified), force_verify skip of prenote wait, accept
after wait, and resend of paused verified. They never locked that staff hold
of a still-pending prenote is link_not_verified and leaves pending (accept
stays too_soon; fingerprint stays occupied), so pause is not a wait bypass
around accept_prenote.
"""
import unittest
from decimal import Decimal

from utility.link import (
    LinkError,
    LinkPolicy,
    LinkService,
    MemoryLinkStore,
)


class LinkHoldPendingPrenoteTests(unittest.TestCase):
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

    def test_staff_hold_of_pending_prenote_does_not_skip_wait(self):
        link = self._add(method='prenote')
        self.assertEqual(link.status, 'pending')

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

        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'pending')

        with self.assertRaises(LinkError) as ctx:
            self.service.accept_prenote(
                link_id=link.link_id, actor='teller', actor_type='tier1',
            )
        self.assertEqual(ctx.exception.code, 'too_soon')

        with self.assertRaises(LinkError) as ctx:
            self._add(nickname='Chase Dup', method='prenote')
        self.assertEqual(ctx.exception.code, 'link_duplicate')

        self.now[0] += 86400
        accepted = self.service.accept_prenote(
            link_id=link.link_id, actor='teller', actor_type='tier1',
        )
        self.assertEqual(accepted.status, 'verified')

    def test_customer_pause_of_pending_prenote_also_not_verified(self):
        link = self._add(nickname='Other Bank', account_last4='9900', method='prenote')
        with self.assertRaises(LinkError) as ctx:
            self.service.set_link_status(
                link_id=link.link_id, actor='alice', actor_type='customer',
                status='pause',
            )
        self.assertEqual(ctx.exception.code, 'link_not_verified')
        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'pending')


if __name__ == '__main__':
    unittest.main()
