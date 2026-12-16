"""claimed-employee GET still rewrites PII; tier1 matching / hr mismatch still write.

Unique vs still-open PRs #235/#233/#231/#229/#227/#225/#223/#221/#220/#218/#216:
those locked claimed-tier2 GET /modifyCustomer writes (matching userid),
claimed-tier1 GET /modifyCustomer writes (matching) and mismatch 403,
claimed-admin GET /modifyCustomer mismatch writes, claimed-employee GET
/modifyCustomer mismatch 403, claimed-customer GET /modifyCustomer 403,
claimed-hr GET/POST /modifyCustomer 403, claimed-employee POST
/updateEmployee matching userid still writes another emp_id, and
claimed-customer POST /updateEmployee matching userid still writes
(master locked employee self-edit and employee mismatch 403). They never
locked that claimed-employee GET /modifyCustomer still writes another
customer's PII with a matching userid (employee is allowlisted; GET sibling
of master POST; unlike employee GET mismatch 403), that claimed-tier1 POST
/updateEmployee with a matching session userid still writes another emp_id
(gate is admin/hr OR userid match; employee matching locked #235), or that
claimed-hr POST /updateEmployee with a mismatched userid still writes
(hr is allowlisted without a userid match; unlike employee mismatch 403).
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


class EmployeeModifyTier1HrUpdateGateTests(unittest.TestCase):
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

    def test_claimed_employee_get_modify_customer_matching_writes_pii(self):
        # employee is allowlisted (unlike claimed-customer GET /modifyCustomer 403).
        # Gate is session userid match OR admin — customer_id is not the owner.
        # GET sibling of master POST; a GET CSRF still rewrites PII.
        # employee GET mismatch is 403 (locked #233); matching still writes.
        self._session("emp1", "employee", emp_tier=1)
        with patch("app.Customers") as customers_cls:
            customers_cls.return_value.update_account_info.return_value = "updated"
            response = self.client.get("/modifyCustomer", json=_MODIFY_CUSTOMER)
        self.assertEqual(response.status_code, 200)
        customers_cls.return_value.update_account_info.assert_called_once_with(
            "cust2", "L", "", "F", "1", "a@b.com", "1", "d", "x",
        )

    def test_claimed_tier1_post_update_employee_matching_writes_other(self):
        # Gate is admin/hr OR session userid match — emp_id is not the
        # session user. Employee matching locked #235; customer matching
        # locked #227; employee mismatch 403 and employee self-edit are on master.
        self._session("emp1", "tier1", emp_tier=1)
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

    def test_claimed_hr_post_update_employee_mismatch_writes_other(self):
        # hr is allowlisted without a userid match (unlike employee mismatch
        # 403 on master). Matching-userid still-writes for employee/customer
        # are already locked; this is the OR-hr bypass.
        self._session("hr1", "hr")
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.update_employee.return_value = "Employee Updated"
            response = self.client.post(
                "/updateEmployee", json=_UPDATE_EMPLOYEE_MISMATCH,
            )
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
