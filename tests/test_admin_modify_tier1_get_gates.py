"""claimed-admin GET still rewrites PII; tier1 GET still dumps PII.

Unique vs still-open PRs #231/#229/#227/#225/#223/#221/#220/#218/#216/#214/#213:
those locked claimed-tier1 GET /modifyCustomer writes (matching userid),
claimed-customer GET /modifyCustomer 403, claimed-employee GET /getCustomer
dumps SSN, claimed-tier2 GET /getCustomer dumps SSN, claimed-admin GET
/getCustomer 403, claimed-customer GET /getCustomer 403, claimed-employee
POST /deactivateEmployee 403, claimed-customer POST /deactivateEmployee 403,
and claimed-hr POST /deactivateEmployee 403 (master locked usertype=tier2).
They never locked that claimed-admin GET /modifyCustomer still writes another
customer's PII even with a mismatched userid (admin bypasses the userid match;
GET sibling of master POST; unlike claimed-customer 403 and unlike
claimed-tier1 which needed a matching userid), that claimed-employee GET
/modifyCustomer with a mismatched userid is 403 (the OR-admin bypass is
admin-only), that claimed-tier1 GET /getCustomer still dumps customer SSN
(tier1 is allowlisted; unlike claimed-admin 403), or that claimed-tier1 POST
/deactivateEmployee is 403 (admin-only; matching session userid does not
OR-open the gate the way /updateEmployee does).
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
    "userid": "emp9",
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


class AdminModifyTier1GetGateTests(unittest.TestCase):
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

    def test_claimed_admin_get_modify_customer_mismatch_writes_pii(self):
        # admin is allowlisted and bypasses the userid match (unlike
        # claimed-customer GET /modifyCustomer 403 and unlike claimed-tier1
        # GET which still required session userid == values['userid']).
        # GET sibling of master POST; a GET CSRF still rewrites PII.
        self._session("admin1", "admin")
        with patch("app.Customers") as customers_cls:
            customers_cls.return_value.update_account_info.return_value = "updated"
            response = self.client.get("/modifyCustomer", json=_MODIFY_CUSTOMER)
        self.assertEqual(response.status_code, 200)
        customers_cls.return_value.update_account_info.assert_called_once_with(
            "cust2", "L", "", "F", "1", "a@b.com", "1", "d", "x",
        )

    def test_claimed_employee_get_modify_customer_mismatch_is_403(self):
        # employee is allowlisted, but the userid gate is session match OR
        # admin — a mismatched userid is 403 (unlike claimed-admin above).
        self._session("emp1", "employee", emp_tier=1)
        with patch("app.Customers") as customers_cls:
            response = self.client.get("/modifyCustomer", json=_MODIFY_CUSTOMER)
        self.assertEqual(response.status_code, 403)
        customers_cls.return_value.update_account_info.assert_not_called()

    def test_claimed_tier1_get_get_customer_dumps_pii(self):
        # tier1 is allowlisted (unlike claimed-admin GET /getCustomer 403).
        # GET sibling of master POST; a GET CSRF still returns customer SSN.
        self._session("emp1", "tier1", emp_tier=1)
        with patch("app.Customers") as customers_cls:
            customers_cls.return_value.get_all_account.return_value = {}
            customers_cls.return_value.get_customer_details.return_value = {
                "ssn": "111223333",
                "first_name": "Pat",
            }
            response = self.client.get(
                "/getCustomer",
                json={"userid": "emp1", "customer_id": "cust9"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["Info"]["ssn"], "111223333")
        customers_cls.return_value.get_customer_details.assert_called_once_with("cust9")

    def test_claimed_tier1_post_deactivate_employee_is_403(self):
        # admin-only; employee POST locked #231; customer POST locked #229;
        # hr POST locked #213; master locked usertype=tier2. Matching session
        # userid does not OR-open this gate (unlike POST /updateEmployee).
        self._session("emp1", "tier1", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            response = self.client.post(
                "/deactivateEmployee",
                json={"userid": "emp1", "emp_id": "emp2"},
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.deactivate_employee.assert_not_called()


if __name__ == "__main__":
    unittest.main()
