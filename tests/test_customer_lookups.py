"""Customer lookup/history/appointment helpers used by dashboards and money queues."""
import importlib
import unittest

import tests  # noqa: F401


class CustomerLookupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import customer as customer_module

        importlib.reload(customer_module)
        cls.Customers = customer_module.Customers
        cls.cursor = customer_module.cursor
        cls.db = customer_module.db

    def setUp(self):
        self.cursor.reset_mock()
        self.db.reset_mock()
        self.cursor.fetchall.side_effect = None
        self.cursor.fetchone.side_effect = None
        self.cursor.fetchall.return_value = []
        self.db.commit.side_effect = None
        self.db.rollback.side_effect = None

    def tearDown(self):
        self.db.commit.side_effect = None
        self.db.rollback.side_effect = None

    def test_credit_overdraft_on_pending_txn_cancels_pending(self):
        # 20f580d: overdraft on a live request closes it via _cancel_pending_transaction
        # (parameterized, status=1 only) — not deny_funds_requested, which now requires
        # an approver id and would TypeError here.
        customer = self.Customers()
        self.cursor.fetchall.side_effect = [[(1,)], [(0,)], [(0.0, 1, "credit")]]
        self.assertEqual(
            customer.fund_transfers(10, 20, 5001.0, transaction_no=55),
            "Insufficient Balance in Credit Card",
        )
        cancel = [
            call.args
            for call in self.cursor.execute.call_args_list
            if len(call.args) > 1 and call.args[1] == (55,)
        ]
        self.assertEqual(len(cancel), 1)
        sql = cancel[0][0]
        self.assertIn("Request Denied", sql)
        self.assertIn("status = 1", sql)
        self.assertIn("transaction_no = %s", sql)
        self.assertNotIn("approver1_id", sql)

    def test_credit_overdraft_without_pending_txn_does_not_cancel(self):
        customer = self.Customers()
        self.cursor.fetchall.side_effect = [[(1,)], [(0,)], [(0.0, 1, "credit")]]
        customer.fund_transfers(10, 20, 5001.0)
        self.assertFalse(
            any(
                len(call.args) > 1 and "Request Denied" in str(call.args[0])
                for call in self.cursor.execute.call_args_list
            )
        )

    def test_checking_nsf_on_pending_txn_leaves_request_open(self):
        # Only the credit-overdraft branch cancels. Checking NSF keeps status=1 so
        # the queue item can be retried — a revert that starts denying every NSF
        # would silently drop customer requests.
        customer = self.Customers()
        self.cursor.fetchall.side_effect = [[(1,)], [(0,)], [(50.0, 1, "checkin")]]
        self.assertEqual(
            customer.fund_transfers(10, 20, 100.0, transaction_no=55),
            "Insufficient Balance",
        )
        self.assertFalse(
            any(
                len(call.args) > 1 and call.args[1] == (55,)
                for call in self.cursor.execute.call_args_list
            )
        )

    def test_cancel_pending_transaction_commit_failure_does_not_change_nsf_result(self):
        customer = self.Customers()
        self.cursor.fetchall.side_effect = [[(1,)], [(0,)], [(0.0, 1, "credit")]]
        # fund_transfers does an early commit, then cancel commits again.
        self.db.commit.side_effect = [None, RuntimeError("disk full")]
        self.assertEqual(
            customer.fund_transfers(10, 20, 5001.0, transaction_no=55),
            "Insufficient Balance in Credit Card",
        )
        self.db.rollback.assert_called()

    def test_make_appointment_inserts_open_row(self):
        self.assertEqual(
            self.Customers().make_appointment("cust1", "10:00"),
            "Appointment fixed",
        )
        sql = self.cursor.execute.call_args.args[0]
        self.assertIn("Appointments", sql)
        self.assertIn("cust1", sql)
        self.assertIn("10:00", sql)
        self.db.commit.assert_called()

    def test_handle_appointment_marks_done(self):
        self.assertEqual(self.Customers().handle_appointment(3), "Appointment done")
        sql = self.cursor.execute.call_args.args[0]
        self.assertIn("status = 0", sql)
        self.assertIn("3", sql)

    def test_get_appointment_empty(self):
        self.cursor.fetchall.return_value = []
        self.assertEqual(self.Customers().get_appointment("cust1"), "None")

    def test_get_appointment_returns_open_rows(self):
        self.cursor.fetchall.return_value = [(1, "cust1", "10:00", 1)]
        self.assertEqual(self.Customers().get_appointment("cust1")[0][0], 1)

    def test_get_funds_requests_empty(self):
        self.cursor.fetchall.return_value = []
        self.assertEqual(self.Customers().get_funds_requests("cust1"), "None")

    def test_get_funds_requests_filters_open_for_approver(self):
        self.cursor.fetchall.return_value = [(9, 10, 20)]
        result = self.Customers().get_funds_requests("cust1")
        self.assertEqual(result, [(9, 10, 20)])
        sql = self.cursor.execute.call_args.args[0]
        self.assertIn("approver1_id='cust1'", sql)
        self.assertIn("status=1", sql)

    def test_get_cheque_list_empty(self):
        self.cursor.fetchall.return_value = []
        self.assertEqual(self.Customers().get_cheque_list("cust1"), "None")

    def test_get_cheque_list_returns_rows(self):
        rows = [(5, 20, 10, 40.0, 1)]
        self.cursor.fetchall.return_value = rows
        self.assertEqual(self.Customers().get_cheque_list("cust1"), rows)

    def test_get_transaction_history_returns_rows(self):
        self.cursor.fetchall.return_value = [("$10 transfered",)]
        self.assertEqual(
            self.Customers().get_transaction_history(10),
            [("$10 transfered",)],
        )
        sql = self.cursor.execute.call_args.args[0]
        self.assertIn("transaction_history", sql)
        self.assertIn("10", sql)

    def test_update_login_history_concatenates(self):
        self.Customers().update_login_history("cust1")
        sql = self.cursor.execute.call_args.args[0]
        self.assertIn("login_history=concat", sql)
        self.assertIn("cust1", sql)
        self.db.commit.assert_called()

    def test_check_user_id_requires_active(self):
        self.cursor.fetchall.return_value = []
        self.assertEqual(self.Customers().check_user_id("cust1"), 0)
        sql = self.cursor.execute.call_args.args[0]
        self.assertIn("active=1", sql)

    def test_retrieve_hashed_password_is_parameterized(self):
        self.cursor.fetchone.return_value = ("$2b$hash",)
        hashed = self.Customers().retrieve_hashed_password("cust1")
        self.assertEqual(hashed, "$2b$hash")
        args, kwargs = self.cursor.execute.call_args
        self.assertEqual(args[1], ("cust1",))
        self.assertNotIn("'cust1'", args[0])

    def test_update_account_info_writes_provided_ssn(self):
        self.assertEqual(
            self.Customers().update_account_info(
                "cust1", "L", "", "F", "1", "a@b.com", "123456789", "dob", "addr"
            ),
            "updated",
        )
        sql = self.cursor.execute.call_args.args[0]
        self.assertIn("123456789", sql)
        self.assertIn("cust1", sql)


if __name__ == "__main__":
    unittest.main()
