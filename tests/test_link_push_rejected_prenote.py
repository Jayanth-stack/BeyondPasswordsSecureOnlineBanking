"""Push/pull of a rejected prenote is not a debit/credit bypass.

Unique vs still-open PRs #241/#239/#237/#235/#233/#231/#229/#227/#223/#221/#220/#218
and master test_link / test_link_contracts / test_link_routes: those locked
staff reject_prenote of a pending prenote (rejected, fingerprint freed,
accept_prenote invalid_status, force_verify already_closed, re-link of the
same last4), customer cannot reject prenote, customer/staff push/pull of a
still-closed verified link (already_closed, fingerprint freed then re-link
move), customer/staff push/pull of a still-pending prenote
(link_not_verified), customer/staff push/pull of a still-locked micro
(link_locked), and customer/staff push/pull of a still-expired micro
(link_expired). They never locked that customer or staff push/pull of a
still-rejected prenote is already_rejected and does not debit or credit, or
that the freed fingerprint can be re-linked (micro) and then actually moved.
"""
import unittest
from decimal import Decimal

from utility.link import (
    LinkError,
    LinkPolicy,
    LinkService,
    MemoryLinkStore,
)


class LinkPushRejectedPrenoteTests(unittest.TestCase):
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

    def test_staff_push_of_rejected_prenote_does_not_debit(self):
        link = self._add(method='prenote')
        self.assertEqual(link.status, 'pending')

        rejected = self.service.reject_prenote(
            link_id=link.link_id, actor='teller', actor_type='tier1',
        )
        self.assertEqual(rejected.status, 'rejected')

        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='teller', actor_type='tier1',
                link_id=link.link_id, amount='40.00', direction='push',
                trace_id='rejected-staff-push',
            )
        self.assertEqual(ctx.exception.code, 'already_rejected')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='teller', actor_type='tier1',
                link_id=link.link_id, amount='15.00', direction='pull',
                trace_id='rejected-staff-pull',
            )
        self.assertEqual(ctx.exception.code, 'already_rejected')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'rejected')
        self.assertEqual(self.service.store.list_movements('alice'), [])

        # fingerprint is freed: same last4 can be re-linked as a micro and moved.
        relinked = self._add(nickname='Chase Relink')
        self.assertEqual(relinked.status, 'pending')
        self.assertNotEqual(relinked.link_id, link.link_id)
        self._verify(relinked)
        movement, created = self.service.move(
            owner_userid='alice', actor='alice', actor_type='customer',
            link_id=relinked.link_id, amount='10.00', direction='push',
            trace_id='relink-push',
        )
        self.assertTrue(created)
        self.assertEqual(movement.status, 'sent')
        self.assertEqual(self.debits, [('1001', '10.00', 'ach to Chase Relink')])
        self.assertEqual(self.credits, [])

    def test_customer_pull_of_rejected_prenote_also_already_rejected(self):
        link = self._add(
            method='prenote', nickname='Other Bank', account_last4='9900',
        )
        self.service.reject_prenote(
            link_id=link.link_id, actor='teller', actor_type='tier1',
        )
        with self.assertRaises(LinkError) as ctx:
            self.service.move(
                owner_userid='alice', actor='alice', actor_type='customer',
                link_id=link.link_id, amount='10.00', direction='pull',
            )
        self.assertEqual(ctx.exception.code, 'already_rejected')
        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'rejected')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])


if __name__ == '__main__':
    unittest.main()
