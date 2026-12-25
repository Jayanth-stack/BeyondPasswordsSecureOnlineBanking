"""claimed-employee GET /updateInfo writes; GET /approveUpdateInfo mutates; GET /sendOTP has no session gate.

Unique vs still-open PRs #253/#251/#249/#248/#245/#243/#241/#239/#237/#235/#233/#231/#229/#227/#225/#223/#221/#220/#218/#216/#214/#213/#211/#209:
those locked claimed-role GET/POST /loadEmployee /loadCustomer SSN dumps and 401s,
GET identity register/login/otp, GET modifyEmployee/getSystemLogs/getEmployee,
GET loadEmployee employee-session, and POST /updateInfo /approveUpdateInfo
/sendOTP happy paths on master. They never locked that claimed-employee GET
/updateInfo with a matching userid still writes (no usertype gate; POST sibling
of master customer POST), claimed-employee GET /approveUpdateInfo with a
matching userid still mutates (GET sibling of master POST; unlike claimed-customer
POST 403 and claimed-tier2 POST 403), or unauthenticated GET /sendOTP still
creates a Twilio verification (no session check at all; POST customer send is
on master).
"""
import importlib
import unittest
from unittest.mock import patch

import tests  # noqa: F401


def _load_app():
    with patch("twilio.rest.Client"):
        import app as app_module

        importlib.reload(app_module)
        app_module.app.config["TESTING"] = True
        return app_module


class EmployeeGetUpdateInfoApproveSendOtpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app_module = _load_app()
        cls.app = cls.app_module.app
        cls.client = cls.app.test_client()

    def setUp(self):
        with self.client.session_transaction() as sess:
            sess.clear()

    def _session(self, userid, usertype, emp_tier=None):
        with self.client.session_transaction() as sess:
            sess["userid"] = userid
            sess["usertype"] = usertype
            if emp_tier is not None:
                sess["emp_tier"] = emp_tier

    def test_claimed_employee_get_update_info_matching_userid_still_writes(self):
        # Gate is session userid+usertype present, then userid match. There is
        # no customer-only usertype check, so a GET CSRF as claimed-employee
        # still places an update-info request for the session userid.
        self._session("emp1", "employee", emp_tier=1)
        with patch("app.Customers") as customers_cls:
            customers_cls.return_value.update_info_reqest.return_value = (
                "Update Info Request Placed"
            )
            response = self.client.get(
                "/updateInfo",
                json={
                    "userid": "emp1",
                    "email": "a@b.com",
                    "contact_no": "1",
                    "address": "x",
                    "requester": "Customer",
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json()["message"], "Update Info Request Placed"
        )
        customers_cls.return_value.update_info_reqest.assert_called_once_with(
            "Customer", "emp1", "a@b.com", "1", "x"
        )

    def test_claimed_employee_get_approve_update_info_matching_userid_still_mutates(self):
        # GET is allowlisted. employee + emp_tier >= 2 with matching userid
        # still forwards to the helper — CSRF as GET is not a no-op.
        self._session("emp1", "employee", emp_tier=2)
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.approve_update_info.return_value = "Customer Updated"
            response = self.client.get(
                "/approveUpdateInfo",
                json={"userid": "emp1", "update_req_no": 9},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["message"], "Customer Updated")
        emp_cls.return_value.approve_update_info.assert_called_once_with("emp1", 9)

    def test_unauthenticated_get_send_otp_still_sends(self):
        # Route never reads session. GET CSRF with a body still looks up the
        # phone and creates a Twilio verification.
        with patch("app.Customers") as customers_cls, patch("app.twilio_client") as twilio:
            customers_cls.return_value.retrieve_phone_number.return_value = "+14155552671"
            twilio.verify.v2.services.return_value.verifications.create.return_value.sid = (
                "SM-get"
            )
            response = self.client.get(
                "/sendOTP",
                json={"userid": "cust1", "requester": "Customer"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["sid"], "SM-get")
        customers_cls.return_value.retrieve_phone_number.assert_called_once_with("cust1")
        twilio.verify.v2.services.return_value.verifications.create.assert_called_once()


if __name__ == "__main__":
    unittest.main()
