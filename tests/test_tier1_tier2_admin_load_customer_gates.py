"""claimed-tier1/tier2 GET /loadCustomer is 401; claimed-admin POST is 401.

Unique vs still-open PRs #245/#243/#241/#239/#237/#235/#233/#231/#229/#227/#225/#223/#221/#220/#218/#216/#214/#213/#211:
those locked claimed-hr GET/POST /loadCustomer 401, claimed-admin GET
/loadCustomer 401, claimed-employee GET /loadCustomer 401, claimed-hr GET
/loadEmployee 401, claimed-admin GET /loadEmployee still dumps SSN, and
claimed-customer GET /loadEmployee 401. Master locked unauthenticated POST
/loadCustomer 401 and claimed-tier1 POST /loadCustomer 401. They never locked
that claimed-tier1 GET /loadCustomer is 401 (GET sibling of master POST;
tier1 dumps SSN on /loadEmployee), claimed-tier2 GET /loadCustomer is 401
(tier2 dumps SSN on /loadEmployee), or claimed-admin POST /loadCustomer is
401 (POST sibling of GET #245; admin dumps SSN on /loadEmployee).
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


class Tier1Tier2AdminLoadCustomerGateTests(unittest.TestCase):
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

    def test_claimed_tier1_get_load_customer_is_401(self):
        # Gate is usertype == 'customer'. Tier1 dumps SSN on /loadEmployee
        # (#229) but cannot read a customer dashboard. Master locked
        # claimed-tier1 POST; claimed-employee GET locked #211; claimed-hr
        # GET locked #245.
        self._session("tier1emp", "tier1", emp_tier=1)
        with patch("app.Customers") as customers_cls:
            response = self.client.get("/loadCustomer")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.get_json()["message"],
            "Unauthorized access or session expired",
        )
        customers_cls.assert_not_called()

    def test_claimed_tier2_get_load_customer_is_401(self):
        # Tier2 dumps SSN on /loadEmployee (#231) and is allowlisted on
        # /getCustomer, but /loadCustomer is customer-only.
        self._session("tier2emp", "tier2", emp_tier=2)
        with patch("app.Customers") as customers_cls:
            response = self.client.get("/loadCustomer")
        self.assertEqual(response.status_code, 401)
        customers_cls.assert_not_called()

    def test_claimed_admin_post_load_customer_is_401(self):
        # POST sibling of GET #245. Admin dumps SSN on /loadEmployee (#211)
        # but is omitted from the customer-only gate.
        self._session("admin1", "admin", emp_tier=3)
        with patch("app.Customers") as customers_cls:
            response = self.client.post("/loadCustomer", json={})
        self.assertEqual(response.status_code, 401)
        customers_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
