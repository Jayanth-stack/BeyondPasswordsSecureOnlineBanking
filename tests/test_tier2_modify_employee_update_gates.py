"""claimed-tier2 GET still rewrites PII; employee matching update still writes.

Unique vs still-open PRs #233/#231/#229/#227/#225/#223/#221/#220/#218/#216/#214:
those locked claimed-admin GET /modifyCustomer writes (mismatched userid),
claimed-employee GET /modifyCustomer mismatch 403, claimed-tier1 GET
/modifyCustomer writes (matching userid), claimed-customer GET
/modifyCustomer 403, claimed-hr GET/POST /modifyCustomer 403, and
claimed-customer POST /updateEmployee matching userid still writes another
emp_id (master locked employee self-edit and employee mismatch 403). They
never locked that claimed-tier2 GET /modifyCustomer still writes another
customer's PII with a matching userid (tier2 is allowlisted; GET sibling of
master POST; unlike claimed-customer 403), that claimed-tier1 GET
/modifyCustomer with a mismatched userid is 403 (the OR-admin bypass is
admin-only; employee mismatch locked #233), or that claimed-employee POST
/updateEmployee with a matching session userid still writes another emp_id
(gate is admin/hr OR userid match; customer matching locked #227).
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

_MODIFY_CUSTOMER_MISMATCH = dict(_MODIFY_CUSTOMER, userid="emp9")

_UPDATE_EMPLOYEE = {
    "userid": "emp1",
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


class Tier2ModifyEmployeeUpdateGateTests(unittest.TestCase):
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

    def test_claimed_tier2_get_modify_customer_matching_writes_pii(self):
        # tier2 is allowlisted (unlike claimed-customer GET /modifyCustomer 403).
        # Gate is session userid match OR admin — customer_id is not the owner.
        # GET sibling of master POST; a GET CSRF still rewrites PII.
        self._session("emp1", "tier2", emp_tier=2)
        with patch("app.Customers") as customers_cls:
            customers_cls.return_value.update_account_info.return_value = "updated"
            response = self.client.get("/modifyCustomer", json=_MODIFY_CUSTOMER)
        self.assertEqual(response.status_code, 200)
        customers_cls.return_value.update_account_info.assert_called_once_with(
            "cust2", "L", "", "F", "1", "a@b.com", "1", "d", "x",
        )

    def test_claimed_tier1_get_modify_customer_mismatch_is_403(self):
        # tier1 is allowlisted, but the userid gate is session match OR
        # admin — a mismatched userid is 403 (unlike claimed-admin GET
        # /modifyCustomer mismatch writes; employee mismatch locked #233).
        self._session("emp1", "tier1", emp_tier=1)
        with patch("app.Customers") as customers_cls:
            response = self.client.get(
                "/modifyCustomer", json=_MODIFY_CUSTOMER_MISMATCH,
            )
        self.assertEqual(response.status_code, 403)
        customers_cls.return_value.update_account_info.assert_not_called()

    def test_claimed_tier2_get_modify_customer_mismatch_is_403(self):
        # Completes the OR-admin gate for tier2: matching writes above,
        # mismatch is 403 (admin-only bypass; unlike claimed-admin #233).
        self._session("emp1", "tier2", emp_tier=2)
        with patch("app.Customers") as customers_cls:
            response = self.client.get(
                "/modifyCustomer", json=_MODIFY_CUSTOMER_MISMATCH,
            )
        self.assertEqual(response.status_code, 403)
        customers_cls.return_value.update_account_info.assert_not_called()

    def test_claimed_employee_post_update_employee_matching_writes_other(self):
        # Gate is admin/hr OR session userid match — emp_id is not the
        # session user. Customer matching locked #227; employee mismatch
        # 403 and employee self-edit are on master.
        self._session("emp1", "employee", emp_tier=1)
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
