"""Positive Pay Same-Day / Payee / Reverse origination with issued-item ids.

Customers send USD issued-check remittances to a 6-digit presenting FI +
10-digit DDA on-us, optional +1 US mobile, ABA routing proxy, or email over
Same-Day Positive Pay (24/7), Payee Positive Pay (09:00-16:00 ET Fed days),
or Reverse Positive Pay (07:00-18:00 ET). Independent of domestic Fedwire
(PR #73), ACH linking (PR #68), unmerged Positive Pay PR #119 (`pospay.py`),
lockbox PRs #236/#238 (`lxpay.py` / `lxrecv.py`), Check21, Zelle, CHIPS,
SWIFT, SEPA, and TCH RTP rails. Existing `/fundTransfer`,
`/withdrawAmount`, `/sendWire`, and `/depositCheck` stay unchanged.
`Customers.debit_request` / `credit_request` still write `debited` /
`direct deposited` unless a remark is supplied here.

Foundations (reusable beyond this screen):
- Presenting FI 6-digit id (`211370` Konoha source, `021000` Chase DDA)
- 10-digit DDA on-us (compose from account; reject `0000000000`)
- 1-10 digit check serial (optional; reject all-zero serials)
- ABA routing checksum + ABA-to-FI directory (`021000021` → `021000`)
- On-us gate: presenting FI cannot equal this bank (`on_us_not_allowed`)
- 15-digit issue-item sequence (cycle date tail + 9-digit seq)
- SHA-256 issued-item fingerprint (never in snapshots)
- Payee display name (NFC Latin, José García → J***a)
- +1 US NANP mobile (reject Canadian NPAs and trunk `0` landlines) and email
- Name inquiry (`match` / `close_match` / `no_match` / `unavailable`)
- PXS1 / PXP1 / PXR1 End-to-End ID (`PXS1`/`PXP1`/`PXR1` + YYYYMMDD + seq)
- PX1 pipe clearing (XML/DOCTYPE and non-pospay clearing rejected,
  including Check21 `C21I`/`C21N`/`C21L`, lockbox `LXR1`/`LXW1`/`LXI1`,
  BAI2/`LOCK`/`LBX1`/`PPAY1`, InstaPay `INST`, SEPA `SCTI`, SWIFT `SGPI`,
  CHIPS `CHP1`/`NET1`, Zelle `ZEL1`)
- PxClock in ET (UTC-5): Same-Day 24/7; Payee 09:00-16:00; Reverse 07:00-18:00;
  US Fed holidays + one weekday after a weekend cluster
  (New Year 2022-01-01 Sat → Payee value date 2022-01-04)
- USDUSD 1.000000 via 6-dp `parse_fx_rate` ($10,000 = $10,000.00;
  0.006700 must not go through 2-dp `parse_money`)
- Dual-control at USD 50,000; Same-Day cap 50k / Payee 1m / Reverse 100m

Reuses Fedwire OFAC screening, money parsing, fee helper, and account
directory from `utility.wire`. Stores are pluggable (memory for tests,
sqlite WAL for restart-safe default). Full DDA, FI+DDA fingerprint,
payee name, phone, email, ABA, issue sequence, issued-item fingerprint,
and E2E ID never appear unmasked in to_dict / snapshots. Module name
`pxpay` avoids colliding with unmerged `pospay.py` / `pxpay.py` /
`lxrecv.py` / `lockbox.py`.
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
    DEBIT_NSF,
    DEBIT_OK,
    DEFAULT_WATCHLIST,
    EMPLOYEE_ROLES,
    MONEY_QUANTUM,
    AccountError,
    AmountError,
    ScreenResult,
    account_types_from_customer_payload,
    compute_fee,
    last4,
    money_str,
    normalize_account,
    own_accounts_from_customer_payload,
    parse_money,
    screen_name,
)

BENE_ACTIVE = 'active'
BENE_PAUSED = 'paused'
BENE_ARCHIVED = 'archived'
BENE_STATUSES = frozenset({BENE_ACTIVE, BENE_PAUSED, BENE_ARCHIVED})
OPEN_BENE = frozenset({BENE_ACTIVE, BENE_PAUSED})
PN_HELD = 'held'
PN_QUEUED = 'queued'
PN_PENDING = 'pending_release'
PN_SENT = 'sent'
PN_COMPLETED = 'completed'
PN_REJECTED = 'rejected'
PN_CANCELLED = 'cancelled'
PN_RECALLED = 'recalled'
PN_NSF = 'nsf'
PN_FAILED = 'failed'
PN_STATUSES = frozenset({
    PN_HELD, PN_QUEUED, PN_PENDING, PN_SENT, PN_COMPLETED, PN_REJECTED,
    PN_CANCELLED, PN_RECALLED, PN_NSF, PN_FAILED,
})
OPEN_PN = frozenset({PN_HELD, PN_QUEUED, PN_PENDING, PN_SENT})
CANCELABLE = frozenset({PN_HELD, PN_QUEUED, PN_PENDING})
FEE_NONE = 'none'
FEE_COLLECTED = 'collected'
FEE_WAIVED = 'waived'
FEE_NSF = 'nsf'
PURPOSES = frozenset({'family', 'goods', 'payroll', 'tax', 'loan', 'rent', 'other'})
PURPOSE_ALIASES = {
    'personal': 'family', 'gift': 'family', 'support': 'family',
    'invoice': 'goods', 'purchase': 'goods', 'vendor': 'goods',
    'salary': 'payroll', 'wage': 'payroll',
    'vat': 'tax', 'taxes': 'tax', 'revenue': 'tax',
    'mortgage': 'loan', 'housing': 'rent',
}

RAILS = frozenset({'inst', 'std', 'fst'})
RAIL_ALIASES = {
    'inst': 'inst', 'instant': 'inst', 'send': 'inst', 'pospay': 'inst',
    'pxpay': 'inst', 'pxs1': 'inst', '24/7': 'inst', 'sameday': 'inst',
    'same_day': 'inst', 'issue': 'inst', 'issued': 'inst',
    'std': 'std', 'standard': 'std', 'batch': 'std', 'payee': 'std',
    'payee_pp': 'std', 'pxp1': 'std', 'name': 'std',
    'fst': 'fst', 'fast': 'fst', 'rtp': 'fst', 'rtgs': 'fst',
    'reverse': 'fst', 'pxr1': 'fst', 'rev': 'fst', 'large': 'fst',
}
ACCOUNT_TYPES = frozenset({'1', '2', '4'})
ACCOUNT_TYPE_ALIASES = {
    'ordinary': '1', 'demand': '1',
    'current': '2', 'checking': '2',
    'savings': '4',
}
PROXY_TYPES = frozenset({'issd', 'phone', 'aba', 'email'})
PROXY_ALIASES = {
    'account': 'issd', 'bank': 'issd', 'acct': 'issd', 'issd': 'issd',
    'issued': 'issd', 'micr': 'issd', 'dda': 'issd', 'check': 'issd',
    'serial': 'issd', 'pospay': 'issd', 'pxpay': 'issd',
    'mobile': 'phone', 'msisdn': 'phone', 'tel': 'phone', 'sms': 'phone',
    'mail': 'email', 'e_mail': 'email',
    'aba': 'aba', 'routing': 'aba', 'routing_number': 'aba',
    'fedwire': 'aba', 'rtn': 'aba', 'payor': 'aba',
}
PAYEE_MATCH = 'match'
PAYEE_CLOSE = 'close_match'
PAYEE_NONE = 'no_match'
PAYEE_UNAVAILABLE = 'unavailable'
PAYEE_OUTCOMES = frozenset({PAYEE_MATCH, PAYEE_CLOSE, PAYEE_NONE, PAYEE_UNAVAILABLE})
CLEARING_BY_RAIL = {'inst': 'PXS1', 'std': 'PXP1', 'fst': 'PXR1'}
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
    'SGPI', 'MT13', 'MCOV', 'SW1', 'GPI',
    'CHP1', 'NET1', 'PRF1', 'CHIPS',
    'ZEL1', 'ZSTD', 'ZFST', 'ZELLE',
    'BAI2', 'ICL1', 'OCL1', 'CHEK', 'CHECK', 'PPAY',
    'C21I', 'C21N', 'C21L', 'LOCK', 'LBX1', 'PPAY1',
    'LXR1', 'LXW1', 'LXI1', 'ISSUE', 'PPAY',
})
DEFAULT_BANKS = {
    '211370': 'KONOHA BANK',
    '021000': 'JPMORGAN CHASE',
    '026009': 'BANK OF AMERICA',
    '121000': 'WELLS FARGO',
    '111000': 'CITIBANK',
    '031000': 'HSBC BANK USA',
    '041000': 'GOLDMAN SACHS',
}
ABA_TO_PARTICIPANT = {
    '021000021': '021000',
    '021000089': '021000',
    '011000015': '026009',
    '026009593': '121000',
    '121000248': '111000',
    '021001033': '031000',
    '026002580': '041000',
}
POSPAY_PASS = frozenset({
    ('021000', '1234567890'),
    ('026009', '6543210987'),
    ('121000', '1112223334'),
})
DEFAULT_PAYEE_DIRECTORY = {
    'issd:0210001234567890': 'José García',
    'phone:+12125551212': 'José García',
    'aba:021000089': 'José García',
    'email:jose@example.com': 'José García',
    'issd:0260096543210987': 'Marie Dupont',
}
PX1_VERSION = '1'
PX1_FIELDS = 14
DEFAULT_STORE_PATH = 'SystemLogs/pxpay.sqlite'
DEFAULT_SOURCE_BANK = '211370'
DEFAULT_SOURCE_BRANCH = ''
STAFF_COMPLAINT_DAYS = 90
ET_OFFSET_MINUTES = -300
DEFAULT_USDUSD = Decimal('1.000000')
DEFAULT_CADUSD = Decimal('0.730000')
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
    'CHP1', 'NET1', 'PRF1', 'CHIPS',
    'ZEL1', 'ZSTD', 'ZFST', 'BAI2', 'ICL1', 'OCL1', 'CHEK',
    'C21I', 'C21N', 'C21L', 'LOCK', 'LBX1', 'PPAY1',
    'LXR1', 'LXW1', 'LXI1', 'ISSUE', 'PPAY',
)
E2E_PREFIX = {'inst': 'PXS1', 'std': 'PXP1', 'fst': 'PXR1'}
SUPPORTED_CCY = frozenset({'USD'})
CANADIAN_NPAS = frozenset({
    '204', '226', '236', '249', '250', '289', '306', '343', '365', '367', '368',
    '382', '403', '416', '418', '431', '437', '438', '450', '468', '474', '506',
    '514', '519', '548', '579', '581', '584', '587', '604', '613', '639', '647',
    '672', '705', '709', '742', '753', '778', '780', '782', '807', '819', '825',
    '867', '873', '879', '902', '905',
})


class PxPayError(ValueError):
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
        raise PxPayError('invalid_nickname', 'Nickname must be 2-40 characters.')
    return text


def normalize_legal_name(value: Any) -> str:
    text = ' '.join(str(value or '').strip().split())
    if not (2 <= len(text) <= 80):
        raise PxPayError('invalid_name', 'Legal name must be 2-80 characters.')
    return text.upper()


def normalize_purpose(value: Any, *, default: str = 'other') -> str:
    text = str(value or '').strip().lower()
    text = PURPOSE_ALIASES.get(text, text)
    if not text:
        return default
    if text not in PURPOSES:
        raise PxPayError('invalid_purpose', 'Unknown payment purpose.')
    return text


def normalize_rail(value: Any, *, default: str = 'inst') -> str:
    text = str(value or '').strip().lower().replace(' ', '_')
    text = RAIL_ALIASES.get(text, text)
    if not text:
        text = default
    if text not in RAILS:
        raise PxPayError('invalid_rail', 'Rail must be inst, std, or fst.')
    return text


def normalize_currency(value: Any, *, default: str = 'USD', rail: str = 'inst') -> str:
    _ = rail
    text = str(value or default or 'USD').strip().upper()
    aliases = {'EURO': 'EUR', '€': 'EUR', 'YEN': 'JPY', '£': 'GBP'}
    text = aliases.get(text, text)
    if text not in SUPPORTED_CCY:
        raise PxPayError('invalid_currency', 'Unsupported Positive Pay currency.')
    return text


def normalize_proxy_type(value: Any, *, default: str = '') -> str:
    text = str(value or '').strip().lower().replace('-', '_')
    text = PROXY_ALIASES.get(text, text)
    if not text:
        return default
    if text not in PROXY_TYPES:
        raise PxPayError('invalid_proxy', 'Proxy must be issd, phone, aba, or email.')
    return text


def normalize_account_type(value: Any, *, default: str = '1') -> str:
    text = str(value or '').strip().lower()
    text = ACCOUNT_TYPE_ALIASES.get(text, text)
    if not text:
        text = default
    if text not in ACCOUNT_TYPES:
        raise PxPayError('invalid_account_type', 'Account type must be 1, 2, or 4.')
    return text


def uid_compact(value: Any) -> str:
    return ''.join(ch for ch in str(value or '') if ch.isdigit())


def uid_ok(uid: str) -> bool:
    digits = uid_compact(uid)
    return len(digits) == 10 and digits != '0000000000'


def compose_uid(account: Any) -> str:
    """Fold a DDA into a 10-digit on-us token."""
    digits = uid_compact(account)
    if not digits:
        raise PxPayError('invalid_uid', 'Account or token is required.')
    if uid_ok(digits):
        return digits
    total = 0
    padded = digits.zfill(16)[-16:]
    for index, ch in enumerate(padded):
        total += int(ch) * (index + 3)
    tail = int(digits[-4:]) if len(digits) >= 4 else int(digits or '0')
    uid = (total * 97 + tail) % 10000000000
    if uid == 0:
        uid = 1
    return '%010d' % uid


def normalize_uid_account(value: Any, *, required: bool = True) -> str:
    digits = uid_compact(value)
    if not digits:
        if required:
            raise PxPayError('invalid_uid', 'DDA on-us is required.')
        return ''
    if len(digits) < 10:
        digits = digits.zfill(10)
    if not uid_ok(digits):
        raise PxPayError('invalid_uid', 'DDA on-us must be ten digits.')
    return digits


def uid_account_ok(account: str) -> bool:
    return uid_ok(account)


def normalize_bank_code(value: Any, *, required: bool = True) -> str:
    """Presenting FI: 6 digits, not 000000."""
    raw = str(value or '').strip()
    digits = ''.join(ch for ch in raw if ch.isdigit())
    if not digits:
        if required:
            raise PxPayError('invalid_bank', 'Presenting FI is required.')
        if raw:
            raise PxPayError('invalid_bank', 'Presenting FI must be six digits.')
        return ''
    if len(digits) < 6:
        digits = digits.zfill(6)
    if len(digits) != 6 or digits == '000000':
        raise PxPayError('invalid_bank', 'Presenting FI must be six digits.')
    return digits


def normalize_branch_code(value: Any, *, required: bool = False) -> str:
    """Optional check serial: empty or 1-10 digits, not all zeros."""
    digits = ''.join(ch for ch in str(value or '') if ch.isdigit())
    if not digits:
        if required:
            raise PxPayError('invalid_serial', 'Check serial is required.')
        return ''
    if len(digits) > 10:
        raise PxPayError('invalid_serial', 'Check serial must be 1-10 digits.')
    if set(digits) == {'0'}:
        raise PxPayError('invalid_serial', 'Check serial cannot be all zeros.')
    if len(digits) <= 3:
        return digits.zfill(3)
    return digits


def pospay_ok(bank: str, account: str, branch: str = '') -> bool:
    _ = branch
    try:
        pid = normalize_bank_code(bank, required=False)
        uid = normalize_uid_account(account, required=False)
    except PxPayError:
        return False
    if not pid or not uid:
        return False
    if (pid, uid) in POSPAY_PASS:
        return True
    return uid_ok(uid) and len(pid) == 6 and pid != '000000'


def bank_name(value: Any, *, directory: Optional[Dict[str, str]] = None) -> str:
    try:
        code = normalize_bank_code(value, required=False)
    except PxPayError:
        return ''
    table = directory or DEFAULT_BANKS
    return table.get(code, '')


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
            raise PxPayError('invalid_aba', 'ABA routing number is required.')
        return ''
    if len(digits) != 9:
        raise PxPayError('invalid_aba', 'ABA routing number failed checksum.')
    if not aba_digits_ok(digits):
        raise PxPayError('invalid_aba', 'ABA routing number failed checksum.')
    return digits


def participant_from_aba(value: Any, *, mapping: Optional[Dict[str, str]] = None) -> str:
    aba = normalize_aba_proxy(value, required=True)
    table = mapping if mapping is not None else ABA_TO_PARTICIPANT
    pid = table.get(aba) or aba[:6]
    if pid == DEFAULT_SOURCE_BANK:
        raise PxPayError('on_us_not_allowed', 'Presenting ABA is this bank.')
    return pid


def normalize_issd_proxy(value: Any) -> str:
    digits = uid_compact(value)
    if len(digits) == 16:
        normalize_bank_code(digits[:6], required=True)
        normalize_uid_account(digits[6:], required=True)
        return digits
    if len(digits) == 10:
        return normalize_uid_account(digits, required=True)
    raise PxPayError('invalid_proxy', 'issued proxy must be FI+on-us (16 digits) or 10-digit on-us.')


def _letter_chars(text: str) -> List[str]:
    return [ch for ch in text if ch.isalpha()]


def normalize_payee_name(value: Any, *, required: bool = True) -> str:
    text = unicodedata.normalize('NFC', str(value or ''))
    text = ' '.join(text.replace('\u00a0', ' ').split())
    if not text:
        if required:
            raise PxPayError('invalid_payee_name', 'Payee name is required.')
        return ''
    letters = _letter_chars(text)
    if required and len(letters) < 2:
        raise PxPayError('invalid_payee_name', 'Payee name must contain at least two letters.')
    if len(text) > 80:
        raise PxPayError('invalid_payee_name', 'Payee name must be 2-80 characters.')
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


def mask_account(value: Any) -> str:
    digits = uid_compact(value)
    if len(digits) == 9 and aba_check_ok(digits):
        return digits[:4] + '****' + digits[-1:]
    if len(digits) < 3:
        return '*' * len(digits)
    if len(digits) <= 6:
        return '***' + digits[-3:]
    return ('*' * (len(digits) - 4)) + digits[-4:]


def normalize_phone(value: Any, *, required: bool = False) -> str:
    digits = ''.join(ch for ch in str(value or '') if ch.isdigit())
    if not digits:
        if required:
            raise PxPayError('invalid_phone', 'Mobile number is required.')
        return ''
    if digits.startswith('0') or digits.startswith('44') or digits.startswith('49'):
        raise PxPayError('invalid_phone', 'US NANP mobile is required; Canadian NPAs are rejected.')
    if digits.startswith('1') and len(digits) == 11:
        national = digits[1:]
    elif len(digits) == 10:
        national = digits
    else:
        raise PxPayError('invalid_phone', 'US NANP mobile is required; Canadian NPAs are rejected.')
    npa, nxx = national[:3], national[3:6]
    if npa[:1] in {'0', '1'} or nxx[:1] in {'0', '1'}:
        raise PxPayError('invalid_phone', 'US NANP mobile is required; Canadian NPAs are rejected.')
    if npa in CANADIAN_NPAS:
        raise PxPayError('invalid_phone', 'US NANP mobile is required; Canadian NPAs are rejected.')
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
            raise PxPayError('invalid_email', 'Email is required.')
        return ''
    if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', text):
        raise PxPayError('invalid_email', 'Email is not valid.')
    return text


def mask_email(value: Any) -> str:
    text = str(value or '')
    if '@' not in text:
        return text
    local, _, domain = text.partition('@')
    head = local[:1] if local else '*'
    return '%s***@%s' % (head, domain)


def normalize_proxy(proxy_type: Any, value: Any, *, required: bool = False) -> Tuple[str, str]:
    kind = normalize_proxy_type(proxy_type, default='')
    if not kind:
        if required:
            raise PxPayError('invalid_proxy', 'Proxy type is required.')
        return '', ''
    if kind == 'phone':
        return kind, normalize_phone(value, required=True)
    if kind == 'email':
        return kind, normalize_email(value, required=True)
    if kind == 'aba':
        return kind, normalize_aba_proxy(value, required=True)
    if kind == 'issd':
        return kind, normalize_issd_proxy(value)
    return kind, normalize_uid_account(value, required=True)


def mask_proxy(proxy_type: str, value: str) -> str:
    if proxy_type == 'phone':
        return mask_phone(value)
    if proxy_type == 'email':
        return mask_email(value)
    if proxy_type == 'aba':
        return mask_account(value)
    if proxy_type == 'issd':
        return mask_account(value)
    return mask_account(value)


def proxy_key(kind: str, value: str) -> str:
    return '%s:%s' % (kind, value)


def fingerprint_for(userid: str, bank: str, branch: str, account: str, proxy: str) -> str:
    material = '|'.join((userid, bank, branch, account, proxy))
    return hashlib.sha256(material.encode('utf-8')).hexdigest()


def mask_e2e(value: Any) -> str:
    text = str(value or '')
    if len(text) < 8:
        return text
    return text[:4] + '****' + text[-4:]


def compose_e2e(rail: str, cycle_date: str, sequence: int) -> str:
    kind = normalize_rail(rail)
    if not re.match(r'^\d{8}$', cycle_date):
        raise PxPayError('invalid_e2e', 'Cycle date must be YYYYMMDD.')
    prefix = E2E_PREFIX[kind]
    if any(cycle_date.startswith(blocked) for blocked in BLOCKED_E2E_PREFIXES):
        raise PxPayError('invalid_e2e', 'Reserved end-to-end prefix.')
    return '%s%s%06d' % (prefix, cycle_date, int(sequence))


def compose_uetr() -> str:
    """Issued-item UETR is a UUID v4."""
    return str(uuid.uuid4())


def compose_issue(cycle_date: str, sequence: int) -> str:
    """15-digit issue-item sequence: YYMMDD + 9-digit seq."""
    if not re.match(r'^\d{8}$', cycle_date):
        raise PxPayError('invalid_issue', 'Cycle date must be YYYYMMDD.')
    seq = int(sequence) % 1000000000
    return '%s%09d' % (cycle_date[2:], seq)


def mask_issue(value: Any) -> str:
    digits = ''.join(ch for ch in str(value or '') if ch.isdigit())
    if len(digits) < 8:
        return digits
    return digits[:4] + '****' + digits[-4:]


def issue_fingerprint(bank: str, account: str, serial: str = '') -> str:
    """SHA-256 of issued-item material. Never stored as image bytes, never in snapshots."""
    material = '|'.join((bank or '', account or '', serial or ''))
    return hashlib.sha256(material.encode('utf-8')).hexdigest()


def compose_px1(
    *,
    rail: str,
    amount: str,
    bank_code: str,
    branch_code: str,
    account_last4: str,
    e2e_id: str,
    purpose: str,
    value_date: str,
    payee_mask: str,
    ofac_hit: bool,
    sequence: int,
    source_bank: str = DEFAULT_SOURCE_BANK,
    currency: str = 'USD',
) -> str:
    kind = normalize_rail(rail)
    clearing = CLEARING_BY_RAIL[kind]
    fields = [
        PX1_VERSION,
        clearing,
        currency,
        money_str(parse_money(amount, allow_zero=True)),
        bank_code,
        branch_code,
        account_last4,
        e2e_id,
        purpose,
        value_date,
        payee_mask or '****',
        'Y' if ofac_hit else 'N',
        str(int(sequence)),
        source_bank,
    ]
    return '|'.join(fields)


def parse_px1(payload: Any) -> Dict[str, str]:
    text = str(payload or '').strip()
    upper = text.upper()
    if (
        '<!DOCTYPE' in upper or '<?XML' in upper or '<POSPAY' in upper or '<CHIPS' in upper
        or '<ZELL' in upper or '<CHIP' in upper or '<SEPA' in upper or '<SCT' in upper or '<IETC' in upper
        or '<LYNX' in upper or '<INTERAC' in upper or '<INSTA' in upper or '<CNAPS' in upper
        or '<TARG' in upper or '<BAI2' in upper or '<BAI2' in upper or '<ICL' in upper
        or '<OCL' in upper or '<ZELLE' in upper or '<POSPAY' in upper or '<BAI2' in upper or '<ISSUE' in upper or '<CHECK' in upper
    ):
        raise PxPayError('invalid_px1', 'XML/DOCTYPE Positive Pay payloads are rejected.')
    parts = text.split('|')
    if len(parts) != PX1_FIELDS:
        raise PxPayError('invalid_px1', 'PX1 must have 14 pipe fields.')
    clearing = parts[1].strip().upper()
    if clearing in REJECTED_CLEARING:
        raise PxPayError('invalid_clearing', 'Clearing %s is not a Positive Pay rail.' % clearing)
    if clearing not in {'PXS1', 'PXP1', 'PXR1'}:
        raise PxPayError('invalid_clearing', 'Unknown Positive Pay clearing.')
    currency = parts[2].strip().upper()
    if currency not in SUPPORTED_CCY:
        raise PxPayError('invalid_currency', 'PX1 currency is not supported.')
    return {
        'version': parts[0],
        'clearing': clearing,
        'currency': currency,
        'amount': parts[3],
        'bank_code': parts[4],
        'branch_code': parts[5],
        'account_last4': parts[6],
        'e2e_id': parts[7],
        'purpose': parts[8],
        'value_date': parts[9],
        'payee_mask': parts[10],
        'ofac': parts[11],
        'sequence': parts[12],
        'source_bank': parts[13],
    }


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


@dataclass
class PxPayResolution:
    outcome: str
    registered_name: str
    presented_name: str
    proxy_type: str
    proxy_mask: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            'outcome': self.outcome,
            'registered_mask': mask_payee_name(self.registered_name),
            'presented_mask': mask_payee_name(self.presented_name),
            'proxy_type': self.proxy_type,
            'proxy_mask': self.proxy_mask,
        }


def resolve_payee(
    proxy_type: Any,
    proxy: Any,
    presented_name: Any = '',
    *,
    bank_code: Any = '',
    branch_code: Any = '',
    account_number: Any = '',
    directory: Optional[Dict[str, str]] = None,
) -> PxPayResolution:
    table = directory or DEFAULT_PAYEE_DIRECTORY
    kind = normalize_proxy_type(proxy_type, default='')
    value = ''
    if kind:
        kind, value = normalize_proxy(kind, proxy, required=True)
        key = proxy_key(kind, value)
        mask = mask_proxy(kind, value)
    else:
        bank = normalize_bank_code(bank_code, required=False)
        branch = normalize_branch_code(branch_code, required=False)
        account = normalize_uid_account(account_number, required=False)
        if not account:
            return PxPayResolution(PAYEE_UNAVAILABLE, '', str(presented_name or ''), '', '')
        key = proxy_key('issd', (bank or '') + account)
        mask = format_uid(bank, account, branch)
        kind = 'issd'
        value = (bank or '') + account
    registered = table.get(key, '')
    presented = str(presented_name or '')
    if not registered:
        return PxPayResolution(PAYEE_UNAVAILABLE, '', presented, kind, mask)
    outcome = payee_name_outcome(registered, presented)
    return PxPayResolution(outcome, registered, presented, kind, mask)


FX_QUANTUM = Decimal('0.000001')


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
    text = format(quantized.normalize(), 'f')
    if '.' not in text:
        text += '.0'
    return text


def convert_instructed_to_usd(amount: Decimal, rate: Decimal) -> Decimal:
    usd = (amount * rate).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_EVEN)
    return usd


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


def pospay_holidays(year: int) -> set:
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


class PxClock:
    def __init__(
        self,
        *,
        std_open_hour: int = 9,
        std_open_minute: int = 0,
        std_cutoff_hour: int = 16,
        std_cutoff_minute: int = 0,
        fst_open_hour: int = 7,
        fst_open_minute: int = 0,
        fst_cutoff_hour: int = 18,
        fst_cutoff_minute: int = 0,
        tz_offset_minutes: int = ET_OFFSET_MINUTES,
        extra_holidays: Sequence[str] = (),
    ) -> None:
        self.std_open_hour = std_open_hour
        self.std_open_minute = std_open_minute
        self.std_cutoff_hour = std_cutoff_hour
        self.std_cutoff_minute = std_cutoff_minute
        self.fst_open_hour = fst_open_hour
        self.fst_open_minute = fst_open_minute
        self.fst_cutoff_hour = fst_cutoff_hour
        self.fst_cutoff_minute = fst_cutoff_minute
        self.tz_offset_minutes = tz_offset_minutes
        self.extra_holidays = tuple(extra_holidays)

    def local_dt(self, ts: float) -> datetime:
        tz = timezone(timedelta(minutes=self.tz_offset_minutes))
        return datetime.fromtimestamp(ts, tz=tz)

    def is_weekend(self, day: date) -> bool:
        return day.weekday() >= 5

    def is_holiday(self, day: date) -> bool:
        if day in pospay_holidays(day.year):
            return True
        iso = day.isoformat()
        return iso in self.extra_holidays

    def is_business_day(self, day: date) -> bool:
        return not self.is_weekend(day) and not self.is_holiday(day)

    def next_business_day(self, day: date) -> date:
        cursor = day
        for _ in range(21):
            cursor += timedelta(days=1)
            if self.is_business_day(cursor):
                return cursor
        return day + timedelta(days=1)

    def _window(self, rail: str) -> Tuple[int, int, int, int]:
        if rail == 'fst':
            return (
                self.fst_open_hour, self.fst_open_minute,
                self.fst_cutoff_hour, self.fst_cutoff_minute,
            )
        return (
            self.std_open_hour, self.std_open_minute,
            self.std_cutoff_hour, self.std_cutoff_minute,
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

    def snapshot(self, ts: float, *, rail: str = 'inst') -> Dict[str, Any]:
        kind = normalize_rail(rail)
        local = self.local_dt(ts)
        after = self.is_after_cutoff(ts, rail=kind)
        value = self.value_date(ts, rail=kind)
        if kind == 'fst':
            cutoff = '%02d:%02d' % (self.fst_cutoff_hour, self.fst_cutoff_minute)
        elif kind == 'std':
            cutoff = '%02d:%02d' % (self.std_cutoff_hour, self.std_cutoff_minute)
        else:
            cutoff = '24/7'
        return {
            'rail': kind,
            'local': local.strftime('%Y-%m-%d %H:%M'),
            'value_date': value.isoformat(),
            'after_cutoff': after,
            'cutoff': cutoff,
            'business_day': self.is_business_day(local.date()),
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
    raw = os.environ.get(name, default)
    try:
        return parse_money(raw, allow_zero=True)
    except AmountError:
        return parse_money(default, allow_zero=True)


def _env_rate(name: str, default: str) -> Decimal:
    raw = os.environ.get(name, default)
    try:
        return parse_fx_rate(raw)
    except AmountError:
        return parse_fx_rate(default)


def _env_list(name: str) -> Tuple[str, ...]:
    raw = os.environ.get(name, '')
    return tuple(item.strip() for item in raw.split(',') if item.strip())


def _classify_money_result(result: Any) -> str:
    if result in (None, True, 1):
        return 'ok'
    if isinstance(result, str):
        low = result.lower()
        if any(token in low for token in DEBIT_NSF):
            return 'nsf'
        if low in DEBIT_OK:
            return 'ok'
        return 'failed'
    return 'failed'


@dataclass
class PxPayPolicy:
    enabled: bool = True
    customer_manage: bool = True
    customer_send: bool = True
    allow_credit: bool = False
    require_payee_match: bool = True
    max_beneficiaries: int = 12
    max_payments: int = 120
    min_amount: Decimal = Decimal('1.00')
    inst_cap: Decimal = Decimal('50000.00')
    std_cap: Decimal = Decimal('1000000.00')
    fst_cap: Decimal = Decimal('100000000.00')
    outbound_fee: Decimal = Decimal('0.00')
    fst_fee: Decimal = Decimal('25.00')
    dual_control_threshold: Decimal = Decimal('50000.00')
    usdusd: Decimal = DEFAULT_USDUSD
    cadusd: Decimal = DEFAULT_CADUSD
    jpyusd: Decimal = DEFAULT_JPYUSD
    std_open_hour: int = 9
    std_open_minute: int = 0
    std_cutoff_hour: int = 16
    std_cutoff_minute: int = 0
    fst_cutoff_hour: int = 18
    fst_cutoff_minute: int = 0
    tz_offset_minutes: int = ET_OFFSET_MINUTES
    source_bank: str = DEFAULT_SOURCE_BANK
    source_branch: str = DEFAULT_SOURCE_BRANCH
    watchlist: Tuple[str, ...] = DEFAULT_WATCHLIST
    extra_holidays: Tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> 'PxPayPolicy':
        extra = _env_list('PXPAY_OFAC_LIST')
        watch = tuple(dict.fromkeys(DEFAULT_WATCHLIST + extra))
        return cls(
            enabled=_env_bool('PXPAY_ENABLED', True),
            customer_manage=_env_bool('PXPAY_CUSTOMER_MANAGE', True),
            customer_send=_env_bool('PXPAY_CUSTOMER_SEND', True),
            allow_credit=_env_bool('PXPAY_ALLOW_CREDIT', False),
            require_payee_match=_env_bool('PXPAY_REQUIRE_NAME', _env_bool('PXPAY_REQUIRE_NAME', True)),
            max_beneficiaries=max(1, _env_int('PXPAY_MAX_BENEFICIARIES', 12)),
            max_payments=max(1, _env_int('PXPAY_MAX_PAYMENTS', 120)),
            min_amount=_env_money('PXPAY_MIN_AMOUNT', '1.00'),
            inst_cap=_env_money('PXPAY_INST_CAP', '50000.00'),
            std_cap=_env_money('PXPAY_STD_CAP', '1000000.00'),
            fst_cap=_env_money('PXPAY_FST_CAP', '100000000.00'),
            outbound_fee=_env_money('PXPAY_FEE', '0.00'),
            fst_fee=_env_money('PXPAY_FST_FEE', '25.00'),
            dual_control_threshold=_env_money('PXPAY_DUAL_CONTROL', '50000.00'),
            usdusd=_env_rate('PXPAY_FX_USDUSD', '1.000000'),
            cadusd=_env_rate('PXPAY_FX_CADUSD', '0.730000'),
            jpyusd=_env_rate('PXPAY_FX_JPYUSD', '0.006700'),
            std_open_hour=max(0, min(23, _env_int('PXPAY_STD_OPEN_HOUR', 9))),
            std_open_minute=max(0, min(59, _env_int('PXPAY_STD_OPEN_MINUTE', 0))),
            std_cutoff_hour=max(0, min(23, _env_int('PXPAY_STD_CUTOFF_HOUR', 16))),
            std_cutoff_minute=max(0, min(59, _env_int('PXPAY_STD_CUTOFF_MINUTE', 0))),
            fst_cutoff_hour=max(0, min(23, _env_int('PXPAY_FST_CUTOFF_HOUR', 18))),
            fst_cutoff_minute=max(0, min(59, _env_int('PXPAY_FST_CUTOFF_MINUTE', 0))),
            tz_offset_minutes=_env_int('PXPAY_TZ_OFFSET', ET_OFFSET_MINUTES),
            source_bank=normalize_bank_code(os.environ.get('PXPAY_SOURCE_BANK', DEFAULT_SOURCE_BANK), required=False) or DEFAULT_SOURCE_BANK,
            source_branch=normalize_branch_code(os.environ.get('PXPAY_SOURCE_BRANCH', DEFAULT_SOURCE_BRANCH), required=False) or DEFAULT_SOURCE_BRANCH,
            watchlist=watch,
            extra_holidays=_env_list('PXPAY_HOLIDAYS'),
        )

    def cap_for(self, rail: str) -> Decimal:
        if rail == 'fst':
            return self.fst_cap
        if rail == 'std':
            return self.std_cap
        return self.inst_cap

    def fee_for(self, rail: str) -> Decimal:
        if rail == 'fst':
            return self.fst_fee
        return self.outbound_fee

    def rate_for(self, currency: str) -> Decimal:
        ccy = str(currency or 'USD').upper()
        if ccy == 'JPY':
            return self.jpyusd
        if ccy == 'CAD':
            return self.cadusd
        return self.usdusd


@dataclass
class PxPayBeneficiary:
    beneficiary_id: str
    userid: str
    nickname: str
    legal_name: str
    payee_name: str
    proxy_type: str
    proxy: str
    bank_code: str
    branch_code: str
    account_number: str
    account_type: str
    default_account: str
    status: str
    actor: str
    created_at: float
    updated_at: float
    fingerprint: str = ''

    def to_dict(self) -> Dict[str, Any]:
        return {
            'beneficiary_id': self.beneficiary_id,
            'userid': self.userid,
            'nickname': self.nickname,
            'legal_name': self.legal_name,
            'payee_mask': mask_payee_name(self.payee_name),
            'proxy_type': self.proxy_type,
            'proxy_mask': mask_proxy(self.proxy_type, self.proxy) if self.proxy_type else '',
            'bank_code': self.bank_code,
            'bank_name': bank_name(self.bank_code),
            'branch_code': self.branch_code,
            'account_last4': (uid_compact(self.account_number)[-4:] if self.account_number else ''),
            'account_type': self.account_type,
            'default_account': self.default_account,
            'status': self.status,
            'actor': self.actor,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
            'active': self.status == BENE_ACTIVE,
            'paused': self.status == BENE_PAUSED,
            'archived': self.status == BENE_ARCHIVED,
        }


@dataclass
class PxPayPayment:
    payment_id: str
    trace_id: str
    beneficiary_id: str
    userid: str
    internal_account: str
    rail: str
    currency: str
    instructed_amount: str
    usd_amount: str
    fx_rate: str
    fee: str
    fee_status: str
    nickname: str
    legal_name: str
    payee_mask: str
    proxy_type: str
    proxy_mask: str
    bank_code: str
    branch_code: str
    account_last4: str
    purpose: str
    memo: str
    status: str
    e2e_id: str
    value_date: str
    payee_outcome: str
    actor: str
    releaser: str
    ofac_hit: int
    ofac_match: str
    created_at: float
    updated_at: float
    sent_at: float = 0.0
    completed_at: float = 0.0
    recalled_at: float = 0.0
    note: str = ''
    reason: str = ''

    def to_dict(self) -> Dict[str, Any]:
        return {
            'payment_id': self.payment_id,
            'trace_id': self.trace_id,
            'beneficiary_id': self.beneficiary_id,
            'userid': self.userid,
            'internal_account': self.internal_account,
            'rail': self.rail,
            'currency': self.currency,
            'amount': self.instructed_amount,
            'instructed_amount': self.instructed_amount,
            'usd_amount': self.usd_amount,
            'fx_rate': self.fx_rate,
            'fee': self.fee,
            'fee_status': self.fee_status,
            'nickname': self.nickname,
            'legal_name': self.legal_name,
            'payee_mask': self.payee_mask,
            'proxy_type': self.proxy_type,
            'proxy_mask': self.proxy_mask,
            'bank_code': self.bank_code,
            'branch_code': self.branch_code,
            'account_last4': self.account_last4,
            'purpose': self.purpose,
            'memo': self.memo,
            'status': self.status,
            'e2e_id': mask_e2e(self.e2e_id),
            'value_date': self.value_date,
            'payee_outcome': self.payee_outcome,
            'actor': self.actor,
            'releaser': self.releaser,
            'ofac_hit': bool(self.ofac_hit),
            'ofac_match': self.ofac_match,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
            'sent_at': self.sent_at,
            'completed_at': self.completed_at,
            'recalled_at': self.recalled_at,
            'note': self.note,
            'reason': self.reason,
            'held': self.status == PN_HELD,
            'queued': self.status == PN_QUEUED,
            'pending_release': self.status == PN_PENDING,
            'sent': self.status == PN_SENT,
            'completed': self.status == PN_COMPLETED,
            'cancelable': self.status in CANCELABLE,
            'instant': self.rail == 'inst',
        }


def _clone_bene(row: PxPayBeneficiary) -> PxPayBeneficiary:
    return PxPayBeneficiary(**{k: getattr(row, k) for k in row.__dataclass_fields__})


def _clone_pay(row: PxPayPayment) -> PxPayPayment:
    return PxPayPayment(**{k: getattr(row, k) for k in row.__dataclass_fields__})


def _bene_from_row(row: Any) -> PxPayBeneficiary:
    keys = row.keys() if hasattr(row, 'keys') else []
    return PxPayBeneficiary(
        beneficiary_id=row['beneficiary_id'],
        userid=row['userid'],
        nickname=row['nickname'],
        legal_name=row['legal_name'],
        payee_name=row['payee_name'] if 'payee_name' in keys else '',
        proxy_type=row['proxy_type'] or '',
        proxy=row['proxy'] or '',
        bank_code=row['bank_code'] or '',
        branch_code=row['branch_code'] or '',
        account_number=row['account_number'] or '',
        account_type=row['account_type'] if 'account_type' in keys else '1',
        default_account=row['default_account'],
        status=row['status'],
        actor=row['actor'],
        created_at=float(row['created_at']),
        updated_at=float(row['updated_at']),
        fingerprint=row['fingerprint'] or '',
    )


def _pay_from_row(row: Any) -> PxPayPayment:
    keys = row.keys() if hasattr(row, 'keys') else []
    return PxPayPayment(
        payment_id=row['payment_id'],
        trace_id=row['trace_id'],
        beneficiary_id=row['beneficiary_id'],
        userid=row['userid'],
        internal_account=row['internal_account'],
        rail=row['rail'],
        currency=row['currency'] if 'currency' in keys else 'USD',
        instructed_amount=row['instructed_amount'],
        usd_amount=row['usd_amount'],
        fx_rate=row['fx_rate'],
        fee=row['fee'],
        fee_status=row['fee_status'],
        nickname=row['nickname'],
        legal_name=row['legal_name'],
        payee_mask=row['payee_mask'] or '',
        proxy_type=row['proxy_type'] or '',
        proxy_mask=row['proxy_mask'] or '',
        bank_code=row['bank_code'] or '',
        branch_code=row['branch_code'] if 'branch_code' in keys else '',
        account_last4=row['account_last4'] or '',
        purpose=row['purpose'],
        memo=row['memo'] or '',
        status=row['status'],
        e2e_id=row['e2e_id'] or '',
        value_date=row['value_date'],
        payee_outcome=row['payee_outcome'] or '',
        actor=row['actor'],
        releaser=row['releaser'] or '',
        ofac_hit=int(row['ofac_hit'] or 0),
        ofac_match=row['ofac_match'] or '',
        created_at=float(row['created_at']),
        updated_at=float(row['updated_at']),
        sent_at=float(row['sent_at'] or 0),
        completed_at=float(row['completed_at'] or 0),
        recalled_at=float(row['recalled_at'] or 0),
        note=row['note'] or '',
        reason=row['reason'] or '',
    )


class MemoryPxPayStore:
    def __init__(self) -> None:
        self._benes: Dict[str, PxPayBeneficiary] = {}
        self._pays: Dict[str, PxPayPayment] = {}
        self._by_trace: Dict[str, str] = {}
        self._lock = threading.Lock()

    def put_beneficiary(self, row: PxPayBeneficiary) -> None:
        with self._lock:
            self._benes[row.beneficiary_id] = _clone_bene(row)

    def get_beneficiary(self, beneficiary_id: str) -> Optional[PxPayBeneficiary]:
        with self._lock:
            row = self._benes.get(beneficiary_id)
            return _clone_bene(row) if row else None

    def update_beneficiary(self, row: PxPayBeneficiary) -> None:
        self.put_beneficiary(row)

    def list_beneficiaries(self, userid: Optional[str] = None, *, include_archived: bool = True) -> List[PxPayBeneficiary]:
        with self._lock:
            rows = list(self._benes.values())
        if userid is not None:
            rows = [row for row in rows if row.userid == userid]
        if not include_archived:
            rows = [row for row in rows if row.status != BENE_ARCHIVED]
        rows.sort(key=lambda item: item.created_at, reverse=True)
        return [_clone_bene(row) for row in rows]

    def find_beneficiary_by_nickname(self, userid: str, nickname: str) -> Optional[PxPayBeneficiary]:
        wanted = nickname.strip().lower()
        for row in self.list_beneficiaries(userid, include_archived=False):
            if row.status in OPEN_BENE and row.nickname.lower() == wanted:
                return row
        return None

    def find_beneficiary_by_fingerprint(self, userid: str, fingerprint: str) -> Optional[PxPayBeneficiary]:
        for row in self.list_beneficiaries(userid, include_archived=False):
            if row.status in OPEN_BENE and row.fingerprint == fingerprint:
                return row
        return None

    def put_payment(self, row: PxPayPayment) -> PxPayPayment:
        with self._lock:
            existing_id = self._by_trace.get(row.trace_id)
            if existing_id is not None:
                return _clone_pay(self._pays[existing_id])
            self._pays[row.payment_id] = _clone_pay(row)
            self._by_trace[row.trace_id] = row.payment_id
            return _clone_pay(row)

    def update_payment(self, row: PxPayPayment) -> None:
        with self._lock:
            self._pays[row.payment_id] = _clone_pay(row)
            self._by_trace[row.trace_id] = row.payment_id

    def get_payment(self, payment_id: str) -> Optional[PxPayPayment]:
        with self._lock:
            row = self._pays.get(payment_id)
            return _clone_pay(row) if row else None

    def get_payment_by_trace(self, trace_id: str) -> Optional[PxPayPayment]:
        with self._lock:
            payment_id = self._by_trace.get(trace_id)
            row = self._pays.get(payment_id) if payment_id else None
            return _clone_pay(row) if row else None

    def list_payments(self, userid: Optional[str] = None, beneficiary_id: Optional[str] = None) -> List[PxPayPayment]:
        with self._lock:
            rows = list(self._pays.values())
        if userid is not None:
            rows = [row for row in rows if row.userid == userid]
        if beneficiary_id is not None:
            rows = [row for row in rows if row.beneficiary_id == beneficiary_id]
        rows.sort(key=lambda item: item.created_at, reverse=True)
        return [_clone_pay(row) for row in rows]

    def next_e2e_sequence(self, cycle_date: str, rail: str) -> int:
        prefix = E2E_PREFIX[normalize_rail(rail)] + cycle_date
        with self._lock:
            n = sum(1 for row in self._pays.values() if (row.e2e_id or '').startswith(prefix))
        return n + 1


class SqlitePxPayStore:
    def __init__(self, path: str) -> None:
        self.path = path
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA foreign_keys=ON')
        return conn

    def _init(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS beneficiaries (
                    beneficiary_id TEXT PRIMARY KEY,
                    userid TEXT NOT NULL,
                    nickname TEXT NOT NULL,
                    legal_name TEXT NOT NULL,
                    payee_name TEXT NOT NULL DEFAULT '',
                    proxy_type TEXT NOT NULL DEFAULT '',
                    proxy TEXT NOT NULL DEFAULT '',
                    bank_code TEXT NOT NULL DEFAULT '',
                    branch_code TEXT NOT NULL DEFAULT '',
                    account_number TEXT NOT NULL DEFAULT '',
                    account_type TEXT NOT NULL DEFAULT '1',
                    default_account TEXT NOT NULL,
                    status TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    fingerprint TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS payments (
                    payment_id TEXT PRIMARY KEY,
                    trace_id TEXT NOT NULL UNIQUE,
                    beneficiary_id TEXT NOT NULL,
                    userid TEXT NOT NULL,
                    internal_account TEXT NOT NULL,
                    rail TEXT NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    instructed_amount TEXT NOT NULL,
                    usd_amount TEXT NOT NULL,
                    fx_rate TEXT NOT NULL,
                    fee TEXT NOT NULL,
                    fee_status TEXT NOT NULL,
                    nickname TEXT NOT NULL,
                    legal_name TEXT NOT NULL,
                    payee_mask TEXT NOT NULL DEFAULT '',
                    proxy_type TEXT NOT NULL DEFAULT '',
                    proxy_mask TEXT NOT NULL DEFAULT '',
                    bank_code TEXT NOT NULL DEFAULT '',
                    branch_code TEXT NOT NULL DEFAULT '',
                    account_last4 TEXT NOT NULL DEFAULT '',
                    purpose TEXT NOT NULL,
                    memo TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    e2e_id TEXT NOT NULL DEFAULT '',
                    value_date TEXT NOT NULL,
                    payee_outcome TEXT NOT NULL DEFAULT '',
                    actor TEXT NOT NULL,
                    releaser TEXT NOT NULL DEFAULT '',
                    ofac_hit INTEGER NOT NULL DEFAULT 0,
                    ofac_match TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    sent_at REAL NOT NULL DEFAULT 0,
                    completed_at REAL NOT NULL DEFAULT 0,
                    recalled_at REAL NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.commit()

    def put_beneficiary(self, row: PxPayBeneficiary) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO beneficiaries (
                    beneficiary_id, userid, nickname, legal_name, payee_name, proxy_type, proxy,
                    bank_code, branch_code, account_number, account_type, default_account, status, actor,
                    created_at, updated_at, fingerprint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row.beneficiary_id, row.userid, row.nickname, row.legal_name, row.payee_name,
                    row.proxy_type, row.proxy, row.bank_code, row.branch_code, row.account_number,
                    row.account_type, row.default_account, row.status, row.actor, row.created_at,
                    row.updated_at, row.fingerprint,
                ),
            )
            conn.commit()

    def get_beneficiary(self, beneficiary_id: str) -> Optional[PxPayBeneficiary]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                'SELECT * FROM beneficiaries WHERE beneficiary_id = ?', (beneficiary_id,),
            ).fetchone()
        return _bene_from_row(row) if row else None

    def update_beneficiary(self, row: PxPayBeneficiary) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE beneficiaries SET nickname=?, legal_name=?, payee_name=?, proxy_type=?, proxy=?,
                    bank_code=?, branch_code=?, account_number=?, account_type=?, default_account=?, status=?,
                    actor=?, updated_at=?, fingerprint=?
                WHERE beneficiary_id=?
                """,
                (
                    row.nickname, row.legal_name, row.payee_name, row.proxy_type, row.proxy,
                    row.bank_code, row.branch_code, row.account_number, row.account_type, row.default_account, row.status,
                    row.actor, row.updated_at, row.fingerprint, row.beneficiary_id,
                ),
            )
            conn.commit()

    def list_beneficiaries(self, userid: Optional[str] = None, *, include_archived: bool = True) -> List[PxPayBeneficiary]:
        sql = 'SELECT * FROM beneficiaries'
        params: List[Any] = []
        clauses = []
        if userid is not None:
            clauses.append('userid = ?')
            params.append(userid)
        if not include_archived:
            clauses.append("status != 'archived'")
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY created_at DESC'
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_bene_from_row(row) for row in rows]

    def find_beneficiary_by_nickname(self, userid: str, nickname: str) -> Optional[PxPayBeneficiary]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM beneficiaries
                WHERE userid = ? AND lower(nickname) = lower(?)
                  AND status IN ('active', 'paused')
                """,
                (userid, nickname),
            ).fetchone()
        return _bene_from_row(row) if row else None

    def find_beneficiary_by_fingerprint(self, userid: str, fingerprint: str) -> Optional[PxPayBeneficiary]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM beneficiaries
                WHERE userid = ? AND fingerprint = ?
                  AND status IN ('active', 'paused')
                """,
                (userid, fingerprint),
            ).fetchone()
        return _bene_from_row(row) if row else None

    def put_payment(self, row: PxPayPayment) -> PxPayPayment:
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                'SELECT * FROM payments WHERE trace_id = ?', (row.trace_id,)
            ).fetchone()
            if existing is not None:
                return _pay_from_row(existing)
            conn.execute(
                """
                INSERT INTO payments (
                    payment_id, trace_id, beneficiary_id, userid, internal_account, rail,
                    currency, instructed_amount, usd_amount, fx_rate, fee, fee_status, nickname, legal_name,
                    payee_mask, proxy_type, proxy_mask, bank_code, branch_code, account_last4, purpose, memo, status,
                    e2e_id, value_date, payee_outcome, actor, releaser, ofac_hit, ofac_match,
                    created_at, updated_at, sent_at, completed_at, recalled_at, note, reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row.payment_id, row.trace_id, row.beneficiary_id, row.userid,
                    row.internal_account, row.rail, row.currency, row.instructed_amount, row.usd_amount,
                    row.fx_rate, row.fee, row.fee_status, row.nickname, row.legal_name,
                    row.payee_mask, row.proxy_type, row.proxy_mask, row.bank_code, row.branch_code, row.account_last4,
                    row.purpose, row.memo, row.status, row.e2e_id, row.value_date,
                    row.payee_outcome, row.actor, row.releaser, row.ofac_hit, row.ofac_match,
                    row.created_at, row.updated_at, row.sent_at, row.completed_at,
                    row.recalled_at, row.note, row.reason,
                ),
            )
            conn.commit()
            return row

    def update_payment(self, row: PxPayPayment) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE payments SET fee=?, fee_status=?, status=?, e2e_id=?,
                    value_date=?, payee_outcome=?, actor=?, releaser=?, ofac_hit=?,
                    ofac_match=?, updated_at=?, sent_at=?, completed_at=?,
                    recalled_at=?, note=?, reason=?
                WHERE payment_id=?
                """,
                (
                    row.fee, row.fee_status, row.status, row.e2e_id, row.value_date,
                    row.payee_outcome, row.actor, row.releaser, row.ofac_hit, row.ofac_match,
                    row.updated_at, row.sent_at, row.completed_at, row.recalled_at,
                    row.note, row.reason, row.payment_id,
                ),
            )
            conn.commit()

    def get_payment(self, payment_id: str) -> Optional[PxPayPayment]:
        with self._lock, self._connect() as conn:
            row = conn.execute('SELECT * FROM payments WHERE payment_id = ?', (payment_id,)).fetchone()
        return _pay_from_row(row) if row else None

    def get_payment_by_trace(self, trace_id: str) -> Optional[PxPayPayment]:
        with self._lock, self._connect() as conn:
            row = conn.execute('SELECT * FROM payments WHERE trace_id = ?', (trace_id,)).fetchone()
        return _pay_from_row(row) if row else None

    def list_payments(self, userid: Optional[str] = None, beneficiary_id: Optional[str] = None) -> List[PxPayPayment]:
        sql = 'SELECT * FROM payments'
        params: List[Any] = []
        clauses = []
        if userid is not None:
            clauses.append('userid = ?')
            params.append(userid)
        if beneficiary_id is not None:
            clauses.append('beneficiary_id = ?')
            params.append(beneficiary_id)
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY created_at DESC'
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_pay_from_row(row) for row in rows]

    def next_e2e_sequence(self, cycle_date: str, rail: str) -> int:
        prefix = E2E_PREFIX[normalize_rail(rail)] + cycle_date
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM payments WHERE e2e_id LIKE ?",
                (prefix + '%',),
            ).fetchone()
        return int(row['n'] if row else 0) + 1


class PxPayService:
    def __init__(
        self,
        policy: PxPayPolicy,
        store: Any,
        *,
        clock: Optional[Callable[[], float]] = None,
        debit_fn: Optional[Callable[..., Any]] = None,
        credit_fn: Optional[Callable[..., Any]] = None,
        accounts_fn: Optional[Callable[[str], Any]] = None,
        screen_fn: Optional[Callable[..., ScreenResult]] = None,
        calendar: Optional[PxClock] = None,
        directory: Optional[Dict[str, str]] = None,
    ) -> None:
        self.policy = policy
        self.store = store
        self.clock = clock or (lambda: __import__('time').time())
        self.debit_fn = debit_fn
        self.credit_fn = credit_fn
        self.accounts_fn = accounts_fn
        self.screen_fn = screen_fn
        self.calendar = calendar or PxClock(
            std_open_hour=policy.std_open_hour,
            std_open_minute=policy.std_open_minute,
            std_cutoff_hour=policy.std_cutoff_hour,
            std_cutoff_minute=policy.std_cutoff_minute,
            fst_open_hour=7,
            fst_open_minute=0,
            fst_cutoff_hour=policy.fst_cutoff_hour,
            fst_cutoff_minute=policy.fst_cutoff_minute,
            tz_offset_minutes=policy.tz_offset_minutes,
            extra_holidays=policy.extra_holidays,
        )
        self.directory = dict(directory or DEFAULT_PAYEE_DIRECTORY)

    def _require_enabled(self) -> None:
        if not self.policy.enabled:
            raise PxPayError('pxpay_disabled', 'Positive Pay Same-Day / Payee / Reverse is disabled.')

    def _require_manage(self, actor_type: str) -> None:
        self._require_enabled()
        if actor_type not in EMPLOYEE_ROLES and not self.policy.customer_manage:
            raise PxPayError('pxpay_forbidden', 'Customers cannot manage PxPay beneficiaries.')

    def _require_send(self, actor_type: str) -> None:
        self._require_enabled()
        if actor_type not in EMPLOYEE_ROLES and not self.policy.customer_send:
            raise PxPayError('pxpay_forbidden', 'Customers cannot originate PxPay payments.')

    def _require_staff(self, actor_type: str) -> None:
        self._require_enabled()
        if actor_type not in EMPLOYEE_ROLES:
            raise PxPayError('pxpay_forbidden', 'Staff only.')

    def _owned_accounts(self, userid: str) -> List[str]:
        if self.accounts_fn is None:
            return []
        try:
            return own_accounts_from_customer_payload(self.accounts_fn(userid))
        except Exception:
            return []

    def _account_types(self, userid: str) -> Dict[str, str]:
        if self.accounts_fn is None:
            return {}
        try:
            return account_types_from_customer_payload(self.accounts_fn(userid))
        except Exception:
            return {}

    def _assert_internal_account(self, userid: str, account: str) -> None:
        owned = self._owned_accounts(userid)
        if owned and account not in owned:
            raise PxPayError('invalid_account', 'Account is not owned by this customer.')
        types = self._account_types(userid)
        kind = types.get(account)
        if kind == 'credit' and not self.policy.allow_credit:
            raise PxPayError('credit_not_allowed', 'Credit accounts cannot originate PxPay.')

    def _assert_amount(self, won: Decimal, rail: str, *, currency: str = 'USD') -> None:
        _ = currency
        cap = self.policy.cap_for(rail)
        if won < self.policy.min_amount or won > cap:
            raise PxPayError('amount_out_of_range', 'Amount is outside the %s cap.' % rail)

    def _screen(self, name: str, aliases: Sequence[str] = ()) -> ScreenResult:
        if self.screen_fn is not None:
            return self.screen_fn(name, watchlist=self.policy.watchlist, aliases=aliases)
        return screen_name(name, watchlist=self.policy.watchlist, aliases=aliases)

    def _needs_dual_control(self, amount: Decimal, rail: str) -> bool:
        _ = rail
        return amount >= self.policy.dual_control_threshold

    def lookup(
        self,
        *,
        actor: str,
        actor_type: str,
        proxy_type: Any,
        proxy: Any,
        presented_name: Any = '',
        bank_code: Any = '',
        branch_code: Any = '',
        account_number: Any = '',
    ) -> PxPayResolution:
        self._require_send(actor_type)
        _ = actor
        return resolve_payee(
            proxy_type, proxy, presented_name,
            bank_code=bank_code, branch_code=branch_code, account_number=account_number,
            directory=self.directory,
        )

    def quote_fx(self, amount: Any, *, rail: Any = 'inst', currency: Any = 'USD') -> Dict[str, Any]:
        kind = normalize_rail(rail)
        currency = normalize_currency(currency, rail=kind)
        instructed = parse_money(amount)
        self._assert_amount(instructed, kind, currency=currency)
        rate = self.policy.rate_for(currency)
        usd = convert_instructed_to_usd(instructed, rate)
        fee = compute_fee(instructed, self.policy.fee_for(kind))
        return {
            'rail': kind,
            'currency': currency,
            'instructed_amount': money_str(instructed),
            'usd_amount': money_str(usd),
            'fx_rate': rate_str(rate),
            'fee': money_str(fee),
            'usd_total': money_str(usd + convert_instructed_to_usd(fee, rate) if fee else usd),
        }

    def add_beneficiary(
        self,
        *,
        owner_userid: str,
        actor: str,
        actor_type: str,
        nickname: Any,
        legal_name: Any,
        default_account: Any,
        payee_name: Any = '',
        proxy_type: Any = '',
        proxy: Any = '',
        bank_code: Any = '',
        branch_code: Any = '',
        account_number: Any = '',
        account_type: Any = '1',
    ) -> PxPayBeneficiary:
        self._require_manage(actor_type)
        if actor_type not in EMPLOYEE_ROLES and actor != owner_userid:
            raise PxPayError('pxpay_forbidden', 'Not allowed to add beneficiaries for this customer.')
        name = normalize_nickname(nickname)
        legal = normalize_legal_name(legal_name)
        kana = normalize_payee_name(payee_name or legal_name, required=True)
        account = normalize_account(default_account)
        self._assert_internal_account(owner_userid, account)
        kind, value = normalize_proxy(proxy_type, proxy, required=False)
        bank = normalize_bank_code(bank_code, required=False)
        branch = normalize_branch_code(branch_code, required=False)
        external = normalize_uid_account(account_number, required=False)
        acct_type = normalize_account_type(account_type)
        if kind == 'issd':
            if len(value) == 16:
                bank = bank or value[:6]
                external = external or value[6:]
            elif len(value) == 10:
                external = external or value
            elif uid_ok(value):
                external = external or value
        if kind == 'aba' and value and not bank:
            try:
                bank = participant_from_aba(value)
            except PxPayError:
                pass
        if not external and not kind:
            raise PxPayError('invalid_uid', 'Account is required.')
        if (external or bank) and external and not pospay_ok(bank or DEFAULT_SOURCE_BANK, external, branch):
            raise PxPayError('invalid_uid', 'Presenting FI plus DDA on-us is not valid.')
        if bank and bank == self.policy.source_bank:
            raise PxPayError('on_us_not_allowed', 'Presenting FI cannot be this bank.')
        if self.store.find_beneficiary_by_nickname(owner_userid, name) is not None:
            raise PxPayError('beneficiary_duplicate', 'A beneficiary with that nickname already exists.')
        fingerprint = fingerprint_for(owner_userid, bank, branch, external, value)
        if self.store.find_beneficiary_by_fingerprint(owner_userid, fingerprint) is not None:
            raise PxPayError('beneficiary_duplicate', 'That Positive Pay destination is already on file.')
        open_rows = [row for row in self.store.list_beneficiaries(owner_userid) if row.status in OPEN_BENE]
        if len(open_rows) >= self.policy.max_beneficiaries:
            raise PxPayError('beneficiary_limit', 'PxPay beneficiary limit reached.')
        now = float(self.clock())
        row = PxPayBeneficiary(
            beneficiary_id=uuid.uuid4().hex,
            userid=owner_userid,
            nickname=name,
            legal_name=legal,
            payee_name=kana,
            proxy_type=kind,
            proxy=value,
            bank_code=bank,
            branch_code=branch,
            account_number=external,
            account_type=acct_type,
            default_account=account,
            status=BENE_ACTIVE,
            actor=str(actor),
            created_at=now,
            updated_at=now,
            fingerprint=fingerprint,
        )
        self.store.put_beneficiary(row)
        return row

    def get_beneficiary(self, *, beneficiary_id: str, actor: str, actor_type: str) -> PxPayBeneficiary:
        self._require_enabled()
        row = self.store.get_beneficiary(beneficiary_id)
        if row is None:
            raise PxPayError('beneficiary_not_found', 'PxPay beneficiary not found.')
        if actor_type not in EMPLOYEE_ROLES and row.userid != actor:
            raise PxPayError('pxpay_forbidden', 'Not allowed to view this beneficiary.')
        return row

    def enforce_beneficiary(
        self,
        *,
        beneficiary_id: str,
        actor: str,
        actor_type: str,
        require_active: bool = True,
    ) -> PxPayBeneficiary:
        row = self.get_beneficiary(beneficiary_id=beneficiary_id, actor=actor, actor_type=actor_type)
        if row.status == BENE_ARCHIVED:
            raise PxPayError('already_archived', 'Beneficiary is archived.')
        if row.status == BENE_PAUSED:
            raise PxPayError('beneficiary_paused', 'Beneficiary is paused.')
        if require_active and row.status != BENE_ACTIVE:
            raise PxPayError('invalid_status', 'Beneficiary is not active.')
        return row

    def set_beneficiary_status(
        self,
        *,
        beneficiary_id: str,
        actor: str,
        actor_type: str,
        status: str,
    ) -> PxPayBeneficiary:
        self._require_manage(actor_type)
        row = self.get_beneficiary(beneficiary_id=beneficiary_id, actor=actor, actor_type=actor_type)
        wanted = str(status or '').strip().lower()
        aliases = {
            'pause': BENE_PAUSED, 'hold': BENE_PAUSED,
            'resume': BENE_ACTIVE, 'activate': BENE_ACTIVE, 'unpause': BENE_ACTIVE,
            'archive': BENE_ARCHIVED, 'close': BENE_ARCHIVED, 'cancel': BENE_ARCHIVED,
        }
        wanted = aliases.get(wanted, wanted)
        if wanted not in {BENE_PAUSED, BENE_ACTIVE, BENE_ARCHIVED}:
            raise PxPayError('invalid_status', 'Status must be pause, resume, or archive.')
        if row.status == BENE_ARCHIVED:
            raise PxPayError('already_archived', 'Beneficiary is already archived.')
        if wanted == BENE_PAUSED:
            if row.status == BENE_PAUSED:
                raise PxPayError('already_paused', 'Beneficiary is already paused.')
            if row.status != BENE_ACTIVE:
                raise PxPayError('invalid_status', 'Only an active beneficiary can be paused.')
        elif wanted == BENE_ACTIVE:
            if row.status == BENE_ACTIVE:
                raise PxPayError('already_active', 'Beneficiary is already active.')
            if row.status != BENE_PAUSED:
                raise PxPayError('invalid_status', 'Only a paused beneficiary can be resumed.')
        row.status = wanted
        row.actor = str(actor)
        row.updated_at = float(self.clock())
        self.store.update_beneficiary(row)
        return row

    def _payee_for(self, bene: PxPayBeneficiary, *, presented_name: Any = '', override: bool = False) -> PxPayResolution:
        presented = presented_name or bene.payee_name
        resolution = resolve_payee(
            bene.proxy_type, bene.proxy, presented,
            bank_code=bene.bank_code, branch_code=bene.branch_code, account_number=bene.account_number,
            directory=self.directory,
        )
        if override:
            resolution.outcome = PAYEE_MATCH
            return resolution
        if self.policy.require_payee_match and resolution.outcome in {PAYEE_NONE, PAYEE_UNAVAILABLE}:
            raise PxPayError(
                'payee_mismatch',
                'Payee name inquiry did not match.',
                payee=resolution,
            )
        return resolution

    def preview(
        self,
        *,
        owner_userid: str,
        actor: str,
        actor_type: str,
        beneficiary_id: Any,
        amount: Any,
        rail: Any = 'inst',
        internal_account: Any = None,
        waive_fee: bool = False,
        presented_name: Any = '',
        currency: Any = 'USD',
    ) -> Dict[str, Any]:
        self._require_send(actor_type)
        bene = self.enforce_beneficiary(
            beneficiary_id=str(beneficiary_id or '').strip(), actor=actor, actor_type=actor_type,
        )
        if bene.userid != owner_userid:
            raise PxPayError('pxpay_forbidden', 'Beneficiary does not belong to this customer.')
        kind = normalize_rail(rail)
        if not (bene.bank_code and bene.account_number) and not bene.proxy_type:
            raise PxPayError('invalid_uid', 'Account is required.')
        ccy = normalize_currency(currency, rail=kind)
        instructed = parse_money(amount)
        self._assert_amount(instructed, kind, currency=ccy)
        account = normalize_account(internal_account or bene.default_account)
        self._assert_internal_account(owner_userid, account)
        staff_waive = bool(waive_fee) and actor_type in EMPLOYEE_ROLES
        fee = compute_fee(instructed, self.policy.fee_for(kind), waived=staff_waive)
        rate = self.policy.rate_for(ccy)
        usd = convert_instructed_to_usd(instructed, rate)
        now = float(self.clock())
        ofac = self._screen(bene.legal_name, aliases=(bene.nickname,))
        kana = self._payee_for(bene, presented_name=presented_name)
        clock = self.calendar.snapshot(now, rail=kind)
        return {
            'amount': money_str(instructed),
            'instructed_amount': money_str(instructed),
            'currency': ccy,
            'usd_amount': money_str(usd),
            'fx_rate': rate_str(rate),
            'fee': money_str(fee),
            'total_usd': money_str(usd + convert_instructed_to_usd(fee, rate)),
            'internal_account': account,
            'rail': kind,
            'beneficiary': bene.to_dict(),
            'ofac': ofac.to_dict(),
            'payee': kana.to_dict(),
            'dual_control': self._needs_dual_control(instructed, kind),
            'clock': clock,
        }

    def _place(
        self,
        *,
        owner_userid: str,
        actor: str,
        bene: PxPayBeneficiary,
        account: str,
        rail: str,
        currency: str,
        instructed: Decimal,
        usd: Decimal,
        fee: Decimal,
        purpose: str,
        memo: str,
        trace_id: str,
        ofac: ScreenResult,
        kana: PxPayResolution,
        waive_fee: bool,
    ) -> PxPayPayment:
        now = float(self.clock())
        value = self.calendar.cycle_date(now, rail=rail)
        fee_status = FEE_WAIVED if waive_fee or fee == 0 else FEE_NONE
        clock = self.calendar.snapshot(now, rail=rail)
        if ofac.hit:
            status = PN_HELD
        elif self._needs_dual_control(instructed, rail):
            status = PN_PENDING
        elif clock['after_cutoff']:
            status = PN_QUEUED
        elif rail == 'inst':
            status = PN_COMPLETED
        else:
            status = PN_SENT
        payment = PxPayPayment(
            payment_id=uuid.uuid4().hex,
            trace_id=trace_id,
            beneficiary_id=bene.beneficiary_id,
            userid=owner_userid,
            internal_account=account,
            rail=rail,
            currency=currency,
            instructed_amount=money_str(instructed),
            usd_amount=money_str(usd),
            fx_rate=rate_str(self.policy.rate_for(currency)),
            fee=money_str(fee),
            fee_status=fee_status,
            nickname=bene.nickname,
            legal_name=bene.legal_name,
            payee_mask=mask_payee_name(bene.payee_name),
            proxy_type=bene.proxy_type,
            proxy_mask=mask_proxy(bene.proxy_type, bene.proxy) if bene.proxy_type else '',
            bank_code=bene.bank_code,
            branch_code=bene.branch_code,
            account_last4=(uid_compact(bene.account_number)[-4:] if bene.account_number else ''),
            purpose=purpose,
            memo=memo,
            status=status if status in {PN_HELD, PN_PENDING, PN_QUEUED} else PN_SENT,
            e2e_id='',
            value_date=value,
            payee_outcome=kana.outcome,
            actor=str(actor),
            releaser='',
            ofac_hit=1 if ofac.hit else 0,
            ofac_match=ofac.matched,
            created_at=now,
            updated_at=now,
        )
        if status in {PN_SENT, PN_COMPLETED}:
            self._transmit(payment, actor=actor, complete=status == PN_COMPLETED)
        return payment

    def _transmit(self, payment: PxPayPayment, *, actor: str, complete: bool = False) -> PxPayPayment:
        now = float(self.clock())
        cycle = payment.value_date or self.calendar.cycle_date(now, rail=payment.rail)
        seq = self.store.next_e2e_sequence(cycle, payment.rail)
        payment.e2e_id = compose_e2e(payment.rail, cycle, seq)
        usd = parse_money(payment.usd_amount)
        fee_instructed = parse_money(payment.fee, allow_zero=True)
        fee_usd = convert_instructed_to_usd(fee_instructed, parse_fx_rate(payment.fx_rate)) if fee_instructed else Decimal('0.00')
        remark = 'pospay to %s' % payment.nickname
        status = PN_SENT
        fail_note = ''
        if self.debit_fn is not None:
            try:
                result = self.debit_fn(payment.internal_account, money_str(usd), remark)
            except Exception as exc:
                status = PN_FAILED
                fail_note = str(exc)[:240]
            else:
                kind = _classify_money_result(result)
                if kind == 'nsf':
                    status = PN_NSF
                    fail_note = str(result)[:240]
                elif kind != 'ok':
                    status = PN_FAILED
                    fail_note = str(result)[:240]
        if status == PN_SENT and fee_usd > 0 and payment.fee_status != FEE_WAIVED and self.debit_fn is not None:
            try:
                fee_result = self.debit_fn(payment.internal_account, money_str(fee_usd), 'pospay fee %s' % mask_e2e(payment.e2e_id))
            except Exception:
                payment.fee_status = FEE_NSF
            else:
                kind = _classify_money_result(fee_result)
                payment.fee_status = FEE_COLLECTED if kind == 'ok' else FEE_NSF
        elif status == PN_SENT and (fee_usd == 0 or payment.fee_status == FEE_WAIVED):
            payment.fee_status = FEE_WAIVED if payment.fee_status == FEE_WAIVED or fee_usd == 0 else payment.fee_status
        payment.updated_at = now
        if status == PN_SENT:
            payment.sent_at = now
            payment.releaser = str(actor)
            if complete or payment.rail == 'inst':
                payment.status = PN_COMPLETED
                payment.completed_at = now
            else:
                payment.status = PN_SENT
        else:
            payment.status = status
            payment.e2e_id = ''
            payment.note = fail_note
        return payment

    def originate(
        self,
        *,
        owner_userid: str,
        actor: str,
        actor_type: str,
        beneficiary_id: Any,
        amount: Any,
        rail: Any = 'inst',
        internal_account: Any = None,
        purpose: Any = 'other',
        memo: Any = '',
        trace_id: Any = None,
        waive_fee: bool = False,
        presented_name: Any = '',
        payee_override: bool = False,
        currency: Any = 'USD',
    ) -> Tuple[PxPayPayment, bool]:
        self._require_send(actor_type)
        if actor_type not in EMPLOYEE_ROLES and actor != owner_userid:
            raise PxPayError('pxpay_forbidden', 'Not allowed to originate PxPay for this customer.')
        staff_override = bool(payee_override) and actor_type in EMPLOYEE_ROLES
        bene = self.enforce_beneficiary(
            beneficiary_id=str(beneficiary_id or '').strip(), actor=actor, actor_type=actor_type,
        )
        if bene.userid != owner_userid:
            raise PxPayError('pxpay_forbidden', 'Beneficiary does not belong to this customer.')
        kind = normalize_rail(rail)
        ccy = normalize_currency(currency, rail=kind)
        instructed = parse_money(amount)
        self._assert_amount(instructed, kind, currency=ccy)
        account = normalize_account(internal_account or bene.default_account)
        self._assert_internal_account(owner_userid, account)
        staff_waive = bool(waive_fee) and actor_type in EMPLOYEE_ROLES
        fee = compute_fee(instructed, self.policy.fee_for(kind), waived=staff_waive)
        usd = convert_instructed_to_usd(instructed, self.policy.rate_for(ccy))
        trace = normalize_id(trace_id)
        existing = self.store.get_payment_by_trace(trace)
        if existing is not None:
            return existing, False
        if len(self.store.list_payments(owner_userid)) >= self.policy.max_payments:
            raise PxPayError('pxpay_limit', 'PxPay history limit reached.')
        ofac = self._screen(bene.legal_name, aliases=(bene.nickname,))
        kana = self._payee_for(bene, presented_name=presented_name, override=staff_override)
        if staff_override and kana.outcome in {PAYEE_NONE, PAYEE_UNAVAILABLE}:
            kana = PxPayResolution(
                outcome=PAYEE_MATCH, registered_name=bene.payee_name,
                presented_name=str(presented_name or bene.payee_name),
                proxy_type=bene.proxy_type or 'issd',
                proxy_mask=mask_proxy(bene.proxy_type, bene.proxy) if bene.proxy_type else format_uid(bene.bank_code, bene.account_number, bene.branch_code),
            )
        payment = self._place(
            owner_userid=owner_userid,
            actor=actor,
            bene=bene,
            account=account,
            rail=kind,
            currency=ccy,
            instructed=instructed,
            usd=usd,
            fee=fee,
            purpose=normalize_purpose(purpose),
            memo=normalize_note(memo, limit=140),
            trace_id=trace,
            ofac=ofac,
            kana=kana,
            waive_fee=staff_waive,
        )
        stored = self.store.put_payment(payment)
        if stored.payment_id != payment.payment_id:
            return stored, False
        if stored.status == PN_NSF:
            raise PxPayError('nsf', 'Insufficient funds for PxPay.', payment=stored)
        if stored.status == PN_FAILED:
            raise PxPayError('failed', 'PxPay debit did not complete.', payment=stored)
        return stored, True

    def get_payment(self, *, payment_id: str, actor: str, actor_type: str) -> PxPayPayment:
        self._require_enabled()
        row = self.store.get_payment(payment_id)
        if row is None:
            raise PxPayError('payment_not_found', 'PxPay payment not found.')
        if actor_type not in EMPLOYEE_ROLES and row.userid != actor:
            raise PxPayError('pxpay_forbidden', 'Not allowed to view this payment.')
        return row

    def cancel_payment(
        self,
        *,
        payment_id: str,
        actor: str,
        actor_type: str,
        note: Any = '',
    ) -> PxPayPayment:
        self._require_send(actor_type)
        row = self.get_payment(payment_id=payment_id, actor=actor, actor_type=actor_type)
        if actor_type not in EMPLOYEE_ROLES and row.userid != actor:
            raise PxPayError('pxpay_forbidden', 'Not allowed to cancel this payment.')
        if row.status not in CANCELABLE:
            raise PxPayError('not_cancelable', 'Payment can no longer be cancelled.')
        row.status = PN_CANCELLED
        row.actor = str(actor)
        row.note = normalize_note(note)
        row.updated_at = float(self.clock())
        self.store.update_payment(row)
        return row

    def release_payment(self, *, payment_id: str, actor: str, actor_type: str) -> PxPayPayment:
        self._require_staff(actor_type)
        row = self.get_payment(payment_id=payment_id, actor=actor, actor_type=actor_type)
        if row.ofac_hit:
            raise PxPayError('ofac_hold', 'OFAC hold must be overridden first.')
        if row.status not in {PN_PENDING, PN_QUEUED}:
            raise PxPayError('not_releasable', 'Payment is not waiting for release.')
        if row.status == PN_PENDING and row.actor == str(actor):
            raise PxPayError('same_approver', 'Maker cannot release their own payment.')
        complete = row.rail == 'inst'
        self._transmit(row, actor=actor, complete=complete)
        if row.status == PN_NSF:
            self.store.update_payment(row)
            raise PxPayError('nsf', 'Insufficient funds for PxPay.', payment=row)
        if row.status == PN_FAILED:
            self.store.update_payment(row)
            raise PxPayError('failed', 'PxPay debit did not complete.', payment=row)
        self.store.update_payment(row)
        return row

    def reject_payment(
        self,
        *,
        payment_id: str,
        actor: str,
        actor_type: str,
        reason: Any = 'other',
        note: Any = '',
    ) -> PxPayPayment:
        self._require_staff(actor_type)
        row = self.get_payment(payment_id=payment_id, actor=actor, actor_type=actor_type)
        if row.status not in {PN_HELD, PN_QUEUED, PN_PENDING}:
            raise PxPayError('not_rejectable', 'Payment cannot be rejected.')
        row.status = PN_REJECTED
        row.reason = normalize_note(reason, limit=40) or 'other'
        row.note = normalize_note(note)
        row.actor = str(actor)
        row.updated_at = float(self.clock())
        self.store.update_payment(row)
        return row

    def complete_payment(self, *, payment_id: str, actor: str, actor_type: str) -> PxPayPayment:
        self._require_staff(actor_type)
        row = self.get_payment(payment_id=payment_id, actor=actor, actor_type=actor_type)
        if row.status == PN_COMPLETED:
            raise PxPayError('already_completed', 'Payment is already completed.')
        if row.status != PN_SENT:
            raise PxPayError('not_completable', 'Only a sent payment can be completed.')
        now = float(self.clock())
        row.status = PN_COMPLETED
        row.completed_at = now
        row.updated_at = now
        row.actor = str(actor)
        self.store.update_payment(row)
        return row

    def recall_payment(
        self,
        *,
        payment_id: str,
        actor: str,
        actor_type: str,
        note: Any = '',
    ) -> PxPayPayment:
        self._require_staff(actor_type)
        row = self.get_payment(payment_id=payment_id, actor=actor, actor_type=actor_type)
        if row.status == PN_RECALLED:
            raise PxPayError('already_recalled', 'Payment is already recalled.')
        if row.status not in {PN_SENT, PN_COMPLETED}:
            raise PxPayError('not_recallable', 'Payment cannot be recalled.')
        now = float(self.clock())
        window = STAFF_COMPLAINT_DAYS * 24 * 60 * 60
        sent_at = row.sent_at or row.created_at
        if row.rail == 'inst' and (now - sent_at) > window:
            raise PxPayError('not_recallable', 'PxPay recall window has closed.')
        usd = parse_money(row.usd_amount)
        if self.credit_fn is not None:
            try:
                result = self.credit_fn(row.internal_account, money_str(usd), 'pospay recall %s' % mask_e2e(row.e2e_id))
            except Exception as exc:
                raise PxPayError('recall_failed', 'Recall credit did not complete.', payment=row) from exc
            if _classify_money_result(result) != 'ok':
                raise PxPayError('recall_failed', 'Recall credit did not complete.', payment=row)
        row.status = PN_RECALLED
        row.recalled_at = now
        row.updated_at = now
        row.actor = str(actor)
        row.note = normalize_note(note)
        self.store.update_payment(row)
        return row

    def override_ofac(
        self,
        *,
        payment_id: str,
        actor: str,
        actor_type: str,
        note: Any = '',
    ) -> PxPayPayment:
        self._require_staff(actor_type)
        row = self.get_payment(payment_id=payment_id, actor=actor, actor_type=actor_type)
        if row.status != PN_HELD:
            raise PxPayError('not_releasable', 'No OFAC hold to override.')
        row.ofac_hit = 0
        row.note = normalize_note(note)
        complete = row.rail == 'inst'
        if self._needs_dual_control(parse_money(row.instructed_amount), row.rail):
            row.status = PN_PENDING
            row.updated_at = float(self.clock())
            self.store.update_payment(row)
            return row
        clock = self.calendar.snapshot(float(self.clock()), rail=row.rail)
        if clock['after_cutoff']:
            row.status = PN_QUEUED
            row.updated_at = float(self.clock())
            self.store.update_payment(row)
            return row
        self._transmit(row, actor=actor, complete=complete)
        self.store.update_payment(row)
        return row

    def override_payee(
        self,
        *,
        payment_id: str,
        actor: str,
        actor_type: str,
        note: Any = '',
    ) -> PxPayPayment:
        self._require_staff(actor_type)
        row = self.get_payment(payment_id=payment_id, actor=actor, actor_type=actor_type)
        row.payee_outcome = PAYEE_MATCH
        row.note = normalize_note(note)
        row.actor = str(actor)
        row.updated_at = float(self.clock())
        self.store.update_payment(row)
        return row

    def waive_fee(self, *, payment_id: str, actor: str, actor_type: str) -> PxPayPayment:
        self._require_staff(actor_type)
        row = self.get_payment(payment_id=payment_id, actor=actor, actor_type=actor_type)
        if row.status not in CANCELABLE | {PN_SENT}:
            raise PxPayError('not_releasable', 'Fee can no longer be waived.')
        row.fee_status = FEE_WAIVED
        row.fee = money_str(Decimal('0.00'))
        row.actor = str(actor)
        row.updated_at = float(self.clock())
        self.store.update_payment(row)
        return row

    def run_due(self, userid: str) -> List[PxPayPayment]:
        now = float(self.clock())
        due = []
        for row in self.store.list_payments(userid):
            if row.status != PN_QUEUED:
                continue
            clock = self.calendar.snapshot(now, rail=row.rail)
            if clock['after_cutoff']:
                continue
            complete = row.rail == 'inst'
            self._transmit(row, actor=row.actor or 'system', complete=complete)
            self.store.update_payment(row)
            due.append(row)
        return due

    def export_px1(self, userid: str, *, actor: str, actor_type: str) -> str:
        self._require_staff(actor_type)
        _ = actor
        lines = []
        for index, row in enumerate(self.store.list_payments(userid), start=1):
            if row.status not in {PN_SENT, PN_COMPLETED}:
                continue
            lines.append(compose_px1(
                rail=row.rail,
                amount=row.instructed_amount,
                bank_code=row.bank_code or self.policy.source_bank,
                branch_code=row.branch_code or self.policy.source_branch,
                account_last4=row.account_last4,
                e2e_id=row.e2e_id,
                purpose=row.purpose,
                value_date=row.value_date,
                payee_mask=row.payee_mask,
                ofac_hit=bool(row.ofac_hit),
                sequence=index,
                source_bank=self.policy.source_bank,
                currency=row.currency,
            ))
        return '\n'.join(lines)

    def snapshot(self, userid: str, *, actor: Optional[str] = None, actor_type: str = 'customer') -> Dict[str, Any]:
        self._require_enabled()
        if actor_type not in EMPLOYEE_ROLES and actor and actor != userid:
            raise PxPayError('pxpay_forbidden', 'Not allowed to view this PxPay book.')
        benes = self.store.list_beneficiaries(userid)
        pays = self.store.list_payments(userid)
        ytd = Decimal('0.00')
        ytd_fees = Decimal('0.00')
        recalled = Decimal('0.00')
        for row in pays:
            if row.status in {PN_SENT, PN_COMPLETED}:
                ytd += parse_money(row.instructed_amount, allow_zero=True)
                ytd_fees += parse_money(row.fee, allow_zero=True)
            if row.status == PN_RECALLED:
                recalled += parse_money(row.instructed_amount, allow_zero=True)
        now = float(self.clock())
        return {
            'enabled': True,
            'beneficiaries': [row.to_dict() for row in benes],
            'payments': [row.to_dict() for row in pays],
            'ytd_sent': money_str(ytd),
            'ytd_fees': money_str(ytd_fees),
            'recalled_ytd': money_str(recalled),
            'active_count': sum(1 for row in benes if row.status == BENE_ACTIVE),
            'open_count': sum(1 for row in pays if row.status in OPEN_PN),
            'fx_rate': rate_str(self.policy.usdusd),
            'usd_fx_rate': rate_str(self.policy.usdusd),
            'clock': self.calendar.snapshot(now, rail='inst'),
            'std_clock': self.calendar.snapshot(now, rail='std'),
            'fst_clock': self.calendar.snapshot(now, rail='fst'),
        }


_SERVICE: Optional[PxPayService] = None


def set_service(service: Optional[PxPayService]) -> None:
    global _SERVICE
    _SERVICE = service


def get_service() -> Optional[PxPayService]:
    return _SERVICE


def default_store() -> Any:
    kind = os.environ.get('PXPAY_STORE', 'sqlite').strip().lower()
    if kind in {'memory', 'mem'}:
        return MemoryPxPayStore()
    path = os.environ.get('PXPAY_DB', DEFAULT_STORE_PATH)
    return SqlitePxPayStore(path)


def build_service(
    *,
    clock: Optional[Callable[[], float]] = None,
    store: Any = None,
    debit_fn: Optional[Callable[..., Any]] = None,
    credit_fn: Optional[Callable[..., Any]] = None,
    accounts_fn: Optional[Callable[[str], Any]] = None,
    screen_fn: Optional[Callable[..., ScreenResult]] = None,
    calendar: Optional[PxClock] = None,
    directory: Optional[Dict[str, str]] = None,
) -> PxPayService:
    if store is None:
        store = default_store()
    return PxPayService(
        PxPayPolicy.from_env(),
        store,
        clock=clock,
        debit_fn=debit_fn,
        credit_fn=credit_fn,
        accounts_fn=accounts_fn,
        screen_fn=screen_fn,
        calendar=calendar,
        directory=directory,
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


def _owner_userid(actor: str, actor_type: str, values: Dict[str, Any]) -> str:
    if actor_type in EMPLOYEE_ROLES:
        return str(values.get('customer_id') or values.get('owner') or '').strip()
    return actor


def _error_status(code: str) -> int:
    return {
        'beneficiary_duplicate': 409,
        'beneficiary_limit': 409,
        'pxpay_limit': 409,
        'already_archived': 409,
        'already_paused': 409,
        'already_active': 409,
        'already_completed': 409,
        'already_recalled': 409,
        'nsf': 409,
        'failed': 409,
        'recall_failed': 409,
        'pxpay_forbidden': 403,
        'pxpay_disabled': 403,
        'beneficiary_paused': 403,
        'credit_not_allowed': 403,
        'ofac_hold': 403,
        'same_approver': 403,
        'payee_mismatch': 403,
        'not_cancelable': 403,
        'not_releasable': 403,
        'not_rejectable': 403,
        'not_completable': 403,
        'not_recallable': 403,
        'beneficiary_not_found': 404,
        'payment_not_found': 404,
        'invalid_amount': 400,
        'invalid_account': 400,
        'invalid_nickname': 400,
        'invalid_name': 400,
        'invalid_bank': 400,
        'invalid_branch': 400,
        'invalid_serial': 400,
        'invalid_issue': 400,
        'on_us_not_allowed': 400,
        'invalid_account': 400,
        'invalid_uid': 400,
        'invalid_payee_name': 400,
        'invalid_phone': 400,
        'invalid_aba': 400,
        'invalid_email': 400,
        'invalid_proxy': 400,
        'invalid_purpose': 400,
        'invalid_status': 400,
        'invalid_e2e': 400,
        'invalid_px1': 400,
        'invalid_clearing': 400,
        'invalid_currency': 400,
        'invalid_rail': 400,
        'invalid_account_type': 400,
        'amount_out_of_range': 400,
        'missing_customer_id': 400,
        'missing_beneficiary': 400,
        'missing_payment': 400,
    }.get(code, 400)


def _error_body(exc: PxPayError) -> Dict[str, Any]:
    body = {'message': exc.message, 'error': exc.code}
    if exc.extra.get('payment') is not None:
        body['payment'] = exc.extra['payment'].to_dict()
    if exc.extra.get('beneficiary') is not None:
        body['beneficiary'] = exc.extra['beneficiary'].to_dict()
    if exc.extra.get('payee') is not None:
        body['payee'] = exc.extra['payee'].to_dict()
    return body


def _handle_errors(fn):
    try:
        return fn()
    except AccountError:
        return jsonify({'message': 'Invalid account', 'error': 'invalid_account'}), 400
    except AmountError:
        return jsonify({'message': 'Invalid amount', 'error': 'invalid_amount'}), 400
    except PxPayError as exc:
        return jsonify(_error_body(exc)), _error_status(exc.code)


def handle_list(service: PxPayService):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}
    actor_type = session.get('usertype') or 'customer'
    owner = userid
    if actor_type in EMPLOYEE_ROLES:
        owner = str(values.get('customer_id') or userid).strip() or userid
    return jsonify({'PxPay': service.snapshot(owner, actor=userid, actor_type=actor_type)}), 200


def handle_lookup(service: PxPayService):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}
    actor_type = session.get('usertype') or 'customer'

    def _run():
        resolution = service.lookup(
            actor=userid,
            actor_type=actor_type,
            proxy_type=values.get('proxy_type') or values.get('proxy_kind'),
            proxy=values.get('proxy') or values.get('phone') or values.get('email') or values.get('aba') or values.get('routing'),
            presented_name=values.get('payee_name') or values.get('legal_name') or values.get('name') or '',
            bank_code=values.get('bank_code') or values.get('bank'),
            branch_code=values.get('branch_code') or values.get('branch'),
            account_number=values.get('account_number') or values.get('external_account'),
        )
        return jsonify({'pxpay': resolution.to_dict()}), 200

    return _handle_errors(_run)


def handle_quote(service: PxPayService):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}

    def _run():
        quote = service.quote_fx(
            values.get('amount'),
            rail=values.get('rail') or 'inst',
            currency=values.get('currency') or 'USD',
        )
        return jsonify({'quote': quote}), 200

    return _handle_errors(_run)


def handle_add_beneficiary(service: PxPayService):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}
    actor_type = session.get('usertype') or 'customer'
    owner = _owner_userid(userid, actor_type, values)
    if not owner:
        return jsonify({'message': 'Some data missing', 'error': 'missing_customer_id'}), 400

    def _run():
        row = service.add_beneficiary(
            owner_userid=owner,
            actor=userid,
            actor_type=actor_type,
            nickname=values.get('nickname'),
            legal_name=values.get('legal_name') or values.get('name'),
            payee_name=values.get('payee_name') or values.get('pospay_name') or values.get('token_name'),
            default_account=values.get('default_account') or values.get('account') or values.get('from_account'),
            proxy_type=values.get('proxy_type') or values.get('proxy_kind'),
            proxy=values.get('proxy') or values.get('phone') or values.get('email') or values.get('aba') or values.get('routing'),
            bank_code=values.get('bank_code') or values.get('bank'),
            branch_code=values.get('branch_code') or values.get('branch'),
            account_number=values.get('account_number') or values.get('external_account'),
            account_type=values.get('account_type') or '1',
        )
        return jsonify({
            'message': 'PxPay beneficiary added',
            'beneficiary': row.to_dict(),
            'PxPay': service.snapshot(owner, actor=userid, actor_type=actor_type),
        }), 201

    return _handle_errors(_run)


def _bene_status_route(service: PxPayService, status: str, ok_message: str):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}
    beneficiary_id = str(values.get('beneficiary_id') or '').strip()
    if not beneficiary_id:
        return jsonify({'message': 'Some data missing', 'error': 'missing_beneficiary'}), 400
    actor_type = session.get('usertype') or 'customer'

    def _run():
        row = service.set_beneficiary_status(
            beneficiary_id=beneficiary_id, actor=userid, actor_type=actor_type, status=status,
        )
        return jsonify({
            'message': ok_message,
            'beneficiary': row.to_dict(),
            'PxPay': service.snapshot(row.userid, actor=userid, actor_type=actor_type),
        }), 200

    return _handle_errors(_run)


def handle_preview(service: PxPayService):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}
    actor_type = session.get('usertype') or 'customer'
    owner = _owner_userid(userid, actor_type, values)
    if not owner:
        return jsonify({'message': 'Some data missing', 'error': 'missing_customer_id'}), 400
    beneficiary_id = str(values.get('beneficiary_id') or '').strip()
    if not beneficiary_id:
        return jsonify({'message': 'Some data missing', 'error': 'missing_beneficiary'}), 400

    def _run():
        preview = service.preview(
            owner_userid=owner,
            actor=userid,
            actor_type=actor_type,
            beneficiary_id=beneficiary_id,
            amount=values.get('amount'),
            rail=values.get('rail') or 'inst',
            internal_account=values.get('account') or values.get('internal_account') or values.get('from_account'),
            waive_fee=bool(values.get('waive_fee')),
            presented_name=values.get('payee_name') or values.get('legal_name') or '',
            currency=values.get('currency') or 'USD',
        )
        return jsonify({'preview': preview, 'PxPay': service.snapshot(owner, actor=userid, actor_type=actor_type)}), 200

    return _handle_errors(_run)


def handle_send(service: PxPayService):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}
    actor_type = session.get('usertype') or 'customer'
    owner = _owner_userid(userid, actor_type, values)
    if not owner:
        return jsonify({'message': 'Some data missing', 'error': 'missing_customer_id'}), 400
    beneficiary_id = str(values.get('beneficiary_id') or '').strip()
    if not beneficiary_id:
        return jsonify({'message': 'Some data missing', 'error': 'missing_beneficiary'}), 400

    def _run():
        payment, created = service.originate(
            owner_userid=owner,
            actor=userid,
            actor_type=actor_type,
            beneficiary_id=beneficiary_id,
            amount=values.get('amount'),
            rail=values.get('rail') or 'inst',
            internal_account=values.get('account') or values.get('internal_account') or values.get('from_account'),
            purpose=values.get('purpose') or 'other',
            memo=values.get('memo') or values.get('note') or '',
            trace_id=values.get('trace_id'),
            waive_fee=bool(values.get('waive_fee')),
            presented_name=values.get('payee_name') or values.get('legal_name') or values.get('name') or '',
            payee_override=bool(values.get('payee_override') or values.get('cop_override')),
            currency=values.get('currency') or 'USD',
        )
        return jsonify({
            'message': 'PxPay originated' if created else 'PxPay already posted',
            'payment': payment.to_dict(),
            'PxPay': service.snapshot(owner, actor=userid, actor_type=actor_type),
        }), 201 if created else 200

    return _handle_errors(_run)


def handle_cancel(service: PxPayService):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}
    payment_id = str(values.get('payment_id') or '').strip()
    if not payment_id:
        return jsonify({'message': 'Some data missing', 'error': 'missing_payment'}), 400
    actor_type = session.get('usertype') or 'customer'

    def _run():
        payment = service.cancel_payment(
            payment_id=payment_id, actor=userid, actor_type=actor_type, note=values.get('note') or '',
        )
        return jsonify({
            'message': 'PxPay cancelled',
            'payment': payment.to_dict(),
            'PxPay': service.snapshot(payment.userid, actor=userid, actor_type=actor_type),
        }), 200

    return _handle_errors(_run)


def _staff_route(service: PxPayService, action: str):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}
    payment_id = str(values.get('payment_id') or '').strip()
    if not payment_id:
        return jsonify({'message': 'Some data missing', 'error': 'missing_payment'}), 400
    actor_type = session.get('usertype') or 'customer'

    def _run():
        if action == 'release':
            payment = service.release_payment(payment_id=payment_id, actor=userid, actor_type=actor_type)
            message = 'PxPay released'
        elif action == 'reject':
            payment = service.reject_payment(
                payment_id=payment_id, actor=userid, actor_type=actor_type,
                reason=values.get('reason') or 'other', note=values.get('note') or '',
            )
            message = 'PxPay rejected'
        elif action == 'complete':
            payment = service.complete_payment(payment_id=payment_id, actor=userid, actor_type=actor_type)
            message = 'PxPay completed'
        elif action == 'recall':
            payment = service.recall_payment(
                payment_id=payment_id, actor=userid, actor_type=actor_type, note=values.get('note') or '',
            )
            message = 'PxPay recalled'
        elif action == 'override':
            payment = service.override_ofac(
                payment_id=payment_id, actor=userid, actor_type=actor_type, note=values.get('note') or '',
            )
            message = 'OFAC hold overridden'
        elif action == 'name':
            payment = service.override_payee(
                payment_id=payment_id, actor=userid, actor_type=actor_type, note=values.get('note') or '',
            )
            message = 'PxPay name inquiry overridden'
        elif action == 'waive':
            payment = service.waive_fee(payment_id=payment_id, actor=userid, actor_type=actor_type)
            message = 'PxPay fee waived'
        else:
            raise PxPayError('invalid_status', 'Unknown PxPay action.')
        return jsonify({
            'message': message,
            'payment': payment.to_dict(),
            'PxPay': service.snapshot(payment.userid, actor=userid, actor_type=actor_type),
        }), 200

    return _handle_errors(_run)


def handle_run_due(service: PxPayService):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}
    actor_type = session.get('usertype') or 'customer'
    owner = userid
    if actor_type in EMPLOYEE_ROLES:
        owner = str(values.get('customer_id') or userid).strip() or userid
    service.run_due(owner)
    return jsonify({'PxPay': service.snapshot(owner, actor=userid, actor_type=actor_type)}), 200


def handle_export(service: PxPayService):
    userid, error = _require_session_user()
    if error:
        return error
    values = request.get_json(silent=True) or {}
    actor_type = session.get('usertype') or 'customer'
    owner = userid
    if actor_type in EMPLOYEE_ROLES:
        owner = str(values.get('customer_id') or userid).strip() or userid

    def _run():
        payload = service.export_px1(owner, actor=userid, actor_type=actor_type)
        return jsonify({'px1': payload, 'PxPay': service.snapshot(owner, actor=userid, actor_type=actor_type)}), 200

    return _handle_errors(_run)


def attach_pxpay_routes(app, service: PxPayService) -> None:
    @app.route('/listPxPay', methods=['POST', 'GET'])
    def list_pxpay_route():
        return handle_list(service)

    @app.route('/lookupPxPay', methods=['POST', 'GET'])
    def lookup_pxpay_route():
        return handle_lookup(service)

    @app.route('/quotePxPayFx', methods=['POST', 'GET'])
    def quote_pxpay_route():
        return handle_quote(service)

    @app.route('/addPxPayBeneficiary', methods=['POST', 'GET'])
    def add_pxpay_beneficiary_route():
        return handle_add_beneficiary(service)

    @app.route('/pausePxPayBeneficiary', methods=['POST', 'GET'])
    def pause_pxpay_beneficiary_route():
        return _bene_status_route(service, BENE_PAUSED, 'PxPay beneficiary paused')

    @app.route('/resumePxPayBeneficiary', methods=['POST', 'GET'])
    def resume_pxpay_beneficiary_route():
        return _bene_status_route(service, BENE_ACTIVE, 'PxPay beneficiary resumed')

    @app.route('/archivePxPayBeneficiary', methods=['POST', 'GET'])
    def archive_pxpay_beneficiary_route():
        return _bene_status_route(service, BENE_ARCHIVED, 'PxPay beneficiary archived')

    @app.route('/previewPxPay', methods=['POST', 'GET'])
    def preview_pxpay_route():
        return handle_preview(service)

    @app.route('/sendPxPay', methods=['POST', 'GET'])
    def send_pxpay_route():
        return handle_send(service)

    @app.route('/cancelPxPay', methods=['POST', 'GET'])
    def cancel_pxpay_route():
        return handle_cancel(service)

    @app.route('/releasePxPay', methods=['POST', 'GET'])
    def release_pxpay_route():
        return _staff_route(service, 'release')

    @app.route('/rejectPxPay', methods=['POST', 'GET'])
    def reject_pxpay_route():
        return _staff_route(service, 'reject')

    @app.route('/completePxPay', methods=['POST', 'GET'])
    def complete_pxpay_route():
        return _staff_route(service, 'complete')

    @app.route('/recallPxPay', methods=['POST', 'GET'])
    def recall_pxpay_route():
        return _staff_route(service, 'recall')

    @app.route('/overridePxPayOfac', methods=['POST', 'GET'])
    def override_pxpay_ofac_route():
        return _staff_route(service, 'override')

    @app.route('/overridePxPayName', methods=['POST', 'GET'])
    def override_payee_name_route():
        return _staff_route(service, 'name')

    @app.route('/waivePxPayFee', methods=['POST', 'GET'])
    def waive_pxpay_fee_route():
        return _staff_route(service, 'waive')

    @app.route('/runDuePxPay', methods=['POST', 'GET'])
    def run_due_pxpay_route():
        return handle_run_due(service)

    @app.route('/exportPxPay', methods=['POST', 'GET'])
    def export_pxpay_route():
        return handle_export(service)
