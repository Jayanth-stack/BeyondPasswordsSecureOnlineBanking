"""claimed-tier1/admin POST /loadEmployee dumps SSN; claimed-employee POST /loadCustomer is 401.

Unique vs still-open PRs #248/#245/#243/#241/#239/#237/#235/#233/#231/#229/#227/#225/#223/#221/#220/#218/#216/#214/#213/#211:
those locked claimed-tier1 GET /loadEmployee dumps SSN, claimed-admin GET
/loadEmployee dumps SSN, claimed-employee GET /loadCustomer 401, claimed-tier1
GET /loadCustomer 401, claimed-tier2 GET /loadCustomer 401, claimed-admin POST
/loadCustomer 401, claimed-hr GET/POST /loadCustomer 401, claimed-hr GET
/loadEmployee 401, and claimed-customer GET /loadEmployee 401. Master locked
unauthenticated POST /loadCustomer 401, claimed-tier1 POST /loadCustomer 401,
and claimed-tier2 POST /loadEmployee. They never locked that claimed-tier1
POST /loadEmployee still dumps session SSN (POST sibling of GET #229),
claimed-admin POST /loadEmployee still dumps session SSN (POST sibling of GET
#211), or claimed-employee POST /loadCustomer is 401 (POST sibling of GET
#211; employee dumps SSN on /loadEmployee).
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


class Tier1AdminPostLoadEmployeeEmployeePostLoadCustomerTests(unittest.TestCase):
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

    def test_claimed_tier1_post_load_employee_dumps_ssn(self):
        # Gate is admin/employee/tier1/tier2. GET sibling locked #229; master
        # locked POST for tier2, not tier1. A POST CSRF still dumps session SSN.
        self._session("emp1", "tier1", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.get_employee_details.return_value = {
                "ssn": "999887777",
                "tier": 1,
            }
            emp_cls.return_value.fund_transfer_requests.return_value = "None"
            emp_cls.return_value.update_info_request_list.return_value = 0
            response = self.client.post("/loadEmployee", json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["Info"]["ssn"], "999887777")
        emp_cls.return_value.get_employee_details.assert_called_once_with("emp1")

    def test_claimed_admin_post_load_employee_dumps_ssn(self):
        # Admin is allowlisted. GET sibling locked #211. Unlike claimed-hr GET
        # /loadEmployee 401, POST still dumps session SSN.
        self._session("admin1", "admin", emp_tier=3)
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.get_employee_details.return_value = {
                "ssn": "111223333",
                "tier": 3,
            }
            emp_cls.return_value.fund_transfer_requests.return_value = "None"
            emp_cls.return_value.update_info_request_list.return_value = 0
            response = self.client.post("/loadEmployee", json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["Info"]["ssn"], "111223333")
        emp_cls.return_value.get_employee_details.assert_called_once_with("admin1")

    def test_claimed_employee_post_load_customer_is_401(self):
        # Gate is usertype == 'customer'. GET locked #211; claimed-admin POST
        # locked #248; claimed-hr POST locked #245; master locked claimed-tier1
        # POST. Employee dumps SSN on /loadEmployee but cannot read a customer
        # dashboard.
        self._session("emp1", "employee", emp_tier=1)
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
