# Copyright (c) 2026, Frappe Technologies and Contributors
# License: MIT. See LICENSE
"""Stripe payouts, fees and charges read from Stripe (decisions/003)."""

import json
import warnings
from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import frappe
from frappe.integrations.utils import create_request_log
from frappe.tests import IntegrationTestCase

from payments.payment_gateways import stripe_reconciliation as recon
from payments.payments.doctype.gateway_payout.gateway_payout import claim, release
from payments.utils.settlement import get_settlement

MOD = "payments.payment_gateways.stripe_reconciliation"
SETTINGS = "payments.payment_gateways.doctype.stripe_settings.stripe_settings"


@contextmanager
def contained():
	"""Keep commits made by the code under test inside the test transaction."""
	frappe.db._disable_transaction_control += 1
	try:
		with warnings.catch_warnings():
			warnings.simplefilter("ignore")
			yield
	finally:
		frappe.db._disable_transaction_control -= 1


def ts(day: str, hour: int = 12) -> int:
	return int(datetime.fromisoformat(f"{day}T{hour:02d}:00:00").replace(tzinfo=UTC).timestamp())


# The apps' hooks, pointed at these functions by the tests: each delegates to a mock.
HOOK = "payments.payment_gateways.doctype.stripe_settings.test_stripe_reconciliation"
calls = {}


def first_app(**kwargs):
	return calls["first_app"](**kwargs)


def second_app(**kwargs):
	return calls["second_app"](**kwargs)


def listing(rows):
	result = MagicMock()
	result.auto_paging_iter.return_value = iter(rows)
	return result


def charge(charge_id="ch_1", amount=10000, fee=320, currency="usd"):
	return frappe._dict(
		id=charge_id,
		amount=amount,
		currency=currency,
		balance_transaction=frappe._dict(
			currency=currency, fee=fee, net=amount - fee, available_on=ts("2026-12-03", 0)
		),
	)


def intent(intent_id, request=None, **values):
	return frappe._dict(
		id=intent_id,
		status="succeeded",
		amount=10000,
		currency="usd",
		created=ts("2026-12-01"),
		description="Tuition",
		metadata={"integration_request": request} if request else {},
		latest_charge=charge(),
		invoice=None,
		**values,
	)


def payout(payout_id, **values):
	return frappe._dict(
		{
			"id": payout_id,
			"status": "paid",
			"automatic": True,
			"reconciliation_status": "completed",
			"amount": 19360,
			"currency": "usd",
			"arrival_date": ts("2026-12-05", 0),
			"created": ts("2026-12-04"),
			**values,
		}
	)


class StripeReconciliationTestCase(IntegrationTestCase):
	"""The class shares one transaction, so every test makes its own ids."""

	def setUp(self):
		super().setUp()
		self.reference = frappe.get_doc({"doctype": "ToDo", "description": "Stripe test charge"}).insert()
		self.settings = self.make_settings()
		self.hooks = {}
		calls.clear()
		self.enterContext(patch(f"{MOD}.hook_paths", side_effect=lambda name: self.hooks.get(name, [])))
		self.enterContext(patch(f"{MOD}.set_api_key"))

	def make_settings(self, **values):
		settings = frappe.get_doc(
			{
				"doctype": "Stripe Settings",
				"gateway_name": f"Test Stripe {frappe.generate_hash(length=6)}",
				"publishable_key": "pk_test",
				"secret_key": "sk_test",  # pragma: allowlist secret
				"webhook_secret": "whsec_test",  # pragma: allowlist secret
				"book_payouts_from": "2026-12-01",
				"check_unknown_charges": 1,
				**values,
			}
		)
		settings.flags.ignore_mandatory = True
		with contained():
			settings.insert(ignore_permissions=True)
		return settings

	def make_request(self, status="Queued", request_id=None):
		with contained():
			request = create_request_log(
				{"amount": 100, "reference_doctype": "ToDo", "reference_docname": self.reference.name},
				service_name="Stripe",
			)
		request.db_set({"status": status, "request_id": request_id or f"pi_{frappe.generate_hash(length=8)}"})
		return request

	def unique(self, prefix):
		return f"{prefix}_{frappe.generate_hash(length=10)}"


class IntegrationTestSettlement(StripeReconciliationTestCase):
	def test_a_succeeded_payment_keeps_its_fee_and_is_recorded_once(self):
		request = self.make_request()
		self.settings.integration_request = request
		self.settings.data = frappe._dict(json.loads(request.data))
		with patch(f"{SETTINGS}.record_payment") as record:
			self.settings.settle(intent(request.request_id, request.name))
			# the webhook, or the daily check, arriving after the payer's browser
			self.settings.settle(intent(request.request_id, request.name))

		self.assertEqual(record.call_count, 1)
		settlement = get_settlement(request.name)
		self.assertEqual(settlement["processor_id"], "ch_1")
		self.assertEqual(settlement["gross"], 100)
		self.assertEqual(settlement["fee"], 3.2)
		self.assertEqual(settlement["net"], 96.8)
		self.assertEqual(settlement["estimated_credit_date"], "2026-12-03")

	def test_a_converted_charge_keeps_no_fee_in_another_currency(self):
		request = self.make_request(status="Completed")
		converted = charge(currency="eur")
		converted.balance_transaction.currency = "usd"
		recon.record_intent_settlement(request, frappe._dict(latest_charge=converted))

		settlement = get_settlement(request.name)
		self.assertEqual(settlement["gross"], 100)
		self.assertIsNone(settlement["fee"])

	def test_zero_decimal_currencies_are_whole_units(self):
		self.assertEqual(recon.from_minor(500, "jpy"), 500)
		self.assertEqual(recon.from_minor(1999, "usd"), 19.99)


class IntegrationTestPayouts(StripeReconciliationTestCase):
	def balance_rows(self, request_intent):
		return [
			frappe._dict(
				type="charge",
				amount=10000,
				fee=320,
				net=9680,
				currency="usd",
				description="Tuition",
				source=frappe._dict(id="ch_a", payment_intent=request_intent),
			),
			frappe._dict(
				type="charge",
				amount=10000,
				fee=320,
				net=9680,
				currency="usd",
				description="Gift",
				source=frappe._dict(id="ch_b", payment_intent="pi_other"),
			),
			frappe._dict(
				type="payout", amount=-19360, fee=0, net=-19360, currency="usd", description="", source="po"
			),
		]

	def period_rows(self):
		return [
			frappe._dict(type="charge", amount=10000, fee=320),
			frappe._dict(type="refund", amount=-2000, fee=0),
			frappe._dict(type="stripe_fee", amount=-200, fee=0),
			frappe._dict(type="adjustment", amount=-5000, fee=1500),
			frappe._dict(type="payout_failure", amount=7000, fee=0),
		]

	def record(self, stripe_payout, previous=(), rows=None, period=None):
		def balance_list(**kwargs):
			return listing(
				rows if "payout" in kwargs else period if period is not None else self.period_rows()
			)

		with (
			patch("stripe.Payout.list", return_value=listing(list(previous))),
			patch("stripe.BalanceTransaction.list", side_effect=balance_list) as balance,
		):
			doc = recon.record_payout(self.settings, stripe_payout)
		return doc, balance

	def test_a_paid_payout_is_kept_with_its_period_fees_and_handed_on(self):
		request = self.make_request(status="Completed")
		self.hooks[recon.DISBURSEMENT_HOOK] = [f"{HOOK}.first_app"]
		hook = calls["first_app"] = MagicMock()
		po_id = self.unique("po")
		previous = [payout("po_prev", created=ts("2026-12-02"))]
		doc, balance = self.record(payout(po_id), previous, self.balance_rows(request.request_id))

		self.assertEqual(doc.name, po_id)
		self.assertEqual(doc.gateway, "Stripe-" + self.settings.gateway_name)
		self.assertEqual(doc.amount, 193.6)
		self.assertEqual(str(doc.arrival_date), "2026-12-05")
		# 3.20 on the charge + 15.00 on the dispute; the refund and payout rows are not Stripe's
		self.assertEqual(doc.fee_total, 18.2)
		# Stripe's own fee 2.00 and the disputed 50.00
		self.assertEqual(doc.adjustment_total, 52)
		period = balance.call_args_list[0].kwargs["created"]
		self.assertEqual(period, {"gt": ts("2026-12-02"), "lte": ts("2026-12-04")})
		self.assertEqual([row.processor_id for row in doc.transactions], ["ch_a", "ch_b"])
		self.assertEqual(get_settlement(request.name)["credit_date"], "2026-12-05")
		hook.assert_called_once()
		self.assertEqual(hook.call_args.kwargs["gateway_payout"], po_id)
		self.assertEqual(hook.call_args.kwargs["transaction_ids"], ["ch_a", "ch_b"])
		self.assertEqual(hook.call_args.kwargs["currency"], "USD")

	def test_the_first_period_starts_at_book_payouts_from_and_skips_failed_payouts(self):
		previous = [
			payout("po_failed", status="failed", created=ts("2026-12-03")),
			payout("po_eur", currency="eur", created=ts("2026-12-03")),
		]
		doc, balance = self.record(payout(self.unique("po"), automatic=False), previous, period=[])

		start = balance.call_args.kwargs["created"]["gt"]
		self.assertEqual(start, recon.to_timestamp("2026-12-01"))
		self.assertFalse(doc.transactions)  # a manual payout lists nothing

	def test_a_payout_kept_twice_is_one_record_handed_on_until_booked(self):
		po_id = self.unique("po")
		first, _ = self.record(payout(po_id), rows=[], period=[])
		with patch(f"{MOD}.hand_on") as hand_on:
			again, _ = self.record(payout(po_id), rows=[], period=[])
			self.assertEqual(again.name, first.name)
			hand_on.assert_called_once()

			claim(po_id, "books")
			self.record(payout(po_id), rows=[], period=[])
			hand_on.assert_called_once()

	def test_payouts_not_ready_or_before_book_payouts_from_are_left(self):
		for stripe_payout in (
			payout(self.unique("po"), status="in_transit"),
			payout(self.unique("po"), reconciliation_status="in_progress"),
			payout(self.unique("po"), arrival_date=ts("2026-11-30", 0)),
		):
			doc, _ = self.record(stripe_payout, rows=[], period=[])
			self.assertIsNone(doc)
			self.assertFalse(frappe.db.exists("Gateway Payout", stripe_payout.id))

	def test_one_app_failing_does_not_stop_the_others(self):
		self.hooks[recon.DISBURSEMENT_HOOK] = [f"{HOOK}.first_app", f"{HOOK}.second_app"]
		calls["first_app"] = MagicMock(side_effect=RuntimeError("books down"))
		working = calls["second_app"] = MagicMock()
		with patch("frappe.log_error"):
			self.record(payout(self.unique("po")), rows=[], period=[])
		working.assert_called_once()


class IntegrationTestClaim(StripeReconciliationTestCase):
	def test_only_the_first_app_claims_a_payout(self):
		with (
			patch("stripe.Payout.list", return_value=listing([])),
			patch("stripe.BalanceTransaction.list", return_value=listing([])),
		):
			doc = recon.record_payout(self.settings, payout(self.unique("po")))

		self.assertTrue(claim(doc.name, "billing_app"))
		self.assertFalse(claim(doc.name, "billing_app"))
		self.assertFalse(claim(doc.name, "giving_app"))
		release(doc.name, "giving_app")  # not its claim: nothing happens
		self.assertEqual(frappe.db.get_value("Gateway Payout", doc.name, "booked_by"), "billing_app")
		release(doc.name, "billing_app")
		self.assertTrue(claim(doc.name, "giving_app"))


class IntegrationTestCharges(StripeReconciliationTestCase):
	def test_a_request_the_browser_never_finished_is_recorded(self):
		request = self.make_request()
		with patch(f"{SETTINGS}.record_payment") as record:
			self.assertTrue(recon.check_charge(self.settings, intent(request.request_id, request.name)))
		record.assert_called_once()
		self.assertEqual(frappe.db.get_value("Integration Request", request.name, "status"), "Completed")
		self.assertEqual(get_settlement(request.name)["fee"], 3.2)

	def test_an_app_that_recognises_the_payment_ends_the_check(self):
		self.hooks[recon.CHARGE_HOOK] = [f"{HOOK}.first_app", f"{HOOK}.second_app"]
		calls["first_app"] = MagicMock(return_value=None)
		calls["second_app"] = MagicMock(return_value=True)
		pi = intent(self.unique("pi"))
		self.assertTrue(recon.check_charge(self.settings, pi))
		self.assertEqual(calls["second_app"].call_args.kwargs["intent"], pi)
		self.assertFalse(frappe.db.exists("Unrecorded Payment", {"processor_id": pi.id}))

	def test_a_payment_nobody_recorded_goes_to_staff_once(self):
		pi = intent(self.unique("pi"))
		self.hooks[recon.CHARGE_HOOK] = [f"{HOOK}.first_app"]
		calls["first_app"] = MagicMock(return_value=None)
		with (
			patch(
				"payments.payments.doctype.unrecorded_payment.unrecorded_payment.UnrecordedPayment.notify_staff"
			) as notify,
		):
			self.assertFalse(recon.check_charge(self.settings, pi, report_unknown=False))
			self.assertFalse(frappe.db.exists("Unrecorded Payment", {"processor_id": pi.id}))
			recon.check_charge(self.settings, pi)
			recon.check_charge(self.settings, pi)

		rows = frappe.get_all("Unrecorded Payment", {"processor_id": pi.id}, ["status", "gateway", "error"])
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Needs Attention")
		self.assertEqual(rows[0].gateway, "Stripe-" + self.settings.gateway_name)
		self.assertIn("USD", rows[0].error)
		notify.assert_called_once()

	def test_a_shared_account_can_turn_the_check_off(self):
		self.settings.check_unknown_charges = 0
		pi = intent(self.unique("pi"))
		recon.check_charge(self.settings, pi)
		self.assertFalse(frappe.db.exists("Unrecorded Payment", {"processor_id": pi.id}))

	def test_retry_asks_the_apps_again(self):
		pi = intent(self.unique("pi"))
		with patch(
			"payments.payments.doctype.unrecorded_payment.unrecorded_payment.UnrecordedPayment.notify_staff"
		):
			recon.check_charge(self.settings, pi)
		doc = frappe.get_doc("Unrecorded Payment", {"processor_id": pi.id})
		with patch(f"{MOD}.recheck", return_value=False):
			self.assertFalse(doc.retry())
		self.assertEqual(doc.status, "Needs Attention")
		self.assertIn("no app on this site recorded it", doc.error)
		with patch(f"{MOD}.recheck", return_value=True):
			self.assertTrue(doc.retry())
		self.assertEqual(doc.status, "Resolved")


class IntegrationTestTheWebhook(StripeReconciliationTestCase):
	def call(self, event=None, gateway=None, error=None):
		request = MagicMock()
		request.get_data.return_value = b"{}"
		for name, value in (("request", request), ("request_ip", "127.0.0.1")):
			self.addCleanup(setattr, frappe.local, name, getattr(frappe.local, name, None))
			setattr(frappe.local, name, value)
		construct = patch("stripe.Webhook.construct_event", return_value=event, side_effect=error)
		with construct, patch("frappe.get_request_header", return_value="t=1,v1=x"):
			return recon.webhook(gateway=gateway or self.settings.gateway_name)

	def test_a_bad_signature_is_refused(self):
		import stripe

		with self.assertRaises(frappe.PermissionError):
			self.call(error=stripe.error.SignatureVerificationError("bad", "sig"))

	def test_an_account_without_a_secret_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self.call(gateway="Stripe-nobody")
		from frappe.utils.password import remove_encrypted_password

		remove_encrypted_password("Stripe Settings", self.settings.name, "webhook_secret")
		with self.assertRaises(frappe.PermissionError):
			self.call(gateway="Stripe-" + self.settings.gateway_name)

	def test_a_payout_event_keeps_the_payout(self):
		event = {"type": "payout.paid", "data": {"object": {"id": "po_1"}}}
		with (
			patch("stripe.Payout.retrieve", return_value=payout("po_1")),
			patch(f"{MOD}.record_payout") as record,
		):
			self.assertEqual(self.call(event)["status"], "processed")
		record.assert_called_once()

	def test_a_payment_event_checks_without_reporting(self):
		event = {"type": "payment_intent.succeeded", "data": {"object": {"id": "pi_1"}}}
		with (
			patch("stripe.PaymentIntent.retrieve", return_value=intent("pi_1")),
			patch(f"{MOD}.check_charge") as check,
		):
			self.call(event)
		self.assertFalse(check.call_args.kwargs["report_unknown"])

	def test_other_events_are_answered_and_dropped(self):
		self.assertEqual(self.call({"type": "customer.created", "data": {"object": {}}})["status"], "ignored")
