"""claimed-employee cannot deactivate accounts/customers; tier2 cannot modify employees.

Unique vs still-open PRs #218/#216/#214/#213: those locked claimed-admin
GET/POST /deactivateAccount 403, claimed-admin GET/POST /deactivateCustomer
401, claimed-hr GET/POST /modifyEmployee redirect, claimed-tier1 GET/POST
/getEmployee 403, and claimed-hr POST /deactivateEmployee 403. Master already
locks POST /deactivateAccount for customer/tier1, POST /deactivateCustomer
for tier1, POST /getEmployee for tier2, and POST /modifyEmployee for
customer. They never locked that claimed-employee GET/POST /deactivateAccount
is 403 (employee can open accounts and getEmployee), that claimed-employee
GET/POST /deactivateCustomer is 401 (usertype folded into the session
check), that claimed-tier2 GET/POST /modifyEmployee redirects (tier2 can
deactivate accounts but is omitted from admin/employee), or that
claimed-tier2 GET /getEmployee is 403 (POST-only is on master).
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
    "userid": "emp1",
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


class EmployeeDeactivateTier2ModifyGateTests(unittest.TestCase):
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

    def test_claimed_employee_get_deactivate_account_is_403(self):
        # employee is omitted from usertype=='tier2'; unlike openNewAccount.
        self._session("emp1", "employee", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            response = self.client.get(
                "/deactivateAccount",
                json={"userid": "emp1", "account_no": 10},
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.deactivate_account.assert_not_called()

    def test_claimed_employee_post_deactivate_account_is_403(self):
        self._session("emp1", "employee", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            response = self.client.post(
                "/deactivateAccount",
                json={"userid": "emp1", "account_no": 10},
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.deactivate_account.assert_not_called()

    def test_claimed_employee_get_deactivate_customer_is_401(self):
        # Only usertype=='tier2'; employee is 401 (session check), unlike
        # /deactivateAccount which 403s after get_json (#216 admin).
        self._session("emp1", "employee", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            response = self.client.get(
                "/deactivateCustomer",
                json={"userid": "emp1", "customer_id": "cust1"},
            )
        self.assertEqual(response.status_code, 401)
        emp_cls.return_value.deactivate_customer.assert_not_called()

    def test_claimed_employee_post_deactivate_customer_is_401(self):
        self._session("emp1", "employee", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            response = self.client.post(
                "/deactivateCustomer",
                json={"userid": "emp1", "customer_id": "cust1"},
            )
        self.assertEqual(response.status_code, 401)
        emp_cls.return_value.deactivate_customer.assert_not_called()

    def test_claimed_tier2_get_modify_employee_redirects(self):
        # tier2 omitted from ['admin', 'employee']; session before get_json.
        # Unlike claimed-employee self-write and unlike /deactivateAccount.
        self._session("emp1", "tier2", emp_tier=2)
        with patch("app.Employee") as emp_cls:
            response = self.client.get("/modifyEmployee", json=_MODIFY_EMPLOYEE)
        self.assertIn(response.status_code, (301, 302))
        emp_cls.return_value.update_account_info.assert_not_called()

    def test_claimed_tier2_post_modify_employee_redirects(self):
        self._session("emp1", "tier2", emp_tier=2)
        with patch("app.Employee") as emp_cls:
            response = self.client.post("/modifyEmployee", json=_MODIFY_EMPLOYEE)
        self.assertIn(response.status_code, (301, 302))
        emp_cls.return_value.update_account_info.assert_not_called()

    def test_claimed_tier2_get_get_employee_is_403(self):
        # GET sibling of master POST /getEmployee rejects tier2; unlike
        # GET /getCustomer which allows tier2. claimed-tier1 GET locked #218.
        self._session("emp1", "tier2", emp_tier=2)
        with patch("app.Employee") as emp_cls:
            response = self.client.get(
                "/getEmployee", json={"userid": "emp1", "emp_id": "emp2"}
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.get_employee_details.assert_not_called()


if __name__ == "__main__":
    unittest.main()
