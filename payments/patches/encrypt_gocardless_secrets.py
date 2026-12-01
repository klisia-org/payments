"""Move GoCardless access tokens and webhook secrets from plain columns to the encrypted store.

Both fields used to be Data; now that they are Password fields, every row's
plaintext goes to __Auth the way a Desk save would store it, and the column is
left holding Frappe's dummy mask so the form still shows the secret as set.
"""

import frappe
from frappe.utils.password import set_encrypted_password

DOCTYPE = "GoCardless Settings"
FIELDS = ("access_token", "webhooks_secret")


def execute():
	if not frappe.db.table_exists(DOCTYPE):
		return

	for row in frappe.get_all(DOCTYPE, fields=["name", *FIELDS]):
		for fieldname in FIELDS:
			value = row.get(fieldname)
			if not value or "".join(set(value)) == "*":
				continue
			set_encrypted_password(DOCTYPE, row.name, value, fieldname)
			frappe.db.set_value(DOCTYPE, row.name, fieldname, "*" * len(value), update_modified=False)

	from payments.payment_gateways.doctype.gocardless_settings import clear_cache

	clear_cache()
