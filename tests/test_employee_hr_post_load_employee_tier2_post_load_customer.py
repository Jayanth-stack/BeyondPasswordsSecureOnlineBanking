"""claimed-employee POST /loadEmployee dumps SSN; claimed-hr POST is 401; claimed-tier2 POST /loadCustomer is 401.

Unique vs still-open PRs #249/#248/#245/#243/#241/#239/#237/#235/#233/#231/#229/#227/#225/#223/#221/#220/#218/#216/#214/#213/#211:
those locked claimed-tier1/admin POST /loadEmployee dumps SSN, claimed-tier1 GET
/loadEmployee dumps SSN, claimed-admin GET /loadEmployee dumps SSN, claimed-hr
GET /loadEmployee 401, claimed-employee GET /loadCustomer 401, claimed-employee
POST /loadCustomer 401, claimed-tier2 GET /loadCustomer 401, claimed-admin POST
/loadCustomer 401, claimed-hr GET/POST /loadCustomer 401, and claimed-customer
GET /loadEmployee 401. Master locked unauthenticated POST /loadCustomer 401,
claimed-tier1 POST /loadCustomer 401, claimed-customer POST /loadEmployee 401,
and claimed-tier2 POST /loadEmployee. They never locked that claimed-employee
POST /loadEmployee still dumps session SSN (employee is allowlisted; POST
sibling of GET employee-session #209), claimed-hr POST /loadEmployee is 401
(POST sibling of GET #211; hr is omitted unlike /updateEmployee), or
claimed-tier2 POST /loadCustomer is 401 (POST sibling of GET #248; unlike
claimed-tier2 GET /loadEmployee which dumps SSN).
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


class EmployeeHrPostLoadEmployeeTier2PostLoadCustomerTests(unittest.TestCase):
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

    def test_claimed_employee_post_load_employee_dumps_ssn(self):
        # Gate is admin/employee/tier1/tier2. GET employee-session locked #209;
        # #249 locked POST for tier1/admin; master locked POST for tier2. A POST
        # CSRF as claimed-employee still dumps session SSN.
        self._session("emp1", "employee", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.get_employee_details.return_value = {
                "ssn": "888776666",
                "tier": 1,
            }
            emp_cls.return_value.fund_transfer_requests.return_value = "None"
            emp_cls.return_value.update_info_request_list.return_value = 0
            response = self.client.post("/loadEmployee", json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["Info"]["ssn"], "888776666")
        emp_cls.return_value.get_employee_details.assert_called_once_with("emp1")

    def test_claimed_hr_post_load_employee_is_401(self):
        # hr is omitted from admin/employee/tier1/tier2. GET sibling locked #211.
        # Unlike claimed-hr POST /updateEmployee (allowlisted), dashboard POST
        # is 401 and does not call the helper.
        self._session("hr1", "hr", emp_tier=2)
        with patch("app.Employee") as emp_cls:
            response = self.client.post("/loadEmployee", json={})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.get_json()["message"],
            "Unauthorized access or session expired",
        )
        emp_cls.assert_not_called()

    def test_claimed_tier2_post_load_customer_is_401(self):
        # Gate is usertype == 'customer'. GET locked #248; claimed-employee POST
        # locked #249; claimed-admin POST locked #248; master locked claimed-tier1
        # POST. Claimed-tier2 GET /loadEmployee dumps SSN but cannot read a
        # customer dashboard.
        self._session("emp2", "tier2", emp_tier=2)
        with patch("app.Customers") as customers_cls:
            response = self.client.post("/loadCustomer", json={})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.get_json()["message"],
            "Unauthorized access or session expired",
        )
        customers_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
