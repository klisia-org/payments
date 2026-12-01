# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: MIT. See LICENSE

import json

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import flt, fmt_money

from payments.payment_gateways.doctype.asaas_settings.asaas_settings import (
	get_payer_tax_id,
	mask_cpf_cnpj,
)
from payments.utils.rate_limits import PAYER_LIMIT
from payments.utils.utils import validate_integration_request

no_cache = 1

expected_keys = (
	"amount",
	"title",
	"description",
	"reference_doctype",
	"reference_docname",
	"payer_name",
	"payer_email",
	"currency",
)


def get_context(context):
	context.no_cache = 1

	try:
		validate_integration_request(frappe.form_dict["token"])

		doc = frappe.get_doc("Integration Request", frappe.form_dict["token"])
		payment_details = json.loads(doc.data)

		for key in expected_keys:
			context[key] = payment_details.get(key)

		context["token"] = frappe.form_dict["token"]
		context["amount"] = flt(context["amount"])
		context["formatted_amount"] = fmt_money(context["amount"], currency=context["currency"])
		context["is_subscription"] = bool(payment_details.get("subscription_details"))
		cpf_cnpj = get_payer_tax_id(payment_details)
		context["cpf_cnpj_on_file"] = mask_cpf_cnpj(cpf_cnpj) if cpf_cnpj else None

	except Exception:
		frappe.redirect_to_message(
			_("Invalid Token"),
			_("Seems token you are using is invalid!"),
			http_status_code=400,
			indicator_color="red",
		)

		frappe.local.flags.redirect_location = frappe.local.response.location
		raise frappe.Redirect


@frappe.whitelist(allow_guest=True)  # nosemgrep -- reviewed guest endpoint (093)
@rate_limit(**PAYER_LIMIT)
def make_payment(token, cpf_cnpj=None, payer_name=None, payer_phone=None):
	# a blank cpf_cnpj means "the one on file", looked up again server-side
	validate_integration_request(token)

	data = frappe.get_doc("Asaas Settings").create_request(
		{
			"token": token,
			"cpf_cnpj": cpf_cnpj,
			"payer_name": payer_name,
			"payer_phone": payer_phone,
		}
	)
	frappe.db.commit()
	return data
