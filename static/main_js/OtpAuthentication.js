const homeURL = '/';

function showOtpError(message) {
    const errorEl = document.getElementById('otpError');
    if (errorEl) {
        errorEl.textContent = message;
        errorEl.style.display = 'block';
    } else {
        alert('Error: ' + message);
    }
}

function clearOtpError() {
    const errorEl = document.getElementById('otpError');
    if (errorEl) {
        errorEl.textContent = '';
        errorEl.style.display = 'none';
    }
}

function loadTotpSetup() {
    fetch(homeURL + 'totp-setup', { method: 'GET', credentials: 'same-origin' })
        .then(response => {
            if (response.status === 401) {
                window.location.href = homeURL;
                return null;
            }
            if (!response.ok) {
                // Already enrolled — keep QR setup panel hidden.
                return null;
            }
            return response.json();
        })
        .then(data => {
            if (!data || !data.enrollment_required) {
                return;
            }
            const panel = document.getElementById('totpSetupPanel');
            const qrImg = document.getElementById('totpQrImage');
            const keyEl = document.getElementById('totpManualKey');
            const subtitle = document.getElementById('otpSubtitle');
            if (qrImg && data.qr_svg_data_url) {
                qrImg.src = data.qr_svg_data_url;
            }
            if (keyEl && data.manual_key) {
                keyEl.textContent = data.manual_key;
            }
            if (subtitle) {
                subtitle.textContent = 'Link your authenticator app once, then enter the 6-digit code to sign in.';
            }
            if (panel) {
                panel.style.display = 'block';
            }
        })
        .catch(() => {
            // Silently leave standard OTP entry visible if setup check fails.
        });
}

function submitOtp() {
    const otpInputField = document.getElementById('otp');
    const verifyButton = document.getElementById('verifyBtn');
    const userEnteredOTP = otpInputField.value.trim().replace(/[\s-]+/g, '');

    clearOtpError();
    if (!/^\d{6}$/.test(userEnteredOTP)) {
        showOtpError('Please enter a valid 6-digit code from your authenticator app.');
        return;
    }

    verifyButton.textContent = 'Verifying...';
    verifyButton.disabled = true;

    fetch(homeURL + 'verify-otp', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({ otp_code: userEnteredOTP }),
    })
    .then(response => {
        if (response.redirected) {
            window.location.href = response.url;
            return null;
        }
        return response.json();
    })
    .then(data => {
        if (data && !data.success) {
            throw new Error(data.error || 'Incorrect or expired code. Please try again.');
        }
    })
    .catch(error => {
        showOtpError(error.message);
    })
    .finally(() => {
        verifyButton.textContent = 'Verify Code';
        verifyButton.disabled = false;
    });
}

document.addEventListener('DOMContentLoaded', () => {
    loadTotpSetup();

    document.getElementById('verifyBtn').addEventListener('click', submitOtp);
    document.getElementById('otp').addEventListener('keydown', (event) => {
        if (event.key === 'Enter') {
            event.preventDefault();
            submitOtp();
        }
    });

    const copyBtn = document.getElementById('copyKeyBtn');
    if (copyBtn) {
        copyBtn.addEventListener('click', () => {
            const key = document.getElementById('totpManualKey').textContent;
            if (!key || !navigator.clipboard) {
                return;
            }
            navigator.clipboard.writeText(key).then(() => {
                copyBtn.textContent = 'Copied!';
                setTimeout(() => { copyBtn.textContent = 'Copy'; }, 1500);
            });
        });
    }
});
