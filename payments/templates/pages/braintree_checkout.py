# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# License: MIT. See LICENSE

import json

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import flt

from payments.payment_gateways.doctype.braintree_settings.braintree_settings import (
	get_client_token,
	get_gateway_controller,
)
from payments.utils import payment_page
from payments.utils.rate_limits import PAYER_LIMIT

no_cache = 1

expected_keys = (
	"amount",
	"title",
	"description",
	"reference_doctype",
	"reference_docname",
	"payer_name",
	"payer_email",
	"order_id",
	"currency",
)


def get_context(context):
	context.no_cache = 1

	# all these keys exist in form_dict
	if not (set(expected_keys) - set(list(frappe.form_dict))):
		for key in expected_keys:
			context[key] = frappe.form_dict[key]

		context.client_token = get_client_token(context.reference_docname)

		context["amount"] = flt(context["amount"])

		gateway_controller = get_gateway_controller(context.reference_docname)
		context.logo = frappe.db.get_value("Braintree Settings", gateway_controller, "header_img")
		payment_page.prepare(context, "braintree")
		context.payment_boot = {
			"csrf_token": context.csrf_token,
			"client_token": context.client_token,
			"data": dict(frappe.form_dict),
			"text": {
				"success": _("Your payment has been successfully registered."),
				"error": _("An error occured during the payment process. Please contact us."),
			},
		}

	else:
		frappe.redirect_to_message(
			_("Some information is missing"),
			_("Looks like someone sent you to an incomplete URL. Please ask them to look into it."),
		)
		frappe.local.flags.redirect_location = frappe.local.response.location
		raise frappe.Redirect


# Guest checkout: buyers pay without a site account.
@frappe.whitelist(allow_guest=True)  # nosemgrep
@rate_limit(**PAYER_LIMIT)
def make_payment(payload_nonce: str, data: str | dict, reference_doctype: str, reference_docname: str):
	if isinstance(data, str):
		data = json.loads(data)

	data.update({"payload_nonce": payload_nonce})

	gateway_controller = get_gateway_controller(reference_docname)
	data = frappe.get_doc("Braintree Settings", gateway_controller).create_payment_request(data)
	# Also reachable over GET, which Frappe does not commit, and the payment must be recorded.
	frappe.db.commit()  # nosemgrep
	return data
