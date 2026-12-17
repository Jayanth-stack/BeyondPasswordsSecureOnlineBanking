"""Push/pull of a pending prenote is not a debit/credit bypass.

Unique vs still-open PRs #237/#235/#233/#231/#229/#227/#223/#221/#220/#218/#216
and master test_link / test_link_contracts: those locked staff hold/pause of a
still-pending prenote (link_not_verified), staff activate/unpause of a
still-pending prenote (invalid_status), close of pending prenote, accept after
wait, unverified pending micro cannot move (link_not_verified), pause of
verified blocks push (link_paused), customer/staff push/pull of a still-locked
micro (link_locked, no debit), and customer/staff push/pull of a still-expired
micro (link_expired, no debit). They never locked that customer or staff
push/pull of a still-pending prenote is link_not_verified and does not debit
or credit, so prenote wait is not a move bypass around accept_prenote.
"""
import unittest
from decimal import Decimal

from utility.link import (
    LinkError,
    LinkPolicy,
    LinkService,
    MemoryLinkStore,
)


class LinkPushPendingPrenoteTests(unittest.TestCase):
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

    def test_staff_push_of_pending_prenote_does_not_debit(self):
        link = self._add(method='prenote')
        self.assertEqual(link.status, 'pending')
        self.assertEqual(link.method, 'prenote')

        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='teller', actor_type='tier1',
                link_id=link.link_id, amount='40.00', direction='push',
                trace_id='prenote-push',
            )
        self.assertEqual(ctx.exception.code, 'link_not_verified')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='teller', actor_type='tier1',
                link_id=link.link_id, amount='15.00', direction='pull',
                trace_id='prenote-pull',
            )
        self.assertEqual(ctx.exception.code, 'link_not_verified')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'pending')
        self.assertEqual(self.service.store.list_movements('alice'), [])

        with self.assertRaises(LinkError) as ctx:
            self._add(nickname='Chase Dup')
        self.assertEqual(ctx.exception.code, 'link_duplicate')

        # wait is not skipped: accept still too_soon, then verifies.
        with self.assertRaises(LinkError) as ctx:
            self.service.accept_prenote(
                link_id=link.link_id, actor='teller', actor_type='tier1',
            )
        self.assertEqual(ctx.exception.code, 'too_soon')
        self.now[0] += 86400
        accepted = self.service.accept_prenote(
            link_id=link.link_id, actor='teller', actor_type='tier1',
        )
        self.assertEqual(accepted.status, 'verified')

    def test_customer_push_of_pending_prenote_also_not_verified(self):
        link = self._add(
            method='prenote', nickname='Other Bank', account_last4='9900',
        )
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
