"""Inbound CHIPS Send / Net / Prefunded receive posting.

Staff ingest incoming USD credits. Recipients enroll CHIPS proxies
(4-digit participant + 6-digit UID, +1 US mobile, ABA routing, email)
at this bank's participant id. Matched Send credits post instantly 24/7.
CHIPS Net waits for 09:00-16:00 ET. CHIPS Prefunded waits for
07:00-18:00 ET. Unmatched proxies wait for a customer claim or staff
assignment. Independent of outbound CHIPS origination (PR #222), inbound
SWIFT (PR #219), domestic Fedwire (PR #73), ACH linking (PR #68), and
the older CHIPS PRs #131/#133. Existing `/fundTransfer`,
`/withdrawAmount`, and `/sendWire` stay unchanged.

Foundations (reusable beyond this screen):
- CHIPS 4-digit participant (`0001` JPM receiver, `0002` Citi sender;
  reject `0000`) + 6-digit Universal Identifier (reject `000000`)
- ABA routing checksum (`021000021` → `0001`; require exactly 9 digits)
- Latin NFC payee (`José García` → `J***a`)
- +1 US NANP mobile (reject Canadian NPAs and trunk `0` / `+44` / `+49`)
  and email proxy
- Name inquiry (`match` / `close_match` / `no_match` / `unavailable`)
- CHP1 / NET1 / PRF1 End-to-End ID (`CHP1`/`NET1`/`PRF1` + YYYYMMDD + seq)
- CH1 14-pipe file (XML/DOCTYPE and non-CHIPS clearing rejected,
  including 5-letter `CHIPS`, InstaPay `INST`, SEPA `SCTI`, SWIFT `SGPI`)
- ChClock ET UTC-5: Send 24/7; Net 09:00–16:00; Prefunded 07:00–18:00;
  US Fed holidays + one weekday after a weekend cluster
  (New Year 2022-01-01 Sat → Net value date 2022-01-04)
- USDUSD 1.000000 via 6-dp `parse_fx_rate` ($10,000 = $10,000.00;
  0.006700 must not go through 2-dp `parse_money`)
- CHIPS claim (customer presents matching proxy; enroll rematches unmatched)
- Return windows (Send 24h customer / Net+Prefunded next ET session / 90-day staff)
- Dual-control at USD 50,000; Send cap 50k / Net 1m / Prefunded 100m

Reuses Fedwire OFAC screening, money parsing, and account directory
from `utility.wire`. Stores are pluggable (memory for tests, sqlite WAL
for restart-safe default). Full UID, participant+UID fingerprint, payee
name, phone, email, ABA, and E2E ID never appear in to_dict / snapshots.
Module name `chrecv` avoids colliding with unmerged `chips.py` / `chpay.py`.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import threading
import uuid
from dataclasses import dataclass
import unicodedata
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from flask import jsonify, request, session

from utility.wire import (
    DEFAULT_WATCHLIST,
    EMPLOYEE_ROLES,
    MONEY_QUANTUM,
    AccountError,
    AmountError,
    ScreenResult,
    account_types_from_customer_payload,
    last4,
    money_str,
    normalize_account,
    own_accounts_from_customer_payload,
    parse_money,
    screen_name,
)

KEY_ACTIVE = 'active'
KEY_PAUSED = 'paused'
KEY_CANCELLED = 'cancelled'
KEY_STATUSES = frozenset({KEY_ACTIVE, KEY_PAUSED, KEY_CANCELLED})
OPEN_KEY = frozenset({KEY_ACTIVE, KEY_PAUSED})
IN_UNMATCHED = 'unmatched'
IN_HELD = 'held'
IN_QUEUED = 'queued'
IN_PENDING = 'pending_release'
IN_POSTED = 'posted'
IN_REJECTED = 'rejected'
IN_RETURNED = 'returned'
IN_EXPIRED = 'expired'
IN_FAILED = 'failed'
IN_STATUSES = frozenset({
    IN_UNMATCHED, IN_HELD, IN_QUEUED, IN_PENDING, IN_POSTED, IN_REJECTED,
    IN_RETURNED, IN_EXPIRED, IN_FAILED,
})
OPEN_IN = frozenset({IN_UNMATCHED, IN_HELD, IN_QUEUED, IN_PENDING})
PURPOSES = frozenset({'family', 'goods', 'payroll', 'tax', 'loan', 'rent', 'other'})
PURPOSE_ALIASES = {
    'personal': 'family', 'gift': 'family', 'support': 'family',
    'invoice': 'goods', 'purchase': 'goods', 'vendor': 'goods',
    'salary': 'payroll', 'wage': 'payroll',
    'vat': 'tax', 'taxes': 'tax', 'revenue': 'tax',
    'mortgage': 'loan', 'housing': 'rent',
}
RAILS = frozenset({'inst', 'net', 'prf'})
RAIL_ALIASES = {
    'inst': 'inst', 'instant': 'inst', 'send': 'inst', 'chip': 'inst',
    'chips': 'inst', 'chp1': 'inst', '24/7': 'inst', 'chpay': 'inst',
    'chrecv': 'inst',
    'net': 'net', 'nets': 'net', 'batch': 'net', 'multilateral': 'net',
    'chips_net': 'net', 'net1': 'net', 'session': 'net',
    'prf': 'prf', 'prefund': 'prf', 'pref': 'prf', 'collateral': 'prf',
    'rtgs': 'prf', 'prf1': 'prf', 'finality': 'prf', 'cover': 'prf',
}
ACCOUNT_TYPES = frozenset({'1', '2', '4'})
ACCOUNT_TYPE_ALIASES = {
    'ordinary': '1', 'demand': '1', 'savings_ord': '1',
    'current': '2', 'checking': '2',
    'savings': '4',
}
PROXY_TYPES = frozenset({'chip', 'phone', 'aba', 'email'})
PROXY_ALIASES = {
    'account': 'chip', 'bank': 'chip', 'acct': 'chip', 'chip': 'chip',
    'participant': 'chip', 'uid': 'chip',
    'mobile': 'phone', 'msisdn': 'phone', 'tel': 'phone', 'sms': 'phone',
    'mail': 'email', 'e_mail': 'email',
    'aba': 'aba', 'routing': 'aba', 'routing_number': 'aba', 'rtn': 'aba',
    'fedwire': 'aba', 'tin': 'aba',
}
PAYEE_MATCH = 'match'
PAYEE_CLOSE = 'close_match'
PAYEE_NONE = 'no_match'
PAYEE_UNAVAILABLE = 'unavailable'
PAYEE_OUTCOMES = frozenset({PAYEE_MATCH, PAYEE_CLOSE, PAYEE_NONE, PAYEE_UNAVAILABLE})
CLEARING_BY_RAIL = {'inst': 'CHP1', 'net': 'NET1', 'prf': 'PRF1'}
REJECTED_CLEARING = frozenset({
    'AUNPP', 'USRTPP', 'FEDNOW', 'FEDWIRE', 'ACH', 'UPI', 'CHIPS',
    'PIX', 'SPEI', 'NPP', 'OSKO', 'FAST', 'PAYNOW', 'MEPS', 'GIRO', 'PNW',
    'FPS', 'FPS1', 'CHATS', 'ECG', 'HKFPS', 'HKID', 'CHAPS', 'BACS',
    'ZGN', 'KFT1', 'MTS', 'BOJ', 'BOJNET', 'ZENGIN', 'MORETIME',
    'OPEN', 'EFTC', 'BOKW', 'KFTC', 'PPAY', 'SMRT', 'BAHT', 'PP1', 'SMART',
    'DUIT', 'IBGX', 'RNTS', 'DN1', 'BAHTNET', 'PROMPTPAY', 'IBG', 'RENTAS',
    'INST', 'INSTAPAY', 'PESO', 'PASS', 'IP1', 'PESONET', 'PHILPASS',
    'IBPS', 'BEPS', 'CIPS', 'CNAPS', 'CN1',
    'SCTI', 'SCT1', 'TARG', 'SE1', 'SEPA',
    'IETC', 'CPA5', 'LYNX', 'CA1', 'INTERAC',
    'SGPI', 'MT13', 'MCOV', 'SW1', 'GPI', 'SWIFT',
})
DEFAULT_BANKS = {
    '0001': 'JPMORGAN CHASE',
    '0002': 'CITIBANK',
    '0008': 'BANK OF NEW YORK MELLON',
    '0103': 'BANK OF AMERICA',
    '0210': 'WELLS FARGO',
    '0430': 'HSBC BANK USA',
    '0509': 'GOLDMAN SACHS',
}
ABA_TO_PARTICIPANT = {
    '021000021': '0001',
    '021000089': '0002',
    '011000015': '0008',
    '026009593': '0103',
    '121000248': '0210',
    '021001033': '0430',
    '026002580': '0509',
}
CHIPS_PASS = frozenset({
    ('0002', '123456'),
    ('0008', '654321'),
    ('0103', '111222'),
})
DEFAULT_PAYEE_DIRECTORY = {
    'chip:0002123456': 'José García',
    'phone:+12125551212': 'José García',
    'aba:021000089': 'José García',
    'email:jose@example.com': 'José García',
    'chip:0008654321': 'Marie Dupont',
}
CH1_VERSION = '1'
CH1_FIELDS = 14
DEFAULT_STORE_PATH = 'SystemLogs/chrecv.sqlite'
DEFAULT_RECEIVER_BANK = '0001'
DEFAULT_SENDER_BANK = '0002'
CUSTOMER_RETURN_SECONDS = 24 * 60 * 60
STAFF_COMPLAINT_DAYS = 90
CLAIM_SECONDS = 24 * 60 * 60
ET_OFFSET_MINUTES = -300
DEFAULT_USDUSD = Decimal('1.000000')
DEFAULT_GBPUSD = Decimal('1.270000')
DEFAULT_JPYUSD = Decimal('0.006700')
BLOCKED_E2E_PREFIXES = (
    'IMAD', 'UETR', 'NPP', 'AUNPP', 'RRN', 'STAN', 'ARN', 'RFI', 'RFR', 'RTR',
    'PNW', 'FAST', 'MEPS', 'GIRO', 'PIX', 'SPEI', 'UPI', 'FPS1', 'CHATS', 'ECG',
    'HKFPS', 'HKID', 'PAYNOW', 'FPS', 'CHAPS', 'BACS', 'FEDWIRE', 'FEDNOW',
    'MTS', 'ZGN', 'BOJ', 'KFT1', 'MORETIME', 'ZENGIN', 'OPEN', 'EFTC', 'BOKW',
    'KFTC', 'PPAY', 'SMRT', 'BAHT', 'PP1', 'SMART', 'DUIT', 'IBGX', 'RNTS', 'DN1',
    'INST', 'PESO', 'PASS', 'IP1', 'INSTAPAY', 'PESONET', 'PHILPASS',
    'IBPS', 'BEPS', 'CIPS', 'CNAPS', 'SCTI', 'SCT1', 'TARG', 'SE1',
    'IETC', 'CPA5', 'LYNX', 'SGPI', 'MT13', 'MCOV', 'SW1',
)
E2E_PREFIX = {'inst': 'CHP1', 'net': 'NET1', 'prf': 'PRF1'}
SUPPORTED_CCY = frozenset({'USD'})
CANADIAN_NPAS = frozenset({
    '204', '226', '236', '249', '250', '289', '306', '343', '365', '367', '368',
    '382', '403', '416', '418', '431', '437', '438', '450', '468', '474', '506',
    '514', '519', '548', '579', '581', '584', '587', '604', '613', '639', '647',
    '672', '705', '709', '742', '753', '778', '780', '782', '807', '819', '825',
    '867', '873', '879', '902', '905',
})
FX_QUANTUM = Decimal('0.000001')
CREDIT_OK = frozenset({'success', 'done', 'ok', 'amount debited', 'amount credited'})
CREDIT_NSF = ('insufficient',)


class ChrecvError(ValueError):
    def __init__(self, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


def normalize_note(value: Any, *, limit: int = 500) -> str:
    return str(value or '').strip()[:limit]


def normalize_id(value: Any) -> str:
    text = str(value or '').strip()
    if not text:
        return uuid.uuid4().hex
    return text[:120]


def normalize_nickname(value: Any) -> str:
    text = ' '.join(str(value or '').strip().split())
    if not (2 <= len(text) <= 40):
        raise ChrecvError('invalid_nickname', 'Nickname must be 2-40 characters.')
    return text


def normalize_legal_name(value: Any) -> str:
    text = ' '.join(str(value or '').strip().split())
    if not (2 <= len(text) <= 80):
        raise ChrecvError('invalid_name', 'Legal name must be 2-80 characters.')
    return text.upper()


def normalize_purpose(value: Any, *, default: str = 'other') -> str:
    text = str(value or '').strip().lower()
    text = PURPOSE_ALIASES.get(text, text)
    if not text:
        return default
    if text not in PURPOSES:
        raise ChrecvError('invalid_purpose', 'Unknown payment purpose.')
    return text


def normalize_rail(value: Any, *, default: str = 'inst') -> str:
    text = str(value or '').strip().lower().replace(' ', '_')
    text = RAIL_ALIASES.get(text, text)
    if not text:
        text = default
    if text not in RAILS:
        raise ChrecvError('invalid_rail', 'Rail must be inst, net, or prf.')
    return text


def normalize_currency(value: Any, *, default: str = 'USD', rail: str = 'inst') -> str:
    _ = rail
    text = str(value or default or 'USD').strip().upper()
    aliases = {'EURO': 'EUR', '€': 'EUR', 'YEN': 'JPY', '£': 'GBP'}
    text = aliases.get(text, text)
    if text not in SUPPORTED_CCY:
        raise ChrecvError('invalid_currency', 'Unsupported CHIPS currency.')
    return text


def normalize_proxy_type(value: Any, *, default: str = '') -> str:
    text = str(value or '').strip().lower().replace('-', '_')
    text = PROXY_ALIASES.get(text, text)
    if not text:
        return default
    if text not in PROXY_TYPES:
        raise ChrecvError('invalid_proxy', 'Proxy must be chip, phone, aba, or email.')
    return text


def normalize_account_type(value: Any, *, default: str = '1') -> str:
    text = str(value or '').strip().lower()
    text = ACCOUNT_TYPE_ALIASES.get(text, text)
    if not text:
        text = default
    if text not in ACCOUNT_TYPES:
        raise ChrecvError('invalid_account_type', 'Account type must be 1, 2, or 4.')
    return text


def uid_compact(value: Any) -> str:
    return ''.join(ch for ch in str(value or '') if ch.isdigit())


def uid_ok(uid: str) -> bool:
    digits = uid_compact(uid)
    return len(digits) == 6 and digits != '000000'


def compose_uid(account: Any) -> str:
    """Fold a DDA into a 6-digit CHIPS Universal Identifier."""
    digits = uid_compact(account)
    if not digits:
        raise ChrecvError('invalid_uid', 'Account or UID is required.')
    if uid_ok(digits):
        return digits
    total = 0
    padded = digits.zfill(12)[-12:]
    for index, ch in enumerate(padded):
        total += int(ch) * (index + 3)
    tail = int(digits[-4:]) if len(digits) >= 4 else int(digits or '0')
    uid = (total * 97 + tail) % 1000000
    if uid == 0:
        uid = 1
    return '%06d' % uid


def normalize_uid_account(value: Any, *, required: bool = True) -> str:
    digits = uid_compact(value)
    if not digits:
        if required:
            raise ChrecvError('invalid_uid', 'CHIPS UID is required.')
        return ''
    if len(digits) < 6:
        digits = digits.zfill(6)
    if not uid_ok(digits):
        raise ChrecvError('invalid_uid', 'CHIPS UID must be six digits.')
    return digits


def normalize_bank_code(value: Any, *, required: bool = True) -> str:
    """CHIPS participant id: 4 digits, not 0000."""
    raw = str(value or '').strip()
    digits = ''.join(ch for ch in raw if ch.isdigit())
    if not digits:
        if required:
            raise ChrecvError('invalid_bank', 'CHIPS participant id is required.')
        if raw:
            raise ChrecvError('invalid_bank', 'CHIPS participant id must be four digits.')
        return ''
    if len(digits) < 4:
        digits = digits.zfill(4)
    if len(digits) != 4 or digits == '0000':
        raise ChrecvError('invalid_bank', 'CHIPS participant id must be four digits.')
    return digits


def normalize_branch_code(value: Any, *, required: bool = False) -> str:
    digits = ''.join(ch for ch in str(value or '') if ch.isdigit())
    if not digits:
        if required:
            raise ChrecvError('invalid_branch', 'CHIPS branch must be empty or 3 digits.')
        return ''
    if len(digits) > 3:
        raise ChrecvError('invalid_branch', 'CHIPS branch must be empty or 3 digits.')
    return digits.zfill(3)


def chips_ok(bank: str, account: str, branch: str = '') -> bool:
    _ = branch
    try:
        pid = normalize_bank_code(bank, required=False)
        uid = normalize_uid_account(account, required=False)
    except ChrecvError:
        return False
    if not pid or not uid:
        return False
    if (pid, uid) in CHIPS_PASS:
        return True
    return uid_ok(uid) and len(pid) == 4 and pid != '0000'


def bank_name(value: Any, *, directory: Optional[Dict[str, str]] = None) -> str:
    try:
        code = normalize_bank_code(value, required=False)
    except ChrecvError:
        return ''
    table = directory or DEFAULT_BANKS
    return table.get(code, '')


def mask_bank(value: Any) -> str:
    try:
        text = normalize_bank_code(value, required=False)
    except ChrecvError:
        text = ''.join(ch for ch in str(value or '') if ch.isdigit())
    if len(text) >= 4:
        return text[0] + '***'
    if text:
        return text[0] + '***'
    return '****'


def format_uid(bank: str, account: str, branch: str = '') -> str:
    _ = bank
    _ = branch
    digits = uid_compact(account)
    if len(digits) < 3:
        return '***' if digits else ''
    return '***' + digits[-3:]


def aba_check_ok(digits: str) -> bool:
    """ABA routing checksum: 3(d1+d4+d7)+7(d2+d5+d8)+(d3+d6+d9) divisible by 10."""
    text = ''.join(ch for ch in str(digits or '') if ch.isdigit())
    if len(text) != 9:
        return False
    weights = (3, 7, 1, 3, 7, 1, 3, 7, 1)
    total = sum(int(d) * w for d, w in zip(text, weights))
    return total % 10 == 0


def aba_digits_ok(digits: str) -> bool:
    text = ''.join(ch for ch in str(digits or '') if ch.isdigit())
    if len(text) != 9:
        return False
    return aba_check_ok(text) and text != '000000000'


def normalize_aba_proxy(value: Any, *, required: bool = False) -> str:
    digits = ''.join(ch for ch in str(value or '') if ch.isdigit())
    if not digits:
        if required:
            raise ChrecvError('invalid_aba', 'ABA routing number is required.')
        return ''
    if len(digits) != 9:
        raise ChrecvError('invalid_aba', 'ABA routing number failed checksum.')
    if not aba_digits_ok(digits):
        raise ChrecvError('invalid_aba', 'ABA routing number failed checksum.')
    return digits


def participant_from_aba(value: Any, *, mapping: Optional[Dict[str, str]] = None) -> str:
    aba = normalize_aba_proxy(value, required=True)
    table = mapping if mapping is not None else ABA_TO_PARTICIPANT
    pid = table.get(aba)
    if not pid:
        raise ChrecvError('unknown_participant', 'No CHIPS participant mapped for that ABA.')
    return pid


def normalize_chip_proxy(value: Any) -> str:
    digits = uid_compact(value)
    if len(digits) == 10:
        normalize_bank_code(digits[:4], required=True)
        normalize_uid_account(digits[4:], required=True)
        return digits
    if len(digits) == 6:
        return normalize_uid_account(digits, required=True)
    raise ChrecvError('invalid_proxy', 'CHIPS proxy must be participant+UID (10 digits) or UID.')


def normalize_external_account(value: Any, *, required: bool = True) -> str:
    return normalize_uid_account(value, required=required)


def mask_account(value: Any) -> str:
    digits = uid_compact(value)
    if len(digits) == 9 and aba_check_ok(digits):
        return digits[:4] + '****' + digits[-1:]
    if len(digits) < 3:
        return '*' * len(digits)
    if len(digits) <= 6:
        return '***' + digits[-3:]
    return ('*' * (len(digits) - 4)) + digits[-4:]


def _letter_chars(text: str) -> List[str]:
    return [ch for ch in text if ch.isalpha()]


def normalize_payee_name(value: Any, *, required: bool = True) -> str:
    text = unicodedata.normalize('NFC', str(value or ''))
    text = ' '.join(text.replace('\u00a0', ' ').split())
    if not text:
        if required:
            raise ChrecvError('invalid_payee_name', 'Payee name is required.')
        return ''
    letters = _letter_chars(text)
    if required and len(letters) < 2:
        raise ChrecvError('invalid_payee_name', 'Payee name must contain at least two letters.')
    if len(text) > 80:
        raise ChrecvError('invalid_payee_name', 'Payee name must be 2-80 characters.')
    return text


def mask_payee_name(value: Any) -> str:
    """Mask using first and last letter so José García → J***a."""
    text = unicodedata.normalize('NFC', str(value or ''))
    letters = _letter_chars(text)
    if letters:
        if len(letters) == 1:
            return letters[0] + '***'
        return letters[0] + '***' + letters[-1]
    if len(text) <= 2:
        return text[:1] + '***' if text else ''
    return text[0] + '***' + text[-1]


def normalize_phone(value: Any, *, required: bool = False) -> str:
    digits = ''.join(ch for ch in str(value or '') if ch.isdigit())
    if not digits:
        if required:
            raise ChrecvError('invalid_phone', 'Mobile number is required.')
        return ''
    if digits.startswith('0') or digits.startswith('44') or digits.startswith('49'):
        raise ChrecvError('invalid_phone', 'US NANP mobile is required; Canadian NPAs are rejected.')
    if digits.startswith('1') and len(digits) == 11:
        national = digits[1:]
    elif len(digits) == 10:
        national = digits
    else:
        raise ChrecvError('invalid_phone', 'US NANP mobile is required; Canadian NPAs are rejected.')
    npa, nxx = national[:3], national[3:6]
    if npa[:1] in {'0', '1'} or nxx[:1] in {'0', '1'}:
        raise ChrecvError('invalid_phone', 'US NANP mobile is required; Canadian NPAs are rejected.')
    if npa in CANADIAN_NPAS:
        raise ChrecvError('invalid_phone', 'US NANP mobile is required; Canadian NPAs are rejected.')
    return '+1' + national


def mask_phone(value: Any) -> str:
    text = str(value or '')
    if len(text) < 4:
        return text
    return '+1****' + text[-4:]


def normalize_email(value: Any, *, required: bool = False) -> str:
    text = str(value or '').strip().lower()
    if not text:
        if required:
            raise ChrecvError('invalid_email', 'Email is required.')
        return ''
    if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', text):
        raise ChrecvError('invalid_email', 'Email is not valid.')
    return text


def mask_email(value: Any) -> str:
    text = str(value or '')
    if '@' not in text:
        return text
    local, _, domain = text.partition('@')
    head = local[:1] if local else '*'
    return '%s***@%s' % (head, domain)


def infer_proxy_type(value: Any) -> str:
    text = str(value or '').strip()
    if '@' in text:
        return 'email'
    digits = ''.join(ch for ch in text if ch.isdigit())
    if len(digits) in {10, 11} and not aba_digits_ok(digits):
        try:
            normalize_phone(text, required=True)
            return 'phone'
        except ChrecvError:
            pass
    if len(digits) == 9 and aba_digits_ok(digits):
        return 'aba'
    if len(digits) in {6, 10}:
        return 'chip'
    return ''


def normalize_proxy(proxy_type: Any, value: Any, *, required: bool = False) -> Tuple[str, str]:
    kind = normalize_proxy_type(proxy_type, default='')
    if not kind:
        kind = infer_proxy_type(value)
    if not kind:
        if required:
            raise ChrecvError('invalid_proxy', 'Proxy type is required.')
        return '', ''
    if kind == 'phone':
        return kind, normalize_phone(value, required=True)
    if kind == 'email':
        return kind, normalize_email(value, required=True)
    if kind == 'aba':
        return kind, normalize_aba_proxy(value, required=True)
    if kind == 'chip':
        return kind, normalize_chip_proxy(value)
    return kind, normalize_uid_account(value, required=True)


def mask_proxy(proxy_type: str, value: str) -> str:
    if proxy_type == 'phone':
        return mask_phone(value)
    if proxy_type == 'email':
        return mask_email(value)
    if proxy_type == 'aba':
        return mask_account(value)
    if proxy_type == 'chip':
        return mask_account(value)
    return mask_account(value)


def proxy_fingerprint(proxy_type: Any, value: Any) -> str:
    kind, proxy = normalize_proxy(proxy_type, value, required=True)
    material = '%s:%s' % (kind, proxy)
    return hashlib.sha256(material.encode('utf-8')).hexdigest()


def proxy_key(proxy_type: str, value: str) -> str:
    return '%s:%s' % (proxy_type, value)


def mask_e2e(value: Any) -> str:
    text = str(value or '').strip().upper()
    if len(text) < 8:
        return '****'
    prefix = re.match(r'(CHP1|NET1|PRF1|[A-Z]{3,4})', text)
    head = prefix.group(0) if prefix else text[:4]
    return head + '****' + text[-4:]


def compose_e2e(rail: str, cycle_date: str, sequence: int) -> str:
    kind = normalize_rail(rail)
    if not re.fullmatch(r'\d{8}', str(cycle_date or '')):
        raise ChrecvError('invalid_reference', 'Cycle date must be YYYYMMDD.')
    seq = int(sequence)
    if seq < 1 or seq > 999999:
        raise ChrecvError('invalid_reference', 'E2E sequence out of range.')
    return '%s%s%06d' % (E2E_PREFIX[kind], cycle_date, seq)


def normalize_e2e(value: Any) -> str:
    text = re.sub(r'[^A-Z0-9]', '', str(value or '').upper())
    if not text:
        raise ChrecvError('invalid_reference', 'CHIPS End-to-End ID is required.')
    if any(text.startswith(prefix) for prefix in BLOCKED_E2E_PREFIXES):
        raise ChrecvError('invalid_reference', 'End-to-End ID must not use another rail prefix.')
    if len(text) == 22 and text[:8].isdigit():
        raise ChrecvError('invalid_reference', 'Fedwire IMAD is not a CHIPS End-to-End ID.')
    if not re.fullmatch(r'(CHP1|NET1|PRF1)\d{14}', text):
        raise ChrecvError('invalid_reference', 'E2E ID must be CHP1/NET1/PRF1 + date + seq.')
    return text


def compose_amount_field(amount: Decimal) -> str:
    quantized = amount.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_EVEN)
    if quantized < 0 or quantized > Decimal('999999999.99'):
        raise ChrecvError('invalid_amount', 'Amount cannot be encoded in CH1.')
    return money_str(quantized)


def parse_amount_field(value: Any) -> Decimal:
    try:
        return parse_money(value)
    except AmountError as exc:
        raise ChrecvError('invalid_amount', 'CH1 amount field is invalid.') from exc


def parse_fx_rate(value: Any) -> Decimal:
    text = str(value or '').strip()
    try:
        rate = Decimal(text)
    except Exception as exc:
        raise AmountError('FX rate is not a number.') from exc
    if rate <= 0:
        raise AmountError('FX rate must be positive.')
    return rate.quantize(FX_QUANTUM, rounding=ROUND_HALF_EVEN)


def rate_str(value: Decimal) -> str:
    quantized = Decimal(value).quantize(FX_QUANTUM, rounding=ROUND_HALF_EVEN)
    return format(quantized, 'f')


def convert_instructed_to_usd(amount: Decimal, rate: Decimal) -> Decimal:
    if rate <= 0:
        raise ChrecvError('invalid_fx', 'FX rate must be positive.')
    return (amount * rate).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_EVEN)


def payee_name_outcome(registered: str, presented: str) -> str:
    left = normalize_payee_name(registered, required=False)
    right = normalize_payee_name(presented, required=False)
    if not left or not right:
        return PAYEE_UNAVAILABLE
    if left == right:
        return PAYEE_MATCH
    if left.startswith(right) or right.startswith(left):
        return PAYEE_CLOSE
    left_letters = ''.join(_letter_chars(left)).casefold()
    right_letters = ''.join(_letter_chars(right)).casefold()
    if len(left_letters) >= 1 and len(right_letters) >= 1 and left_letters[0] == right_letters[0]:
        return PAYEE_CLOSE
    return PAYEE_NONE


def _reject_markup(text: str) -> None:
    lowered = text.lower()
    if (
        '<xml' in lowered or '<!doctype' in lowered or '<?xml' in lowered
        or '<ch1' in lowered or '<chp1' in lowered or '<chips' in lowered
        or '<chip' in lowered or '<net1' in lowered or '<prf1' in lowered
        or '<swift' in lowered or '<sgpi' in lowered or '<sepa' in lowered
        or '<ietc' in lowered or '<insta' in lowered or '<scti' in lowered
        or '<ca1' in lowered or '<se1' in lowered or '<uk1' in lowered
    ):
        raise ChrecvError('invalid_file', 'XML/DOCTYPE CH1 files are rejected.')


def compose_ch1(
    *,
    e2e: str,
    rail: str,
    proxy_type: str,
    proxy: str,
    bank: str,
    account_number: str,
    extra: str,
    amount: Decimal,
    purpose: str,
    status: str,
    currency: str = 'USD',
    mask: bool = True,
) -> str:
    kind = normalize_rail(rail)
    clearing = CLEARING_BY_RAIL[kind]
    money = normalize_currency(currency, rail=kind)
    name_field = extra or ''
    if mask and name_field:
        name_field = mask_payee_name(name_field)
    return '|'.join((
        'CH1',
        CH1_VERSION,
        mask_e2e(e2e) if mask else normalize_e2e(e2e),
        kind,
        proxy_type or '',
        mask_proxy(proxy_type, proxy) if mask and proxy else (proxy or ''),
        mask_bank(bank) if mask and bank else (normalize_bank_code(bank, required=False) if bank else ''),
        mask_account(account_number) if mask and account_number else (account_number or ''),
        name_field,
        compose_amount_field(amount),
        normalize_purpose(purpose),
        str(status or IN_POSTED),
        money,
        clearing,
    ))


def parse_ch1(text: Any) -> Dict[str, Any]:
    raw = str(text or '').strip()
    if not raw:
        raise ChrecvError('invalid_file', 'CH1 record is empty.')
    _reject_markup(raw)
    parts = raw.split('|')
    if len(parts) != CH1_FIELDS or parts[0] != 'CH1' or parts[1] != CH1_VERSION:
        raise ChrecvError('invalid_file', 'CH1 record is malformed.')
    clearing = parts[13].strip().upper()
    if clearing in REJECTED_CLEARING or clearing not in {'CHP1', 'NET1', 'PRF1'}:
        raise ChrecvError('invalid_file', 'CH1 clearing must be CHP1/NET1/PRF1.')
    rail = normalize_rail(parts[3])
    if CLEARING_BY_RAIL[rail] != clearing:
        raise ChrecvError('invalid_file', 'CH1 rail and clearing do not match.')
    joined = '|'.join(parts[2:9])
    if '*' in joined or '…' in joined or '***' in joined:
        raise ChrecvError('invalid_file', 'Masked CH1 record cannot be re-ingested.')
    proxy_type = normalize_proxy_type(parts[4]) if parts[4] else ''
    proxy = ''
    if parts[5]:
        proxy_type, proxy = normalize_proxy(proxy_type, parts[5], required=True)
    return {
        'e2e': normalize_e2e(parts[2]),
        'rail': rail,
        'proxy_type': proxy_type,
        'proxy': proxy,
        'bank': normalize_bank_code(parts[6], required=bool(parts[6])),
        'recv_bank': normalize_bank_code(parts[6], required=bool(parts[6])),
        'account_number': normalize_external_account(parts[7], required=bool(parts[7])),
        'payee_name': normalize_payee_name(parts[8], required=False) if parts[8] else '',
        'amount': parse_amount_field(parts[9]),
        'purpose': normalize_purpose(parts[10]),
        'status': parts[11],
        'currency': normalize_currency(parts[12], rail=rail),
        'clearing': clearing,
        'name': '',
        'send_bank': DEFAULT_SENDER_BANK,
    }


def split_ch1_file(text: Any) -> List[str]:
    raw = str(text or '')
    _reject_markup(raw)
    records = [line.strip() for line in raw.replace('\r\n', '\n').split('\n') if line.strip()]
    if not records:
        raise ChrecvError('invalid_file', 'CH1 file is empty.')
    return records


def message_from_values(values: Dict[str, Any]) -> Dict[str, Any]:
    recv = normalize_bank_code(
        values.get('recv_bank') or values.get('receiver') or values.get('bank') or DEFAULT_RECEIVER_BANK,
    )
    send = normalize_bank_code(
        values.get('send_bank') or values.get('sender_bank') or DEFAULT_SENDER_BANK,
        required=False,
    ) or DEFAULT_SENDER_BANK
    proxy_raw = (
        values.get('proxy') or values.get('chip') or values.get('key')
        or values.get('phone') or values.get('email') or values.get('aba')
        or values.get('uid') or values.get('participant')
    )
    proxy_type = values.get('proxy_type') or values.get('key_type') or values.get('kind') or ''
    proxy = ''
    kind = ''
    if proxy_raw:
        kind, proxy = normalize_proxy(proxy_type, proxy_raw, required=True)
    amount = values.get('amount')
    if not isinstance(amount, Decimal):
        try:
            amount = parse_money(amount)
        except AmountError as exc:
            raise ChrecvError('invalid_amount', 'Amount is invalid.') from exc
    e2e = str(values.get('end_to_end_id') or values.get('e2e') or '').strip()
    rail = normalize_rail(values.get('rail') or 'inst')
    if e2e:
        e2e = normalize_e2e(e2e)
    else:
        cycle = str(values.get('value_date') or values.get('cycle_date') or '').strip()
        if '-' in cycle:
            cycle = cycle.replace('-', '')[:8]
        seq = values.get('sequence') or values.get('seq') or 1
        e2e = compose_e2e(rail, cycle, int(seq))
    name = str(values.get('name') or values.get('sender_name') or values.get('payer') or '').strip()
    if name:
        name = normalize_legal_name(name)
    dest_acct = normalize_external_account(
        values.get('account_number') or values.get('external_account') or '',
        required=False,
    )
    currency = normalize_currency(values.get('currency') or 'USD', rail=rail)
    payee = normalize_payee_name(
        values.get('payee_name') or values.get('beneficiary_name') or values.get('cop_name') or '',
        required=False,
    )
    return {
        'e2e': e2e,
        'rail': rail,
        'proxy_type': kind,
        'proxy': proxy,
        'bank': recv,
        'account_number': dest_acct,
        'payee_name': payee,
        'amount': amount,
        'purpose': normalize_purpose(values.get('purpose')),
        'name': name or 'CHIPS PAYER',
        'currency': currency,
        'send_bank': send,
        'recv_bank': recv,
    }


def easter_date(year: int) -> date:
    """Anonymous Gregorian Easter (Western)."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    ll = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ll) // 451
    month = (h + ll - 7 * m + 114) // 31
    day = ((h + ll - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return date(year, month, 1 + offset + (n - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        cursor = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        cursor = date(year, month + 1, 1) - timedelta(days=1)
    while cursor.weekday() != weekday:
        cursor -= timedelta(days=1)
    return cursor


def chips_holidays(year: int) -> set:
    """US Fed holidays plus the weekday after a weekend-touching cluster."""
    raw = {
        date(year, 1, 1),
        _nth_weekday(year, 1, 0, 3),
        _nth_weekday(year, 2, 0, 3),
        _last_weekday(year, 5, 0),
        date(year, 6, 19),
        date(year, 7, 4),
        _nth_weekday(year, 9, 0, 1),
        _nth_weekday(year, 10, 0, 2),
        date(year, 11, 11),
        _nth_weekday(year, 11, 3, 4),
        date(year, 12, 25),
    }
    observed = set(raw)
    for day in sorted(raw):
        if day.weekday() < 5:
            continue
        cursor = day + timedelta(days=1)
        while cursor.weekday() >= 5 or cursor in observed:
            cursor += timedelta(days=1)
        observed.add(cursor)
    return observed


class ChClock:
    """ET Send 24/7 vs CHIPS Net / Prefunded banking-day clock."""

    def __init__(
        self,
        *,
        prf_open_hour: int = 7,
        prf_open_minute: int = 0,
        prf_cutoff_hour: int = 18,
        prf_cutoff_minute: int = 0,
        net_open_hour: int = 9,
        net_open_minute: int = 0,
        net_cutoff_hour: int = 16,
        net_cutoff_minute: int = 0,
        tz_offset_minutes: int = ET_OFFSET_MINUTES,
        extra_holidays: Sequence[str] = (),
    ) -> None:
        self.prf_open_hour = int(prf_open_hour)
        self.prf_open_minute = int(prf_open_minute)
        self.prf_cutoff_hour = int(prf_cutoff_hour)
        self.prf_cutoff_minute = int(prf_cutoff_minute)
        self.net_open_hour = int(net_open_hour)
        self.net_open_minute = int(net_open_minute)
        self.net_cutoff_hour = int(net_cutoff_hour)
        self.net_cutoff_minute = int(net_cutoff_minute)
        self.tz_offset_minutes = int(tz_offset_minutes)
        self.tz = timezone(timedelta(minutes=self.tz_offset_minutes))
        extra = set()
        for item in extra_holidays:
            text = str(item).strip()
            if not text:
                continue
            extra.add(date.fromisoformat(text[:10]) if '-' in text else datetime.strptime(text[:8], '%Y%m%d').date())
        self.extra_holidays = extra

    def local_dt(self, ts: float) -> datetime:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(self.tz)

    def holidays(self, year: int) -> set:
        return chips_holidays(year) | {day for day in self.extra_holidays if day.year == year}

    def is_weekend(self, day: date) -> bool:
        return day.weekday() >= 5

    def is_holiday(self, day: date) -> bool:
        return day in self.holidays(day.year)

    def is_business_day(self, day: date) -> bool:
        return not self.is_weekend(day) and not self.is_holiday(day)

    def _window(self, rail: str) -> Tuple[int, int, int, int]:
        if rail == 'net':
            return (
                self.net_open_hour, self.net_open_minute,
                self.net_cutoff_hour, self.net_cutoff_minute,
            )
        return (
            self.prf_open_hour, self.prf_open_minute,
            self.prf_cutoff_hour, self.prf_cutoff_minute,
        )

    def is_after_cutoff(self, ts: float, *, rail: str = 'inst') -> bool:
        kind = normalize_rail(rail)
        if kind == 'inst':
            return False
        local = self.local_dt(ts)
        day = local.date()
        if not self.is_business_day(day):
            return True
        open_h, open_m, cut_h, cut_m = self._window(kind)
        minutes = local.hour * 60 + local.minute
        return minutes < open_h * 60 + open_m or minutes >= cut_h * 60 + cut_m

    def is_session(self, ts: float, *, rail: str = 'prf') -> bool:
        kind = normalize_rail(rail)
        if kind == 'inst':
            return True
        return not self.is_after_cutoff(ts, rail=kind)

    def next_business_day(self, day: date) -> date:
        cursor = day + timedelta(days=1)
        while not self.is_business_day(cursor):
            cursor += timedelta(days=1)
        return cursor

    def value_date(self, ts: float, *, rail: str = 'inst') -> date:
        kind = normalize_rail(rail)
        local = self.local_dt(ts)
        day = local.date()
        if kind == 'inst':
            return day
        if not self.is_business_day(day) or self.is_after_cutoff(ts, rail=kind):
            return self.next_business_day(day)
        return day

    def cycle_date(self, ts: float, *, rail: str = 'inst') -> str:
        return self.value_date(ts, rail=rail).strftime('%Y%m%d')

    def session_close_ts(self, day: date, *, rail: str = 'prf') -> float:
        kind = normalize_rail(rail)
        if kind == 'net':
            hour, minute = self.net_cutoff_hour, self.net_cutoff_minute
        else:
            hour, minute = self.prf_cutoff_hour, self.prf_cutoff_minute
        local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=self.tz)
        return local.timestamp()

    def snapshot(self, ts: float, *, rail: str = 'inst') -> Dict[str, Any]:
        kind = normalize_rail(rail)
        local = self.local_dt(ts)
        day = local.date()
        after = self.is_after_cutoff(ts, rail=kind)
        if kind == 'net':
            cutoff = '%02d:%02d' % (self.net_cutoff_hour, self.net_cutoff_minute)
            open_at = '%02d:%02d' % (self.net_open_hour, self.net_open_minute)
        elif kind == 'prf':
            cutoff = '%02d:%02d' % (self.prf_cutoff_hour, self.prf_cutoff_minute)
            open_at = '%02d:%02d' % (self.prf_open_hour, self.prf_open_minute)
        else:
            cutoff = '24/7'
            open_at = '00:00'
        return {
            'rail': kind,
            'local_date': day.isoformat(),
            'local_time': local.strftime('%H:%M'),
            'timezone': 'ET',
            'open': open_at,
            'cutoff': cutoff,
            'session': self.is_session(ts, rail=kind),
            'after_cutoff': after,
            'always_on': kind == 'inst',
            'weekend': self.is_weekend(day),
            'holiday': self.is_holiday(day),
            'business_day': self.is_business_day(day),
            'value_date': self.value_date(ts, rail=kind).isoformat(),
            'cycle_date': self.cycle_date(ts, rail=kind),
            'clearing': CLEARING_BY_RAIL[kind],
        }


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {'1', 'true', 'yes', 'on'}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        return default


def _env_money(name: str, default: str) -> Decimal:
    raw = os.environ.get(name)
    try:
        return parse_money(raw if raw not in (None, '') else default, allow_zero=True)
    except AmountError:
        return parse_money(default, allow_zero=True)


def _env_rate(name: str, default: str) -> Decimal:
    raw = os.environ.get(name, default)
    try:
        return parse_fx_rate(raw)
    except AmountError:
        return parse_fx_rate(default)


def _env_list(name: str) -> Tuple[str, ...]:
    raw = os.environ.get(name) or ''
    return tuple(item.strip() for item in raw.split(',') if item.strip())


def _classify_money_result(result: Any) -> str:
    if result in (None, True, 1):
        return 'ok'
    text = str(result or '').strip().lower()
    if any(token in text for token in CREDIT_NSF):
        return 'nsf'
    if text in CREDIT_OK or 'debit' in text or 'credit' in text or 'success' in text:
        return 'ok'
    return 'failed'


@dataclass
class ChrecvPolicy:
    enabled: bool = True
    customer_manage: bool = True
    customer_claim: bool = True
    customer_return: bool = True
    allow_credit: bool = False
    max_keys: int = 12
    max_inbounds: int = 120
    min_amount: Decimal = Decimal('0.01')
    inst_cap: Decimal = Decimal('50000.00')
    net_cap: Decimal = Decimal('1000000.00')
    prf_cap: Decimal = Decimal('100000000.00')
    dual_control_threshold: Decimal = Decimal('50000.00')
    usdusd: Decimal = DEFAULT_USDUSD
    gbpusd: Decimal = DEFAULT_GBPUSD
    jpyusd: Decimal = DEFAULT_JPYUSD
    require_payee_match: bool = True
    payee_directory: Dict[str, str] = None  # type: ignore[assignment]
    tz_offset_minutes: int = ET_OFFSET_MINUTES
    prf_open_hour: int = 7
    prf_open_minute: int = 0
    prf_cutoff_hour: int = 18
    prf_cutoff_minute: int = 0
    net_open_hour: int = 9
    net_open_minute: int = 0
    net_cutoff_hour: int = 16
    net_cutoff_minute: int = 0
    receiver_bank: str = DEFAULT_RECEIVER_BANK
    customer_return_seconds: int = CUSTOMER_RETURN_SECONDS
    staff_complaint_days: int = STAFF_COMPLAINT_DAYS
    claim_seconds: int = CLAIM_SECONDS
    watchlist: Tuple[str, ...] = DEFAULT_WATCHLIST
    extra_holidays: Tuple[str, ...] = ()
    banks: Dict[str, str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.banks is None:
            self.banks = dict(DEFAULT_BANKS)
        if self.payee_directory is None:
            self.payee_directory = dict(DEFAULT_PAYEE_DIRECTORY)

    def cap_for(self, rail: str) -> Decimal:
        if rail == 'prf':
            return self.prf_cap
        if rail == 'net':
            return self.net_cap
        return self.inst_cap

    def rate_for(self, currency: str) -> Decimal:
        ccy = str(currency or 'USD').upper()
        if ccy == 'JPY':
            return self.jpyusd
        if ccy == 'GBP':
            return self.gbpusd
        return self.usdusd

    @classmethod
    def from_env(cls) -> 'ChrecvPolicy':
        extra = _env_list('CHRECV_OFAC_LIST')
        watch = tuple(dict.fromkeys(DEFAULT_WATCHLIST + extra))
        source = os.environ.get('CHRECV_RECEIVER') or DEFAULT_RECEIVER_BANK
        try:
            receiver = normalize_bank_code(source)
        except ChrecvError:
            receiver = DEFAULT_RECEIVER_BANK
        return cls(
            enabled=_env_bool('CHRECV_ENABLED', True),
            customer_manage=_env_bool('CHRECV_CUSTOMER_MANAGE', True),
            customer_claim=_env_bool('CHRECV_CUSTOMER_CLAIM', True),
            customer_return=_env_bool('CHRECV_CUSTOMER_RETURN', True),
            allow_credit=_env_bool('CHRECV_ALLOW_CREDIT', False),
            max_keys=max(1, _env_int('CHRECV_MAX_KEYS', 12)),
            max_inbounds=max(1, _env_int('CHRECV_MAX_INBOUNDS', 120)),
            min_amount=_env_money('CHRECV_MIN_AMOUNT', '0.01'),
            inst_cap=_env_money('CHRECV_INST_CAP', '50000.00'),
            net_cap=_env_money('CHRECV_NET_CAP', '1000000.00'),
            prf_cap=_env_money('CHRECV_PRF_CAP', '100000000.00'),
            dual_control_threshold=_env_money('CHRECV_DUAL_CONTROL', '50000.00'),
            usdusd=_env_rate('CHRECV_FX_USDUSD', '1.000000'),
            gbpusd=_env_rate('CHRECV_FX_GBPUSD', '1.270000'),
            jpyusd=_env_rate('CHRECV_FX_JPYUSD', '0.006700'),
            require_payee_match=_env_bool('CHRECV_REQUIRE_PAYEE', True),
            tz_offset_minutes=_env_int('CHRECV_TZ_OFFSET', ET_OFFSET_MINUTES),
            prf_open_hour=max(0, min(23, _env_int('CHRECV_PRF_OPEN_HOUR', 7))),
            prf_open_minute=max(0, min(59, _env_int('CHRECV_PRF_OPEN_MINUTE', 0))),
            prf_cutoff_hour=max(0, min(23, _env_int('CHRECV_PRF_CUTOFF_HOUR', 18))),
            prf_cutoff_minute=max(0, min(59, _env_int('CHRECV_PRF_CUTOFF_MINUTE', 0))),
            net_open_hour=max(0, min(23, _env_int('CHRECV_NET_OPEN_HOUR', 9))),
            net_open_minute=max(0, min(59, _env_int('CHRECV_NET_OPEN_MINUTE', 0))),
            net_cutoff_hour=max(0, min(23, _env_int('CHRECV_NET_CUTOFF_HOUR', 16))),
            net_cutoff_minute=max(0, min(59, _env_int('CHRECV_NET_CUTOFF_MINUTE', 0))),
            receiver_bank=receiver,
            customer_return_seconds=max(60, _env_int('CHRECV_RETURN_SECONDS', CUSTOMER_RETURN_SECONDS)),
            staff_complaint_days=max(1, _env_int('CHRECV_COMPLAINT_DAYS', STAFF_COMPLAINT_DAYS)),
            claim_seconds=max(60, _env_int('CHRECV_CLAIM_SECONDS', CLAIM_SECONDS)),
            watchlist=watch,
            extra_holidays=_env_list('CHRECV_HOLIDAYS'),
        )


@dataclass
class ChrecvKey:
    key_id: str
    userid: str
    nickname: str
    proxy_type: str
    proxy: str
    fingerprint: str
    destination_account: str
    status: str
    actor: str
    created_at: float
    updated_at: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            'key_id': self.key_id,
            'userid': self.userid,
            'nickname': self.nickname,
            'proxy_type': self.proxy_type,
            'proxy_masked': mask_proxy(self.proxy_type, self.proxy),
            'account_last4': last4(self.destination_account),
            'status': self.status,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
            'active': self.status == KEY_ACTIVE,
            'paused': self.status == KEY_PAUSED,
            'cancelled': self.status == KEY_CANCELLED,
        }


@dataclass
class ChrecvInbound:
    inbound_id: str
    e2e: str
    userid: str
    destination_account: str
    amount_instructed: str
    amount_usd: str
    currency: str
    sender_name: str
    send_bank: str
    recv_bank: str
    rail: str
    proxy_type: str
    proxy: str
    fingerprint: str
    account_number: str
    purpose: str
    status: str
    reason: str
    actor: str
    releaser: str
    ofac_hit: bool
    ofac_match: str
    ofac_overridden: bool
    created_at: float
    updated_at: float
    posted_at: float = 0.0
    returned_at: float = 0.0
    expiry_at: float = 0.0
    note: str = ''
    payee_name: str = ''
    payee_outcome: str = ''
    payee_overridden: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            'inbound_id': self.inbound_id,
            'e2e_masked': mask_e2e(self.e2e),
            'userid': self.userid,
            'account_last4': last4(self.destination_account) if self.destination_account else '',
            'amount_instructed': self.amount_instructed,
            'amount_usd': self.amount_usd,
            'amount_usd_instructed': self.amount_instructed if self.currency == 'USD' else '',
            'currency': self.currency,
            'sender_name': self.sender_name,
            'send_bank_masked': mask_bank(self.send_bank) if self.send_bank else '',
            'send_name': bank_name(self.send_bank) if self.send_bank else '',
            'recv_bank_masked': mask_bank(self.recv_bank) if self.recv_bank else '',
            'rail': self.rail,
            'proxy_type': self.proxy_type,
            'proxy_masked': mask_proxy(self.proxy_type, self.proxy) if self.proxy else '****',
            'payee_masked': mask_payee_name(self.payee_name) if self.payee_name else '',
            'payee_outcome': self.payee_outcome,
            'purpose': self.purpose,
            'status': self.status,
            'reason': self.reason,
            'ofac_hit': self.ofac_hit,
            'returnable': self.status in OPEN_IN or self.status == IN_POSTED,
            'claimable': self.status == IN_UNMATCHED,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
            'posted_at': self.posted_at,
            'expiry_at': self.expiry_at,
        }


def _key_from_row(row: Any) -> ChrecvKey:
    data = dict(row)
    return ChrecvKey(
        key_id=data['key_id'], userid=data['userid'], nickname=data['nickname'],
        proxy_type=data['proxy_type'], proxy=data['proxy'], fingerprint=data['fingerprint'],
        destination_account=data['destination_account'], status=data['status'], actor=data['actor'],
        created_at=float(data['created_at']), updated_at=float(data['updated_at']),
    )


def _inbound_from_row(row: Any) -> ChrecvInbound:
    data = dict(row)
    return ChrecvInbound(
        inbound_id=data['inbound_id'], e2e=data['e2e'], userid=data['userid'],
        destination_account=data['destination_account'], amount_instructed=data['amount_instructed'],
        amount_usd=data['amount_usd'], currency=data.get('currency') or 'USD',
        sender_name=data['sender_name'],
        send_bank=data['send_bank'], recv_bank=data['recv_bank'], rail=data['rail'],
        proxy_type=data['proxy_type'], proxy=data['proxy'], fingerprint=data['fingerprint'],
        account_number=data.get('account_number') or '', purpose=data['purpose'],
        status=data['status'], reason=data['reason'], actor=data['actor'], releaser=data['releaser'],
        ofac_hit=bool(int(data['ofac_hit'])), ofac_match=data['ofac_match'],
        ofac_overridden=bool(int(data['ofac_overridden'])),
        created_at=float(data['created_at']), updated_at=float(data['updated_at']),
        posted_at=float(data.get('posted_at') or 0), returned_at=float(data.get('returned_at') or 0),
        expiry_at=float(data.get('expiry_at') or 0), note=data.get('note') or '',
        payee_name=data.get('payee_name') or '', payee_outcome=data.get('payee_outcome') or '',
        payee_overridden=bool(int(data.get('payee_overridden') or 0)),
    )


class MemoryChrecvStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.keys: Dict[str, ChrecvKey] = {}
        self.inbounds: Dict[str, ChrecvInbound] = {}
        self._by_e2e: Dict[str, str] = {}

    def put_key(self, row: ChrecvKey) -> None:
        with self._lock:
            self.keys[row.key_id] = row

    def get_key(self, key_id: str) -> Optional[ChrecvKey]:
        return self.keys.get(key_id)

    def get_key_by_fingerprint(self, fingerprint: str) -> Optional[ChrecvKey]:
        matches = [
            row for row in self.keys.values()
            if row.fingerprint == fingerprint and row.status in OPEN_KEY
        ]
        if not matches:
            return None
        return sorted(matches, key=lambda row: row.created_at, reverse=True)[0]

    def update_key(self, row: ChrecvKey) -> None:
        self.put_key(row)

    def list_keys(self, userid: Optional[str] = None) -> List[ChrecvKey]:
        rows = list(self.keys.values())
        if userid is not None:
            rows = [row for row in rows if row.userid == userid]
        return sorted(rows, key=lambda row: row.created_at)

    def put_inbound(self, row: ChrecvInbound) -> None:
        with self._lock:
            self.inbounds[row.inbound_id] = row
            self._by_e2e[row.e2e] = row.inbound_id

    def get_inbound(self, inbound_id: str) -> Optional[ChrecvInbound]:
        return self.inbounds.get(inbound_id)

    def get_by_e2e(self, e2e: str) -> Optional[ChrecvInbound]:
        inbound_id = self._by_e2e.get(e2e)
        return self.inbounds.get(inbound_id) if inbound_id else None

    def update_inbound(self, row: ChrecvInbound) -> None:
        self.put_inbound(row)

    def list_inbounds(self, userid: Optional[str] = None, status: Optional[str] = None) -> List[ChrecvInbound]:
        rows = list(self.inbounds.values())
        if userid is not None:
            rows = [row for row in rows if row.userid == userid]
        if status is not None:
            rows = [row for row in rows if row.status == status]
        return sorted(rows, key=lambda row: row.created_at, reverse=True)


class SqliteChrecvStore:
    def __init__(self, path: str = DEFAULT_STORE_PATH) -> None:
        self.path = path
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        return conn

    def _init(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS keys (
                    key_id TEXT PRIMARY KEY,
                    userid TEXT NOT NULL,
                    nickname TEXT NOT NULL,
                    proxy_type TEXT NOT NULL,
                    proxy TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    destination_account TEXT NOT NULL,
                    status TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS inbounds (
                    inbound_id TEXT PRIMARY KEY,
                    e2e TEXT NOT NULL UNIQUE,
                    userid TEXT NOT NULL DEFAULT '',
                    destination_account TEXT NOT NULL DEFAULT '',
                    amount_instructed TEXT NOT NULL,
                    amount_usd TEXT NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    sender_name TEXT NOT NULL,
                    send_bank TEXT NOT NULL,
                    recv_bank TEXT NOT NULL,
                    rail TEXT NOT NULL,
                    proxy_type TEXT NOT NULL DEFAULT '',
                    proxy TEXT NOT NULL DEFAULT '',
                    fingerprint TEXT NOT NULL DEFAULT '',
                    account_number TEXT NOT NULL DEFAULT '',
                    purpose TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    actor TEXT NOT NULL,
                    releaser TEXT NOT NULL DEFAULT '',
                    ofac_hit INTEGER NOT NULL DEFAULT 0,
                    ofac_match TEXT NOT NULL DEFAULT '',
                    ofac_overridden INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    posted_at REAL NOT NULL DEFAULT 0,
                    returned_at REAL NOT NULL DEFAULT 0,
                    expiry_at REAL NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    payee_name TEXT NOT NULL DEFAULT '',
                    payee_outcome TEXT NOT NULL DEFAULT '',
                    payee_overridden INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.commit()

    def put_key(self, row: ChrecvKey) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO keys (
                    key_id, userid, nickname, proxy_type, proxy, fingerprint,
                    destination_account, status, actor, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row.key_id, row.userid, row.nickname, row.proxy_type, row.proxy,
                    row.fingerprint, row.destination_account, row.status, row.actor,
                    row.created_at, row.updated_at,
                ),
            )
            conn.commit()

    def get_key(self, key_id: str) -> Optional[ChrecvKey]:
        with self._lock, self._connect() as conn:
            row = conn.execute('SELECT * FROM keys WHERE key_id = ?', (key_id,)).fetchone()
        return _key_from_row(row) if row else None

    def get_key_by_fingerprint(self, fingerprint: str) -> Optional[ChrecvKey]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM keys WHERE fingerprint = ? AND status IN ('active', 'paused')
                ORDER BY created_at DESC LIMIT 1
                """,
                (fingerprint,),
            ).fetchone()
        return _key_from_row(row) if row else None

    def update_key(self, row: ChrecvKey) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE keys SET nickname=?, proxy_type=?, proxy=?, fingerprint=?,
                    destination_account=?, status=?, actor=?, updated_at=?
                WHERE key_id=?
                """,
                (
                    row.nickname, row.proxy_type, row.proxy, row.fingerprint,
                    row.destination_account, row.status, row.actor, row.updated_at, row.key_id,
                ),
            )
            conn.commit()

    def list_keys(self, userid: Optional[str] = None) -> List[ChrecvKey]:
        sql = 'SELECT * FROM keys'
        args: Tuple[Any, ...] = ()
        if userid is not None:
            sql += ' WHERE userid = ?'
            args = (userid,)
        sql += ' ORDER BY created_at'
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [_key_from_row(row) for row in rows]

    def put_inbound(self, row: ChrecvInbound) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO inbounds (
                    inbound_id, e2e, userid, destination_account, amount_instructed, amount_usd,
                    currency, sender_name, send_bank, recv_bank, rail, proxy_type, proxy, fingerprint,
                    account_number, purpose, status, reason, actor, releaser, ofac_hit,
                    ofac_match, ofac_overridden, created_at, updated_at, posted_at,
                    returned_at, expiry_at, note, payee_name, payee_outcome, payee_overridden
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row.inbound_id, row.e2e, row.userid, row.destination_account, row.amount_instructed,
                    row.amount_usd, row.currency, row.sender_name, row.send_bank, row.recv_bank, row.rail,
                    row.proxy_type, row.proxy, row.fingerprint, row.account_number, row.purpose,
                    row.status, row.reason, row.actor, row.releaser, int(row.ofac_hit),
                    row.ofac_match, int(row.ofac_overridden), row.created_at, row.updated_at,
                    row.posted_at, row.returned_at, row.expiry_at, row.note,
                    row.payee_name, row.payee_outcome, int(row.payee_overridden),
                ),
            )
            conn.commit()

    def get_inbound(self, inbound_id: str) -> Optional[ChrecvInbound]:
        with self._lock, self._connect() as conn:
            row = conn.execute('SELECT * FROM inbounds WHERE inbound_id = ?', (inbound_id,)).fetchone()
        return _inbound_from_row(row) if row else None

    def get_by_e2e(self, e2e: str) -> Optional[ChrecvInbound]:
        with self._lock, self._connect() as conn:
            row = conn.execute('SELECT * FROM inbounds WHERE e2e = ?', (e2e,)).fetchone()
        return _inbound_from_row(row) if row else None

    def update_inbound(self, row: ChrecvInbound) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE inbounds SET userid=?, destination_account=?, amount_instructed=?, amount_usd=?,
                    currency=?, sender_name=?, send_bank=?, recv_bank=?, rail=?, proxy_type=?, proxy=?,
                    fingerprint=?, account_number=?, purpose=?, status=?, reason=?, actor=?,
                    releaser=?, ofac_hit=?, ofac_match=?, ofac_overridden=?, updated_at=?,
                    posted_at=?, returned_at=?, expiry_at=?, note=?, payee_name=?, payee_outcome=?,
                    payee_overridden=?
                WHERE inbound_id=?
                """,
                (
                    row.userid, row.destination_account, row.amount_instructed, row.amount_usd,
                    row.currency, row.sender_name, row.send_bank, row.recv_bank, row.rail, row.proxy_type,
                    row.proxy, row.fingerprint, row.account_number, row.purpose, row.status,
                    row.reason, row.actor, row.releaser, int(row.ofac_hit), row.ofac_match,
                    int(row.ofac_overridden), row.updated_at, row.posted_at, row.returned_at,
                    row.expiry_at, row.note, row.payee_name, row.payee_outcome,
                    int(row.payee_overridden), row.inbound_id,
                ),
            )
            conn.commit()

    def list_inbounds(self, userid: Optional[str] = None, status: Optional[str] = None) -> List[ChrecvInbound]:
        clauses = []
        args: List[Any] = []
        if userid is not None:
            clauses.append('userid = ?')
            args.append(userid)
        if status is not None:
            clauses.append('status = ?')
            args.append(status)
        sql = 'SELECT * FROM inbounds'
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY created_at DESC'
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, tuple(args)).fetchall()
        return [_inbound_from_row(row) for row in rows]


class ChrecvService:
    def __init__(
        self,
        policy: ChrecvPolicy,
        store: Any,
        *,
        clock: Optional[Callable[[], float]] = None,
        debit_fn: Optional[Callable[..., Any]] = None,
        credit_fn: Optional[Callable[..., Any]] = None,
        accounts_fn: Optional[Callable[[str], Any]] = None,
        screen_fn: Optional[Callable[..., ScreenResult]] = None,
        calendar: Optional[ChClock] = None,
    ) -> None:
        self.policy = policy
        self.store = store
        self.clock = clock or (lambda: datetime.now(tz=timezone.utc).timestamp())
        self.debit_fn = debit_fn
        self.credit_fn = credit_fn
        self.accounts_fn = accounts_fn
        self.screen_fn = screen_fn or screen_name
        self.calendar = calendar or ChClock(
            prf_open_hour=policy.prf_open_hour,
            prf_open_minute=policy.prf_open_minute,
            prf_cutoff_hour=policy.prf_cutoff_hour,
            prf_cutoff_minute=policy.prf_cutoff_minute,
            net_open_hour=policy.net_open_hour,
            net_open_minute=policy.net_open_minute,
            net_cutoff_hour=policy.net_cutoff_hour,
            net_cutoff_minute=policy.net_cutoff_minute,
            tz_offset_minutes=policy.tz_offset_minutes,
            extra_holidays=policy.extra_holidays,
        )

    def _now(self) -> float:
        return float(self.clock())

    def _require_enabled(self) -> None:
        if not self.policy.enabled:
            raise ChrecvError('chrecv_disabled', 'CHIPS receive is disabled.')

    def _require_staff(self, actor_type: str) -> None:
        if actor_type not in EMPLOYEE_ROLES:
            raise ChrecvError('chrecv_forbidden', 'Staff only.')

    def _require_customer_manage(self, actor_type: str) -> None:
        if actor_type in EMPLOYEE_ROLES:
            return
        if not self.policy.customer_manage:
            raise ChrecvError('chrecv_forbidden', 'Customers cannot manage CHIPS proxies.')

    def _accounts(self, userid: str) -> Any:
        if not self.accounts_fn:
            return {}
        return self.accounts_fn(userid) or {}

    def _owned(self, userid: str, account: str) -> None:
        owned = own_accounts_from_customer_payload(self._accounts(userid))
        if account not in owned:
            raise ChrecvError('invalid_account', 'Destination is not an account of this customer.')

    def _account_type(self, userid: str, account: str) -> str:
        return account_types_from_customer_payload(self._accounts(userid)).get(account, '')

    def _credit_allowed(self, userid: str, account: str) -> bool:
        kind = self._account_type(userid, account)
        if kind == 'credit' and not self.policy.allow_credit:
            return False
        return True

    def add_key(
        self,
        *,
        owner_userid: str,
        actor: str,
        actor_type: str,
        nickname: str,
        proxy_type: Any,
        proxy: Any,
        destination_account: Any,
    ) -> ChrecvKey:
        self._require_enabled()
        self._require_customer_manage(actor_type)
        if actor_type not in EMPLOYEE_ROLES and actor != owner_userid:
            raise ChrecvError('chrecv_forbidden', 'Cannot enroll a CHIPS proxy for another customer.')
        kind, value = normalize_proxy(proxy_type, proxy, required=True)
        account = normalize_account(destination_account)
        self._owned(owner_userid, account)
        if not self._credit_allowed(owner_userid, account):
            raise ChrecvError('credit_not_allowed', 'Credit accounts cannot receive CHIPS credits.')
        fingerprint = proxy_fingerprint(kind, value)
        existing = self.store.get_key_by_fingerprint(fingerprint)
        if existing and existing.status in OPEN_KEY:
            raise ChrecvError('key_duplicate', 'That CHIPS proxy is already enrolled.')
        open_rows = [row for row in self.store.list_keys(owner_userid) if row.status in OPEN_KEY]
        if any(row.nickname.lower() == normalize_nickname(nickname).lower() for row in open_rows):
            raise ChrecvError('key_duplicate', 'That nickname is already in use.')
        if len(open_rows) >= self.policy.max_keys:
            raise ChrecvError('key_limit', 'CHIPS enrollment limit reached.')
        now = self._now()
        row = ChrecvKey(
            key_id=uuid.uuid4().hex,
            userid=owner_userid,
            nickname=normalize_nickname(nickname),
            proxy_type=kind,
            proxy=value,
            fingerprint=fingerprint,
            destination_account=account,
            status=KEY_ACTIVE,
            actor=actor,
            created_at=now,
            updated_at=now,
        )
        self.store.put_key(row)
        self._rematch_unmatched(row)
        return row

    def set_key_status(
        self,
        *,
        key_id: str,
        actor: str,
        actor_type: str,
        status: str,
    ) -> ChrecvKey:
        self._require_enabled()
        row = self.store.get_key(key_id)
        if row is None:
            raise ChrecvError('key_not_found', 'CHIPS enrollment not found.')
        if actor_type not in EMPLOYEE_ROLES and actor != row.userid:
            raise ChrecvError('chrecv_forbidden', 'Cannot change another customer CHIPS proxy.')
        self._require_customer_manage(actor_type)
        if status not in KEY_STATUSES:
            raise ChrecvError('invalid_status', 'Unknown CHIPS status.')
        if row.status == KEY_CANCELLED:
            raise ChrecvError('already_cancelled', 'Cancelled CHIPS proxies cannot change.')
        if status == KEY_PAUSED and row.status != KEY_ACTIVE:
            raise ChrecvError('already_paused' if row.status == KEY_PAUSED else 'invalid_status', 'CHIPS proxy is not active.')
        if status == KEY_ACTIVE and row.status != KEY_PAUSED:
            raise ChrecvError('already_active', 'CHIPS proxy is already active.')
        if status == row.status:
            code = 'already_paused' if status == KEY_PAUSED else 'already_active'
            raise ChrecvError(code, 'CHIPS proxy already in that status.')
        row.status = status
        row.actor = actor
        row.updated_at = self._now()
        self.store.update_key(row)
        if status == KEY_ACTIVE:
            self._rematch_unmatched(row)
        return row

    def _rematch_unmatched(self, enrollment: ChrecvKey) -> None:
        if enrollment.status != KEY_ACTIVE:
            return
        for inbound in self.store.list_inbounds(status=IN_UNMATCHED):
            if inbound.fingerprint != enrollment.fingerprint:
                continue
            inbound.userid = enrollment.userid
            inbound.destination_account = enrollment.destination_account
            inbound.updated_at = self._now()
            self.store.update_inbound(inbound)
            self._evaluate(inbound, rescreen=True)

    def ingest(
        self,
        *,
        actor: str,
        actor_type: str,
        values: Dict[str, Any],
    ) -> Tuple[ChrecvInbound, bool]:
        self._require_enabled()
        self._require_staff(actor_type)
        payload = dict(values or {})
        if not payload.get('end_to_end_id') and not payload.get('e2e') and not payload.get('cycle_date') and not payload.get('value_date'):
            payload['cycle_date'] = self.calendar.cycle_date(
                self._now(), rail=normalize_rail(payload.get('rail') or 'inst'),
            )
        parsed = message_from_values(payload)
        return self._ingest_parsed(actor=actor, parsed=parsed)

    def ingest_file(
        self,
        *,
        actor: str,
        actor_type: str,
        payload: str,
        sender_name: str = '',
        send_bank: str = '',
    ) -> Tuple[List[ChrecvInbound], int]:
        self._require_enabled()
        self._require_staff(actor_type)
        created = 0
        rows = []
        fallback = ''
        if sender_name:
            fallback = normalize_legal_name(sender_name)
        sender = ''
        if send_bank:
            sender = normalize_bank_code(send_bank, required=False)
        for record in split_ch1_file(payload):
            parsed = parse_ch1(record)
            parsed['recv_bank'] = parsed.get('recv_bank') or parsed.get('bank') or self.policy.receiver_bank
            parsed['send_bank'] = sender or parsed.get('send_bank') or DEFAULT_SENDER_BANK
            if fallback:
                parsed['name'] = fallback
            elif not parsed.get('name'):
                parsed['name'] = 'CHIPS PAYER'
            row, is_new = self._ingest_parsed(actor=actor, parsed=parsed)
            rows.append(row)
            if is_new:
                created += 1
        return rows, created

    def _ingest_parsed(self, *, actor: str, parsed: Dict[str, Any]) -> Tuple[ChrecvInbound, bool]:
        recv = parsed.get('recv_bank') or parsed.get('bank') or self.policy.receiver_bank
        if recv != self.policy.receiver_bank:
            raise ChrecvError('wrong_receiver', 'Credit is not for this participant.')
        existing = self.store.get_by_e2e(parsed['e2e'])
        if existing is not None:
            return existing, False
        total = len(self.store.list_inbounds())
        if total >= self.policy.max_inbounds:
            raise ChrecvError('inbound_limit', 'Inbound CHIPS limit reached.')
        amount = parsed['amount'] if isinstance(parsed['amount'], Decimal) else parse_money(parsed['amount'])
        rail = normalize_rail(parsed.get('rail') or 'inst')
        cap = self.policy.cap_for(rail)
        if amount < self.policy.min_amount or amount > cap:
            code = '%s_amount_exceeded' % rail if amount > cap else 'amount_out_of_range'
            raise ChrecvError(code, 'Amount is outside the %s range.' % rail)
        now = self._now()
        currency = normalize_currency(parsed.get('currency') or 'USD', rail=rail)
        proxy = parsed.get('proxy') or ''
        kind = parsed.get('proxy_type') or ''
        fingerprint = proxy_fingerprint(kind, proxy) if proxy else ''
        usd = convert_instructed_to_usd(amount, self.policy.rate_for(currency))
        row = ChrecvInbound(
            inbound_id=uuid.uuid4().hex,
            e2e=parsed['e2e'],
            userid='',
            destination_account='',
            amount_instructed=money_str(amount),
            amount_usd=money_str(usd),
            currency=currency,
            sender_name=parsed.get('name') or 'CHIPS PAYER',
            send_bank=parsed.get('send_bank') or '',
            recv_bank=recv,
            rail=rail,
            proxy_type=kind,
            proxy=proxy,
            fingerprint=fingerprint,
            account_number=parsed.get('account_number') or '',
            purpose=parsed.get('purpose') or 'other',
            status=IN_UNMATCHED,
            reason='',
            actor=actor,
            releaser='',
            ofac_hit=False,
            ofac_match='',
            ofac_overridden=False,
            created_at=now,
            updated_at=now,
            expiry_at=now + self.policy.claim_seconds,
            payee_name=parsed.get('payee_name') or '',
        )
        enrollment = None
        if fingerprint:
            enrollment = self.store.get_key_by_fingerprint(fingerprint)
        if enrollment is not None and enrollment.status == KEY_ACTIVE:
            row.userid = enrollment.userid
            row.destination_account = enrollment.destination_account
        self.store.put_inbound(row)
        self._evaluate(row, rescreen=True)
        return row, True

    def _evaluate(self, row: ChrecvInbound, *, rescreen: bool) -> ChrecvInbound:
        now = self._now()
        if row.status in {IN_POSTED, IN_REJECTED, IN_RETURNED, IN_EXPIRED, IN_FAILED}:
            return row
        if row.status == IN_UNMATCHED and row.expiry_at and now > row.expiry_at:
            row.status = IN_EXPIRED
            row.reason = 'expired'
            row.updated_at = now
            self.store.update_inbound(row)
            return row
        if not row.userid or not row.destination_account:
            row.status = IN_UNMATCHED
            row.reason = 'unmatched'
            row.updated_at = now
            self.store.update_inbound(row)
            return row
        try:
            self._owned(row.userid, row.destination_account)
        except ChrecvError:
            row.status = IN_UNMATCHED
            row.reason = 'unmatched'
            row.userid = ''
            row.destination_account = ''
            row.updated_at = now
            self.store.update_inbound(row)
            return row
        if not self._credit_allowed(row.userid, row.destination_account):
            row.status = IN_UNMATCHED
            row.reason = 'credit_not_allowed'
            row.updated_at = now
            self.store.update_inbound(row)
            return row
        if rescreen and not row.ofac_overridden:
            hit = self.screen_fn(row.sender_name, watchlist=self.policy.watchlist)
            row.ofac_hit = bool(hit.hit)
            row.ofac_match = hit.matched
            if row.ofac_hit:
                row.status = IN_HELD
                row.reason = 'ofac'
                row.updated_at = now
                self.store.update_inbound(row)
                return row
        elif row.ofac_hit and not row.ofac_overridden:
            row.status = IN_HELD
            row.reason = 'ofac'
            row.updated_at = now
            self.store.update_inbound(row)
            return row
        if self.policy.require_payee_match and not row.payee_overridden:
            registered = ''
            if row.proxy:
                registered = (self.policy.payee_directory or {}).get(proxy_key(row.proxy_type, row.proxy), '')
            outcome = payee_name_outcome(registered, row.payee_name) if (registered or row.payee_name) else PAYEE_UNAVAILABLE
            row.payee_outcome = outcome
            if outcome == PAYEE_NONE:
                row.status = IN_HELD
                row.reason = 'payee'
                row.updated_at = now
                self.store.update_inbound(row)
                return row
        instructed = parse_money(row.amount_instructed)
        if instructed >= self.policy.dual_control_threshold and not row.releaser:
            row.status = IN_PENDING
            row.reason = 'dual_control'
            row.updated_at = now
            self.store.update_inbound(row)
            return row
        if row.rail in {'prf', 'net'} and self.calendar.is_after_cutoff(now, rail=row.rail):
            row.status = IN_QUEUED
            row.reason = 'prf_session' if row.rail == 'prf' else 'net_session'
            row.updated_at = now
            self.store.update_inbound(row)
            return row
        return self._post(row)

    def _post(self, row: ChrecvInbound) -> ChrecvInbound:
        if self.credit_fn is None:
            raise ChrecvError('failed', 'Credit function is not configured.')
        remark = '%s from %s' % (row.rail, row.sender_name[:40])
        result = self.credit_fn(row.destination_account, row.amount_usd, remark)
        classified = _classify_money_result(result)
        now = self._now()
        if classified == 'nsf':
            row.status = IN_FAILED
            row.reason = 'nsf'
            row.updated_at = now
            self.store.update_inbound(row)
            raise ChrecvError('nsf', 'Credit failed for insufficient funds.', inbound=row)
        if classified != 'ok':
            row.status = IN_FAILED
            row.reason = 'failed'
            row.updated_at = now
            self.store.update_inbound(row)
            raise ChrecvError('failed', 'Credit failed.', inbound=row)
        row.status = IN_POSTED
        row.reason = ''
        row.posted_at = now
        row.updated_at = now
        self.store.update_inbound(row)
        return row

    def preview(self, *, inbound_id: str = '', e2e: str = '', actor: str = '', actor_type: str = '') -> Dict[str, Any]:
        row = self._get(inbound_id=inbound_id, e2e=e2e)
        self._assert_visible(row, actor, actor_type)
        return {
            'inbound': row.to_dict(),
            'clock': self.calendar.snapshot(self._now(), rail=row.rail),
            'receiver': mask_bank(self.policy.receiver_bank),
        }

    def _get(self, *, inbound_id: str = '', e2e: str = '') -> ChrecvInbound:
        row = None
        if inbound_id:
            row = self.store.get_inbound(str(inbound_id).strip())
        if row is None and e2e:
            row = self.store.get_by_e2e(normalize_e2e(e2e))
        if row is None:
            raise ChrecvError('inbound_not_found', 'Inbound CHIPS credit not found.')
        return row

    def _assert_visible(self, row: ChrecvInbound, actor: str, actor_type: str) -> None:
        if actor_type in EMPLOYEE_ROLES:
            return
        if row.userid and row.userid != actor:
            raise ChrecvError('chrecv_forbidden', 'Cannot view another customer CHIPS credit.')

    def assign(
        self,
        *,
        inbound_id: str,
        actor: str,
        actor_type: str,
        customer_id: str,
        account: Any,
        nickname: str = '',
    ) -> ChrecvInbound:
        self._require_enabled()
        self._require_staff(actor_type)
        row = self._get(inbound_id=inbound_id)
        if row.status != IN_UNMATCHED:
            raise ChrecvError('not_assignable', 'Only unmatched CHIPS credits can be assigned.')
        owner = str(customer_id or '').strip()
        if not owner:
            raise ChrecvError('missing_customer_id', 'Customer id is required to assign.')
        dest = normalize_account(account)
        self._owned(owner, dest)
        if not self._credit_allowed(owner, dest):
            raise ChrecvError('credit_not_allowed', 'Credit accounts cannot receive CHIPS credits.')
        if row.proxy:
            existing = self.store.get_key_by_fingerprint(row.fingerprint)
            if existing is None or existing.status == KEY_CANCELLED:
                self.add_key(
                    owner_userid=owner, actor=actor, actor_type=actor_type,
                    nickname=nickname or ('CHIPS %s' % (row.proxy_type or 'proxy')),
                    proxy_type=row.proxy_type, proxy=row.proxy, destination_account=dest,
                )
                fresh = self.store.get_inbound(row.inbound_id)
                if fresh is not None and fresh.status != IN_UNMATCHED:
                    return fresh
            elif existing.userid != owner:
                raise ChrecvError('key_duplicate', 'CHIPS proxy belongs to another customer.')
        row.userid = owner
        row.destination_account = dest
        row.updated_at = self._now()
        self.store.update_inbound(row)
        return self._evaluate(row, rescreen=True)

    def claim(
        self,
        *,
        actor: str,
        actor_type: str,
        inbound_id: str = '',
        proxy_type: Any = '',
        proxy: Any = '',
        destination_account: Any = '',
        nickname: str = '',
        owner_userid: str = '',
    ) -> ChrecvInbound:
        """CHIPS claim: customer presents the matching proxy for an unmatched credit."""
        self._require_enabled()
        if actor_type not in EMPLOYEE_ROLES:
            if not self.policy.customer_claim:
                raise ChrecvError('chrecv_forbidden', 'Customers cannot claim CHIPS credits.')
            owner = actor
        else:
            owner = str(owner_userid or '').strip()
            if not owner:
                raise ChrecvError('missing_customer_id', 'Customer id is required to claim.')
        if not proxy:
            raise ChrecvError('missing_key', 'CHIPS proxy is required to claim.')
        kind, value = normalize_proxy(proxy_type, proxy, required=True)
        fingerprint = proxy_fingerprint(kind, value)
        dest = normalize_account(destination_account)
        self._owned(owner, dest)
        if not self._credit_allowed(owner, dest):
            raise ChrecvError('credit_not_allowed', 'Credit accounts cannot receive CHIPS credits.')
        row = None
        if inbound_id:
            row = self._get(inbound_id=inbound_id)
            if row.fingerprint != fingerprint:
                raise ChrecvError('not_claimable', 'Presented proxy does not match this credit.')
        else:
            for candidate in self.store.list_inbounds(status=IN_UNMATCHED):
                if candidate.fingerprint == fingerprint:
                    row = candidate
                    break
        if row is None:
            raise ChrecvError('inbound_not_found', 'No unmatched CHIPS credit for that proxy.')
        if row.status != IN_UNMATCHED:
            raise ChrecvError('not_claimable', 'This CHIPS credit is not waiting for a claim.')
        if row.expiry_at and self._now() > row.expiry_at:
            row.status = IN_EXPIRED
            row.reason = 'expired'
            row.updated_at = self._now()
            self.store.update_inbound(row)
            raise ChrecvError('return_window_closed', 'CHIPS claim window has closed.')
        existing = self.store.get_key_by_fingerprint(fingerprint)
        if existing is None or existing.status == KEY_CANCELLED:
            self.add_key(
                owner_userid=owner, actor=actor, actor_type=actor_type,
                nickname=nickname or ('CHIPS %s' % kind),
                proxy_type=kind, proxy=value, destination_account=dest,
            )
        elif existing.userid != owner:
            raise ChrecvError('key_duplicate', 'CHIPS proxy belongs to another customer.')
        elif existing.status == KEY_PAUSED:
            self.set_key_status(key_id=existing.key_id, actor=actor, actor_type=actor_type, status=KEY_ACTIVE)
        fresh = self.store.get_inbound(row.inbound_id)
        if fresh is not None and fresh.status != IN_UNMATCHED:
            return fresh
        row.userid = owner
        row.destination_account = dest
        row.updated_at = self._now()
        self.store.update_inbound(row)
        return self._evaluate(row, rescreen=True)

    def override_ofac(self, *, inbound_id: str, actor: str, actor_type: str, note: str = '') -> ChrecvInbound:
        self._require_enabled()
        self._require_staff(actor_type)
        row = self._get(inbound_id=inbound_id)
        if row.status != IN_HELD or row.reason != 'ofac':
            raise ChrecvError('not_overridable', 'Only OFAC-held CHIPS credits can be overridden.')
        row.ofac_overridden = True
        row.ofac_hit = False
        row.note = normalize_note(note)
        row.updated_at = self._now()
        self.store.update_inbound(row)
        return self._evaluate(row, rescreen=False)

    def override_payee(self, *, inbound_id: str, actor: str, actor_type: str, note: str = '') -> ChrecvInbound:
        self._require_enabled()
        self._require_staff(actor_type)
        row = self._get(inbound_id=inbound_id)
        if row.status != IN_HELD or row.reason != 'payee':
            raise ChrecvError('not_overridable', 'Only Name-inquiry-held credits can be overridden.')
        row.payee_overridden = True
        row.note = normalize_note(note)
        row.updated_at = self._now()
        self.store.update_inbound(row)
        return self._evaluate(row, rescreen=False)

    def release(self, *, inbound_id: str, actor: str, actor_type: str) -> ChrecvInbound:
        self._require_enabled()
        self._require_staff(actor_type)
        row = self._get(inbound_id=inbound_id)
        if row.status != IN_PENDING:
            raise ChrecvError('not_releasable', 'Only dual-control CHIPS credits can be released.')
        if actor == row.actor:
            raise ChrecvError('same_approver', 'A different employee must release this credit.')
        row.releaser = actor
        row.updated_at = self._now()
        self.store.update_inbound(row)
        return self._evaluate(row, rescreen=False)

    def reject(self, *, inbound_id: str, actor: str, actor_type: str, note: str = '') -> ChrecvInbound:
        self._require_enabled()
        self._require_staff(actor_type)
        row = self._get(inbound_id=inbound_id)
        if row.status not in OPEN_IN:
            raise ChrecvError('not_rejectable', 'This CHIPS credit cannot be rejected.')
        row.status = IN_REJECTED
        row.reason = 'rejected'
        row.note = normalize_note(note)
        row.updated_at = self._now()
        self.store.update_inbound(row)
        return row

    def export(self, *, inbound_id: str, actor: str, actor_type: str) -> Dict[str, Any]:
        self._require_enabled()
        self._require_staff(actor_type)
        row = self._get(inbound_id=inbound_id)
        if not row.e2e:
            raise ChrecvError('not_exportable', 'CHIPS credit has no End-to-End ID to export.')
        _ = actor
        record = compose_ch1(
            e2e=row.e2e,
            rail=row.rail,
            proxy_type=row.proxy_type,
            proxy=row.proxy,
            bank=row.recv_bank,
            account_number=row.account_number,
            extra=row.payee_name,
            amount=parse_money(row.amount_instructed, allow_zero=True),
            purpose=row.purpose,
            status=row.status,
            currency=row.currency,
            mask=True,
        )
        return {'file': record, 'inbound': row.to_dict()}

    def return_inbound(
        self,
        *,
        inbound_id: str,
        actor: str,
        actor_type: str,
        reason: str = 'cust',
    ) -> ChrecvInbound:
        self._require_enabled()
        self._require_staff(actor_type)
        row = self._get(inbound_id=inbound_id)
        return self._return(row, actor=actor, actor_type=actor_type, reason=reason, honor_window=False)

    def request_return(
        self,
        *,
        inbound_id: str,
        actor: str,
        actor_type: str,
        reason: str = 'cust',
    ) -> ChrecvInbound:
        self._require_enabled()
        row = self._get(inbound_id=inbound_id)
        self._assert_visible(row, actor, actor_type)
        if actor_type not in EMPLOYEE_ROLES:
            if not self.policy.customer_return:
                raise ChrecvError('chrecv_forbidden', 'Customers cannot return CHIPS credits.')
            if actor != row.userid:
                raise ChrecvError('chrecv_forbidden', 'Cannot return another customer CHIPS credit.')
        return self._return(row, actor=actor, actor_type=actor_type, reason=reason, honor_window=True)

    def _customer_deadline(self, row: ChrecvInbound) -> float:
        posted = row.posted_at or row.created_at
        if row.rail in {'prf', 'net'}:
            day = self.calendar.local_dt(posted).date()
            return self.calendar.session_close_ts(self.calendar.next_business_day(day), rail=row.rail)
        return posted + self.policy.customer_return_seconds

    def _return(
        self,
        row: ChrecvInbound,
        *,
        actor: str,
        actor_type: str,
        reason: str,
        honor_window: bool,
    ) -> ChrecvInbound:
        now = self._now()
        _ = actor
        if row.status == IN_RETURNED or row.returned_at:
            raise ChrecvError('already_returned', 'CHIPS credit already returned.')
        if row.status in OPEN_IN:
            row.status = IN_RETURNED
            row.reason = reason or 'cust'
            row.returned_at = now
            row.updated_at = now
            self.store.update_inbound(row)
            return row
        if row.status != IN_POSTED:
            raise ChrecvError('not_returnable', 'This CHIPS credit cannot be returned.')
        if honor_window and actor_type not in EMPLOYEE_ROLES:
            if now > self._customer_deadline(row):
                raise ChrecvError('return_window_closed', 'Customer CHIPS return window has closed.')
        if actor_type in EMPLOYEE_ROLES:
            elapsed = now - (row.posted_at or row.created_at)
            if elapsed > self.policy.staff_complaint_days * 86400:
                raise ChrecvError('med_window_closed', 'Staff complaint window is 90 days.')
        if self.debit_fn is None:
            raise ChrecvError('return_failed', 'Debit function is not configured.')
        remark = '%s return %s' % (row.rail, row.e2e[-12:])
        result = self.debit_fn(row.destination_account, row.amount_usd, remark)
        classified = _classify_money_result(result)
        if classified == 'nsf':
            raise ChrecvError('nsf', 'Return debit failed for insufficient funds.', inbound=row)
        if classified != 'ok':
            raise ChrecvError('return_failed', 'Return debit failed.', inbound=row)
        row.status = IN_RETURNED
        row.reason = reason or 'cust'
        row.returned_at = now
        row.updated_at = now
        self.store.update_inbound(row)
        return row

    def run_due(self, userid: Optional[str] = None) -> List[ChrecvInbound]:
        now = self._now()
        changed = []
        rows = self.store.list_inbounds(userid) if userid else self.store.list_inbounds()
        for row in rows:
            if row.status == IN_UNMATCHED and row.expiry_at and now > row.expiry_at:
                row.status = IN_EXPIRED
                row.reason = 'expired'
                row.updated_at = now
                self.store.update_inbound(row)
                changed.append(row)
            elif row.status == IN_QUEUED:
                updated = self._evaluate(row, rescreen=False)
                if updated.status != IN_QUEUED:
                    changed.append(updated)
        return changed

    def snapshot(self, userid: str, actor: Optional[str] = None, actor_type: str = 'customer') -> Dict[str, Any]:
        _ = actor
        _ = actor_type
        now = self._now()
        if userid:
            self.run_due(userid)
        keys = self.store.list_keys(userid) if userid else []
        inbounds = self.store.list_inbounds(userid) if userid else []
        received = [row for row in inbounds if row.status == IN_POSTED]
        ytd = sum((parse_money(row.amount_usd, allow_zero=True) for row in received), Decimal('0.00'))
        return {
            'enabled': self.policy.enabled,
            'clock': self.calendar.snapshot(now, rail='inst'),
            'receiver': mask_bank(self.policy.receiver_bank),
            'keys': [row.to_dict() for row in keys[:40]],
            'inbounds': [row.to_dict() for row in inbounds[:40]],
            'ytd_received': money_str(ytd),
            'open_count': sum(1 for row in inbounds if row.status in OPEN_IN),
            'active_keys': sum(1 for row in keys if row.status == KEY_ACTIVE),
            'min_amount': money_str(self.policy.min_amount),
            'inst_cap': money_str(self.policy.inst_cap),
            'prf_cap': money_str(self.policy.prf_cap),
            'net_cap': money_str(self.policy.net_cap),
            'dual_control': money_str(self.policy.dual_control_threshold),
            'clearing': 'ch1',
            'currency': 'USD',
            'fx_usdusd': rate_str(self.policy.usdusd),
            'fx_gbpusd': rate_str(self.policy.gbpusd),
            'fx_jpyusd': rate_str(self.policy.jpyusd),
        }

    def unmatched_snapshot(self) -> Dict[str, Any]:
        rows = self.store.list_inbounds(status=IN_UNMATCHED)
        return {
            'enabled': self.policy.enabled,
            'unmatched': [row.to_dict() for row in rows[:40]],
            'count': len(rows),
        }


_SERVICE: Optional[ChrecvService] = None


def set_service(service: Optional[ChrecvService]) -> None:
    global _SERVICE
    _SERVICE = service


def get_service() -> Optional[ChrecvService]:
    return _SERVICE


def default_store() -> Any:
    kind = os.environ.get('CHRECV_STORE', 'sqlite').strip().lower()
    if kind in {'memory', 'mem'}:
        return MemoryChrecvStore()
    path = os.environ.get('CHRECV_DB', DEFAULT_STORE_PATH)
    return SqliteChrecvStore(path)


def build_service(
    *,
    clock: Optional[Callable[[], float]] = None,
    store: Any = None,
    debit_fn: Optional[Callable[..., Any]] = None,
    credit_fn: Optional[Callable[..., Any]] = None,
    accounts_fn: Optional[Callable[[str], Any]] = None,
    screen_fn: Optional[Callable[..., ScreenResult]] = None,
    calendar: Optional[ChClock] = None,
) -> ChrecvService:
    if store is None:
        store = default_store()
    return ChrecvService(
        ChrecvPolicy.from_env(),
        store,
        clock=clock,
        debit_fn=debit_fn,
        credit_fn=credit_fn,
        accounts_fn=accounts_fn,
        screen_fn=screen_fn,
        calendar=calendar,
    )


def _session_userid() -> Optional[str]:
    return session.get('userid')


def _require_session_user() -> Tuple[Optional[str], Optional[Tuple[Any, int]]]:
    userid = _session_userid()
    if not userid:
        return None, (jsonify({'message': 'Unauthorized access or session expired'}), 401)
    values = request.get_json(silent=True) or {}
    claimed = values.get('userid')
    if claimed is not None and str(claimed) != str(userid):
        return None, (jsonify({'message': 'User ID mismatch', 'error': 'userid_mismatch'}), 403)
    return str(userid), None


def _owner_from(actor: str, actor_type: str, values: Dict[str, Any]) -> str:
    if actor_type in EMPLOYEE_ROLES:
        return str(values.get('customer_id') or values.get('owner') or '').strip()
    return actor


def _error_status(code: str) -> int:
    return {
        'key_duplicate': 409,
        'key_limit': 409,
        'inbound_limit': 409,
        'already_cancelled': 409,
        'already_paused': 409,
        'already_active': 409,
        'already_returned': 409,
        'nsf': 409,
        'failed': 409,
        'return_failed': 409,
        'chrecv_forbidden': 403,
        'chrecv_disabled': 403,
        'credit_not_allowed': 403,
        'same_approver': 403,
        'not_assignable': 403,
        'not_overridable': 403,
        'not_releasable': 403,
        'not_rejectable': 403,
        'not_returnable': 403,
        'not_claimable': 403,
        'not_exportable': 403,
        'return_window_closed': 403,
        'med_window_closed': 403,
        'key_not_found': 404,
        'inbound_not_found': 404,
        'invalid_amount': 400,
        'invalid_account': 400,
        'invalid_nickname': 400,
        'invalid_name': 400,
        'invalid_bank': 400,
        'invalid_proxy': 400,
        'invalid_phone': 400,
        'invalid_payee_name': 400,
        'invalid_uid': 400,
        'invalid_aba': 400,
        'unknown_participant': 400,
        'invalid_clearing': 400,
        'prf_amount_exceeded': 400,
        'net_amount_exceeded': 400,
        'invalid_account_type': 400,
        'invalid_branch': 400,
        'invalid_email': 400,
        'amount_out_of_range': 400,
        'invalid_rail': 400,
        'invalid_purpose': 400,
        'invalid_status': 400,
        'invalid_reference': 400,
        'invalid_file': 400,
        'invalid_currency': 400,
        'invalid_fx': 400,
        'wrong_receiver': 400,
        'inst_amount_exceeded': 400,
        'prf_amount_exceeded': 400,
        'net_amount_exceeded': 400,
        'amount_out_of_range': 400,
        'missing_customer_id': 400,
        'missing_inbound': 400,
        'missing_key': 400,
        'missing_file': 400,
    }.get(code, 400)


def _error_body(exc: ChrecvError) -> Dict[str, Any]:
    body = {'message': exc.message, 'error': exc.code}
    if exc.extra.get('inbound') is not None:
        body['inbound'] = exc.extra['inbound'].to_dict()
    return body


def _handle_errors(fn):
    try:
        return fn()
    except AccountError:
        return jsonify({'message': 'Invalid account', 'error': 'invalid_account'}), 400
    except AmountError:
        return jsonify({'message': 'Invalid amount', 'error': 'invalid_amount'}), 400
    except ChrecvError as exc:
        return jsonify(_error_body(exc)), _error_status(exc.code)


def _snapshot_for(service: ChrecvService, userid: str, actor: str, actor_type: str) -> Dict[str, Any]:
    return service.snapshot(userid, actor=actor, actor_type=actor_type)


def handle_list(service: ChrecvService):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}
    actor_type = session.get('usertype') or 'customer'
    owner = userid
    if actor_type in EMPLOYEE_ROLES:
        owner = _owner_from(userid, actor_type, values)
        if not owner:
            return jsonify({'message': 'Customer id required', 'error': 'missing_customer_id'}), 400
    return jsonify({'ChPayIn': _snapshot_for(service, owner, userid, actor_type)}), 200


def handle_unmatched(service: ChrecvService):
    userid, error = _require_session_user()
    if error:
        return error
    actor_type = session.get('usertype') or 'customer'
    if actor_type not in EMPLOYEE_ROLES:
        return jsonify({'message': 'Staff only', 'error': 'chrecv_forbidden'}), 403
    snap = service.unmatched_snapshot()
    return jsonify({'UnmatchedChPayIns': snap, 'ChPayIn': snap}), 200


def handle_add_key(service: ChrecvService):
    userid, error = _require_session_user()
    if error:
        return error

    def _run():
        values = request.get_json(silent=True) or {}
        actor_type = session.get('usertype') or 'customer'
        owner = userid
        if actor_type in EMPLOYEE_ROLES:
            owner = _owner_from(userid, actor_type, values)
            if not owner:
                raise ChrecvError('missing_customer_id', 'Customer id is required.')
        row = service.add_key(
            owner_userid=owner,
            actor=userid,
            actor_type=actor_type,
            nickname=values.get('nickname') or '',
            proxy_type=values.get('proxy_type') or values.get('key_type') or values.get('kind'),
            proxy=values.get('proxy') or values.get('chip') or values.get('key') or values.get('phone') or values.get('email') or values.get('chip') or values.get('aba') or values.get('uid'),
            destination_account=values.get('destination_account') or values.get('account') or values.get('default_account'),
        )
        return jsonify({
            'message': 'CHIPS proxy enrolled',
            'key': row.to_dict(),
            'ChPayIn': _snapshot_for(service, row.userid, userid, actor_type),
        }), 201

    return _handle_errors(_run)


def _key_status_route(service: ChrecvService, status: str, message: str):
    userid, error = _require_session_user()
    if error:
        return error

    def _run():
        values = request.get_json(silent=True) or {}
        key_id = str(values.get('key_id') or '').strip()
        if not key_id:
            raise ChrecvError('missing_key', 'key_id is required.')
        actor_type = session.get('usertype') or 'customer'
        row = service.set_key_status(key_id=key_id, actor=userid, actor_type=actor_type, status=status)
        return jsonify({
            'message': message,
            'key': row.to_dict(),
            'ChPayIn': _snapshot_for(service, row.userid, userid, actor_type),
        }), 200

    return _handle_errors(_run)


def handle_preview(service: ChrecvService):
    userid, error = _require_session_user()
    if error:
        return error

    def _run():
        values = request.get_json(silent=True) or {}
        actor_type = session.get('usertype') or 'customer'
        preview = service.preview(
            inbound_id=str(values.get('inbound_id') or ''),
            e2e=str(values.get('end_to_end_id') or values.get('e2e') or ''),
            actor=userid,
            actor_type=actor_type,
        )
        owner = preview['inbound'].get('userid') or userid
        return jsonify({'preview': preview, 'ChPayIn': _snapshot_for(service, owner, userid, actor_type)}), 200

    return _handle_errors(_run)


def handle_ingest(service: ChrecvService):
    userid, error = _require_session_user()
    if error:
        return error

    def _run():
        values = request.get_json(silent=True) or {}
        actor_type = session.get('usertype') or 'customer'
        row, created = service.ingest(actor=userid, actor_type=actor_type, values=values)
        owner = row.userid or userid
        return jsonify({
            'message': 'CHIPS ingested' if created else 'CHIPS already ingested',
            'inbound': row.to_dict(),
            'ChPayIn': _snapshot_for(service, owner, userid, actor_type),
        }), (201 if created else 200)

    return _handle_errors(_run)


def handle_ingest_file(service: ChrecvService):
    userid, error = _require_session_user()
    if error:
        return error

    def _run():
        values = request.get_json(silent=True) or {}
        payload = values.get('file') or values.get('body') or values.get('payload')
        if not payload:
            raise ChrecvError('missing_file', 'CH1 file body is required.')
        actor_type = session.get('usertype') or 'customer'
        rows, created = service.ingest_file(
            actor=userid, actor_type=actor_type, payload=str(payload),
            sender_name=str(values.get('name') or values.get('sender_name') or ''),
            send_bank=str(values.get('send_bank') or values.get('sender_bank') or ''),
        )
        owner = rows[-1].userid if rows and rows[-1].userid else userid
        return jsonify({
            'message': 'CH1 file ingested',
            'created': created,
            'inbounds': [row.to_dict() for row in rows],
            'ChPayIn': _snapshot_for(service, owner, userid, actor_type),
        }), (201 if created else 200)

    return _handle_errors(_run)


def handle_assign(service: ChrecvService):
    userid, error = _require_session_user()
    if error:
        return error

    def _run():
        values = request.get_json(silent=True) or {}
        inbound_id = str(values.get('inbound_id') or '').strip()
        if not inbound_id:
            raise ChrecvError('missing_inbound', 'inbound_id is required.')
        actor_type = session.get('usertype') or 'customer'
        row = service.assign(
            inbound_id=inbound_id,
            actor=userid,
            actor_type=actor_type,
            customer_id=str(values.get('customer_id') or ''),
            account=values.get('account') or values.get('destination_account'),
            nickname=str(values.get('nickname') or ''),
        )
        return jsonify({
            'message': 'CHIPS assigned',
            'inbound': row.to_dict(),
            'ChPayIn': _snapshot_for(service, row.userid, userid, actor_type),
        }), 200

    return _handle_errors(_run)


def handle_claim(service: ChrecvService):
    userid, error = _require_session_user()
    if error:
        return error

    def _run():
        values = request.get_json(silent=True) or {}
        actor_type = session.get('usertype') or 'customer'
        row = service.claim(
            actor=userid,
            actor_type=actor_type,
            inbound_id=str(values.get('inbound_id') or ''),
            proxy_type=values.get('proxy_type') or values.get('key_type') or values.get('kind'),
            proxy=values.get('proxy') or values.get('chip') or values.get('key') or values.get('phone') or values.get('email') or values.get('chip') or values.get('aba') or values.get('uid'),
            destination_account=values.get('destination_account') or values.get('account'),
            nickname=str(values.get('nickname') or ''),
            owner_userid=str(values.get('customer_id') or ''),
        )
        return jsonify({
            'message': 'CHIPS claimed',
            'inbound': row.to_dict(),
            'ChPayIn': _snapshot_for(service, row.userid or userid, userid, actor_type),
        }), 200

    return _handle_errors(_run)


def _staff_inbound_route(service: ChrecvService, action: str):
    userid, error = _require_session_user()
    if error:
        return error

    def _run():
        values = request.get_json(silent=True) or {}
        inbound_id = str(values.get('inbound_id') or '').strip()
        if not inbound_id:
            raise ChrecvError('missing_inbound', 'inbound_id is required.')
        actor_type = session.get('usertype') or 'customer'
        if action == 'override':
            row = service.override_ofac(
                inbound_id=inbound_id, actor=userid, actor_type=actor_type, note=values.get('note') or '',
            )
            message = 'OFAC hold overridden'
        elif action == 'payee':
            row = service.override_payee(
                inbound_id=inbound_id, actor=userid, actor_type=actor_type, note=values.get('note') or '',
            )
            message = 'Name inquiry hold overridden'
        elif action == 'release':
            row = service.release(inbound_id=inbound_id, actor=userid, actor_type=actor_type)
            message = 'CHIPS released'
        elif action == 'reject':
            row = service.reject(
                inbound_id=inbound_id, actor=userid, actor_type=actor_type, note=values.get('note') or '',
            )
            message = 'CHIPS rejected'
        elif action == 'return':
            row = service.return_inbound(
                inbound_id=inbound_id, actor=userid, actor_type=actor_type,
                reason=str(values.get('reason') or 'cust'),
            )
            message = 'CHIPS returned'
        elif action == 'export':
            exported = service.export(inbound_id=inbound_id, actor=userid, actor_type=actor_type)
            owner = exported['inbound'].get('userid') or userid
            return jsonify({
                'message': 'CH1 exported',
                'file': exported['file'],
                'inbound': exported['inbound'],
                'ChPayIn': _snapshot_for(service, owner, userid, actor_type),
            }), 200
        else:
            raise ChrecvError('invalid_status', 'Unknown CHIPS action.')
        return jsonify({
            'message': message,
            'inbound': row.to_dict(),
            'ChPayIn': _snapshot_for(service, row.userid or userid, userid, actor_type),
        }), 200

    return _handle_errors(_run)


def handle_request_return(service: ChrecvService):
    userid, error = _require_session_user()
    if error:
        return error

    def _run():
        values = request.get_json(silent=True) or {}
        inbound_id = str(values.get('inbound_id') or '').strip()
        if not inbound_id:
            raise ChrecvError('missing_inbound', 'inbound_id is required.')
        actor_type = session.get('usertype') or 'customer'
        row = service.request_return(
            inbound_id=inbound_id, actor=userid, actor_type=actor_type,
            reason=str(values.get('reason') or 'cust'),
        )
        return jsonify({
            'message': 'CHIPS return requested',
            'inbound': row.to_dict(),
            'ChPayIn': _snapshot_for(service, row.userid or userid, userid, actor_type),
        }), 200

    return _handle_errors(_run)


def handle_run_due(service: ChrecvService):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}
    actor_type = session.get('usertype') or 'customer'
    owner = userid
    if actor_type in EMPLOYEE_ROLES:
        owner = str(values.get('customer_id') or userid).strip() or userid
    service.run_due(owner)
    return jsonify({'ChPayIn': _snapshot_for(service, owner, userid, actor_type)}), 200


def attach_chrecv_routes(app, service: ChrecvService) -> None:
    @app.route('/listChPayIns', methods=['POST', 'GET'])
    def list_chpay_ins_route():
        return handle_list(service)

    @app.route('/listChPayRecvKeys', methods=['POST', 'GET'])
    def list_chpay_recv_keys_route():
        return handle_list(service)

    @app.route('/listUnmatchedChPayIns', methods=['POST', 'GET'])
    def list_unmatched_chpay_ins_route():
        return handle_unmatched(service)

    @app.route('/addChPayRecvKey', methods=['POST', 'GET'])
    def add_chpay_recv_key_route():
        return handle_add_key(service)

    @app.route('/pauseChPayRecvKey', methods=['POST', 'GET'])
    def pause_chpay_recv_key_route():
        return _key_status_route(service, KEY_PAUSED, 'CHIPS proxy paused')

    @app.route('/resumeChPayRecvKey', methods=['POST', 'GET'])
    def resume_chpay_recv_key_route():
        return _key_status_route(service, KEY_ACTIVE, 'CHIPS proxy resumed')

    @app.route('/cancelChPayRecvKey', methods=['POST', 'GET'])
    def cancel_chpay_recv_key_route():
        return _key_status_route(service, KEY_CANCELLED, 'CHIPS proxy cancelled')

    @app.route('/previewChPayIn', methods=['POST', 'GET'])
    def preview_chpay_in_route():
        return handle_preview(service)

    @app.route('/ingestChPayIn', methods=['POST', 'GET'])
    def ingest_chpay_in_route():
        return handle_ingest(service)

    @app.route('/ingestChPayInFile', methods=['POST', 'GET'])
    def ingest_chpay_in_file_route():
        return handle_ingest_file(service)

    @app.route('/claimChPayIn', methods=['POST', 'GET'])
    def claim_chpay_in_route():
        return handle_claim(service)

    @app.route('/assignChPayIn', methods=['POST', 'GET'])
    def assign_chpay_in_route():
        return handle_assign(service)

    @app.route('/overrideChPayInOfac', methods=['POST', 'GET'])
    def override_payee_in_ofac_route():
        return _staff_inbound_route(service, 'override')

    @app.route('/overrideChPayInPayee', methods=['POST', 'GET'])
    def override_payee_in_chpay_route():
        return _staff_inbound_route(service, 'payee')

    @app.route('/releaseChPayIn', methods=['POST', 'GET'])
    def release_chpay_in_route():
        return _staff_inbound_route(service, 'release')

    @app.route('/rejectChPayIn', methods=['POST', 'GET'])
    def reject_chpay_in_route():
        return _staff_inbound_route(service, 'reject')

    @app.route('/returnChPayIn', methods=['POST', 'GET'])
    def return_chpay_in_route():
        return _staff_inbound_route(service, 'return')

    @app.route('/exportChPayIn', methods=['POST', 'GET'])
    def export_chpay_in_route():
        return _staff_inbound_route(service, 'export')

    @app.route('/requestChPayInReturn', methods=['POST', 'GET'])
    def request_chpay_in_return_route():
        return handle_request_return(service)

    @app.route('/runDueChPayIns', methods=['POST', 'GET'])
    def run_due_chpay_ins_route():
        return handle_run_due(service)
