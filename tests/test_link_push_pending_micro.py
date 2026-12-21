"""Push/pull of a still-pending micro-deposit is not a debit/credit bypass.

Unique vs still-open PRs #245/#243/#241/#239/#237/#235/#233/#231/#229/#227/#223/#221/#220/#218/#216
and master test_link / test_link_contracts: those locked customer pull of an
unverified pending micro (link_not_verified, no subsequent confirm),
customer/staff push/pull of pending prenote / paused verified / rejected
prenote / closed verified / locked / expired, pause/resume of pending micro,
and hold of pending prenote. They never locked that customer or staff
push/pull of a still-pending micro is link_not_verified and does not debit
or credit, that the fingerprint stays occupied (re-link is link_duplicate),
or that confirm with the original amounts still verifies then push actually
debits — pending wait is not a move bypass around confirm.
"""
import unittest
from decimal import Decimal

from utility.link import (
    LinkError,
    LinkPolicy,
    LinkService,
    MemoryLinkStore,
)


class LinkPushPendingMicroTests(unittest.TestCase):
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

    def test_staff_push_of_pending_micro_does_not_debit(self):
        link = self._add()
        self.assertEqual(link.status, 'pending')

        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='teller', actor_type='tier1',
                link_id=link.link_id, amount='40.00', direction='push',
                trace_id='pending-staff-push',
            )
        self.assertEqual(ctx.exception.code, 'link_not_verified')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='teller', actor_type='tier1',
                link_id=link.link_id, amount='15.00', direction='pull',
                trace_id='pending-staff-pull',
            )
        self.assertEqual(ctx.exception.code, 'link_not_verified')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'pending')
        self.assertEqual(self.service.store.list_movements('alice'), [])

        # fingerprint stays occupied while pending.
        with self.assertRaises(LinkError) as ctx:
            self._add(nickname='Chase Relink')
        self.assertEqual(ctx.exception.code, 'link_duplicate')

        verified = self.service.confirm_micro(
            link_id=link.link_id, actor='alice', actor_type='customer',
            amount1='0.12', amount2='0.47',
        )
        self.assertEqual(verified.status, 'verified')
        movement, created = self.service.move(
            owner_userid='alice', actor='teller', actor_type='tier1',
            link_id=link.link_id, amount='10.00', direction='push',
            trace_id='confirm-push',
        )
        self.assertTrue(created)
        self.assertEqual(movement.status, 'sent')
        self.assertEqual(self.debits, [('1001', '10.00', 'ach to Chase Checking')])
        self.assertEqual(self.credits, [])

    def test_customer_push_of_pending_micro_also_unverified(self):
        # Master only locked customer *pull* of unverified. Push of a still-
        # pending micro must not debit either.
        link = self._add(nickname='Other Bank', account_last4='9900')
        self.assertEqual(link.status, 'pending')
        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='alice', actor_type='customer',
                link_id=link.link_id, amount='10.00', direction='push',
            )
        self.assertEqual(ctx.exception.code, 'link_not_verified')
        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'pending')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])


if __name__ == '__main__':
    unittest.main()
