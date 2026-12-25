import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from utility.wire import AmountError, money_str, parse_money
from utility.brrecv import (
    BrClock,
    BrrecvError,
    BrrecvKey,
    BrrecvPolicy,
    BrrecvService,
    MemoryBrrecvStore,
    SqliteBrrecvStore,
    compose_e2e,
    compose_trace,
    compose_br1,
    br_holidays,
    trace_fingerprint,
    mask_bank,
    mask_e2e,
    mask_trace,
    mask_proxy,
    normalize_bank_code,
    normalize_branch_code,
    normalize_e2e,
    normalize_payee_name,
    normalize_proxy,
    normalize_rail,
    parse_fx_rate,
    parse_br1,
    payee_name_outcome,
    proxy_fingerprint,
    split_br1_file,
)

BRT = timezone(timedelta(hours=-3))
RECEIVER = '60701190'
SENDER = '00360305'
PHONE = '+5511987654321'
CPF = '52998224725'
EMAIL = 'joao@example.com.br'
ACCOUNT = '123456789'


def ts(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=BRT).timestamp()


def e2e(seq=1, day='20240614', rail='inst'):
    return compose_e2e(rail, day, seq)


class FoundationTests(unittest.TestCase):
    def test_bank_proxy_phone_email_payee_and_e2e(self):
        self.assertEqual(normalize_bank_code('60701190'), '60701190')
        self.assertEqual(normalize_bank_code('360305'), '00360305')
        self.assertEqual(mask_bank('60701190'), '6***')
        with self.assertRaises(BrrecvError) as ctx:
            normalize_bank_code('00000000')
        self.assertEqual(ctx.exception.code, 'invalid_bank')
        with self.assertRaises(BrrecvError):
            normalize_bank_code('XX')
        self.assertEqual(normalize_payee_name('João da Silva'), 'João da Silva')
        self.assertEqual(payee_name_outcome('João da Silva', 'João da Silva'), 'match')
        self.assertEqual(payee_name_outcome('João da Silva', 'João'), 'close_match')
        self.assertEqual(payee_name_outcome('João da Silva', 'Charles Babbage'), 'no_match')
        kind, value = normalize_proxy('mobile', '011987654321')
        self.assertEqual((kind, value), ('phone', PHONE))
        self.assertEqual(mask_proxy('phone', PHONE), '+55****4321')
        self.assertEqual(mask_proxy('cpf', CPF), '529****4725')
        self.assertEqual(mask_proxy('email', EMAIL), 'j***@example.com.br')
        self.assertEqual(mask_proxy('pix', '60701190123456789')[-4:], '6789')
        self.assertEqual(parse_fx_rate('0.176500'), Decimal('0.176500'))
        self.assertEqual(parse_money('0.176500', allow_zero=True), Decimal('0.18'))
        self.assertNotEqual(parse_fx_rate('0.176500'), parse_money('0.176500', allow_zero=True))
        self.assertEqual(len(proxy_fingerprint('phone', PHONE)), 64)
        composed = e2e(1)
        self.assertEqual(composed, 'PIX120240614000001')
        self.assertEqual(mask_e2e(composed)[-4:], composed[-4:])
        self.assertTrue(mask_e2e(composed).startswith('PIX1'))
        with self.assertRaises(BrrecvError) as imad:
            normalize_e2e('20240614KONOHA01000001')
        self.assertEqual(imad.exception.code, 'invalid_reference')
        self.assertEqual(parse_fx_rate('0.176500'), Decimal('0.176500'))
        with self.assertRaises(BrrecvError):
            normalize_proxy('phone', '1132221234')

    def test_br_clock_weekend_and_independence(self):
        clock = BrClock()
        friday = ts(2024, 6, 14, 11, 0)
        friday_night = ts(2024, 6, 14, 18, 0)
        peso_early = ts(2024, 6, 14, 8, 30)
        peso_late = ts(2024, 6, 14, 16, 0)
        pass_late = ts(2024, 6, 14, 17, 30)
        self.assertTrue(clock.is_session(friday, rail='fst'))
        self.assertFalse(clock.is_session(friday_night, rail='fst'))
        self.assertTrue(clock.is_session(friday_night, rail='inst'))
        self.assertFalse(clock.is_session(friday_night, rail='std'))
        self.assertFalse(clock.is_session(peso_early, rail='std'))
        self.assertTrue(clock.is_session(peso_early, rail='fst'))
        self.assertTrue(clock.is_session(peso_early, rail='inst'))
        self.assertTrue(clock.is_session(peso_late, rail='fst'))
        self.assertFalse(clock.is_session(peso_late, rail='std'))
        self.assertFalse(clock.is_session(pass_late, rail='fst'))
        self.assertEqual(clock.cycle_date(friday), '20240614')
        saturday = ts(2024, 6, 15, 11, 0)
        self.assertTrue(clock.snapshot(saturday)['weekend'])
        self.assertIn(date(2022, 1, 1), br_holidays(2022))
        self.assertTrue(clock.is_holiday(date(2022, 1, 3)))
        new_year = ts(2022, 1, 1, 11, 0)
        self.assertEqual(clock.value_date(new_year, rail='std').isoformat(), '2022-01-04')
        self.assertEqual(clock.value_date(friday_night, rail='fst').isoformat(), '2024-06-17')
        self.assertEqual(clock.value_date(peso_late, rail='std').isoformat(), '2024-06-17')
        self.assertEqual(clock.value_date(pass_late, rail='fst').isoformat(), '2024-06-17')
        self.assertTrue(clock.snapshot(friday, rail='inst')['always_on'])
        after_prf = ts(2024, 6, 14, 18, 0)
        self.assertTrue(clock.is_after_cutoff(after_prf, rail='fst'))
        self.assertIn(date(2024, 9, 7), br_holidays(2024))
        self.assertIn(date(2024, 9, 9), br_holidays(2024))
        national = ts(2024, 9, 7, 11, 0)
        self.assertEqual(clock.value_date(national, rail='inst').isoformat(), '2024-09-07')
        self.assertEqual(clock.value_date(national, rail='std').isoformat(), '2024-09-10')

    def test_br1_roundtrip_rejects_xml(self):
        record = compose_br1(
            e2e=e2e(1),
            rail='inst',
            proxy_type='phone',
            proxy=PHONE,
            bank=RECEIVER,
            account_number='123456789',
            extra='João da Silva',
            amount=Decimal('10000.00'),
            purpose='goods',
            status='posted',
            mask=False,
        )
        parsed = parse_br1(record)
        self.assertEqual(parsed['e2e'], e2e(1))
        self.assertEqual(parsed['proxy'], PHONE)
        self.assertEqual(parsed['amount'], Decimal('10000.00'))
        self.assertEqual(parsed['currency'], 'BRL')
        self.assertEqual(parsed['payee_name'], 'João da Silva')
        masked = compose_br1(
            e2e=e2e(1),
            rail='inst',
            proxy_type='phone',
            proxy=PHONE,
            bank=RECEIVER,
            account_number='123456789',
            extra='João da Silva',
            amount=Decimal('10000.00'),
            purpose='goods',
            status='posted',
            mask=True,
        )
        self.assertIn('+55****4321', masked)
        self.assertIn('J***a', masked)
        self.assertNotIn('123456789', masked)
        self.assertNotIn(e2e(1), masked)
        with self.assertRaises(BrrecvError) as ctx:
            parse_br1(masked)
        self.assertEqual(ctx.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as xml:
            split_br1_file('<?xml version="1.0"?><!DOCTYPE pix><BR1></BR1>')
        self.assertEqual(xml.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as clearing:
            parse_br1(record.replace('PIX1', 'FEDWIRE'))
        self.assertEqual(clearing.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as inst:
            parse_br1(record.replace('PIX1', 'DUIT'))
        self.assertEqual(inst.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as instapay:
            parse_br1(record.replace('PIX1', 'INST'))
        self.assertEqual(instapay.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as pix3:
            parse_br1(record.replace('PIX1', 'PIX'))
        self.assertEqual(pix3.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as chips:
            parse_br1(record.replace('PIX1', 'CHIPS'))
        self.assertEqual(chips.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as zelle_name_clearing:
            parse_br1(record.replace('PIX1', 'ZELLE'))
        self.assertEqual(zelle_name_clearing.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as sgpi:
            parse_br1(record.replace('PIX1', 'SGPI'))
        self.assertEqual(sgpi.exception.code, 'invalid_file')
        with self.assertRaises(AmountError):
            parse_money('nope')
        self.assertEqual(money_str(parse_money('$12.355')), '12.36')
        with self.assertRaises(BrrecvError) as x937:
            parse_br1(record.replace('PIX1', 'X937'))
        self.assertEqual(x937.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as icl:
            parse_br1(record.replace('PIX1', 'ICL1'))
        self.assertEqual(icl.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as zelle_clearing2:
            parse_br1(record.replace('PIX1', 'ZEL1'))
        self.assertEqual(zelle_clearing2.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as check_clearing:
            parse_br1(record.replace('PIX1', 'CHECK'))
        self.assertEqual(check_clearing.exception.code, 'invalid_file')

        with self.assertRaises(BrrecvError) as c21:
            parse_br1(record.replace('PIX1', 'C21I'))
        self.assertEqual(c21.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as bai:
            parse_br1(record.replace('PIX1', 'BAI2'))
        self.assertEqual(bai.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as lock:
            parse_br1(record.replace('PIX1', 'LOCK'))
        self.assertEqual(lock.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as ppay:
            parse_br1(record.replace('PIX1', 'PPAY1'))
        self.assertEqual(ppay.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as lxr:
            parse_br1(record.replace('PIX1', 'LXR1'))
        self.assertEqual(lxr.exception.code, 'invalid_file')
        with self.assertRaises(BrrecvError) as ip1:
            parse_br1(record.replace('PIX1', 'IP1'))
        self.assertEqual(ip1.exception.code, 'invalid_file')

        self.assertEqual(compose_trace('20240614', 1), '240614000000001')
        self.assertEqual(mask_trace('240614000000001'), '2406****0001')
        self.assertEqual(len(trace_fingerprint('004', '9876543210', '1001')), 64)
        self.assertNotEqual(
            trace_fingerprint('004', '9876543210', '1001'),
            trace_fingerprint('021000', '1234567890', '1002'),
        )
        with self.assertRaises(BrrecvError) as serial:
            normalize_branch_code('0000')
        self.assertEqual(serial.exception.code, 'invalid_branch')
        self.assertEqual(normalize_branch_code('1'), '0001')
        self.assertEqual(normalize_rail('ted'), 'std')
        self.assertEqual(normalize_rail('str'), 'fst')
        self.assertEqual(normalize_rail('pix'), 'inst')
        self.assertEqual(normalize_rail('pix'), 'inst')



class BrrecvServiceTests(unittest.TestCase):
    def setUp(self):
        self.now = [ts(2024, 6, 14, 11, 0)]
        self.debits = []
        self.credits = []

        def debit_fn(account, amount, remark):
            self.debits.append((account, amount, remark))
            return 'Amount Debited'

        def credit_fn(account, amount, remark):
            self.credits.append((account, amount, remark))
            return 'Success'

        def accounts_fn(userid):
            if userid != 'alice':
                return {}
            return {
                'checkin': {'Account': 1001, 'Balance': 5000},
                'savings': {'Account': 1002, 'Balance': 80},
                'credit': {'Account': 1003, 'Balance': -20},
            }

        self.service = BrrecvService(
            BrrecvPolicy(
                dual_control_threshold=Decimal('1000000.00'),
                min_amount=Decimal('0.01'),
                receiver_bank=RECEIVER,
                brlusd=Decimal('0.176500'),
            ),
            MemoryBrrecvStore(),
            clock=lambda: self.now[0],
            debit_fn=debit_fn,
            credit_fn=credit_fn,
            accounts_fn=accounts_fn,
            calendar=BrClock(),
        )

    def _key(self, **kwargs):
        return self.service.add_key(
            owner_userid='alice', actor='alice', actor_type='customer',
            nickname=kwargs.pop('nickname', 'Joao mobile'),
            proxy_type=kwargs.pop('proxy_type', 'phone'),
            proxy=kwargs.pop('proxy', PHONE),
            destination_account=kwargs.pop('destination_account', '1001'),
            **kwargs,
        )

    def _ingest(self, actor='teller', actor_type='tier1', **values):
        body = {
            'end_to_end_id': values.pop('end_to_end_id', e2e(values.pop('seq', 1), rail=values.get('rail', 'inst'))),
            'amount': values.pop('amount', '10000.00'),
            'name': values.pop('name', 'João da Silva'),
            'send_bank': values.pop('send_bank', SENDER),
            'recv_bank': values.pop('recv_bank', RECEIVER),
            'proxy_type': values.pop('proxy_type', 'phone'),
            'proxy': values.pop('proxy', PHONE),
            'rail': values.pop('rail', 'inst'),
            'purpose': values.pop('purpose', 'goods'),
        }
        body.update(values)
        return self.service.ingest(actor=actor, actor_type=actor_type, values=body)

    def test_snapshot_and_to_dict_never_leak_proxy_or_e2e(self):
        enrollment = self._key()
        payload = enrollment.to_dict()
        self.assertNotIn('proxy', payload)
        self.assertNotIn('fingerprint', payload)
        self.assertNotIn('destination_account', payload)
        self.assertEqual(payload['proxy_masked'], '+55****4321')
        inbound, created = self._ingest()
        self.assertTrue(created)
        dumped = inbound.to_dict()
        self.assertNotIn('proxy', dumped)
        self.assertNotIn('e2e', dumped)
        self.assertNotIn('fingerprint', dumped)
        self.assertNotIn('destination_account', dumped)
        self.assertNotIn('payee_name', dumped)
        self.assertEqual(dumped['proxy_masked'], '+55****4321')
        self.assertEqual(dumped['e2e_masked'][-4:], inbound.e2e[-4:])
        self.assertNotIn('trace_fp', dumped)
        self.assertNotIn('issue', dumped)
        self.assertTrue(inbound.issue)
        self.assertEqual(len(inbound.trace_fp), 64)
        self.assertNotIn(inbound.issue, str(dumped))
        snap = self.service.snapshot('alice')
        self.assertNotIn(inbound.trace_fp, str(snap))
        self.assertNotIn('proxy', snap['inbounds'][0])
        self.assertNotIn('e2e', snap['inbounds'][0])
        self.assertEqual(inbound.status, 'posted')
        self.assertEqual(self.credits[0], ('1001', '1765.00', 'inst from JOÃO DA SILVA'))
        self.assertEqual(snap['fx_brlusd'], '0.176500')

    def test_enrolled_is_idempotent_by_e2e(self):
        self._key()
        first, created = self._ingest()
        again, created_again = self._ingest()
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.inbound_id, again.inbound_id)
        self.assertEqual(len(self.credits), 1)

    def test_unmatched_proxy_does_not_credit_until_claim(self):
        inbound, _ = self._ingest(proxy=EMAIL, proxy_type='email', seq=2)
        self.assertEqual(inbound.status, 'unmatched')
        self.assertEqual(self.credits, [])
        claimed = self.service.claim(
            actor='alice', actor_type='customer',
            proxy_type='email', proxy=EMAIL,
            destination_account='1001', nickname='Joao email',
        )
        self.assertEqual(claimed.status, 'posted')
        self.assertEqual(len(self.credits), 1)
        self.assertIn('***', claimed.to_dict()['proxy_masked'])

    def test_enroll_rematches_unmatched_proxy(self):
        inbound, _ = self._ingest(seq=3)
        self.assertEqual(inbound.status, 'unmatched')
        self._key()
        rematched = self.service.store.get_inbound(inbound.inbound_id)
        self.assertEqual(rematched.status, 'posted')
        self.assertEqual(len(self.credits), 1)

    def test_credit_card_destination_stays_unmatched(self):
        now = self.now[0]
        self.service.store.put_key(BrrecvKey(
            key_id='cardkey', userid='alice', nickname='Card', proxy_type='phone',
            proxy=PHONE, fingerprint=proxy_fingerprint('phone', PHONE),
            destination_account='1003', status='active', actor='alice',
            created_at=now, updated_at=now,
        ))
        inbound, _ = self._ingest()
        self.assertEqual(inbound.status, 'unmatched')
        self.assertEqual(inbound.reason, 'credit_not_allowed')
        self.assertEqual(self.credits, [])
        with self.assertRaises(BrrecvError) as ctx:
            self.service.add_key(
                owner_userid='alice', actor='alice', actor_type='customer',
                nickname='Card key', proxy_type='email', proxy=EMAIL,
                destination_account='1003',
            )
        self.assertEqual(ctx.exception.code, 'credit_not_allowed')

    def test_ofac_hold_then_staff_override_posts(self):
        self._key()
        inbound, _ = self._ingest(name='Blocked Person', seq=4)
        self.assertEqual(inbound.status, 'held')
        self.assertTrue(inbound.ofac_hit)
        self.assertEqual(self.credits, [])
        with self.assertRaises(BrrecvError) as ctx:
            self.service.release(inbound_id=inbound.inbound_id, actor='other', actor_type='tier2')
        self.assertEqual(ctx.exception.code, 'not_releasable')
        posted = self.service.override_ofac(
            inbound_id=inbound.inbound_id, actor='teller', actor_type='tier1', note='cleared',
        )
        self.assertEqual(posted.status, 'posted')
        self.assertEqual(self.credits[0][1], '1765.00')

    def test_payee_mismatch_holds_until_staff_override(self):
        self._key()
        inbound, _ = self._ingest(seq=40, payee_name='Charles Babbage')
        self.assertEqual(inbound.status, 'held')
        self.assertEqual(inbound.reason, 'payee')
        self.assertEqual(inbound.payee_outcome, 'no_match')
        self.assertEqual(self.credits, [])
        dumped = inbound.to_dict()
        self.assertNotIn('Charles Babbage', str(dumped))
        posted = self.service.override_payee(
            inbound_id=inbound.inbound_id, actor='teller', actor_type='tier1', note='ops',
        )
        self.assertEqual(posted.status, 'posted')
        self.assertEqual(len(self.credits), 1)

    def test_dual_control_requires_different_employee(self):
        self.service.policy.dual_control_threshold = Decimal('5000.00')
        self._key()
        inbound, _ = self._ingest(amount='10000.00', seq=5)
        self.assertEqual(inbound.status, 'pending_release')
        with self.assertRaises(BrrecvError) as ctx:
            self.service.release(inbound_id=inbound.inbound_id, actor='teller', actor_type='tier1')
        self.assertEqual(ctx.exception.code, 'same_approver')
        posted = self.service.release(inbound_id=inbound.inbound_id, actor='manager', actor_type='tier2')
        self.assertEqual(posted.status, 'posted')
        self.assertEqual(len(self.credits), 1)

    def test_inst_night_still_posts_prf_queues_until_next_session(self):
        self._key()
        self.now[0] = ts(2024, 6, 14, 18, 0)
        inst_in, _ = self._ingest(seq=6, rail='inst')
        self.assertEqual(inst_in.status, 'posted')
        self.assertTrue(self.service.calendar.is_after_cutoff(self.now[0], rail='fst'))
        prf_in, _ = self._ingest(seq=7, rail='fst', proxy=CPF, proxy_type='cpf')
        self.assertEqual(prf_in.status, 'unmatched')
        self.service.add_key(
            owner_userid='alice', actor='alice', actor_type='customer',
            nickname='Joao cpf', proxy_type='cpf', proxy=CPF, destination_account='1001',
        )
        queued = self.service.store.get_inbound(prf_in.inbound_id)
        self.assertEqual(queued.status, 'queued')
        self.assertEqual(queued.reason, 'fst_session')
        self.now[0] = ts(2024, 6, 17, 10, 0)
        due = self.service.run_due()
        self.assertTrue(any(row.status == 'posted' for row in due))
        self.assertEqual(len(self.credits), 2)

    def test_return_window_and_staff_return(self):
        self._key()
        inbound, _ = self._ingest(seq=8)
        self.assertEqual(inbound.status, 'posted')
        self.now[0] = inbound.posted_at + (25 * 60 * 60)
        with self.assertRaises(BrrecvError) as late:
            self.service.request_return(
                inbound_id=inbound.inbound_id, actor='alice', actor_type='customer',
            )
        self.assertEqual(late.exception.code, 'return_window_closed')
        returned = self.service.return_inbound(
            inbound_id=inbound.inbound_id, actor='teller', actor_type='tier1',
        )
        self.assertEqual(returned.status, 'returned')
        self.assertEqual(self.debits[0][0], '1001')
        self.assertEqual(self.debits[0][1], '1765.00')
        self.assertTrue(self.debits[0][2].startswith('inst return '))
        with self.assertRaises(BrrecvError) as again:
            self.service.request_return(
                inbound_id=inbound.inbound_id, actor='alice', actor_type='customer',
            )
        self.assertEqual(again.exception.code, 'already_returned')

    def test_assign_pause_resume_wrong_receiver_and_sqlite(self):
        inbound, _ = self._ingest(proxy=EMAIL, proxy_type='email', seq=9)
        self.assertEqual(inbound.status, 'unmatched')
        assigned = self.service.assign(
            inbound_id=inbound.inbound_id, actor='teller', actor_type='tier1',
            customer_id='alice', account='1001', nickname='Vendor',
        )
        self.assertEqual(assigned.status, 'posted')
        self.assertIn('***', assigned.to_dict()['proxy_masked'])

        with self.assertRaises(BrrecvError) as ctx:
            self._ingest(recv_bank=SENDER, seq=10)
        self.assertEqual(ctx.exception.code, 'wrong_receiver')
        with self.assertRaises(BrrecvError) as huge:
            self._ingest(amount='1000000.01', rail='inst', seq=11)
        self.assertEqual(huge.exception.code, 'inst_amount_exceeded')

        token = [row for row in self.service.store.list_keys('alice') if row.proxy_type == 'email'][0]
        paused = self.service.set_key_status(
            key_id=token.key_id, actor='alice', actor_type='customer', status='paused',
        )
        self.assertEqual(paused.status, 'paused')
        waiting, _ = self._ingest(proxy=EMAIL, proxy_type='email', seq=12)
        self.assertEqual(waiting.status, 'unmatched')
        self.service.set_key_status(
            key_id=token.key_id, actor='alice', actor_type='customer', status='active',
        )
        rematched = self.service.store.get_inbound(waiting.inbound_id)
        self.assertEqual(rematched.status, 'posted')

        expired, _ = self._ingest(proxy='+5511999888888', proxy_type='phone', seq=13)
        self.assertEqual(expired.status, 'unmatched')
        self.now[0] = expired.expiry_at + 1
        due = self.service.run_due()
        self.assertTrue(any(row.status == 'expired' for row in due))

        handle, path = tempfile.mkstemp(suffix='.sqlite')
        os.close(handle)
        try:
            store = SqliteBrrecvStore(path)
            service = BrrecvService(
                BrrecvPolicy(receiver_bank=RECEIVER),
                store,
                clock=lambda: self.now[0],
                debit_fn=lambda *args: 'Amount Debited',
                credit_fn=lambda *args: 'Success',
                accounts_fn=lambda userid: {
                    'checkin': {'Account': 1001, 'Balance': 50},
                    'savings': 'None',
                    'credit': 'None',
                },
            )
            row = service.add_key(
                owner_userid='alice', actor='alice', actor_type='customer',
                nickname='Persist', proxy_type='phone', proxy=PHONE,
                destination_account='1001',
            )
            loaded = SqliteBrrecvStore(path).get_key(row.key_id)
            self.assertEqual(loaded.nickname, 'Persist')
            self.assertNotIn('proxy', loaded.to_dict())
            self.assertEqual(loaded.to_dict()['proxy_masked'], '+55****4321')
            posted, _ = service.ingest(
                actor='teller', actor_type='tier1',
                values={
                    'end_to_end_id': e2e(90),
                    'amount': '10000.00',
                    'name': 'João da Silva',
                    'send_bank': SENDER,
                    'recv_bank': RECEIVER,
                    'proxy_type': 'phone',
                    'proxy': PHONE,
                    'payee_name': 'João da Silva',
                },
            )
            loaded_in = SqliteBrrecvStore(path).get_inbound(posted.inbound_id)
            self.assertEqual(loaded_in.payee_name, 'João da Silva')
            self.assertNotIn('payee_name', loaded_in.to_dict())
            self.assertEqual(loaded_in.to_dict()['payee_masked'], 'J***a')
        finally:
            os.unlink(path)

    def test_export_is_masked_and_customer_cannot_ingest(self):
        self._key()
        inbound, _ = self._ingest(seq=14)
        exported = self.service.export(
            inbound_id=inbound.inbound_id, actor='teller', actor_type='tier1',
        )
        self.assertIn('+55****4321', exported['file'])
        self.assertNotIn('123456789', exported['file'])
        self.assertNotIn(inbound.e2e, exported['file'])
        with self.assertRaises(BrrecvError) as ctx:
            self.service.ingest(
                actor='alice', actor_type='customer',
                values={
                    'end_to_end_id': e2e(15), 'amount': '10000.00', 'name': 'Juan',
                    'send_bank': SENDER, 'recv_bank': RECEIVER,
                    'proxy_type': 'phone', 'proxy': PHONE,
                },
            )
        self.assertEqual(ctx.exception.code, 'brrecv_forbidden')

    def test_claim_wrong_proxy_and_customer_return_within_window(self):
        inbound, _ = self._ingest(seq=16)
        with self.assertRaises(BrrecvError) as wrong:
            self.service.claim(
                actor='alice', actor_type='customer', inbound_id=inbound.inbound_id,
                proxy_type='email', proxy=EMAIL, destination_account='1001',
            )
        self.assertEqual(wrong.exception.code, 'not_claimable')
        claimed = self.service.claim(
            actor='alice', actor_type='customer', inbound_id=inbound.inbound_id,
            proxy_type='phone', proxy=PHONE, destination_account='1001', nickname='Joao mobile',
        )
        self.assertEqual(claimed.status, 'posted')
        returned = self.service.request_return(
            inbound_id=claimed.inbound_id, actor='alice', actor_type='customer',
        )
        self.assertEqual(returned.status, 'returned')
        self.assertEqual(len(self.debits), 1)


if __name__ == '__main__':
    unittest.main()
