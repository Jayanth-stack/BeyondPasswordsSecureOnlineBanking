"""Close of a still-verified ACH link is terminal and frees the fingerprint.

Unique vs still-open PRs #220/#216/#214/#213/#211 and master test_link:
those locked close of a still-pending micro, archive of a pending prenote,
close of locked, cancel of expired, close of paused (resume already_closed),
and resend of paused verified. They never locked that close of a
still-verified (active) link is closed without pause, that confirm is
invalid_status, that force_verify is already_closed, that push is
already_closed, or that the fingerprint drops from OPEN_STATUSES so the
same last4 can be re-linked. Staff archive of verified is the same
terminal close.
"""
import unittest
from decimal import Decimal

from utility.link import (
    LinkError,
    LinkPolicy,
    LinkService,
    MemoryLinkStore,
)


class LinkCloseVerifiedTests(unittest.TestCase):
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

    def _verify(self, link):
        verified = self.service.confirm_micro(
            link_id=link.link_id, actor='alice', actor_type='customer',
            amount1='0.12', amount2='0.47',
        )
        self.assertEqual(verified.status, 'verified')
        return verified

    def test_customer_close_of_verified_is_terminal_and_frees_fingerprint(self):
        link = self._add()
        self._verify(link)

        closed = self.service.set_link_status(
            link_id=link.link_id, actor='alice', actor_type='customer',
            status='close',
        )
        self.assertEqual(closed.status, 'closed')

        with self.assertRaises(LinkError) as ctx:
            self.service.confirm_micro(
                link_id=link.link_id, actor='alice', actor_type='customer',
                amount1='0.12', amount2='0.47',
            )
        self.assertEqual(ctx.exception.code, 'invalid_status')

        with self.assertRaises(LinkError) as ctx:
            self.service.force_verify(
                link_id=link.link_id, actor='teller', actor_type='tier1',
            )
        self.assertEqual(ctx.exception.code, 'already_closed')

        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='alice', actor_type='customer',
                link_id=link.link_id, amount='5.00', direction='push',
                trace_id='closed-push',
            )
        self.assertEqual(ctx.exception.code, 'already_closed')

        relinked = self._add(nickname='Chase Relink')
        self.assertEqual(relinked.status, 'pending')
        self.assertNotEqual(relinked.link_id, link.link_id)

    def test_staff_archive_of_verified_also_closes(self):
        link = self._add(nickname='Other Bank', account_last4='9900')
        self._verify(link)
        archived = self.service.set_link_status(
            link_id=link.link_id, actor='teller', actor_type='tier1',
            status='archive',
        )
        self.assertEqual(archived.status, 'closed')
        with self.assertRaises(LinkError) as ctx:
            self.service.set_link_status(
                link_id=link.link_id, actor='alice', actor_type='customer',
                status='resume',
            )
        self.assertEqual(ctx.exception.code, 'already_closed')


if __name__ == '__main__':
    unittest.main()
