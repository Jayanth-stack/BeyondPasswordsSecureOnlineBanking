import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from utility.brpay import (
    AmountError,
    MemoryBrpayStore,
    BrpayError,
    BrpayPolicy,
    BrpayService,
    SqliteBrpayStore,
    PortugueseResolution,
    BrClock,
    cpf_ok,
    compose_e2e,
    compose_br1,
    convert_instructed_to_usd,
    mask_e2e,
    mask_email,
    mask_phone,
    mask_portuguese,
    money_str,
    normalize_bank_code,
    normalize_email,
    normalize_phone,
    normalize_portuguese,
    parse_fx_rate,
    parse_money,
    parse_br1,
    pix_ok,
    rate_str,
    resolve_pix,
    br_holidays,
)

BRT = timezone(timedelta(hours=-3))


def ts(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=BRT).timestamp()


class FoundationTests(unittest.TestCase):
    def test_parse_money_and_fx(self):
        with self.assertRaises(AmountError):
            parse_money('nope')
        self.assertEqual(money_str(parse_money('12.355')), '12.36')
        self.assertEqual(parse_fx_rate('0.176500'), Decimal('0.176500'))
        self.assertEqual(rate_str(Decimal('0.176500')), '0.1765')
        self.assertEqual(parse_money('0.176500'), Decimal('0.18'))
        self.assertEqual(
            convert_instructed_to_usd(Decimal('10000.00'), Decimal('0.176500')),
            Decimal('1765.00'),
        )
        previous = os.environ.get('BRPAY_FX_BRLUSD')
        os.environ['BRPAY_FX_BRLUSD'] = '0.176500'
        try:
            self.assertEqual(BrpayPolicy.from_env().brlusd, Decimal('0.176500'))
        finally:
            if previous is None:
                os.environ.pop('BRPAY_FX_BRLUSD', None)
            else:
                os.environ['BRPAY_FX_BRLUSD'] = previous

    def test_ispb_and_account(self):
        self.assertTrue(pix_ok('00360305', '123456789'))
        self.assertTrue(pix_ok('60746948', '987654321'))
        self.assertTrue(pix_ok('90400888', '111122223'))
        self.assertFalse(pix_ok('00000000', '123456789'))
        self.assertFalse(pix_ok('00360305', '1234'))
        self.assertEqual(normalize_bank_code('360305'), '00360305')
        with self.assertRaises(BrpayError) as ctx:
            normalize_bank_code('00000000')
        self.assertEqual(ctx.exception.code, 'invalid_bank')

    def test_cpf_receita_checksum(self):
        self.assertTrue(cpf_ok('52998224725'))
        self.assertTrue(cpf_ok('52998224725'))
        self.assertFalse(cpf_ok('52998224724'))
        self.assertFalse(cpf_ok('123'))

    def test_portuguese_nfc_and_mask(self):
        self.assertEqual(normalize_portuguese('João  da  Silva'), 'João da Silva')
        self.assertEqual(normalize_portuguese('João da Silva'), 'João da Silva')
        self.assertEqual(mask_portuguese('João da Silva'), 'J***a')
        with self.assertRaises(BrpayError) as ctx:
            normalize_portuguese('')
        self.assertEqual(ctx.exception.code, 'invalid_portuguese')
        with self.assertRaises(BrpayError):
            normalize_portuguese('J')

    def test_phone_email_and_insta_proxy(self):
        self.assertEqual(normalize_email('Joao@Example.com.br'), 'joao@example.com.br')
        self.assertEqual(mask_email('joao@example.com.br'), 'j***@example.com.br')
        with self.assertRaises(BrpayError):
            normalize_email('not-an-email')
        self.assertEqual(normalize_phone('011987654321'), '+5511987654321')
        self.assertEqual(normalize_phone('+55 11 98765 4321'), '+5511987654321')
        self.assertEqual(mask_phone('+5511987654321'), '+55****4321')
        with self.assertRaises(BrpayError):
            normalize_phone('1132221234')

    def test_e2e_and_ip1_reject_xml_and_foreign_clearing(self):
        self.assertEqual(compose_e2e('pix', '20240614', 1), 'PIX120240614000001')
        self.assertEqual(compose_e2e('ted', '20240614', 2), 'TED120240614000002')
        self.assertEqual(compose_e2e('str', '20240614', 3), 'STR120240614000003')
        self.assertEqual(mask_e2e('PIX120240614000001'), 'PIX1****0001')
        with self.assertRaises(BrpayError) as ctx:
            compose_e2e('pix', '2024-06-14', 1)
        self.assertEqual(ctx.exception.code, 'invalid_e2e')
        line = compose_br1(
            rail='pix', amount='10000.00', bank_code='00360305', branch_code='',
            account_last4='6789', e2e_id='PIX120240614000001', purpose='family',
            value_date='20240614', portuguese_mask='J***a', ofac_hit=False, sequence=1,
        )
        parsed = parse_br1(line)
        self.assertEqual(parsed['clearing'], 'PIX1')
        self.assertEqual(parsed['currency'], 'BRL')
        with self.assertRaises(BrpayError) as ctx:
            parse_br1('<?xml version="1.0"?><PIX/>')
        self.assertEqual(ctx.exception.code, 'invalid_br1')
        with self.assertRaises(BrpayError) as ctx:
            parse_br1('1|PPAY|BRL|10.00|011||7890|PIX120240614000001|family|20240614|****|N|1|011')
        self.assertEqual(ctx.exception.code, 'invalid_clearing')
        with self.assertRaises(BrpayError) as ctx:
            parse_br1('1|ZGN|BRL|10.00|011||7890|PIX120240614000001|family|20240614|****|N|1|011')
        self.assertEqual(ctx.exception.code, 'invalid_clearing')
        with self.assertRaises(BrpayError) as ctx:
            parse_br1('1|PIX1|USD|10.00|011||7890|PIX120240614000001|family|20240614|****|N|1|011')
        self.assertEqual(ctx.exception.code, 'invalid_currency')

    def test_portuguese_inquiry_outcomes(self):
        hit = resolve_pix('', '', 'João da Silva', bank_code='00360305', account_number='123456789')
        self.assertEqual(hit.outcome, 'match')
        close = resolve_pix('phone', '011987654321', 'João')
        self.assertEqual(close.outcome, 'close_match')
        none = resolve_pix('email', 'joao@example.com.br', 'Maria Santos')
        self.assertEqual(none.outcome, 'no_match')
        missing = resolve_pix('phone', '011999988888', 'João')
        self.assertEqual(missing.outcome, 'unavailable')
        self.assertIsInstance(hit, PortugueseResolution)
        self.assertNotIn('123456789', str(hit.to_dict()))
        self.assertEqual(hit.to_dict()['proxy_mask'], '00360305-****6789')
        self.assertEqual(close.to_dict()['proxy_mask'], '+55****4321')
        self.assertEqual(hit.to_dict()['registered_mask'], 'J***a')

    def test_br_clock_pix_247_ted_cutoff_str(self):
        calendar = BrClock()
        friday = ts(2024, 6, 14, 11, 0)
        friday_peso_late = ts(2024, 6, 14, 16, 0)
        friday_pass_late = ts(2024, 6, 14, 17, 30)
        self.assertEqual(calendar.value_date(friday, rail='pix').isoformat(), '2024-06-14')
        self.assertEqual(calendar.value_date(friday_peso_late, rail='pix').isoformat(), '2024-06-14')
        self.assertFalse(calendar.snapshot(friday_peso_late, rail='pix')['after_cutoff'])
        self.assertEqual(calendar.value_date(friday, rail='ted').isoformat(), '2024-06-14')
        self.assertEqual(calendar.value_date(friday_peso_late, rail='ted').isoformat(), '2024-06-17')
        self.assertTrue(calendar.snapshot(friday_peso_late, rail='ted')['after_cutoff'])
        self.assertEqual(calendar.value_date(friday, rail='str').isoformat(), '2024-06-14')
        self.assertEqual(calendar.value_date(friday_pass_late, rail='str').isoformat(), '2024-06-17')
        saturday = ts(2024, 6, 15, 11, 0)
        self.assertEqual(calendar.value_date(saturday, rail='ted').isoformat(), '2024-06-17')
        self.assertIn(datetime(2024, 9, 7).date(), br_holidays(2024))
        self.assertIn(datetime(2024, 9, 7).date(), br_holidays(2024))
        self.assertIn(datetime(2024, 9, 9).date(), br_holidays(2024))
        national = ts(2024, 9, 7, 11, 0)
        self.assertEqual(calendar.value_date(national, rail='pix').isoformat(), '2024-09-07')
        self.assertEqual(calendar.value_date(national, rail='ted').isoformat(), '2024-09-10')


class BrpayServiceTests(unittest.TestCase):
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
            return {
                'checkin': {'Account': 1001, 'Balance': 5000},
                'savings': {'Account': 1002, 'Balance': 80},
                'credit': {'Account': 1003, 'Balance': -20},
            }

        policy = BrpayPolicy(
            outbound_fee=Decimal('0.00'),
            str_fee=Decimal('8.00'),
            dual_control_threshold=Decimal('50000.00'),
            brlusd=Decimal('0.176500'),
        )
        self.service = BrpayService(
            policy,
            MemoryBrpayStore(),
            clock=lambda: self.now[0],
            debit_fn=debit_fn,
            credit_fn=credit_fn,
            accounts_fn=accounts_fn,
            calendar=BrClock(),
        )

    def _add(self, nickname='Joao Mobile', name='Joao Silva', **kwargs):
        return self.service.add_beneficiary(
            owner_userid='alice',
            actor='alice',
            actor_type='customer',
            nickname=nickname,
            legal_name=kwargs.pop('legal_name', name),
            portuguese_name=kwargs.pop('portuguese_name', 'João da Silva'),
            default_account=kwargs.pop('default_account', '1001'),
            proxy_type=kwargs.pop('proxy_type', 'phone'),
            proxy=kwargs.pop('proxy', '011987654321'),
            bank_code=kwargs.pop('bank_code', '00360305'),
            branch_code=kwargs.pop('branch_code', ''),
            account_number=kwargs.pop('account_number', '123456789'),
            **kwargs,
        )

    def test_snapshot_and_to_dict_never_leak_account_portuguese_or_e2e(self):
        bene = self._add()
        payload = bene.to_dict()
        self.assertNotIn('proxy', payload)
        self.assertNotIn('account_number', payload)
        self.assertNotIn('fingerprint', payload)
        self.assertNotIn('portuguese_name', payload)
        self.assertEqual(payload['proxy_mask'], '+55****4321')
        self.assertEqual(payload['account_last4'], '6789')
        self.assertEqual(payload['portuguese_mask'], 'J***a')
        snap = self.service.snapshot('alice')
        self.assertNotIn('proxy', snap['beneficiaries'][0])
        self.assertNotIn('account_number', snap['beneficiaries'][0])
        self.assertNotIn('fingerprint', snap['beneficiaries'][0])
        self.assertNotIn('011987654321', str(snap))
        self.assertNotIn('123456789', str(snap))
        self.assertNotIn('João da Silva', str(snap))
        payment, created = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='10000.00', trace_id='p1',
        )
        self.assertTrue(created)
        self.assertEqual(payment.status, 'completed')
        self.assertEqual(payment.usd_amount, '1765.00')
        self.assertTrue(payment.e2e_id.startswith('PIX120240614'))
        leaked = payment.to_dict()
        self.assertNotEqual(leaked['e2e_id'], payment.e2e_id)
        self.assertTrue(leaked['e2e_id'].startswith('PIX1'))
        self.assertNotIn('011987654321', str(leaked))
        self.assertEqual(self.debits[0], ('1001', '1765.00', 'pix to Joao Mobile'))

    def test_same_day_send_is_idempotent_by_trace(self):
        bene = self._add()
        first, created = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='10000.00', trace_id='dup',
        )
        again, created_again = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='10000.00', trace_id='dup',
        )
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.payment_id, again.payment_id)
        self.assertEqual(len(self.debits), 1)

    def test_ted_after_cutoff_queues_str_night_queues(self):
        self.now[0] = ts(2024, 6, 14, 16, 0)
        bene = self._add(
            nickname='Bradesco RTGS', proxy_type='', proxy='',
            bank_code='60746948', account_number='987654321',
            portuguese_name='Maria Santos', legal_name='Maria Santos',
        )
        core, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='33000.00', rail='ted', trace_id='late-ted',
        )
        self.assertEqual(core.status, 'queued')
        self.assertEqual(core.value_date, '20240617')
        self.assertEqual(self.debits, [])
        self.now[0] = ts(2024, 6, 14, 17, 30)
        philpass, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='40000.00', rail='str', trace_id='late-str',
        )
        self.assertEqual(philpass.status, 'queued')
        self.now[0] = ts(2024, 6, 17, 10, 0)
        due = self.service.run_due('alice')
        statuses = {row.trace_id: row.status for row in due}
        self.assertEqual(statuses['late-ted'], 'sent')
        self.assertEqual(statuses['late-str'], 'sent')
        usd_amounts = [item[1] for item in self.debits]
        self.assertIn('5824.50', usd_amounts)
        self.assertIn('7060.00', usd_amounts)

    def test_ofac_hold_blocks_debit_until_staff_override(self):
        bene = self._add(
            nickname='Blocked', name='Blocked Person',
            proxy_type='', proxy='', bank_code='60746948',
            account_number='987654321', portuguese_name='Maria Santos',
        )
        payment, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='10000.00', rail='pix', trace_id='ofac',
        )
        self.assertEqual(payment.status, 'held')
        self.assertTrue(payment.ofac_hit)
        self.assertEqual(self.debits, [])
        with self.assertRaises(BrpayError) as ctx:
            self.service.release_payment(payment_id=payment.payment_id, actor='teller', actor_type='tier1')
        self.assertEqual(ctx.exception.code, 'ofac_hold')
        released = self.service.override_ofac(
            payment_id=payment.payment_id, actor='teller', actor_type='tier1', note='cleared',
        )
        self.assertEqual(released.status, 'completed')
        self.assertEqual(self.debits[0][1], '1765.00')

    def test_dual_control_requires_a_different_employee(self):
        bene = self._add()
        payment, _ = self.service.originate(
            owner_userid='alice', actor='maker', actor_type='tier1',
            beneficiary_id=bene.beneficiary_id, amount='50000.00', trace_id='hv',
        )
        self.assertEqual(payment.status, 'pending_release')
        self.assertEqual(self.debits, [])
        with self.assertRaises(BrpayError) as ctx:
            self.service.release_payment(payment_id=payment.payment_id, actor='maker', actor_type='tier1')
        self.assertEqual(ctx.exception.code, 'same_approver')
        released = self.service.release_payment(payment_id=payment.payment_id, actor='checker', actor_type='tier2')
        self.assertEqual(released.status, 'completed')
        self.assertEqual(released.releaser, 'checker')
        self.assertEqual(self.debits[0][1], '8825.00')

    def test_portuguese_mismatch_blocks_until_staff_override_on_originate(self):
        bene = self._add(nickname='Wrong Name', name='Someone Else', portuguese_name='Wong Wei Ming')
        with self.assertRaises(BrpayError) as ctx:
            self.service.originate(
                owner_userid='alice', actor='alice', actor_type='customer',
                beneficiary_id=bene.beneficiary_id, amount='10000.00', trace_id='portuguese-no',
            )
        self.assertEqual(ctx.exception.code, 'portuguese_mismatch')
        payment, created = self.service.originate(
            owner_userid='alice', actor='teller', actor_type='tier1',
            beneficiary_id=bene.beneficiary_id, amount='10000.00', trace_id='portuguese-yes',
            portuguese_override=True,
        )
        self.assertTrue(created)
        self.assertEqual(payment.portuguese_outcome, 'match')

    def test_credit_account_pause_pix_cap_and_str_currency(self):
        bene = self._add()
        with self.assertRaises(BrpayError) as ctx:
            self.service.originate(
                owner_userid='alice', actor='alice', actor_type='customer',
                beneficiary_id=bene.beneficiary_id, amount='10000.00',
                internal_account='1003',
            )
        self.assertEqual(ctx.exception.code, 'credit_not_allowed')
        with self.assertRaises(BrpayError) as ctx:
            self.service.originate(
                owner_userid='alice', actor='alice', actor_type='customer',
                beneficiary_id=bene.beneficiary_id, amount='50000.01',
            )
        self.assertEqual(ctx.exception.code, 'amount_out_of_range')
        with self.assertRaises(BrpayError) as ctx:
            self.service.originate(
                owner_userid='alice', actor='alice', actor_type='customer',
                beneficiary_id=bene.beneficiary_id, amount='10000.00',
                rail='str', currency='USD',
            )
        self.assertEqual(ctx.exception.code, 'invalid_currency')
        paused = self.service.set_beneficiary_status(
            beneficiary_id=bene.beneficiary_id, actor='alice', actor_type='customer', status='pause',
        )
        self.assertEqual(paused.status, 'paused')
        with self.assertRaises(BrpayError) as ctx:
            self.service.originate(
                owner_userid='alice', actor='alice', actor_type='customer',
                beneficiary_id=bene.beneficiary_id, amount='10000.00',
            )
        self.assertEqual(ctx.exception.code, 'beneficiary_paused')

    def test_nsf_does_not_assign_e2e(self):
        def nsf(account, amount, remark):
            self.debits.append((account, amount, remark))
            return 'Insufficient Balance'

        self.service.debit_fn = nsf
        bene = self._add()
        with self.assertRaises(BrpayError) as ctx:
            self.service.originate(
                owner_userid='alice', actor='alice', actor_type='customer',
                beneficiary_id=bene.beneficiary_id, amount='10000.00', trace_id='nsf-1',
            )
        self.assertEqual(ctx.exception.code, 'nsf')
        self.assertEqual(ctx.exception.extra['payment'].status, 'nsf')
        self.assertEqual(ctx.exception.extra['payment'].e2e_id, '')

    def test_customer_cannot_cancel_completed_staff_can_recall(self):
        bene = self._add()
        live, _ = self.service.originate(
            owner_userid='alice', actor='alice', actor_type='customer',
            beneficiary_id=bene.beneficiary_id, amount='10000.00', trace_id='live2',
        )
        self.assertEqual(live.status, 'completed')
        with self.assertRaises(BrpayError) as ctx:
            self.service.cancel_payment(payment_id=live.payment_id, actor='alice', actor_type='customer')
        self.assertEqual(ctx.exception.code, 'not_cancelable')
        recalled = self.service.recall_payment(
            payment_id=live.payment_id, actor='teller', actor_type='tier2',
        )
        self.assertEqual(recalled.status, 'recalled')
        self.assertEqual(self.credits[0][1], '1765.00')

    def test_sqlite_roundtrip_masks_portuguese_and_account(self):
        handle, path = tempfile.mkstemp(suffix='.sqlite')
        os.close(handle)
        try:
            store = SqliteBrpayStore(path)
            service = BrpayService(
                BrpayPolicy(),
                store,
                clock=lambda: self.now[0],
                accounts_fn=lambda userid: {'checkin': {'Account': 1001, 'Balance': 10}},
                debit_fn=lambda account, amount, remark: 'Amount Debited',
                calendar=BrClock(),
            )
            bene = service.add_beneficiary(
                owner_userid='alice', actor='alice', actor_type='customer',
                nickname='Caixa Joao', legal_name='Joao Silva', portuguese_name='João da Silva',
                default_account='1001', proxy_type='', proxy='',
                bank_code='00360305', account_number='123456789',
            )
            reloaded = SqliteBrpayStore(path).get_beneficiary(bene.beneficiary_id)
            self.assertEqual(reloaded.account_number, '123456789')
            self.assertEqual(reloaded.portuguese_name, 'João da Silva')
            self.assertNotIn('account_number', reloaded.to_dict())
            self.assertNotIn('portuguese_name', reloaded.to_dict())
            self.assertEqual(reloaded.to_dict()['portuguese_mask'], 'J***a')
            self.assertEqual(reloaded.to_dict()['account_last4'], '6789')
        finally:
            os.unlink(path)


if __name__ == '__main__':
    unittest.main()
