"""claimed-tier1 GET still rewrites PII; tier2 GET still dumps PII.

Unique vs still-open PRs #229/#227/#223/#221/#220/#218/#216/#214/#213/#211: those
locked claimed-customer GET /modifyCustomer 403, claimed-customer GET
/getCustomer 403, claimed-admin GET /getCustomer 403, claimed-employee GET
/getCustomer dumps SSN, claimed-customer GET /loadEmployee 401, claimed-tier1
GET /loadEmployee dumps SSN, claimed-admin GET /loadEmployee dumps SSN, and
claimed-customer POST /deactivateEmployee 403 (hr POST locked #213; master
locked usertype=tier2). They never locked that claimed-tier1 GET
/modifyCustomer still writes another customer's PII (tier1 is allowlisted;
GET sibling of master POST; unlike claimed-customer 403), that claimed-tier2
GET /getCustomer still dumps customer SSN (tier2 is allowlisted; unlike
claimed-admin 403), that claimed-tier2 GET /loadEmployee still dumps session
SSN (tier2 is allowlisted; unlike claimed-customer 401), or that
claimed-employee POST /deactivateEmployee is 403 (admin-only; matching
session userid does not OR-open the gate the way /updateEmployee does).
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


_MODIFY_CUSTOMER = {
    "userid": "emp1",
    "customer_id": "cust2",
    "last_name": "L",
    "middle_name": "",
    "first_name": "F",
    "contact_no": "1",
    "email_id": "a@b.com",
    "ssn": "1",
    "dob": "d",
    "address": "x",
}


class Tier1ModifyTier2GetGateTests(unittest.TestCase):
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

    def test_claimed_tier1_get_modify_customer_writes_pii(self):
        # tier1 is allowlisted (unlike claimed-customer GET /modifyCustomer 403).
        # Gate is session userid match OR admin — customer_id is not the owner.
        # GET sibling of master POST; a GET CSRF still rewrites PII.
        self._session("emp1", "tier1", emp_tier=1)
        with patch("app.Customers") as customers_cls:
            customers_cls.return_value.update_account_info.return_value = "updated"
            response = self.client.get("/modifyCustomer", json=_MODIFY_CUSTOMER)
        self.assertEqual(response.status_code, 200)
        customers_cls.return_value.update_account_info.assert_called_once_with(
            "cust2", "L", "", "F", "1", "a@b.com", "1", "d", "x",
        )

    def test_claimed_tier2_get_get_customer_dumps_pii(self):
        # tier2 is allowlisted (unlike claimed-admin GET /getCustomer 403).
        # GET sibling of master POST; a GET CSRF still returns customer SSN.
        self._session("emp2", "tier2", emp_tier=2)
        with patch("app.Customers") as customers_cls:
            customers_cls.return_value.get_all_account.return_value = {}
            customers_cls.return_value.get_customer_details.return_value = {
                "ssn": "111223333",
                "first_name": "Pat",
            }
            response = self.client.get(
                "/getCustomer",
                json={"userid": "emp2", "customer_id": "cust9"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["Info"]["ssn"], "111223333")
        customers_cls.return_value.get_customer_details.assert_called_once_with("cust9")

    def test_claimed_tier2_get_load_employee_dumps_ssn(self):
        # tier2 is allowlisted (unlike claimed-customer GET /loadEmployee 401).
        # GET sibling of master POST; a GET CSRF still dumps session SSN.
        self._session("emp2", "tier2", emp_tier=2)
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.get_employee_details.return_value = {
                "ssn": "999887777",
                "tier": 2,
            }
            emp_cls.return_value.fund_transfer_requests.return_value = "None"
            emp_cls.return_value.update_info_request_list.return_value = 0
            response = self.client.get("/loadEmployee")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["Info"]["ssn"], "999887777")
        emp_cls.return_value.get_employee_details.assert_called_once_with("emp2")

    def test_claimed_employee_post_deactivate_employee_is_403(self):
        # admin-only; customer POST locked #229; hr POST locked #213; master
        # locked usertype=tier2. Matching session userid does not OR-open this
        # gate (unlike POST /updateEmployee). GET is 405.
        self._session("emp1", "employee", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            response = self.client.post(
                "/deactivateEmployee",
                json={"userid": "emp1", "emp_id": "emp2"},
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.deactivate_employee.assert_not_called()


if __name__ == "__main__":
    unittest.main()
