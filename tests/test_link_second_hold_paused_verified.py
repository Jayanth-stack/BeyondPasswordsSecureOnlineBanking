"""Second hold of a paused verified link is already_paused, not a debit bypass.

Unique vs still-open PRs #248/#245/#243/#241/#239/#237/#235/#233/#231/#229/#227/#223/#221/#220/#218/#216
and master test_link / test_link_contracts: those locked customer/staff
push/pull of a still-paused verified link (link_paused, fingerprint occupied,
resume then push debits), confirm of paused, resend of paused verified,
close of paused, second pause of verified (master already_paused on a
fresh pause of verified is not locked — only first pause then move),
hold/pause of pending/locked/expired, and push/pull of pending micro /
pending prenote / rejected / closed / locked / expired. They never locked
that a second staff hold (or customer pause) of a still-paused verified
link is already_paused and leaves paused (fingerprint stays occupied as
link_duplicate), so a repeated hold is not a resume/move bypass — staff
activate then push still debits.
"""
import unittest
from decimal import Decimal

from utility.link import (
    LinkError,
    LinkPolicy,
    LinkService,
    MemoryLinkStore,
)


class LinkSecondHoldPausedVerifiedTests(unittest.TestCase):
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

    def test_staff_second_hold_of_paused_verified_is_already_paused(self):
        link = self._add()
        self._verify(link)
        paused = self.service.set_link_status(
            link_id=link.link_id, actor='teller', actor_type='tier1',
            status='hold',
        )
        self.assertEqual(paused.status, 'paused')

        with self.assertRaises(LinkError) as ctx:
            self.service.set_link_status(
                link_id=link.link_id, actor='teller', actor_type='tier1',
                status='hold',
            )
        self.assertEqual(ctx.exception.code, 'already_paused')

        with self.assertRaises(LinkError) as ctx:
            self.service.set_link_status(
                link_id=link.link_id, actor='teller', actor_type='tier1',
                status='pause',
            )
        self.assertEqual(ctx.exception.code, 'already_paused')

        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'paused')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])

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
            trace_id='second-hold-resume-push',
        )
        self.assertTrue(created)
        self.assertEqual(movement.status, 'sent')
        self.assertEqual(self.debits, [('1001', '10.00', 'ach to Chase Checking')])
        self.assertEqual(self.credits, [])

    def test_customer_second_pause_of_paused_verified_also_already_paused(self):
        link = self._add(nickname='Other Bank', account_last4='9900')
        self._verify(link)
        paused = self.service.set_link_status(
            link_id=link.link_id, actor='alice', actor_type='customer',
            status='pause',
        )
        self.assertEqual(paused.status, 'paused')
        with self.assertRaises(LinkError) as ctx:
            self.service.set_link_status(
                link_id=link.link_id, actor='alice', actor_type='customer',
                status='pause',
            )
        self.assertEqual(ctx.exception.code, 'already_paused')
        stored = self.service.store.get_link(link.link_id)
        self.assertEqual(stored.status, 'paused')
        self.assertEqual(self.debits, [])
        self.assertEqual(self.credits, [])


if __name__ == '__main__':
    unittest.main()
