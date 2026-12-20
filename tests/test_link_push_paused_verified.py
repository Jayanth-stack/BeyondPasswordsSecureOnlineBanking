"""Push/pull of a paused verified link is not a debit/credit bypass.

Unique vs still-open PRs #243/#241/#239/#237/#235/#233/#231/#229/#227/#223/#221/#220/#218/#216
and master test_link / test_link_contracts: those locked customer push of a
paused verified link then close (link_paused, then already_closed on resume),
confirm of paused (invalid_status), resend of paused verified (reopens
pending), close of paused, customer/staff push/pull of rejected prenote /
closed verified / pending prenote / locked / expired, and hold/pause of
pending/locked/expired. They never locked that customer or staff push/pull of
a still-paused verified link is link_paused and does not debit or credit, that
the fingerprint stays occupied (re-link is link_duplicate), or that staff
resume then push actually debits — pause is not a move bypass around resume.
"""
import unittest
from decimal import Decimal

from utility.link import (
    LinkError,
    LinkPolicy,
    LinkService,
    MemoryLinkStore,
)


class LinkPushPausedVerifiedTests(unittest.TestCase):
    def setUp(self):
        self.now = [1_718_409_600.0]
        self.debits = []
        self.credits = []
        self.amounts = [(Decimal('0.12'), Decimal('0.47'))]

        def accounts_fn(userid):
            return {
                'checkin': {'Account': 1001, 'Balance': 500},
                'savings': {'Account': 1002, 'Balance': 80},
                'credit': {'Account': 1003, 'Balance': -20},
            }

        def debit_fn(account, amount, remark):
            self.debits.append((account, amount, remark))
            return 'Amount Debited'

        def credit_fn(account, amount, remark):
            self.credits.append((account, amount, remark))
            return 'Success'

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
            debit_fn=debit_fn,
            credit_fn=credit_fn,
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

    def test_staff_push_of_paused_verified_does_not_debit(self):
        link = self._add()
        self._verify(link)
        paused = self.service.set_link_status(
            link_id=link.link_id, actor='teller', actor_type='tier1',
            status='hold',
        )
        self.assertEqual(paused.status, 'paused')

        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='teller', actor_type='tier1',
                link_id=link.link_id, amount='40.00', direction='push',
                trace_id='paused-staff-push',
            )
        self.assertEqual(ctx.exception.code, 'link_paused')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='teller', actor_type='tier1',
                link_id=link.link_id, amount='15.00', direction='pull',
                trace_id='paused-staff-pull',
            )
        self.assertEqual(ctx.exception.code, 'link_paused')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'paused')
        self.assertEqual(self.service.store.list_movements('alice'), [])

        # fingerprint stays occupied while paused.
        with self.assertRaises(LinkError) as ctx:
            self._add(nickname='Chase Relink')
        self.assertEqual(ctx.exception.code, 'link_duplicate')

        resumed = self.service.set_link_status(
            link_id=link.link_id, actor='teller', actor_type='tier1',
            status='activate',
        )
        self.assertEqual(resumed.status, 'verified')
        movement, created = self.service.move(
            owner_userid='alice', actor='teller', actor_type='tier1',
            link_id=link.link_id, amount='10.00', direction='push',
            trace_id='resume-push',
        )
        self.assertTrue(created)
        self.assertEqual(movement.status, 'sent')
        self.assertEqual(self.debits, [('1001', '10.00', 'ach to Chase Checking')])
        self.assertEqual(self.credits, [])

    def test_customer_pull_of_paused_verified_also_paused(self):
        link = self._add(nickname='Other Bank', account_last4='9900')
        self._verify(link)
        paused = self.service.set_link_status(
            link_id=link.link_id, actor='alice', actor_type='customer',
            status='pause',
        )
        self.assertEqual(paused.status, 'paused')
        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='alice', actor_type='customer',
                link_id=link.link_id, amount='10.00', direction='pull',
            )
        self.assertEqual(ctx.exception.code, 'link_paused')
        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'paused')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])


if __name__ == '__main__':
    unittest.main()
