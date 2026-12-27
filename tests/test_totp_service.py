"""Unit and route tests for pyotp TOTP authenticator MFA and QR enrollment."""
import importlib
import unittest
from unittest.mock import patch

import pyotp

import tests  # noqa: F401 - installs mysql mocks and test env defaults
from utility import totp_service


class TotpServiceTests(unittest.TestCase):
    def test_generate_secret_and_provisioning_uri(self):
        secret = totp_service.generate_secret()
        self.assertGreaterEqual(len(secret), 32)
        uri = totp_service.build_provisioning_uri(secret, "alice", issuer="BeyondPasswords")
        self.assertTrue(uri.startswith("otpauth://totp/"))
        self.assertIn("alice", uri)
        self.assertIn("BeyondPasswords", uri)
        self.assertIn(secret, uri)

    def test_qr_svg_data_url_is_inline_svg(self):
        secret = totp_service.generate_secret()
        uri = totp_service.build_provisioning_uri(secret, "alice")
        data_url = totp_service.qr_svg_data_url(uri)
        self.assertTrue(data_url.startswith("data:image/svg+xml;base64,"))
        self.assertGreater(len(data_url), 200)

    def test_verify_code_accepts_valid_and_blocks_replay(self):
        secret = totp_service.generate_secret()
        now = 1_700_000_000.0
        code = pyotp.TOTP(secret, interval=totp_service.TOTP_INTERVAL).at(now)
        spaced_code = f"{code[:3]} {code[3:]}"

        ok, step = totp_service.verify_code(secret, spaced_code, now=now)
        self.assertTrue(ok)
        self.assertEqual(step, int(now // totp_service.TOTP_INTERVAL))

        # Replaying the exact same step must fail.
        replayed, rstep = totp_service.verify_code(secret, code, last_used_step=step, now=now)
        self.assertFalse(replayed)
        self.assertIsNone(rstep)

    def test_verify_code_rejects_invalid_and_malformed(self):
        secret = totp_service.generate_secret()
        self.assertEqual(totp_service.verify_code(secret, "12345"), (False, None))
        self.assertEqual(totp_service.verify_code(secret, "abcdef"), (False, None))
        self.assertEqual(totp_service.verify_code(None, "123456"), (False, None))
        self.assertEqual(totp_service.verify_code(secret, "000000", now=1_700_000_000.0), (False, None))


class TotpRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        importlib.reload(app_module)
        app_module.app.config["TESTING"] = True
        cls.app = app_module.app
        cls.client = cls.app.test_client()

    def setUp(self):
        with self.client.session_transaction() as sess:
            sess.clear()

    def test_first_login_enrolls_qr_then_locks_totp_setup(self):
        from utility.encrypt import encrypt

        secret = totp_service.generate_secret()
        with patch("app.Customers") as cust_cls:
            cust = cust_cls.return_value
            cust.retrieve_hashed_password.return_value = encrypt("pw")
            cust.get_totp_state.side_effect = [
                {"secret": None, "enabled": False, "last_step": None},  # /login
                {"secret": secret, "enabled": False, "last_step": None},  # /totp-setup
                {"secret": secret, "enabled": False, "last_step": None},  # /verify-otp
            ]
            cust.set_totp_secret.return_value = True
            cust.mark_totp_verified.return_value = True

            login = self.client.post(
                "/login", json={"userid": "alice", "password": "pw", "usertype": "customer"}
            )
            self.assertIn(login.status_code, (301, 302))
            cust.set_totp_secret.assert_called_once()

            setup = self.client.get("/totp-setup")
            self.assertEqual(setup.status_code, 200)
            body = setup.get_json()
            self.assertTrue(body["enrollment_required"])
            self.assertEqual(body["manual_key"], secret)
            self.assertTrue(body["qr_svg_data_url"].startswith("data:image/svg+xml;base64,"))

            code = pyotp.TOTP(secret, interval=30).now()
            verify = self.client.post("/verify-otp", json={"otp_code": code})
            self.assertIn(verify.status_code, (301, 302))
            cust.mark_totp_verified.assert_called_once()

            with self.client.session_transaction() as sess:
                self.assertEqual(sess.get("userid"), "alice")
                self.assertTrue(sess.get("mfa_verified"))

    def test_totp_setup_rejects_already_enrolled_user(self):
        with self.client.session_transaction() as sess:
            sess["pending_userid"] = "alice"
            sess["pending_usertype"] = "customer"
        with patch("app.Customers") as cust_cls:
            cust_cls.return_value.get_totp_state.return_value = {
                "secret": totp_service.generate_secret(),
                "enabled": True,
                "last_step": 100,
            }
            resp = self.client.get("/totp-setup")
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(resp.get_json()["enrollment_required"])

    def test_send_otp_returns_totp_guidance(self):
        with patch("app.Customers") as cust_cls:
            cust_cls.return_value.get_totp_state.return_value = {
                "secret": totp_service.generate_secret(),
                "enabled": True,
                "last_step": None,
            }
            resp = self.client.post("/sendOTP", json={"userid": "alice", "requester": "Customer"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["mode"], "totp")

    def test_verify_otp_rejects_replayed_code(self):
        import time

        secret = totp_service.generate_secret()
        now_step = int(time.time() // 30)
        code = pyotp.TOTP(secret, interval=30).now()
        with self.client.session_transaction() as sess:
            sess["pending_userid"] = "alice"
            sess["pending_usertype"] = "customer"
        with patch("app.Customers") as cust_cls:
            cust_cls.return_value.get_totp_state.return_value = {
                "secret": secret,
                "enabled": True,
                "last_step": now_step,
            }
            resp = self.client.post("/verify-otp", json={"otp_code": code})
        self.assertEqual(resp.status_code, 401)
        cust_cls.return_value.mark_totp_verified.assert_not_called()


class TotpModelQueryTests(unittest.TestCase):
    def test_customer_totp_queries_are_parameterized(self):
        import customer as customer_module

        customer_module.cursor.reset_mock()
        customer_module.db.reset_mock()
        customer_module.cursor.fetchone.return_value = ("SECRET123", 1, 555)
        customer_module.cursor.rowcount = 1
        c = customer_module.Customers()

        state = c.get_totp_state("alice")
        self.assertEqual(state, {"secret": "SECRET123", "enabled": True, "last_step": 555})
        self.assertEqual(customer_module.cursor.execute.call_args.args[1], ("alice",))

        self.assertTrue(c.set_totp_secret("alice", "NEWSECRET", enabled=False))
        self.assertEqual(customer_module.cursor.execute.call_args.args[1], ("NEWSECRET", 0, "alice"))

        self.assertTrue(c.mark_totp_verified("alice", 556))
        self.assertEqual(customer_module.cursor.execute.call_args.args[1], (556, "alice", 556))

    def test_employee_totp_queries_are_parameterized(self):
        import employee as employee_module

        employee_module.cursor.reset_mock()
        employee_module.db.reset_mock()
        employee_module.cursor.fetchone.return_value = ("EMPSECRET", 0, None)
        employee_module.cursor.rowcount = 1
        e = employee_module.Employee()

        state = e.get_totp_state("emp1")
        self.assertEqual(state, {"secret": "EMPSECRET", "enabled": False, "last_step": None})
        self.assertEqual(employee_module.cursor.execute.call_args.args[1], ("emp1",))

        self.assertTrue(e.set_totp_secret("emp1", "EMPSECRET2", enabled=True))
        self.assertEqual(employee_module.cursor.execute.call_args.args[1], ("EMPSECRET2", 1, "emp1"))

        self.assertTrue(e.mark_totp_verified("emp1", 700))
        self.assertEqual(employee_module.cursor.execute.call_args.args[1], (700, "emp1", 700))


class OtpProviderRegistryTests(unittest.TestCase):
    def test_default_provider_is_totp(self):
        with patch.dict("os.environ", {}, clear=False):
            provider = totp_service.get_otp_provider()
        self.assertEqual(provider.name, "totp")
        self.assertTrue(provider.supports_enrollment)

    def test_unknown_provider_raises_clear_error(self):
        with self.assertRaises(ValueError) as ctx:
            totp_service.get_otp_provider("nonexistent_provider")
        self.assertIn("nonexistent_provider", str(ctx.exception))
        self.assertIn("totp", str(ctx.exception))

    def test_custom_provider_can_be_registered(self):
        class StubEmailProvider:
            name = "email_stub"
            supports_enrollment = False

            def prepare(self, user, userid):
                return totp_service.OtpPrepareResult(ok=True, enrollment_required=False)

            def verify(self, user, userid, code, *, require_enrolled=False):
                return totp_service.OtpVerifyResult(ok=(code == "111222"))

            def guidance(self, user, userid):
                return totp_service.OtpGuidanceResult(200, "Email sent", self.name)

            def enrollment_payload(self, user, userid):
                return 404, {"enrollment_required": False}

        totp_service.register_provider("email_stub", StubEmailProvider)
        try:
            provider = totp_service.get_otp_provider("email_stub")
            self.assertEqual(provider.name, "email_stub")
            self.assertTrue(provider.verify(None, "alice", "111222").ok)
            self.assertFalse(provider.verify(None, "alice", "000000").ok)
        finally:
            totp_service._PROVIDERS.pop("email_stub", None)


if __name__ == "__main__":
    unittest.main()
