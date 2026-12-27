"""TOTP authenticator-app MFA helpers built on pyotp (zero external SMS cost)."""
from __future__ import annotations

import base64
import io
import os
import time
from typing import Optional, Tuple

import pyotp
import qrcode
import qrcode.image.svg

TOTP_INTERVAL = 30
DEFAULT_ISSUER = "BeyondPasswords"


def get_issuer() -> str:
    return (os.getenv("TOTP_ISSUER") or DEFAULT_ISSUER).strip() or DEFAULT_ISSUER


def generate_secret() -> str:
    """Return a new Base32 secret suitable for RFC 6238 authenticator apps."""
    return pyotp.random_base32()


def build_provisioning_uri(secret: str, userid: str, issuer: Optional[str] = None) -> str:
    """Build an otpauth:// URI recognized by Google/Microsoft Authenticator & Apple Passwords."""
    totp = pyotp.TOTP(secret, interval=TOTP_INTERVAL)
    return totp.provisioning_uri(name=userid, issuer_name=issuer or get_issuer())


def qr_svg_data_url(uri: str) -> str:
    """Render an otpauth URI as a self-contained SVG data URL (no Pillow/native deps)."""
    img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


def normalize_code(code: object) -> str:
    """Strip spaces/hyphens from a user-entered OTP code."""
    if code is None:
        return ""
    return str(code).strip().replace(" ", "").replace("-", "")


def verify_code(
    secret: Optional[str],
    code: object,
    *,
    last_used_step: Optional[int] = None,
    valid_window: int = 1,
    now: Optional[float] = None,
) -> Tuple[bool, Optional[int]]:
    """Verify a 6-digit TOTP code with replay protection.

    Returns ``(True, matched_time_step)`` if valid and newer than ``last_used_step``,
    otherwise ``(False, None)``.
    """
    if not secret:
        return False, None
    cleaned = normalize_code(code)
    if len(cleaned) != 6 or not cleaned.isdigit():
        return False, None

    ts = time.time() if now is None else now
    current_step = int(ts // TOTP_INTERVAL)
    totp = pyotp.TOTP(secret, interval=TOTP_INTERVAL)

    for offset in range(-valid_window, valid_window + 1):
        candidate_step = current_step + offset
        if candidate_step < 0:
            continue
        expected = totp.at(candidate_step * TOTP_INTERVAL)
        if pyotp.utils.strings_equal(cleaned, expected):
            if last_used_step is not None and candidate_step <= int(last_used_step):
                return False, None
            return True, candidate_step

    return False, None
