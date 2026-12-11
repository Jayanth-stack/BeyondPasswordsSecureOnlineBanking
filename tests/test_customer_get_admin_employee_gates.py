"""claimed-customer cannot read staff/customer PII; customer updateEmployee hole.

Unique vs still-open PRs #223/#221/#220/#218/#216/#214/#213/#211: those locked
claimed-customer GET /modifyEmployee redirect and /getEmployee 403, claimed-hr
GET /loadEmployee 401, claimed-employee GET /getEmployee coworker PII, GET
/getEmployee no-body 415, claimed-admin GET/POST /getCustomer 403, and GET
/updateEmployee 405. Master already locks POST /getCustomer for a customer
session, POST /getEmployee for admin, POST /loadEmployee for a customer, and
employee POST /updateEmployee with a mismatched userid. They never locked that
claimed-customer GET /getCustomer is 403, that claimed-admin GET /getEmployee
still dumps coworker PII, that claimed-customer GET /loadEmployee is 401, or
that claimed-customer POST /updateEmployee with a matching session userid still
writes another emp_id (usertype gate is OR'd with userid match).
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


_UPDATE_EMPLOYEE = {
    "userid": "cust1",
    "emp_id": "emp2",
    "email": "a@b.com",
    "firstname": "A",
    "midname": "",
    "lastname": "B",
    "phone": "1",
    "dob": "d",
    "ssn": "1",
    "address": "x",
}


class CustomerGetAdminEmployeeGateTests(unittest.TestCase):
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

    def test_claimed_customer_get_get_customer_is_403(self):
        # customer omitted from ['tier1', 'tier2', 'employee']; unlike GET
        # /loadCustomer which is customer-only. Master locked POST.
        self._session("cust1", "customer")
        with patch("app.Customers") as customers_cls:
            response = self.client.get(
                "/getCustomer",
                json={"userid": "cust1", "customer_id": "cust2"},
            )
        self.assertEqual(response.status_code, 403)
        customers_cls.return_value.get_customer_details.assert_not_called()

    def test_claimed_admin_get_get_employee_dumps_coworker_pii(self):
        # admin is allowlisted (unlike claimed-customer GET /getEmployee 403).
        # GET sibling of master POST; a GET CSRF still returns coworker PII.
        self._session("admin1", "admin", emp_tier=3)
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.get_employee_details.return_value = {
                "ssn": "999887777",
                "tier": 2,
            }
            response = self.client.get(
                "/getEmployee",
                json={"userid": "admin1", "emp_id": "emp2"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["Info"]["ssn"], "999887777")
        emp_cls.return_value.get_employee_details.assert_called_once_with("emp2")

    def test_claimed_customer_get_load_employee_is_401(self):
        # customer omitted from ['admin', 'employee', 'tier1', 'tier2'].
        # Master locked POST; GET sibling must not dump staff dashboard PII.
        self._session("cust1", "customer")
        with patch("app.Employee") as emp_cls:
            response = self.client.get("/loadEmployee")
        self.assertEqual(response.status_code, 401)
        emp_cls.return_value.get_employee_details.assert_not_called()

    def test_claimed_customer_post_update_employee_matching_userid_writes(self):
        # Gate is admin/hr OR session userid == body userid. A customer who
        # copies their own userid still updates any emp_id. Master locked the
        # mismatched-userid 403 for usertype=employee only.
        self._session("cust1", "customer")
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.update_employee.return_value = "Employee Updated"
            response = self.client.post("/updateEmployee", json=_UPDATE_EMPLOYEE)
        self.assertEqual(response.status_code, 200)
        emp_cls.return_value.update_employee.assert_called_once_with(
            emp_id="emp2",
            email="a@b.com",
            firstname="A",
            midname="",
            lastname="B",
            phone="1",
            dob="d",
            ssn="1",
            address="x",
        )


if __name__ == "__main__":
    unittest.main()
