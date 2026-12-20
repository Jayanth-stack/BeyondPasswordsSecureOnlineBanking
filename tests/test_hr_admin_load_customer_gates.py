"""claimed-hr/admin GET /loadCustomer is 401 (customer-only).

Unique vs still-open PRs #243/#241/#239/#237/#235/#233/#231/#229/#227/#225/#223/#221/#220/#218/#216/#214/#213/#211:
those locked claimed-employee GET /loadCustomer 401, claimed-hr GET /loadEmployee
401, claimed-admin GET /loadEmployee still dumps SSN, claimed-customer GET
/loadEmployee 401, and claimed-hr GET /getCustomer 403. Master locked
unauthenticated POST /loadCustomer 401 and claimed-tier1 POST /loadCustomer
401. They never locked that claimed-hr GET /loadCustomer is 401 (hr is omitted
from the customer-only gate; GET sibling of master POST), claimed-admin GET
/loadCustomer is 401 (admin dumps SSN on /loadEmployee), or claimed-hr POST
/loadCustomer is 401.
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


class HrAdminLoadCustomerGateTests(unittest.TestCase):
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

    def test_claimed_hr_get_load_customer_is_401(self):
        # Gate is usertype == 'customer'. HR can POST /updateEmployee but
        # cannot read a customer dashboard. Claimed-employee GET locked #211;
        # master locked claimed-tier1 POST.
        self._session("hr1", "hr", emp_tier=3)
        with patch("app.Customers") as customers_cls:
            response = self.client.get("/loadCustomer")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.get_json()["message"],
            "Unauthorized access or session expired",
        )
        customers_cls.assert_not_called()

    def test_claimed_admin_get_load_customer_is_401(self):
        # Admin is omitted from /loadCustomer even though claimed-admin GET
        # /loadEmployee still dumps session SSN (#211).
        self._session("admin1", "admin", emp_tier=3)
        with patch("app.Customers") as customers_cls:
            response = self.client.get("/loadCustomer")
        self.assertEqual(response.status_code, 401)
        customers_cls.assert_not_called()

    def test_claimed_hr_post_load_customer_is_401(self):
        # POST sibling of GET. Master locked claimed-tier1 POST, not hr.
        self._session("hr1", "hr", emp_tier=3)
        with patch("app.Customers") as customers_cls:
            response = self.client.post("/loadCustomer", json={})
        self.assertEqual(response.status_code, 401)
        customers_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
