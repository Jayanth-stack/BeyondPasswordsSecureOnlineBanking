"""Hold/pause of an expired micro is not a resend/unlock bypass.

Unique vs still-open PRs #231/#229/#227/#223/#221/#220/#218/#216/#214/#213/#211
and master test_link / test_link_contracts: those locked staff hold/pause of a
still-locked micro (link_not_verified), staff hold of a still-pending prenote,
staff hold of a pending micro, confirm of expired (link_expired), customer
resend of expired (reopens pending), expired+quota-exhausted customer resend
(resend_limit), cancel of expired, and force_verify of expired. They never
locked that staff hold of a still-expired micro is link_not_verified and
leaves expired (confirm stays link_expired; fingerprint stays occupied), so
pause/resume is not a bypass around resend or force_verify.
"""
import unittest
from decimal import Decimal

from utility.link import (
    LinkError,
    LinkPolicy,
    LinkService,
    MemoryLinkStore,
)


class LinkHoldExpiredTests(unittest.TestCase):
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

    def _expire(self, link):
        self.now[0] += 86400
        changed = self.service.expire_due('alice')
        self.assertEqual(changed[0].link_id, link.link_id)
        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'expired')
        return stored

    def test_staff_hold_of_expired_does_not_reopen(self):
        link = self._expire(self._add())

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
        self.assertEqual(stored.status, 'expired')

        with self.assertRaises(LinkError) as ctx:
            self.service.confirm_micro(
                link_id=link.link_id, actor='alice', actor_type='customer',
                amount1='0.12', amount2='0.47',
            )
        self.assertEqual(ctx.exception.code, 'link_expired')

        with self.assertRaises(LinkError) as ctx:
            self._add(nickname='Chase Dup')
        self.assertEqual(ctx.exception.code, 'link_duplicate')

    def test_customer_pause_of_expired_also_not_verified(self):
        link = self._expire(self._add(nickname='Other Bank', account_last4='9900'))
        with self.assertRaises(LinkError) as ctx:
            self.service.set_link_status(
                link_id=link.link_id, actor='alice', actor_type='customer',
                status='pause',
            )
        self.assertEqual(ctx.exception.code, 'link_not_verified')
        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'expired')


if __name__ == '__main__':
    unittest.main()
