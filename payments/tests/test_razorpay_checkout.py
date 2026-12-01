"""The Razorpay checkout endpoints act only on what Razorpay signed."""

import hashlib
import hmac
import json
from unittest.mock import patch

import frappe
from frappe.integrations.utils import create_request_log
from frappe.tests import IntegrationTestCase

from payments.payment_gateways.doctype.razorpay_settings.razorpay_settings import (
	RazorpaySettings,
	get_api_key,
	order_payment_failure,
	order_payment_success,
)

SECRET = "rzp_test_secret"  # pragma: allowlist secret


def sign(order_id, payment_id, secret=SECRET):
	return hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()


class TestRazorpayCheckout(IntegrationTestCase):
	def setUp(self):
		todo = frappe.get_doc({"doctype": "ToDo", "description": "Pay"}).insert(ignore_permissions=True)
		self.order_id = "order_test1"
		self.request = create_request_log(
			{
				"amount": 10000,
				"currency": "INR",
				"receipt": "R-1",
				"reference_doctype": "ToDo",
				"reference_docname": todo.name,
			},
			service_name="Razorpay",
		)
		# What create_order records once Razorpay has made the order.
		self.request.db_set("request_id", self.order_id, update_modified=False)
		self.other = create_request_log({"request_amount": "100"}, "Host", "MoMo")
		self._patches = [
			patch.object(RazorpaySettings, "get_password", return_value=SECRET),
			patch.object(RazorpaySettings, "authorize_payment"),
			patch.object(frappe.db, "commit"),
		]
		self.authorize = self._patches[1].start()
		self._patches[0].start()
		self._patches[2].start()

	def tearDown(self):
		for p in reversed(self._patches):
			p.stop()
		frappe.db.rollback()

	def params(self, **overrides):
		params = {
			"razorpay_order_id": self.order_id,
			"razorpay_payment_id": "pay_test1",
			"razorpay_signature": sign(self.order_id, "pay_test1"),
		}
		params.update(overrides)
		return json.dumps(params)

	def stored(self):
		status, data = frappe.db.get_value("Integration Request", self.request.name, ["status", "data"])
		return status, json.loads(data)

	def assert_untouched(self):
		status, data = self.stored()
		self.assertEqual(status, "Queued")
		self.assertNotIn("razorpay_payment_id", data)
		self.authorize.assert_not_called()

	def test_a_bad_signature_is_refused_before_anything_is_written(self):
		bad = {
			"wrong": self.params(razorpay_signature="0" * 64),
			"other secret": self.params(razorpay_signature=sign(self.order_id, "pay_test1", "guess")),
			"other payment": self.params(razorpay_payment_id="pay_other"),
			"missing": self.params(razorpay_signature=""),
		}
		for case, params in bad.items():
			with self.subTest(case=case):
				self.assertRaises(frappe.PermissionError, order_payment_success, self.request.name, params)
				self.assert_untouched()

	def test_a_signed_payment_for_another_order_is_refused(self):
		params = self.params(
			razorpay_order_id="order_other", razorpay_signature=sign("order_other", "pay_test1")
		)

		self.assertRaises(frappe.PermissionError, order_payment_success, self.request.name, params)
		self.assert_untouched()

	def test_a_request_that_is_not_an_open_razorpay_order_is_refused(self):
		self.assertRaises(frappe.PermissionError, order_payment_success, self.other.name, self.params())
		self.request.db_set("status", "Completed", update_modified=False)
		self.assertRaises(frappe.PermissionError, order_payment_success, self.request.name, self.params())
		self.authorize.assert_not_called()

	def test_a_correct_signature_records_the_payment_and_authorizes_it(self):
		order_payment_success(self.request.name, self.params(extra="ignored"))

		_status, data = self.stored()
		self.assertEqual(data["razorpay_payment_id"], "pay_test1")
		self.assertEqual(data["razorpay_order_id"], self.order_id)
		self.assertNotIn("extra", data)
		self.authorize.assert_called_once()

	def test_the_key_id_is_given_only_for_an_open_razorpay_order(self):
		self.assertEqual(get_api_key(self.request.name), frappe.get_doc("Razorpay Settings").api_key)
		self.assertRaises(frappe.PermissionError, get_api_key, self.other.name)
		self.assertRaises(frappe.PermissionError, get_api_key, "IR-does-not-exist")

	def test_a_failure_stores_only_the_error(self):
		order_payment_failure(self.request.name, json.dumps({"error": {"code": "BAD_REQUEST"}, "amount": 1}))

		status, data = self.stored()
		self.assertEqual(status, "Queued")
		self.assertEqual(data["error"], {"code": "BAD_REQUEST"})
		self.assertEqual(data["amount"], 10000)
		self.assertRaises(frappe.PermissionError, order_payment_failure, self.other.name, "{}")

	def test_the_state_changing_endpoints_take_post_only(self):
		for method in (order_payment_success, order_payment_failure):
			self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[method], ["POST"])
