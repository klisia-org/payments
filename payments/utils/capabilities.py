"""What each gateway can do, for apps choosing which to offer (decision 002 §4).

`card_entry` says where the payer types card details:
- `redirect`: on the gateway's own page,
- `frame`: in the gateway's frame on our bare payment page,
- `none`: the gateway takes no cards (bank debit, mobile money).

`recurring` is true when this app creates the gateway's subscriptions.

`pay_link` is true when `get_payment_url` returns a page the payer can be sent
to. M-Pesa only pushes a prompt from ERPNext's Payment Request; Paymob's link
needs a Paymob order made first, which nothing here does yet.

`references` names the documents the pay link can be paid against: `any` when
the gateway reports back through the reference document's
`on_payment_authorized`, or the doctypes it reads directly (Braintree,
GoCardless and MoMo load ERPNext's Payment Request).

`get()` adds `currencies`: the currencies the gateway takes, or None when the
merchant account decides.
"""

import frappe
from frappe import _

ANY = "any"
PAYMENT_REQUEST = ("Payment Request",)

CAPABILITIES = {
	"Asaas Settings": {"card_entry": "redirect", "recurring": True, "pay_link": True, "references": ANY},
	"Braintree Settings": {
		"card_entry": "frame",
		"recurring": False,
		"pay_link": True,
		"references": PAYMENT_REQUEST,
	},
	"GoCardless Settings": {
		"card_entry": "none",
		"recurring": False,
		"pay_link": True,
		"references": PAYMENT_REQUEST,
	},
	"MoMo Settings": {
		"card_entry": "none",
		"recurring": False,
		"pay_link": True,
		"references": PAYMENT_REQUEST,
	},
	"Mpesa Settings": {
		"card_entry": "none",
		"recurring": False,
		"pay_link": False,
		"references": PAYMENT_REQUEST,
	},
	"Paymob Settings": {"card_entry": "redirect", "recurring": False, "pay_link": False, "references": ANY},
	"PayPal Settings": {"card_entry": "redirect", "recurring": True, "pay_link": True, "references": ANY},
	"Paytm Settings": {"card_entry": "redirect", "recurring": False, "pay_link": True, "references": ANY},
	"Razorpay Settings": {"card_entry": "frame", "recurring": False, "pay_link": True, "references": ANY},
	"Stripe Settings": {"card_entry": "frame", "recurring": True, "pay_link": True, "references": ANY},
}


def _settings_doctype(payment_gateway: str) -> str | None:
	"""Gateways made by `create_payment_gateway("PayPal")` leave `gateway_settings`
	empty; their settings doctype is then "<gateway> Settings"."""
	if not payment_gateway or not frappe.db.exists("Payment Gateway", payment_gateway):
		return None
	return (
		frappe.db.get_value("Payment Gateway", payment_gateway, "gateway_settings")
		or f"{payment_gateway} Settings"
	)


def _currencies(payment_gateway: str):
	from payments.utils import get_payment_gateway_controller

	try:
		controller = get_payment_gateway_controller(payment_gateway)
	except frappe.ValidationError:
		frappe.clear_last_message()
		return None
	supported = getattr(controller, "supported_currencies", None)
	if isinstance(supported, str):
		supported = tuple(c.strip() for c in supported.split(",") if c.strip())
	return tuple(supported) if supported else None


def get(payment_gateway: str) -> frappe._dict:
	"""The capabilities of a Payment Gateway record, or empty when it is not one of ours."""
	caps = CAPABILITIES.get(_settings_doctype(payment_gateway))
	if not caps:
		return frappe._dict()
	return frappe._dict(caps, currencies=_currencies(payment_gateway))


def problem(payment_gateway: str, reference_doctype: str, currency: str | None = None) -> str | None:
	"""Why a pay link through this gateway cannot settle a `reference_doctype`
	in `currency`, or None when it can. For apps that let a school pick one
	gateway for their documents: they refuse or hide the gateways this names."""
	caps = get(payment_gateway)
	if not caps:
		return _("{0} is not a payment gateway this site can use.").format(payment_gateway)
	if not caps.pay_link:
		return _("{0} has no payment page to send a payer to.").format(payment_gateway)
	if caps.references != ANY and reference_doctype not in caps.references:
		return _("{0} can only be paid against a {1}, which this billing setup does not use.").format(
			payment_gateway, _(caps.references[0])
		)
	if currency and caps.currencies and currency not in caps.currencies:
		return _("{0} does not take payments in {1}.").format(payment_gateway, currency)
	return None
