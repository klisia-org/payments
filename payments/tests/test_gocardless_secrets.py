"""GoCardless secrets live in the encrypted store, and the patch moves old plaintext there."""

import json
from pathlib import Path

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils.password import get_decrypted_password

from payments.patches import encrypt_gocardless_secrets

DOCTYPE = "GoCardless Settings"
JSON = (
	Path(__file__).resolve().parents[1]
	/ "payment_gateways"
	/ "doctype"
	/ "gocardless_settings"
	/ "gocardless_settings.json"
)


class TestGoCardlessSecrets(IntegrationTestCase):
	def test_both_secrets_are_password_fields(self):
		fields = {f["fieldname"]: f["fieldtype"] for f in json.loads(JSON.read_text())["fields"]}
		self.assertEqual(fields["access_token"], "Password")
		self.assertEqual(fields["webhooks_secret"], "Password")

	def test_the_patch_moves_plaintext_into_the_encrypted_store(self):
		name = f"gc-secret-{frappe.generate_hash(length=6)}"
		frappe.db.sql(
			"insert into `tabGoCardless Settings` (name, gateway_name, access_token, webhooks_secret) "
			"values (%s, %s, %s, %s)",
			(name, name, "plain-token-123", "plain-hook-456"),  # pragma: allowlist secret
		)
		encrypt_gocardless_secrets.execute()
		row = frappe.db.get_value(DOCTYPE, name, ["access_token", "webhooks_secret"], as_dict=True)
		self.assertNotIn("plain", row.access_token)
		self.assertNotIn("plain", row.webhooks_secret)
		self.assertEqual(get_decrypted_password(DOCTYPE, name, "access_token"), "plain-token-123")
		self.assertEqual(get_decrypted_password(DOCTYPE, name, "webhooks_secret"), "plain-hook-456")

	def test_the_patch_is_idempotent(self):
		name = f"gc-secret-{frappe.generate_hash(length=6)}"
		frappe.db.sql(
			"insert into `tabGoCardless Settings` (name, gateway_name, access_token) values (%s, %s, %s)",
			(name, name, "plain-token-789"),  # pragma: allowlist secret
		)
		encrypt_gocardless_secrets.execute()
		encrypt_gocardless_secrets.execute()
		self.assertEqual(get_decrypted_password(DOCTYPE, name, "access_token"), "plain-token-789")
