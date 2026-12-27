"""Regression tests for the consolidated security and auth baseline fixes."""
import importlib
import os
import pathlib
import unittest
from unittest.mock import MagicMock, patch

import tests  # noqa: F401 - installs mysql mocks and test env defaults


def _load_app():
    with patch("twilio.rest.Client"):
        import app as app_module

        importlib.reload(app_module)
        app_module.app.config["TESTING"] = True
        return app_module


class SecurityBaselineRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app_module = _load_app()
        cls.app = cls.app_module.app
        cls.client = cls.app.test_client()

    def setUp(self):
        with self.client.session_transaction() as sess:
            sess.clear()

    def test_register_customer_checks_ssn_not_email(self):
        with patch("app.Customers") as cust_cls:
            cust = cust_cls.return_value
            cust.check_user_id.return_value = 0
            cust.check_existing_contact.return_value = 0
            cust.check_existing_email.return_value = 0
            cust.check_existing_ssn.return_value = 1
            resp = self.client.post(
                "/registerCustomer",
                json={
                    "empid": "emp1",
                    "userid": "alice",
                    "password": "pw",
                    "email": "alice@example.com",
                    "firstname": "A",
                    "midname": "",
                    "lastname": "B",
                    "phone": "4155552671",
                    "dob": "2000-01-01",
                    "ssn": "123456789",
                    "address": "1 Main St",
                },
            )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["message"], "SSN already registered")
        cust.check_existing_ssn.assert_called_once_with("123456789")
        cust.check_existing_email.assert_called_once_with("alice@example.com")

    def test_login_stages_pending_mfa_and_verify_promotes(self):
        from utility.encrypt import encrypt

        with patch("app.Customers") as cust_cls, patch("app.twilio_client") as twilio:
            cust = cust_cls.return_value
            cust.retrieve_hashed_password.return_value = encrypt("pw")
            cust.retrieve_phone_number.return_value = "+14155552671"
            twilio.verify.v2.services.return_value.verifications.create.return_value = MagicMock()
            twilio.verify.v2.services.return_value.verification_checks.create.return_value.status = "approved"

            login_resp = self.client.post(
                "/login",
                json={"userid": "alice", "password": "pw", "usertype": "customer"},
            )
            self.assertIn(login_resp.status_code, (301, 302))
            with self.client.session_transaction() as sess:
                self.assertNotIn("userid", sess)
                self.assertNotIn("usertype", sess)
                self.assertEqual(sess.get("pending_userid"), "alice")
                self.assertEqual(sess.get("pending_usertype"), "customer")

            verify_resp = self.client.post("/verify-otp", json={"otp_code": "123456"})
            self.assertIn(verify_resp.status_code, (301, 302))
            with self.client.session_transaction() as sess:
                self.assertEqual(sess.get("userid"), "alice")
                self.assertEqual(sess.get("usertype"), "customer")
                self.assertTrue(sess.get("mfa_verified"))
                self.assertNotIn("pending_userid", sess)

    def test_login_fails_closed_when_twilio_errors(self):
        from twilio.base.exceptions import TwilioRestException
        from utility.encrypt import encrypt

        with patch("app.Customers") as cust_cls, patch("app.twilio_client") as twilio:
            cust = cust_cls.return_value
            cust.retrieve_hashed_password.return_value = encrypt("pw")
            cust.retrieve_phone_number.return_value = "+14155552671"
            twilio.verify.v2.services.return_value.verifications.create.side_effect = TwilioRestException(
                500, "/verifications", "boom"
            )
            resp = self.client.post(
                "/login",
                json={"userid": "alice", "password": "pw", "usertype": "customer"},
            )
        self.assertEqual(resp.status_code, 500)
        with self.client.session_transaction() as sess:
            self.assertNotIn("userid", sess)
            self.assertNotIn("pending_userid", sess)

    def test_otp_access_returns_verified_json(self):
        with patch("app.Customers") as cust_cls, patch("app.twilio_client") as twilio:
            cust_cls.return_value.retrieve_phone_number.return_value = "+14155552671"
            twilio.verify.v2.services.return_value.verification_checks.create.return_value.status = "approved"
            resp = self.client.post(
                "/OTPAccess",
                json={"userid": "alice", "otp": "654321", "requester": "Customer"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["message"], "verified")

    def test_approve_request_emp_rejects_customer(self):
        with self.client.session_transaction() as sess:
            sess["userid"] = "alice"
            sess["usertype"] = "customer"
        with patch("app.Customers") as cust_cls:
            resp = self.client.post(
                "/approveRequestEmp",
                json={"userid": "alice", "transaction_no": 1},
            )
        self.assertEqual(resp.status_code, 403)
        cust_cls.return_value.fund_transfers.assert_not_called()

    def test_approve_request_emp_rejects_invalid_employee_tier(self):
        with self.client.session_transaction() as sess:
            sess["userid"] = "ghost_emp"
            sess["usertype"] = "tier2"
            sess["emp_tier"] = 2
        with patch("app.Employee") as emp_cls, patch("app.Customers") as cust_cls:
            emp_cls.return_value.get_employee_tier.return_value = "None"
            resp = self.client.post(
                "/approveRequestEmp",
                json={"userid": "ghost_emp", "transaction_no": 1},
            )
        self.assertEqual(resp.status_code, 403)
        cust_cls.return_value.fund_transfers.assert_not_called()

    def test_deny_request_allows_tier2_employee(self):
        with self.client.session_transaction() as sess:
            sess["userid"] = "emp2"
            sess["usertype"] = "tier2"
            sess["emp_tier"] = 2
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.deny_funds_requested.return_value = "Request Cancelled"
            resp = self.client.post(
                "/denyRequest",
                json={"userid": "emp2", "transaction_no": 42},
            )
        self.assertEqual(resp.status_code, 200)
        emp_cls.return_value.deny_funds_requested.assert_called_once_with("emp2", 42)

    def test_deactivate_employee_passes_actor_userid(self):
        with self.client.session_transaction() as sess:
            sess["userid"] = "admin1"
            sess["usertype"] = "admin"
            sess["emp_tier"] = 3
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.deactivate_employee.return_value = "Employee deactivated"
            resp = self.client.post(
                "/deactivateEmployee",
                json={"userid": "admin1", "emp_id": "emp9"},
            )
        self.assertEqual(resp.status_code, 200)
        emp_cls.return_value.deactivate_employee.assert_called_once_with("admin1", "emp9")

    def test_approve_and_deny_update_info_allow_tier2_and_admin(self):
        for role, tier in (("tier2", 2), ("admin", 3)):
            with self.client.session_transaction() as sess:
                sess["userid"] = f"u_{role}"
                sess["usertype"] = role
                sess["emp_tier"] = tier
            with patch("app.Employee") as emp_cls:
                emp_cls.return_value.approve_update_info.return_value = "Customer Updated"
                emp_cls.return_value.deny_update_info.return_value = "Done"
                r1 = self.client.post(
                    "/approveUpdateInfo",
                    json={"userid": f"u_{role}", "update_req_no": 7},
                )
                r2 = self.client.post(
                    "/denyUpdateInfo",
                    json={"userid": f"u_{role}", "update_req_no": 7},
                )
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)

    def test_mutating_routes_reject_get(self):
        for path in (
            "/login",
            "/verify-otp",
            "/OTPAccess",
            "/registerCustomer",
            "/registerEmployee",
            "/fundTransfer",
            "/requestFunds",
            "/depositAmount",
            "/withdrawAmount",
            "/approveRequest",
            "/approveRequestEmp",
            "/denyRequest",
            "/getCashierCheque",
            "/depositCheck",
            "/updateInfo",
            "/approveUpdateInfo",
            "/denyUpdateInfo",
            "/modifyCustomer",
            "/modifyEmployee",
            "/deactivateAccount",
            "/deactivateCustomer",
            "/deactivateEmployee",
            "/sendOTP",
            "/resetPassword",
            "/logout",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 405)

    def test_redirect_scheme_matches_cookie_secure(self):
        expected = "https" if self.app.config["SESSION_COOKIE_SECURE"] else "http"
        self.assertEqual(self.app_module._redirect_scheme, expected)


class SecurityBaselineHelperTests(unittest.TestCase):
    def test_crypto_receipt_requires_secret_at_use_time_not_import(self):
        import utility.crypto_receipt as cr

        with patch.dict(os.environ, {}, clear=True):
            reloaded = importlib.reload(cr)
            with self.assertRaises(ValueError):
                reloaded.generate_receipt({"a": 1})
        importlib.reload(cr)

    def test_is_successful_transfer_accepts_signed_receipt(self):
        from utility.crypto_receipt import generate_receipt, is_successful_transfer

        receipt = generate_receipt({"transaction_no": -1, "amount": 10.0})
        self.assertTrue(is_successful_transfer("done"))
        self.assertTrue(is_successful_transfer(receipt))
        self.assertFalse(is_successful_transfer({"transaction_no": -1}))
        self.assertFalse(is_successful_transfer("Insufficient Balance"))

    def test_encrypt_ssn_requires_env_salt(self):
        from utility.encrypt import encrypt_ssn

        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                encrypt_ssn("123456789")

    def test_frontend_js_has_no_broken_route_typos(self):
        js_dir = pathlib.Path(__file__).resolve().parent.parent / "static" / "main_js"
        for js_file in js_dir.glob("*.js"):
            content = js_file.read_text(encoding="utf-8")
            self.assertNotIn("resetpPassword", content, js_file.name)
            self.assertNotIn("'verifyOTP'", content, js_file.name)
            self.assertNotIn('"verifyOTP"', content, js_file.name)

    def test_fund_transfers_minus_one_missing_txn_row_succeeds(self):
        import customer as customer_module

        customer_module.cursor.reset_mock()
        customer_module.db.reset_mock()
        customer_module.cursor.fetchall.side_effect = [
            [(1,)],
            [],
            [(100.0, 1, "savings")],
        ]
        result = customer_module.Customers().fund_transfers(1, 2, 10.0, -1)
        self.assertIsInstance(result, dict)
        self.assertIn("signature", result)

    def test_deposit_check_consumes_cheque_on_signed_receipt(self):
        import customer as customer_module
        from utility.crypto_receipt import generate_receipt

        customer_module.cursor.reset_mock()
        customer_module.db.reset_mock()
        customer_module.cursor.fetchall.side_effect = None
        customer_module.cursor.fetchall.return_value = [(20, 10, 50.0, 1)]
        receipt = generate_receipt({"transaction_no": -1, "amount": 50.0})
        c = customer_module.Customers()
        with patch.object(c, "fund_transfers", return_value=receipt):
            self.assertEqual(c.deposit_check("alice", 7), "Success")
        sql_calls = [call.args[0] for call in customer_module.cursor.execute.call_args_list]
        self.assertTrue(any("UPDATE Cheque SET active=0" in s for s in sql_calls))

    def test_employee_deactivate_customer_parameterizes_string_id(self):
        import employee as employee_module

        employee_module.cursor.reset_mock()
        employee_module.db.reset_mock()
        emp = employee_module.Employee()
        with patch.object(emp, "get_employee_tier", return_value=2), patch.object(
            emp, "getTier2_emp", return_value="t2"
        ), patch("employee.Customers") as cust_cls:
            cust_cls.return_value.check_user_id.return_value = 1
            self.assertEqual(emp.deactivate_customer("t2", "alice_str"), "Customer deactivated")
        calls = employee_module.cursor.execute.call_args_list
        self.assertTrue(any(c.args[1] == ("alice_str",) for c in calls))

    def test_employee_approve_update_info_allows_tier3_admin(self):
        import employee as employee_module

        employee_module.cursor.reset_mock()
        employee_module.db.reset_mock()
        employee_module.cursor.fetchall.return_value = [
            ("Customer", "alice", "555", "a@example.com", "1 Main")
        ]
        emp = employee_module.Employee()
        with patch.object(emp, "get_employee_tier", return_value=3), patch.object(
            emp, "getTier2_emp", return_value="t2"
        ):
            self.assertEqual(emp.approve_update_info("admin1", 3), "Customer Updated")


if __name__ == "__main__":
    unittest.main()
