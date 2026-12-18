"""claimed-admin POST mismatch still rewrites PII; tier1 mismatch update is 403.

Unique vs still-open PRs #239/#237/#235/#233/#231/#229/#227/#225/#223/#221/#220/#218:
those locked claimed-admin GET /modifyCustomer writes (matching userid),
claimed-tier2 POST /updateEmployee matching userid still writes another
emp_id and mismatch 403, claimed-tier1 POST /updateEmployee matching
userid still writes another emp_id, claimed-hr POST /updateEmployee
mismatch writes, claimed-employee POST /updateEmployee matching userid
still writes, and claimed-customer POST /updateEmployee matching userid
still writes (master locked employee self-edit, employee mismatch 403,
and admin POST another-employee with a matching userid). They never
locked that claimed-admin POST /updateEmployee with a mismatched userid
still writes another emp_id (admin is allowlisted without a userid
match; hr mismatch locked #237; admin POST matching another emp_id is
on master), or that claimed-tier1 POST /updateEmployee with a mismatched
userid is 403 (the OR-admin/hr bypass is admin/hr-only; tier2 mismatch
locked #239; tier1 matching locked #237).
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


class AdminUpdateMismatchTier1UpdateGateTests(unittest.TestCase):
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

    def test_claimed_admin_post_update_employee_mismatch_writes_other(self):
        # admin is allowlisted without a userid match (unlike employee
        # mismatch 403 on master). HR mismatch writes locked #237; admin
        # POST matching another emp_id is on master remaining_risk_routes.
        self._session("admin1", "admin", emp_tier=3)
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

    def test_claimed_tier1_post_update_employee_mismatch_is_403(self):
        # Completes the OR-admin/hr gate for tier1: matching writes locked
        # #237, mismatch is 403 (admin/hr-only bypass; unlike claimed-hr
        # mismatch writes locked #237; tier2 mismatch locked #239).
        self._session("emp1", "tier1", emp_tier=1)
        with patch("app.Employee") as emp_cls:
            response = self.client.post(
                "/updateEmployee", json=_UPDATE_EMPLOYEE_MISMATCH,
            )
        self.assertEqual(response.status_code, 403)
        emp_cls.return_value.update_employee.assert_not_called()


if __name__ == "__main__":
    unittest.main()
