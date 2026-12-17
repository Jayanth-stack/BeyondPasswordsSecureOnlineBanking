"""claimed-admin GET matching still rewrites PII; tier2 matching update still writes.

Unique vs still-open PRs #237/#235/#233/#231/#229/#227/#225/#223/#221/#220/#218:
those locked claimed-employee GET /modifyCustomer writes (matching userid),
claimed-tier2 GET /modifyCustomer writes (matching) and mismatch 403,
claimed-admin GET /modifyCustomer mismatch writes, claimed-tier1 GET
/modifyCustomer writes (matching) and mismatch 403, claimed-customer GET
/modifyCustomer 403, claimed-hr GET/POST /modifyCustomer 403, claimed-tier1
POST /updateEmployee matching userid still writes another emp_id,
claimed-employee POST /updateEmployee matching userid still writes, and
claimed-customer POST /updateEmployee matching userid still writes
(master locked employee self-edit, employee mismatch 403, and admin POST
another-employee). They never locked that claimed-admin GET /modifyCustomer
still writes another customer's PII with a matching userid (admin bypasses
userid match; GET sibling of master POST; unlike claimed-customer 403;
mismatch writes locked #233), that claimed-tier2 POST /updateEmployee with
a matching session userid still writes another emp_id (gate is admin/hr OR
userid match; tier1 matching locked #237; employee matching locked #235),
or that claimed-tier2 POST /updateEmployee with a mismatched userid is 403
(the OR-admin/hr bypass is admin/hr-only; unlike matching write).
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
    "userid": "admin1",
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

_UPDATE_EMPLOYEE_MISMATCH = dict(_UPDATE_EMPLOYEE, userid="emp9")


class AdminModifyTier2UpdateGateTests(unittest.TestCase):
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

    def test_claimed_admin_get_modify_customer_matching_writes_pii(self):
        # admin is allowlisted and bypasses the userid match (unlike
        # claimed-customer GET /modifyCustomer 403). GET sibling of master
        # POST; a GET CSRF still rewrites PII. Admin GET mismatch writes
        # locked #233; matching still writes. employee GET matching locked #237.
        self._session("admin1", "admin", emp_tier=3)
        with patch("app.Customers") as customers_cls:
            customers_cls.return_value.update_account_info.return_value = "updated"
            response = self.client.get("/modifyCustomer", json=_MODIFY_CUSTOMER)
        self.assertEqual(response.status_code, 200)
        customers_cls.return_value.update_account_info.assert_called_once_with(
            "cust2", "L", "", "F", "1", "a@b.com", "1", "d", "x",
        )

    def test_claimed_tier2_post_update_employee_matching_writes_other(self):
        # Gate is admin/hr OR session userid match — emp_id is not the
        # session user. Tier1 matching locked #237; employee matching locked
        # #235; customer matching locked #227; employee mismatch 403 and
        # employee self-edit are on master.
        self._session("emp1", "tier2", emp_tier=2)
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

    def test_claimed_tier2_post_update_employee_mismatch_is_403(self):
        # Completes the OR-admin/hr gate for tier2: matching writes above,
        # mismatch is 403 (admin/hr-only bypass; unlike claimed-hr mismatch
        # writes locked #237).
        self._session("emp1", "tier2", emp_tier=2)
        with patch("app.Employee") as emp_cls:
            response = self.client.post(
                "/updateEmployee", json=_UPDATE_EMPLOYEE_MISMATCH,
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.update_employee.assert_not_called()


if __name__ == "__main__":
    unittest.main()
