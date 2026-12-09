"""claimed-customer cannot modify employees; customer/tier1 cannot deactivate.

Unique vs still-open PRs #221/#220/#218/#216/#214: those locked claimed-tier1
GET/POST /modifyEmployee redirect, claimed-hr GET/POST /deactivateAccount 403
and /deactivateCustomer 401, claimed-employee GET/POST deactivate, claimed-admin
GET/POST deactivate, and claimed-customer GET /getEmployee 403. Master already
locks POST /modifyEmployee for customer, POST /deactivateAccount for
customer/tier1, and POST /deactivateCustomer for tier1. They never locked that
claimed-customer GET /modifyEmployee redirects, that claimed-customer GET
/deactivateAccount is 403, that claimed-customer GET/POST /deactivateCustomer
is 401 (usertype folded into the session check), that claimed-tier1 GET
/deactivateAccount is 403, or that claimed-tier1 GET /deactivateCustomer is 401.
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


_MODIFY_EMPLOYEE = {
    "userid": "cust1",
    "emp_id": "emp2",
    "last_name": "L",
    "middle_name": "",
    "first_name": "F",
    "contact_no": "1",
    "email_id": "a@b.com",
    "ssn": "1",
    "dob": "d",
    "address": "x",
    "tier": 2,
}


class CustomerModifyTier1DeactivateGateTests(unittest.TestCase):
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

    def test_claimed_customer_get_modify_employee_redirects(self):
        # customer omitted from ['admin', 'employee']; session before get_json.
        # Master locked POST; GET sibling still redirects and must not write.
        self._session("cust1", "customer")
        with patch("app.Employee") as emp_cls:
            response = self.client.get("/modifyEmployee", json=_MODIFY_EMPLOYEE)
        self.assertIn(response.status_code, (301, 302))
        emp_cls.return_value.update_account_info.assert_not_called()

    def test_claimed_customer_get_deactivate_account_is_403(self):
        # customer omitted from usertype=='tier2'; unlike POST /openNewAccount.
        self._session("cust1", "customer")
        with patch("app.Employee") as emp_cls:
            response = self.client.get(
                "/deactivateAccount",
                json={"userid": "cust1", "account_no": 10},
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.deactivate_account.assert_not_called()

    def test_claimed_customer_get_deactivate_customer_is_401(self):
        # Only usertype=='tier2'; customer is 401 (session check), unlike
        # /deactivateAccount which 403s after get_json.
        self._session("cust1", "customer")
        with patch("app.Employee") as emp_cls:
            response = self.client.get(
                "/deactivateCustomer",
                json={"userid": "cust1", "customer_id": "cust2"},
            )
        self.assertEqual(response.status_code, 401)
        emp_cls.return_value.deactivate_customer.assert_not_called()

    def test_claimed_customer_post_deactivate_customer_is_401(self):
        self._session("cust1", "customer")
        with patch("app.Employee") as emp_cls:
            response = self.client.post(
                "/deactivateCustomer",
                json={"userid": "cust1", "customer_id": "cust2"},
            )
        self.assertEqual(response.status_code, 401)
        emp_cls.return_value.deactivate_customer.assert_not_called()

    def test_claimed_tier1_get_deactivate_account_is_403(self):
        # Master locked POST /deactivateAccount for tier1; GET sibling is 403.
        # Unlike claimed-tier2, who is the only allowlisted usertype.
        self._session("emp1", "tier1", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            response = self.client.get(
                "/deactivateAccount",
                json={"userid": "emp1", "account_no": 10},
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.deactivate_account.assert_not_called()

    def test_claimed_tier1_get_deactivate_customer_is_401(self):
        # Master locked POST; GET still 401 because usertype is folded into
        # the session check (unlike /deactivateAccount 403 after get_json).
        self._session("emp1", "tier1", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            response = self.client.get(
                "/deactivateCustomer",
                json={"userid": "emp1", "customer_id": "cust1"},
            )
        self.assertEqual(response.status_code, 401)
        emp_cls.return_value.deactivate_customer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
