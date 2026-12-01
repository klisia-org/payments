"""Every guest payment endpoint carries an IP-based rate limit.

There is no ``frappe.request`` in a test run, so the limiter is a pass-through
here; what is checked is that each function is wrapped by ``frappe.rate_limiter``
with the expected window, by reading the wrapper's closure.
"""

from frappe.tests import IntegrationTestCase

from payments.utils.rate_limits import GATEWAY_LIMIT, PAYER_LIMIT

PAYER = [
	("payments.templates.pages.stripe_checkout", "make_payment"),
	("payments.templates.pages.stripe_checkout", "confirm_payment"),
	("payments.templates.pages.braintree_checkout", "make_payment"),
	("payments.templates.pages.asaas_checkout", "make_payment"),
	("payments.templates.pages.razorpay_checkout", "make_payment"),
	("payments.templates.pages.gocardless_checkout", "check_mandate"),
	("payments.templates.pages.gocardless_confirmation", "confirm_payment"),
	("payments.utils.utils", "get_checkout_url"),
	("payments.payment_gateways.doctype.razorpay_settings.razorpay_settings", "get_api_key"),
	("payments.payment_gateways.doctype.razorpay_settings.razorpay_settings", "get_order"),
	("payments.payment_gateways.doctype.razorpay_settings.razorpay_settings", "order_payment_success"),
	("payments.payment_gateways.doctype.razorpay_settings.razorpay_settings", "order_payment_failure"),
	("payments.payment_gateways.doctype.paypal_settings.paypal_settings", "get_express_checkout_details"),
	("payments.payment_gateways.doctype.paypal_settings.paypal_settings", "confirm_payment"),
	("payments.payment_gateways.doctype.paypal_settings.paypal_settings", "create_recurring_profile"),
	("payments.payment_gateways.doctype.momo_settings.momo_settings", "get_integration_request_status"),
]

GATEWAY = [
	("payments.payment_gateways.doctype.razorpay_settings.webhook", "razorpay_webhook"),
	(
		"payments.payment_gateways.doctype.razorpay_settings.razorpay_settings",
		"razorpay_subscription_callback",
	),
	("payments.payment_gateways.doctype.braintree_settings.braintree_settings", "webhook"),
	("payments.payment_gateways.doctype.asaas_settings.asaas_settings", "webhook"),
	("payments.payment_gateways.doctype.paytm_settings.paytm_settings", "verify_transaction"),
	("payments.payment_gateways.doctype.paypal_settings.paypal_settings", "ipn_handler"),
	("payments.payment_gateways.doctype.paymob_settings.paymob_settings", "callback"),
	("payments.payment_gateways.doctype.mpesa_settings.mpesa_settings", "verify_transaction"),
	("payments.payment_gateways.doctype.mpesa_settings.mpesa_settings", "process_balance_info"),
	("payments.payment_gateways.doctype.momo_settings.momo_settings", "verify_transaction"),
	("payments.payment_gateways.doctype.gocardless_settings", "webhooks"),
]


def rate_limit_of(fn):
	"""The ``rate_limit`` settings wrapped around ``fn``, or None when it has none.

	``frappe.whitelist`` wraps the function once more for argument validation,
	so the chain of ``__wrapped__`` is walked until the limiter's closure shows up.
	"""
	while fn is not None:
		code = getattr(fn, "__code__", None)
		free = code.co_freevars if code else ()
		if "limit" in free and "seconds" in free and "ip_based" in free:
			cells = dict(zip(free, fn.__closure__, strict=True))
			return {name: cells[name].cell_contents for name in ("key", "limit", "seconds", "ip_based")}
		fn = getattr(fn, "__wrapped__", None)
	return None


def endpoint(module, name):
	return getattr(__import__(module, fromlist=[name]), name)


class TestGuestEndpointRateLimits(IntegrationTestCase):
	def assert_limited(self, module, name, expected):
		found = rate_limit_of(endpoint(module, name))
		self.assertIsNotNone(found, f"{module}.{name} has no rate limit")
		self.assertTrue(found["ip_based"], f"{module}.{name} is not limited per IP")
		self.assertIsNone(found["key"], f"{module}.{name} keys on a request parameter")
		self.assertEqual(
			(found["limit"], found["seconds"]), (expected["limit"], expected["seconds"]), f"{module}.{name}"
		)

	def test_payer_facing_endpoints_are_limited(self):
		for module, name in PAYER:
			self.assert_limited(module, name, PAYER_LIMIT)

	def test_gateway_callbacks_are_limited_generously(self):
		for module, name in GATEWAY:
			self.assert_limited(module, name, GATEWAY_LIMIT)
		self.assertGreaterEqual(GATEWAY_LIMIT["limit"], 10 * PAYER_LIMIT["limit"])

	def test_every_guest_method_in_the_app_is_limited(self):
		"""No guest method is left out of the two lists above."""
		import frappe

		for module, name in PAYER + GATEWAY:
			endpoint(module, name)  # make sure each module is imported and registered
		ours = {
			f"{fn.__module__}.{fn.__name__}"
			for fn in frappe.guest_methods
			if fn.__module__.startswith("payments.")
		}
		listed = {f"{module}.{name}" for module, name in PAYER + GATEWAY}
		# The web form override keeps core's own limiter, see test_web_form_accept_keeps_cores_limit.
		listed.add("payments.overrides.payment_webform.accept")
		self.assertEqual(ours - listed, set(), "guest methods without a rate limit")

	def test_web_form_accept_keeps_cores_limit(self):
		"""The override calls core's ``accept`` object, which is core's limiter wrapper."""
		from payments.overrides import payment_webform

		found = rate_limit_of(payment_webform.frappe_web_form_accept)
		self.assertEqual(found, {"key": "web_form", "limit": 10, "seconds": 60, "ip_based": True})
