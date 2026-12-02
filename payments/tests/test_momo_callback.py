"""The MTN MoMo callback believes MTN, never the body it was sent."""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.integrations.doctype.integration_request.integration_request import IntegrationRequest
from frappe.integrations.utils import create_request_log
from frappe.tests import IntegrationTestCase

from payments.payment_gateways.doctype.momo_settings import momo_settings
from payments.payment_gateways.doctype.momo_settings.momo_settings import (
	_payment_confirmed,
	request_for_payment_by_gateway,
	verify_transaction,
)

MODULE = "payments.payment_gateways.doctype.momo_settings.momo_settings"


def mtn(status, amount="100", currency="XAF"):
	return {
		"amount": amount,
		"currency": currency,
		"financialTransactionId": "fin_1",
		"externalId": "ext_1",
		"payer": {"partyIdType": "MSISDN", "partyId": "237600000000"},
		"status": status,
	}


class TestMoMoCallback(IntegrationTestCase):
	def setUp(self):
		todo = frappe.get_doc({"doctype": "ToDo", "description": "Pay"}).insert(ignore_permissions=True)
		self.reference_id = str(uuid.uuid4())
		create_request_log(
			{
				"sender": "237600000000",
				"request_amount": "100",
				"currency": "XAF",
				"order_id": "ORD-1",
				"reference_doctype": "ToDo",
				"reference_docname": todo.name,
			},
			"Host",
			"MoMo",
			self.reference_id,
		)
		self.connector = MagicMock()
		settings = SimpleNamespace(_get_connector=lambda: self.connector)
		self._patches = [
			patch(f"{MODULE}._momo_settings_for", return_value=settings),
			patch.object(frappe.db, "commit"),
		]
		for p in self._patches:
			p.start()

	def tearDown(self):
		for p in reversed(self._patches):
			p.stop()
		frappe.db.rollback()

	def callback(self, **overrides):
		posted = {
			"referenceId": self.reference_id,
			"status": "SUCCESSFUL",
			"financialTransactionId": "forged",
		}
		posted.update(overrides)
		return verify_transaction(**posted)

	def request(self):
		return frappe.db.get_value(
			"Integration Request", self.reference_id, ["status", "output"], as_dict=True
		)

	def test_a_posted_success_that_mtn_calls_failed_is_not_completed(self):
		self.connector.get_transaction_status.return_value = mtn("FAILED")

		self.callback()

		self.connector.get_transaction_status.assert_called_once_with(self.reference_id)
		self.assertEqual(self.request().status, "Failed")
		self.assertNotIn("forged", self.request().output)

	def test_a_posted_success_that_mtn_calls_pending_changes_nothing(self):
		self.connector.get_transaction_status.return_value = mtn("PENDING")

		self.callback()

		self.assertEqual(self.request().status, "Queued")

	def test_a_success_for_another_amount_or_currency_changes_nothing(self):
		for response in (mtn("SUCCESSFUL", amount="1"), mtn("SUCCESSFUL", currency="UGX")):
			with self.subTest(response=response):
				self.connector.get_transaction_status.return_value = response

				result = self.callback()

				self.assertEqual(result["status"], "error")
				self.assertEqual(self.request().status, "Queued")

	def test_a_status_query_failure_changes_nothing(self):
		self.connector.get_transaction_status.side_effect = ConnectionError("down")

		result = self.callback()

		self.assertEqual(result["status"], "error")
		self.assertEqual(self.request().status, "Queued")

	def test_a_success_mtn_confirms_is_completed_from_mtn_data(self):
		self.connector.get_transaction_status.return_value = mtn("SUCCESSFUL")

		result = self.callback()

		self.assertEqual(result["status"], "processed")
		request = self.request()
		self.assertEqual(request.status, "Completed")
		self.assertEqual(json.loads(request.output)["financialTransactionId"], "fin_1")
		self.assertNotIn("forged", request.output)

	def test_an_unknown_reference_is_not_queried(self):
		result = self.callback(referenceId=str(uuid.uuid4()))

		self.assertEqual(result["status"], "error")
		self.connector.get_transaction_status.assert_not_called()

	def test_finalizers_need_a_confirmed_payment_for_their_payment_request(self):
		frappe.db.set_value(
			"Integration Request",
			self.reference_id,
			{"reference_doctype": "Payment Request", "reference_docname": "PR-TEST"},
		)
		self.connector.get_transaction_status.return_value = mtn("FAILED")

		self.assertFalse(_payment_confirmed(self.reference_id, "PR-OTHER"))
		self.assertFalse(_payment_confirmed(self.reference_id, "PR-TEST"))
		self.assertFalse(_payment_confirmed(str(uuid.uuid4()), "PR-TEST"))
		self.assertEqual(self.request().status, "Queued")

		self.connector.get_transaction_status.return_value = mtn("SUCCESSFUL")
		self.assertTrue(_payment_confirmed(self.reference_id, "PR-TEST"))
		self.assertEqual(self.request().status, "Completed")

	def test_only_the_callback_is_open_to_guests(self):
		self.assertIn(verify_transaction, frappe.guest_methods)
		self.assertEqual(
			frappe.allowed_http_methods_for_whitelisted_func[verify_transaction], ["POST", "PUT"]
		)
		self.assertNotIn(request_for_payment_by_gateway, frappe.guest_methods)
		self.assertNotIn(momo_settings.MoMoSettings.request_for_payment, frappe.guest_methods)

	def test_the_callback_runs_as_the_caller_and_posts_as_the_system_only(self):
		"""Only the Payment Entry posting is lifted out of Guest (ERPNext has no flag)."""
		frappe.db.set_value(
			"Integration Request",
			self.reference_id,
			{"reference_doctype": "Payment Request", "reference_docname": "PR-TEST"},
		)
		self.connector.get_transaction_status.return_value = mtn("SUCCESSFUL")
		seen = {}
		original_handle_success = IntegrationRequest.handle_success

		def handle_success(doc, response):
			seen["handle_success"] = frappe.session.user
			return original_handle_success(doc, response)

		def finalize(payment_request_name, reference_id):
			seen["finalize"] = (frappe.session.user, payment_request_name, reference_id)

		frappe.set_user("Guest")
		try:
			with (
				patch.object(IntegrationRequest, "handle_success", handle_success),
				patch(f"{MODULE}.finalize_pr_payment", side_effect=finalize),
			):
				result = self.callback()
			after = frappe.session.user
		finally:
			frappe.set_user("Administrator")

		self.assertEqual(result["status"], "processed")
		self.assertEqual(seen["handle_success"], "Guest")
		self.assertEqual(seen["finalize"], ("Administrator", "PR-TEST", self.reference_id))
		self.assertEqual(after, "Guest")
		self.assertEqual(self.request().status, "Completed")


class TestSalesInvoiceRelink(IntegrationTestCase):
	"""on_sales_invoice_submit moves a MoMo Payment Entry's reference from the SO to the SI."""

	def tearDown(self):
		frappe.db.rollback()

	def test_the_relinked_reference_row_is_written(self):
		pe_name = f"PE-TEST-{uuid.uuid4().hex[:8]}"
		invoice = SimpleNamespace(
			name="SI-TEST-1",
			grand_total=150.0,
			get=lambda field: [SimpleNamespace(sales_order="SO-TEST-1", get=lambda f: "SO-TEST-1")],
		)
		pe_ref = frappe._dict(parent=pe_name, allocated_amount=100.0)
		real_get_value = frappe.db.get_value

		def get_value(doctype, filters=None, fieldname="name", *args, **kwargs):
			if doctype == "Payment Entry Reference":
				return pe_ref
			if doctype == "Payment Entry":
				return 1
			return real_get_value(doctype, filters, fieldname, *args, **kwargs)

		with (
			patch.object(frappe.db, "get_value", side_effect=get_value),
			patch.object(frappe.db, "set_value") as set_value,
			patch.object(frappe.db, "commit"),
		):
			momo_settings.on_sales_invoice_submit(invoice)

		rows = frappe.get_all(
			"Payment Entry Reference",
			filters={"parent": pe_name},
			fields=[
				"parenttype",
				"parentfield",
				"reference_doctype",
				"reference_name",
				"allocated_amount",
				"total_amount",
				"outstanding_amount",
			],
		)
		self.assertEqual(
			rows,
			[
				{
					"parenttype": "Payment Entry",
					"parentfield": "references",
					"reference_doctype": "Sales Invoice",
					"reference_name": "SI-TEST-1",
					"allocated_amount": 100.0,
					"total_amount": 150.0,
					"outstanding_amount": 150.0,
				}
			],
		)
		set_value.assert_called_once_with(
			"Sales Invoice", "SI-TEST-1", {"outstanding_amount": 50.0, "status": "Partly Paid"}
		)
