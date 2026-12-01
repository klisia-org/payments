# Copyright (c) 2018, Frappe Technologies and contributors
# For license information, please see license.txt


import hashlib
import hmac
import json

import frappe
from frappe.rate_limiter import rate_limit
from frappe.utils.password import get_decrypted_password

from payments.utils.rate_limits import GATEWAY_LIMIT


@frappe.whitelist(allow_guest=True)  # nosemgrep -- reviewed guest endpoint (093)
@rate_limit(**GATEWAY_LIMIT)
def webhooks():
	r = frappe.request
	if not r:
		return

	if not authenticate_signature(r):
		raise frappe.AuthenticationError

	gocardless_events = json.loads(r.get_data()) or []
	for event in gocardless_events["events"]:
		set_status(event)

	return 200


def set_status(event):
	resource_type = event.get("resource_type", {})

	if resource_type == "mandates":
		set_mandate_status(event)


def set_mandate_status(event):
	mandates = []
	if isinstance(event["links"], list):
		for link in event["links"]:
			mandates.append(link["mandate"])
	else:
		mandates.append(event["links"]["mandate"])

	if (
		event["action"] == "pending_customer_approval"
		or event["action"] == "pending_submission"
		or event["action"] == "submitted"
		or event["action"] == "active"
	):
		disabled = 0
	else:
		disabled = 1

	for mandate in mandates:
		frappe.db.set_value("GoCardless Mandate", mandate, "disabled", disabled)


def authenticate_signature(r):
	"""Returns True if the received signature matches the generated signature"""
	received_signature = frappe.get_request_header("Webhook-Signature")

	if not received_signature:
		return False

	for key in get_webhook_keys():
		computed_signature = hmac.new(key.encode("utf-8"), r.get_data(), hashlib.sha256).hexdigest()
		if hmac.compare_digest(str(received_signature), computed_signature):
			return True

	return False


def get_webhook_keys():
	def _get_webhook_keys():
		webhook_keys = [
			get_decrypted_password("GoCardless Settings", name, "webhooks_secret", raise_exception=False)
			for name in frappe.get_all("GoCardless Settings", pluck="name")
		]

		return [key for key in webhook_keys if key]

	return frappe.cache().get_value("gocardless_webhooks_secret", _get_webhook_keys)


def clear_cache():
	frappe.cache().delete_value("gocardless_webhooks_secret")
