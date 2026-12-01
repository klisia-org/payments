"""What the gateways write to the Error Log names the request, never the payer."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from payments.payment_gateways.doctype.momo_settings.momo_connector import MomoConnector
from payments.payment_gateways.doctype.paytm_settings import paytm_settings
from payments.payment_gateways.doctype.razorpay_settings import razorpay_settings

MOMO = "payments.payment_gateways.doctype.momo_settings.momo_connector"
MSISDN = "237600000000"
PAYER_EMAIL = "payer@example.com"


def logged(log_error):
	"""Everything the patched ``frappe.log_error`` was given, as one string."""
	parts = []
	for call in log_error.call_args_list:
		parts.extend(str(value) for value in call.args)
		parts.extend(str(value) for value in call.kwargs.values())
	return "\n".join(parts)


class TestErrorLogPII(IntegrationTestCase):
	def test_momo_rejection_logs_reference_and_code_only(self):
		rejection = {"code": "PAYER_NOT_FOUND", "message": "Payer not found", "payer": {"partyId": MSISDN}}
		response = MagicMock(status_code=400, text=frappe.as_json(rejection))
		response.json.return_value = rejection

		with patch.object(MomoConnector, "authenticate"):
			connector = MomoConnector(api_user_id="u", api_key="k", subscription_key="s")
		with patch(f"{MOMO}.requests.post", return_value=response), patch("frappe.log_error") as log_error:
			connector.request_to_pay(
				amount="100",
				currency="XAF",
				payer_msisdn=MSISDN,
				external_id="ORD-1",
				callback_url="https://example.com/cb",
				reference_id="ref-1",
			)

		text = logged(log_error)
		self.assertTrue(log_error.called)
		self.assertNotIn(MSISDN, text)
		self.assertNotIn("partyId", text)
		self.assertNotIn("payload", text.lower())
		self.assertIn("ref-1", text)
		self.assertIn("PAYER_NOT_FOUND", text)
		self.assertIn("400", text)

	def test_momo_accepted_request_logs_nothing(self):
		response = MagicMock(status_code=202)
		with patch.object(MomoConnector, "authenticate"):
			connector = MomoConnector(api_user_id="u", api_key="k", subscription_key="s")
		with patch(f"{MOMO}.requests.post", return_value=response), patch("frappe.log_error") as log_error:
			result = connector.request_to_pay(
				amount="100", currency="XAF", payer_msisdn=MSISDN, external_id="ORD-1", callback_url="cb"
			)
		self.assertEqual(result["status"], "PENDING")
		log_error.assert_not_called()

	def test_razorpay_failure_logs_the_error_not_the_payload(self):
		integration = SimpleNamespace(name="IR-1", status="Queued", update_status=MagicMock())
		params = {
			"error": {
				"code": "BAD_REQUEST_ERROR",
				"description": "Payment failed",
				"reason": "payment_failed",
			},
			"email": PAYER_EMAIL,
			"contact": MSISDN,
		}
		with (
			patch.object(razorpay_settings, "_open_order_request", return_value=integration),
			patch("frappe.log_error") as log_error,
		):
			razorpay_settings.order_payment_failure("IR-1", frappe.as_json(params))

		text = logged(log_error)
		self.assertNotIn(PAYER_EMAIL, text)
		self.assertNotIn(MSISDN, text)
		self.assertIn("IR-1", text)
		self.assertIn("BAD_REQUEST_ERROR", text)
		integration.update_status.assert_called_once()

	def test_paytm_failure_logs_order_and_response_code_only(self):
		posted = {
			"ORDERID": "ORD-9",
			"RESPCODE": "227",
			"RESPMSG": "Your payment has been declined by your bank.",
			"CUST_ID": PAYER_EMAIL,
			"MOBILE_NO": MSISDN,
			"CHECKSUMHASH": "not-a-real-checksum",
		}
		with (
			patch.object(paytm_settings, "get_paytm_config", return_value=frappe._dict(merchant_key="k")),
			patch.object(paytm_settings, "verifySignature", return_value=False),
			patch("frappe.respond_as_web_page"),
			patch("frappe.log_error") as log_error,
		):
			paytm_settings.verify_transaction(**posted)

		text = logged(log_error)
		self.assertNotIn(PAYER_EMAIL, text)
		self.assertNotIn(MSISDN, text)
		self.assertIn("ORD-9", text)
		self.assertIn("227", text)
