"""claimed-customer cannot rewrite PII; employee GET still dumps customer PII.

Unique vs still-open PRs #227/#223/#221/#220/#218/#216/#214/#213/#211: those locked
claimed-customer GET /getCustomer 403, GET /modifyEmployee redirect, GET
/deactivateAccount 403, claimed-admin GET /getCustomer 403, claimed-employee
GET /getEmployee coworker PII, claimed-admin GET /getEmployee coworker PII,
claimed-customer GET /loadEmployee 401, claimed-hr GET /loadEmployee 401,
claimed-admin GET /loadEmployee SSN dump, and claimed-hr POST
/deactivateEmployee 403. Master already locks POST /modifyCustomer for a
customer session, POST /getCustomer for employee, POST /loadEmployee for
tier2, and POST /deactivateEmployee for tier2. They never locked that
claimed-customer GET /modifyCustomer is 403, that claimed-employee GET
/getCustomer still dumps another customer's PII (employee is allowlisted;
unlike claimed-admin 403), that claimed-tier1 GET /loadEmployee still dumps
SSN (tier1 is allowlisted; unlike claimed-customer 401), or that
claimed-customer POST /deactivateEmployee is 403 (admin-only; GET is 405).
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
    "userid": "cust1",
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


class CustomerModifyEmployeeGetGateTests(unittest.TestCase):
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

    def test_claimed_customer_get_modify_customer_is_403(self):
        # customer omitted from ['admin', 'employee', 'tier1', 'tier2'];
        # usertype gate runs before required-field parse. Master locked POST.
        self._session("cust1", "customer")
        with patch("app.Customers") as customers_cls:
            response = self.client.get("/modifyCustomer", json=_MODIFY_CUSTOMER)
        self.assertEqual(response.status_code, 403)
        customers_cls.return_value.update_account_info.assert_not_called()

    def test_claimed_employee_get_get_customer_dumps_pii(self):
        # employee is allowlisted (unlike claimed-admin GET /getCustomer 403).
        # GET sibling of master POST; a GET CSRF still returns customer SSN.
        self._session("emp1", "employee", emp_tier=1)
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

    def test_claimed_tier1_get_load_employee_dumps_ssn(self):
        # tier1 is allowlisted (unlike claimed-customer GET /loadEmployee 401).
        # GET sibling of master POST; a GET CSRF still dumps session SSN.
        self._session("emp1", "tier1", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.get_employee_details.return_value = {
                "ssn": "999887777",
                "tier": 1,
            }
            emp_cls.return_value.fund_transfer_requests.return_value = "None"
            emp_cls.return_value.update_info_request_list.return_value = 0
            response = self.client.get("/loadEmployee")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["Info"]["ssn"], "999887777")
        emp_cls.return_value.get_employee_details.assert_called_once_with("emp1")

    def test_claimed_customer_post_deactivate_employee_is_403(self):
        # admin-only; hr POST locked #213; master locked usertype=tier2.
        # GET is 405. A claimed customer POST must not deactivate staff.
        self._session("cust1", "customer")
        with patch("app.Employee") as emp_cls:
            response = self.client.post(
                "/deactivateEmployee",
                json={"userid": "cust1", "emp_id": "emp2"},
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.deactivate_employee.assert_not_called()


if __name__ == "__main__":
    unittest.main()
