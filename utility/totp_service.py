"""Pluggable OTP provider interface with pyotp TOTP authenticator default.

Default provider: ``totp`` (Google/Microsoft Authenticator, Apple Passwords, Authy).
Future providers (e.g., ``email`` SMTP OTP or ``sms_demo``) can implement
``OtpProvider`` and register via ``register_provider()``, selected by ``OTP_PROVIDER``.
"""
from __future__ import annotations

import base64
import io
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Protocol, Tuple

import pyotp
import qrcode
import qrcode.image.svg

TOTP_INTERVAL = 30
DEFAULT_ISSUER = "BeyondPasswords"
DEFAULT_PROVIDER = "totp"


@dataclass(frozen=True)
class OtpPrepareResult:
    """Outcome of starting MFA during login."""

    ok: bool
    enrollment_required: bool = False
    error: Optional[str] = None


@dataclass(frozen=True)
class OtpVerifyResult:
    """Outcome of verifying a user-submitted OTP code."""

    ok: bool
    reason: Optional[str] = None  # 'not_configured', 'not_enrolled', 'invalid', 'replayed'


@dataclass(frozen=True)
class OtpGuidanceResult:
    """Response for POST /sendOTP across push/SMS/email/authenticator modes."""

    status_code: int
    message: str
    mode: str


class OtpProvider(Protocol):
    """Contract for OTP delivery/verification backends."""

    name: str
    supports_enrollment: bool

    def prepare(self, user: Any, userid: str) -> OtpPrepareResult: ...

    def verify(
        self, user: Any, userid: str, code: object, *, require_enrolled: bool = False
    ) -> OtpVerifyResult: ...

    def guidance(self, user: Any, userid: str) -> OtpGuidanceResult: ...

    def enrollment_payload(self, user: Any, userid: str) -> Tuple[int, Dict[str, Any]]: ...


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


class TotpAuthenticatorProvider:
    """RFC 6238 authenticator-app MFA provider backed by user-table TOTP state."""

    name = "totp"
    supports_enrollment = True

    def prepare(self, user: Any, userid: str) -> OtpPrepareResult:
        state = user.get_totp_state(userid)
        if not state["secret"]:
            secret = generate_secret()
            if not user.set_totp_secret(userid, secret, enabled=False):
                return OtpPrepareResult(
                    ok=False, error="Failed to initialize authenticator setup"
                )
            return OtpPrepareResult(ok=True, enrollment_required=True)
        return OtpPrepareResult(ok=True, enrollment_required=not state["enabled"])

    def verify(
        self, user: Any, userid: str, code: object, *, require_enrolled: bool = False
    ) -> OtpVerifyResult:
        state = user.get_totp_state(userid)
        if not state["secret"]:
            return OtpVerifyResult(ok=False, reason="not_configured")
        if require_enrolled and not state["enabled"]:
            return OtpVerifyResult(ok=False, reason="not_enrolled")

        ok, matched_step = verify_code(
            state["secret"], code, last_used_step=state["last_step"]
        )
        if not ok or matched_step is None:
            return OtpVerifyResult(ok=False, reason="invalid")
        if not user.mark_totp_verified(userid, matched_step):
            return OtpVerifyResult(ok=False, reason="replayed")
        return OtpVerifyResult(ok=True)

    def guidance(self, user: Any, userid: str) -> OtpGuidanceResult:
        state = user.get_totp_state(userid)
        if state["secret"] and state["enabled"]:
            return OtpGuidanceResult(
                status_code=200,
                message="Open your authenticator app to get your 6-digit code.",
                mode=self.name,
            )
        if state["secret"]:
            return OtpGuidanceResult(
                status_code=400,
                message="Complete authenticator app setup on your next login first.",
                mode=self.name,
            )
        return OtpGuidanceResult(
            status_code=404,
            message="Invalid User ID or Authenticator Not Enrolled",
            mode=self.name,
        )

    def enrollment_payload(self, user: Any, userid: str) -> Tuple[int, Dict[str, Any]]:
        state = user.get_totp_state(userid)
        if state["enabled"]:
            return 403, {
                "enrollment_required": False,
                "message": "Authenticator already enrolled",
            }
        if not state["secret"]:
            return 400, {"error": "Authenticator setup not initialized"}

        uri = build_provisioning_uri(state["secret"], userid)
        return 200, {
            "enrollment_required": True,
            "userid": userid,
            "issuer": get_issuer(),
            "manual_key": state["secret"],
            "otpauth_uri": uri,
            "qr_svg_data_url": qr_svg_data_url(uri),
        }


_PROVIDERS: Dict[str, Callable[[], OtpProvider]] = {
    "totp": TotpAuthenticatorProvider,
}


def register_provider(name: str, factory: Callable[[], OtpProvider]) -> None:
    """Register a custom OTP provider (e.g., future 'email' or 'sms_demo')."""
    key = name.strip().lower()
    if not key:
        raise ValueError("Provider name must be non-empty")
    _PROVIDERS[key] = factory


def get_otp_provider(name: Optional[str] = None) -> OtpProvider:
    """Resolve the active OTP provider from argument or ``OTP_PROVIDER`` env var."""
    key = (name if name is not None else os.getenv("OTP_PROVIDER", DEFAULT_PROVIDER)).strip().lower()
    if not key:
        key = DEFAULT_PROVIDER
    factory = _PROVIDERS.get(key)
    if factory is None:
        supported = ", ".join(sorted(_PROVIDERS))
        raise ValueError(
            f"Unsupported OTP_PROVIDER={key!r}. Registered providers: {supported}"
        )
    return factory()
