"""claimed-hr POST matching still rewrites PII; admin deactivate mismatch still fires.

Unique vs still-open PRs #241/#239/#237/#235/#233/#231/#229/#227/#225/#223/#221/#220:
those locked claimed-admin POST /updateEmployee mismatch writes, claimed-tier1
POST /updateEmployee mismatch 403, claimed-tier2 POST /updateEmployee matching
userid still writes another emp_id and mismatch 403, claimed-tier1 POST
/updateEmployee matching userid still writes another emp_id, claimed-hr POST
/updateEmployee mismatch writes, claimed-employee POST /updateEmployee matching
userid still writes, and claimed-customer POST /updateEmployee matching userid
still writes (master locked employee self-edit, employee mismatch 403, and
admin POST another-employee with a matching userid). They never locked that
claimed-hr POST /updateEmployee with a matching userid still writes another
emp_id (hr is allowlisted without needing a mismatch; hr mismatch writes
locked #237; admin matching another emp_id is on master; admin mismatch
locked #241), or that claimed-admin POST /deactivateEmployee with a mismatched
userid still deactivates another emp_id (admin-only; userid is never checked;
master locked matching-userid deactivate; hr POST 403 locked #213).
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
    "userid": "hr1",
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


class HrUpdateMatchingAdminDeactivateMismatchTests(unittest.TestCase):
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

    def test_claimed_hr_post_update_employee_matching_writes_other(self):
        # hr is allowlisted without a userid match. Matching session userid
        # still writes a different emp_id (the gate never compares emp_id).
        # HR mismatch writes locked #237; admin POST matching another emp_id
        # is on master remaining_risk_routes; admin mismatch locked #241.
        self._session("hr1", "hr", emp_tier=3)
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.update_employee.return_value = "Employee Updated"
            response = self.client.post(
                "/updateEmployee", json=_UPDATE_EMPLOYEE,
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

    def test_claimed_admin_post_deactivate_employee_mismatch_still_deactivates(self):
        # Admin-only gate never compares session userid to the JSON userid.
        # Master locked matching-userid deactivate of another emp_id; hr POST
        # is 403 locked #213; GET is 405 locked #211.
        self._session("admin1", "admin", emp_tier=3)
        with patch("app.Employee") as emp_cls:
            emp_cls.return_value.deactivate_employee.return_value = "Employee deactivated"
            response = self.client.post(
                "/deactivateEmployee",
                json={"userid": "admin9", "emp_id": "emp2"},
            )
        self.assertEqual(response.status_code, 200)
        emp_cls.return_value.deactivate_employee.assert_called_once_with("emp2")


if __name__ == "__main__":
    unittest.main()
