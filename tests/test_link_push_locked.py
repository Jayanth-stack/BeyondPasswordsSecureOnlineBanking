"""Push/pull of a locked micro is not a debit/credit bypass.

Unique vs still-open PRs #235/#233/#231/#229/#227/#223/#221/#220/#218/#216/#214
and master test_link / test_link_contracts: those locked staff hold/pause of a
still-locked micro (link_not_verified), confirm of locked with correct amounts
(still link_locked), customer/staff resend of locked (customer link_locked;
staff reopens pending), force_verify of locked (unlocks), close of locked
(fingerprint freed), unverified pending cannot move (link_not_verified),
pause of verified blocks push (link_paused), and customer/staff push/pull of
a still-expired micro (link_expired, no debit). They never locked that
customer or staff push/pull of a still-locked micro is link_locked and does
not debit or credit, so lock is not a move bypass around resend/force_verify.
"""
import unittest
from decimal import Decimal

from utility.link import (
    LinkError,
    LinkPolicy,
    LinkService,
    MemoryLinkStore,
)


class LinkPushLockedTests(unittest.TestCase):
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

    def test_staff_push_of_locked_does_not_debit(self):
        link = self._lock(self._add())

        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='teller', actor_type='tier1',
                link_id=link.link_id, amount='40.00', direction='push',
                trace_id='locked-push',
            )
        self.assertEqual(ctx.exception.code, 'link_locked')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='teller', actor_type='tier1',
                link_id=link.link_id, amount='15.00', direction='pull',
                trace_id='locked-pull',
            )
        self.assertEqual(ctx.exception.code, 'link_locked')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'locked')
        self.assertEqual(self.service.store.list_movements('alice'), [])

        with self.assertRaises(LinkError) as ctx:
            self._add(nickname='Chase Dup')
        self.assertEqual(ctx.exception.code, 'link_duplicate')

    def test_customer_push_of_locked_also_locked(self):
        link = self._lock(self._add(nickname='Other Bank', account_last4='9900'))
        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='alice', actor_type='customer',
                link_id=link.link_id, amount='10.00', direction='push',
            )
        self.assertEqual(ctx.exception.code, 'link_locked')
        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'locked')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])


if __name__ == '__main__':
    unittest.main()
