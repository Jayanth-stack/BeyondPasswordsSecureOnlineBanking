"""claimed-tier1 cannot modify employees; HR cannot deactivate accounts/customers.

Unique vs still-open PRs #220/#218/#216/#214/#213: those locked claimed-tier2
GET/POST /modifyEmployee redirect, claimed-employee GET/POST
/deactivateAccount 403, claimed-employee GET/POST /deactivateCustomer 401,
claimed-admin GET/POST /deactivateAccount 403, claimed-admin GET/POST
/deactivateCustomer 401, claimed-hr GET/POST /modifyEmployee, claimed-tier1
GET/POST /getEmployee 403, and claimed-hr GET /getEmployee 403. Master
already locks POST /modifyEmployee for customer, POST /deactivateAccount
for customer/tier1, POST /deactivateCustomer for tier1, and POST
/getEmployee for customer. They never locked that claimed-tier1 GET/POST
/modifyEmployee redirects (tier1 can modifyCustomer but is omitted from
admin/employee), that claimed-hr GET/POST /deactivateAccount is 403 (hr
can POST /updateEmployee), that claimed-hr GET/POST /deactivateCustomer
is 401 (usertype folded into the session check), or that claimed-customer
GET /getEmployee is 403 (GET sibling of master POST).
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


class Tier1ModifyHrDeactivateGateTests(unittest.TestCase):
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

    def test_claimed_tier1_get_modify_employee_redirects(self):
        # tier1 omitted from ['admin', 'employee']; session before get_json.
        # Unlike /modifyCustomer (tier1 allowed) and unlike claimed-employee.
        self._session("emp1", "tier1", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            response = self.client.get("/modifyEmployee", json=_MODIFY_EMPLOYEE)
        self.assertIn(response.status_code, (301, 302))
        emp_cls.return_value.update_account_info.assert_not_called()

    def test_claimed_tier1_post_modify_employee_redirects(self):
        self._session("emp1", "tier1", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            response = self.client.post("/modifyEmployee", json=_MODIFY_EMPLOYEE)
        self.assertIn(response.status_code, (301, 302))
        emp_cls.return_value.update_account_info.assert_not_called()

    def test_claimed_hr_get_deactivate_account_is_403(self):
        # hr omitted from usertype=='tier2'; unlike POST /updateEmployee.
        self._session("hr1", "hr")
        with patch("app.Employee") as emp_cls:
            response = self.client.get(
                "/deactivateAccount",
                json={"userid": "hr1", "account_no": 10},
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.deactivate_account.assert_not_called()

    def test_claimed_hr_post_deactivate_account_is_403(self):
        self._session("hr1", "hr")
        with patch("app.Employee") as emp_cls:
            response = self.client.post(
                "/deactivateAccount",
                json={"userid": "hr1", "account_no": 10},
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.deactivate_account.assert_not_called()

    def test_claimed_hr_get_deactivate_customer_is_401(self):
        # Only usertype=='tier2'; hr is 401 (session check), unlike
        # /deactivateAccount which 403s after get_json (#220 employee).
        self._session("hr1", "hr")
        with patch("app.Employee") as emp_cls:
            response = self.client.get(
                "/deactivateCustomer",
                json={"userid": "hr1", "customer_id": "cust1"},
            )
        self.assertEqual(response.status_code, 401)
        emp_cls.return_value.deactivate_customer.assert_not_called()

    def test_claimed_hr_post_deactivate_customer_is_401(self):
        self._session("hr1", "hr")
        with patch("app.Employee") as emp_cls:
            response = self.client.post(
                "/deactivateCustomer",
                json={"userid": "hr1", "customer_id": "cust1"},
            )
        self.assertEqual(response.status_code, 401)
        emp_cls.return_value.deactivate_customer.assert_not_called()

    def test_claimed_customer_get_get_employee_is_403(self):
        # GET sibling of master POST /getEmployee rejects customer; unlike
        # GET /getCustomer which 403s after session. claimed-tier1 GET
        # locked #218; claimed-tier2 GET locked #220.
        self._session("cust1", "customer")
        with patch("app.Employee") as emp_cls:
            response = self.client.get(
                "/getEmployee", json={"userid": "cust1", "emp_id": "emp1"}
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.get_employee_details.assert_not_called()


if __name__ == "__main__":
    unittest.main()
