"""Stripe payouts, fees and charges, read from Stripe (decisions/003).

Three things a consuming app needs to reconcile Stripe, and that Stripe will
tell us but nobody asked for:

- each charge's fee, net and credit date, kept as the settlement on its
  Integration Request, like the other gateways;
- each payout, kept as a Gateway Payout with the fees Stripe took since the
  previous payout, and handed to the `payment_gateway_disbursement` hook so one
  app can book it as a transfer from the Stripe balance to the bank;
- every payment that succeeded at Stripe, checked against what this site
  recorded, so a lost one reaches Unrecorded Payment (decisions/001).

A webhook per Stripe account gives each of these as it happens; a daily job
looks back 30 days for anything the webhook missed. Both go through the same
functions, which are safe to run twice.
"""

import contextlib
import json
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import add_days, flt, get_datetime, getdate, now_datetime, today
from frappe.utils.data import convert_utc_to_system_timezone, get_system_timezone

from payments.payment_gateways.doctype.stripe_settings.stripe_settings import (
	ZERO_DECIMAL_CURRENCIES,
	set_api_key,
)
from payments.utils.rate_limits import GATEWAY_LIMIT
from payments.utils.settlement import get_settlement, record_settlement

LOOKBACK_DAYS = 30
# A payment younger than this may still be on its way through the payer's
# browser, so the daily check leaves it for tomorrow.
SETTLE_GRACE = timedelta(hours=1)

CHARGE_HOOK = "payment_gateway_charge"
DISBURSEMENT_HOOK = "payment_gateway_disbursement"

# Balance transactions an app books itself: the payment, or its refund. Only
# their fee is the payout's to book.
SALE_TYPES = frozenset(("charge", "payment", "refund", "payment_refund"))
KINDS = {
	"charge": "Charge",
	"payment": "Charge",
	"refund": "Refund",
	"payment_refund": "Refund",
	"stripe_fee": "Fee",
}
# A payout that never reached the bank does not end a fee period.
NOT_PAID_OUT = frozenset(("failed", "canceled"))


# -- amounts and times ---------------------------------------------------------


def from_minor(amount, currency) -> float:
	if (currency or "").upper() in ZERO_DECIMAL_CURRENCIES:
		return flt(amount)
	return flt(flt(amount) / 100, 2)


def to_datetime(timestamp) -> datetime | None:
	"""A Stripe timestamp as a naive datetime in the system time zone."""
	if not timestamp:
		return None
	return convert_utc_to_system_timezone(datetime.fromtimestamp(timestamp, tz=UTC)).replace(tzinfo=None)


def to_date(timestamp) -> date | None:
	"""Stripe dates (arrival_date, available_on) are midnight UTC of that day."""
	return datetime.fromtimestamp(timestamp, tz=UTC).date() if timestamp else None


def to_timestamp(value) -> int:
	"""A system-time-zone date or datetime as a Stripe timestamp."""
	moment = get_datetime(value).replace(tzinfo=ZoneInfo(get_system_timezone()))
	return int(moment.timestamp())


def hook_paths(name: str) -> list[str]:
	return frappe.get_hooks(name) or []


def rollback_to(savepoint: str):
	"""Undo what a failed hook wrote. A hook that committed part way took the
	savepoint with it; what it committed stays, and there is nothing to undo."""
	with contextlib.suppress(Exception):
		frappe.db.rollback(save_point=savepoint)


def gateway_name(settings) -> str:
	return "Stripe-" + settings.gateway_name


def get_settings(gateway: str | None):
	"""The Stripe Settings named by `gateway`: its own name or its Payment Gateway's."""
	if gateway and not frappe.db.exists("Stripe Settings", gateway) and gateway.startswith("Stripe-"):
		gateway = gateway.removeprefix("Stripe-")
	if not gateway or not frappe.db.exists("Stripe Settings", gateway):
		return None
	return frappe.get_doc("Stripe Settings", gateway)


# -- settlement (§1) -----------------------------------------------------------


def record_intent_settlement(integration_request, intent) -> dict | None:
	"""Keep the charge behind a succeeded `intent`: its id, gross, fee, net and
	the day Stripe expects the money to be available."""
	import stripe

	charge = intent.get("latest_charge")
	if isinstance(charge, str):
		charge = stripe.Charge.retrieve(charge, expand=["balance_transaction"])
	if not charge:
		return None
	balance = charge.get("balance_transaction")
	if isinstance(balance, str):
		balance = stripe.BalanceTransaction.retrieve(balance)

	values = {"processor_id": charge["id"], "gross": from_minor(charge["amount"], charge["currency"])}
	# A charge converted into another currency has its fee in that one: keep it
	# out of a settlement that is in the charge's currency.
	if balance and balance["currency"] == charge["currency"]:
		values.update(
			fee=from_minor(balance["fee"], balance["currency"]),
			net=from_minor(balance["net"], balance["currency"]),
			estimated_credit_date=to_date(balance.get("available_on")),
		)
	return record_settlement(integration_request, **values)


def record_settlement_quietly(integration_request, intent):
	"""A settlement that cannot be read must never fail the payment it describes."""
	try:
		record_intent_settlement(integration_request, intent)
	except Exception:
		frappe.log_error(title="Stripe: settlement not recorded")


# -- payouts (§3) --------------------------------------------------------------


def record_payout(settings, payout):
	"""Keep a paid `payout` as a Gateway Payout and hand it on. Returns the
	record, or None when it is not ready, not paid, or before Book Payouts From.
	A payout already kept and not yet booked is handed on again."""
	if payout["status"] != "paid" or not settings.book_payouts_from:
		return None
	if payout.get("automatic") and payout.get("reconciliation_status") != "completed":
		return None  # Stripe can't list what it held yet; reconciliation_completed follows
	arrival = to_date(payout["arrival_date"])
	if arrival < getdate(settings.book_payouts_from):
		return None

	if frappe.db.exists("Gateway Payout", payout["id"]):
		doc = frappe.get_doc("Gateway Payout", payout["id"])
		if not doc.booked_by:
			hand_on(doc)
		return doc

	doc = frappe.get_doc(
		{
			"doctype": "Gateway Payout",
			"gateway": gateway_name(settings),
			"payout_id": payout["id"],
			"status": payout["status"],
			"automatic": 1 if payout.get("automatic") else 0,
			"amount": from_minor(payout["amount"], payout["currency"]),
			"currency": payout["currency"].upper(),
			"arrival_date": arrival,
			"created_at_processor": to_datetime(payout["created"]),
		}
	)
	start = period_start(settings, payout)
	doc.period_start = to_datetime(start)
	doc.fee_total, doc.adjustment_total = period_totals(start, payout["created"], payout["currency"])
	if payout.get("automatic"):
		for row in payout_transactions(payout):
			doc.append("transactions", row)

	frappe.db.savepoint("gateway_payout")
	try:
		doc.insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		# the webhook and the daily job at once: the other one kept it
		frappe.db.rollback(save_point="gateway_payout")
		return frappe.get_doc("Gateway Payout", payout["id"])

	for row in doc.transactions:
		if row.payment_intent:
			request = frappe.db.get_value(
				"Integration Request",
				{"integration_request_service": "Stripe", "request_id": row.payment_intent},
			)
			if request:
				record_settlement(request, processor_id=row.processor_id, credit_date=arrival)
	hand_on(doc)
	return doc


def period_start(settings, payout) -> int:
	"""Where this payout's fee period starts: the previous payout that reached
	the bank, or Book Payouts From. Read from Stripe, not from our records, so
	payouts kept out of order still get periods that don't overlap."""
	import stripe

	floor = to_timestamp(getdate(settings.book_payouts_from))
	earlier = stripe.Payout.list(created={"lt": payout["created"], "gte": floor}, limit=20)
	for previous in earlier.auto_paging_iter():  # newest first
		if previous["currency"] == payout["currency"] and previous["status"] not in NOT_PAID_OUT:
			return max(previous["created"], floor)
	return floor


def period_totals(start: int, end: int, currency: str) -> tuple[float, float]:
	"""What Stripe took from the balance after `start` and up to `end`: the fees
	on payments and refunds, and everything else (its own fees, disputes,
	adjustments) that is not a payment, a refund or a payout."""
	import stripe

	fees = adjustments = 0
	listing = stripe.BalanceTransaction.list(created={"gt": start, "lte": end}, currency=currency, limit=100)
	for row in listing.auto_paging_iter():
		if row["type"].startswith("payout"):
			continue
		fees += row["fee"]
		if row["type"] not in SALE_TYPES:
			adjustments -= row["amount"]
	return from_minor(fees, currency), from_minor(adjustments, currency)


def payout_transactions(payout) -> list[dict]:
	"""What an automatic payout held, one row per balance transaction."""
	import stripe

	rows = []
	listing = stripe.BalanceTransaction.list(payout=payout["id"], limit=100, expand=["data.source"])
	for row in listing.auto_paging_iter():
		if row["type"] == "payout":
			continue
		source = row.get("source") or {}
		if isinstance(source, str):
			source = {"id": source}
		currency = row["currency"]
		rows.append(
			{
				"kind": KINDS.get(row["type"], "Other"),
				"processor_id": source.get("id") or row["id"],
				"payment_intent": source.get("payment_intent"),
				"description": (row.get("description") or row["type"])[:140],
				"gross": from_minor(row["amount"], currency),
				"fee": from_minor(row["fee"], currency),
				"net": from_minor(row["net"], currency),
			}
		)
	return rows


def hand_on(doc):
	"""Tell every app about the payout. One app failing never stops the others,
	and a payout nobody booked is handed on again by the daily job."""
	charges = [row.processor_id for row in doc.transactions if row.kind == "Charge"]
	for path in hook_paths(DISBURSEMENT_HOOK):
		frappe.db.savepoint("payout_hook")
		try:
			frappe.get_attr(path)(
				gateway=doc.gateway,
				payout_id=doc.payout_id,
				date=str(doc.arrival_date),
				amount=flt(doc.amount),
				transaction_ids=charges,
				currency=doc.currency,
				automatic=bool(doc.automatic),
				gateway_payout=doc.name,
			)
		except Exception:
			rollback_to("payout_hook")
			frappe.log_error(title=f"{path} failed on payout {doc.name}")


# -- charges the site may have missed (§6) --------------------------------------


def check_charge(settings, intent, report_unknown=True) -> bool:
	"""Make sure this site recorded a payment that succeeded at Stripe. True
	when it is recorded, or was recorded just now."""
	request = requested_by(intent)
	if request:
		if frappe.db.exists("Integration Request", request):
			settle_request(settings, request, intent)
		# A request older than Log Settings keeps them was deleted with nothing left to check.
		return True

	for path in hook_paths(CHARGE_HOOK):
		frappe.db.savepoint("charge_hook")
		try:
			if frappe.get_attr(path)(gateway=gateway_name(settings), intent=intent):
				return True
		except Exception:
			rollback_to("charge_hook")
			frappe.log_error(title=f"{path} failed on Stripe payment {intent['id']}")

	if report_unknown and settings.check_unknown_charges:
		report_unknown_charge(settings, intent)
	return False


def requested_by(intent) -> str | None:
	"""The Integration Request this app opened for `intent`, if it did. A
	subscription's invoices carry it on the subscription, not the intent."""
	import stripe

	request = (intent.get("metadata") or {}).get("integration_request")
	if request or not intent.get("invoice"):
		return request
	invoice = intent["invoice"]
	if isinstance(invoice, str):
		invoice = stripe.Invoice.retrieve(invoice, expand=["subscription"])
	subscription = invoice.get("subscription")
	if isinstance(subscription, str):
		subscription = stripe.Subscription.retrieve(subscription)
	# Renewals of a subscription this app created are the subscription's
	# reference's to record, as they always were: its request is Completed.
	return ((subscription or {}).get("metadata") or {}).get("integration_request")


def settle_request(settings, request_name, intent):
	"""Finish a request the payer's browser never came back to, or keep the
	settlement of one that did."""
	import stripe

	from payments.payment_gateways.stripe_integration import settle_subscription

	request = frappe.get_doc("Integration Request", request_name)
	if request.status == "Completed":
		if (get_settlement(request_name) or {}).get("fee") is None:
			record_settlement_quietly(request, intent)
		return
	settings.integration_request = request
	settings.data = frappe._dict(json.loads(request.data or "{}"))
	if (request.request_id or "").startswith("sub_"):
		subscription = stripe.Subscription.retrieve(
			request.request_id, expand=["latest_invoice.payment_intent"]
		)
		settle_subscription(settings, subscription)
	else:
		settings.settle(intent)


def report_unknown_charge(settings, intent):
	"""A payment Stripe took that no app here recorded: straight to staff."""
	if frappe.db.exists("Unrecorded Payment", {"processor_id": intent["id"]}):
		return
	currency = intent["currency"]
	doc = frappe.get_doc(
		{
			"doctype": "Unrecorded Payment",
			"status": "Needs Attention",
			"gateway": gateway_name(settings),
			"processor_id": intent["id"],
			"payment_status": "Completed",
			"error": _("Stripe took {0} {1} on {2} ({3}), and no app on this site recorded it.").format(
				frappe.format(from_minor(intent["amount"], currency), {"fieldtype": "Float", "precision": 2}),
				currency.upper(),
				frappe.format(to_datetime(intent["created"]), {"fieldtype": "Datetime"}),
				intent.get("description") or intent["id"],
			),
			"flags_data": json.dumps({"stripe_settings": settings.name}),
		}
	).insert(ignore_permissions=True)
	doc.notify_staff()


def recheck(unrecorded) -> bool:
	"""Retry for an Unrecorded Payment with no request: ask the apps again."""
	import stripe

	data = json.loads(unrecorded.flags_data or "{}")
	settings = get_settings(data.get("stripe_settings") or unrecorded.gateway)
	if not settings:
		frappe.throw(_("The Stripe account of this payment no longer exists."))
	set_api_key(settings)
	intent = stripe.PaymentIntent.retrieve(
		unrecorded.processor_id, expand=["latest_charge.balance_transaction", "invoice"]
	)
	return check_charge(settings, intent, report_unknown=False)


# -- the daily look-back (§5) and the button ---------------------------------------


def daily():
	since = add_days(today(), -LOOKBACK_DAYS)
	for name in frappe.get_all("Stripe Settings", pluck="name"):
		settings = frappe.get_doc("Stripe Settings", name)
		if not settings.get_password("secret_key", raise_exception=False):
			continue
		try:
			sync(settings, since, now_datetime() - SETTLE_GRACE)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Stripe look-back failed for {name}")


def sync(settings, since, until):
	"""Payouts that arrived, settlements still missing their fee, and payments
	that succeeded, from `since` (a date) up to `until` (a datetime)."""
	import stripe

	set_api_key(settings)
	start, end = to_timestamp(getdate(since)), to_timestamp(until)

	payouts = stripe.Payout.list(arrival_date={"gte": start, "lte": end}, limit=100)
	for payout in payouts.auto_paging_iter():
		record_payout(settings, payout)

	for request in frappe.get_all(
		"Integration Request",
		filters={
			"integration_request_service": "Stripe",
			"status": "Completed",
			"request_id": ("like", "pi_%"),
			"creation": (">=", getdate(since)),
		},
		fields=["name", "request_id", "data"],
	):
		settlement = json.loads(request.data or "{}").get("settlement") or {}
		if settlement.get("fee") is None:
			intent = stripe.PaymentIntent.retrieve(
				request.request_id, expand=["latest_charge.balance_transaction"]
			)
			record_settlement_quietly(frappe.get_doc("Integration Request", request.name), intent)

	intents = stripe.PaymentIntent.list(
		created={"gte": start, "lte": end}, limit=100, expand=["data.latest_charge.balance_transaction"]
	)
	for intent in intents.auto_paging_iter():
		if intent["status"] == "succeeded":
			check_charge(settings, intent)


@frappe.whitelist(methods=["POST"])
def fetch_from_stripe(gateway: str, from_date: str, to_date: str):
	"""The Fetch from Stripe button: the daily job, for dates staff choose."""
	settings = frappe.get_doc("Stripe Settings", gateway)
	settings.check_permission("write")
	if getdate(from_date) > getdate(to_date):
		frappe.throw(_("From Date must be on or before To Date."))
	until = min(get_datetime(add_days(to_date, 1)), now_datetime() - SETTLE_GRACE)
	frappe.enqueue(
		"payments.payment_gateways.stripe_reconciliation.sync_in_background",
		queue="long",
		settings_name=settings.name,
		since=str(getdate(from_date)),
		until=str(until),
		user=frappe.session.user,
	)


def sync_in_background(settings_name, since, until, user):
	settings = frappe.get_doc("Stripe Settings", settings_name)
	sync(settings, since, until)
	frappe.publish_realtime(
		"msgprint",
		_("Fetched {0} from Stripe.").format(settings.gateway_name),
		user=user,
	)


# -- the webhook (§2) ---------------------------------------------------------------


# Stripe calls this unauthenticated; the signature is checked with the account's
# signing secret before anything is read or written.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep
@rate_limit(**GATEWAY_LIMIT)
def webhook(gateway: str | None = None):
	"""Receive events from one Stripe account. Each Stripe Settings record has
	its own endpoint, naming the record in the query string:

		/api/method/payments.payment_gateways.stripe_reconciliation.webhook?gateway=<Gateway Name>

	`payout.paid` and `payout.reconciliation_completed` keep the payout;
	`payment_intent.succeeded` checks the payment was recorded, without
	reporting it as unknown (the daily job does that, once the payer's browser
	has had time). Anything else is answered and dropped.
	"""
	import stripe

	settings = get_settings(gateway)
	secret = settings.get_password("webhook_secret", raise_exception=False) if settings else None
	if not secret:
		frappe.throw(_("Unknown Stripe account"), exc=frappe.PermissionError)
	try:
		event = stripe.Webhook.construct_event(
			frappe.request.get_data(), frappe.get_request_header("Stripe-Signature"), secret
		)
	except (ValueError, stripe.error.SignatureVerificationError):
		frappe.throw(_("Stripe Webhook Signature Verification Failed"), exc=frappe.PermissionError)

	kind, obj = event["type"], event["data"]["object"]
	set_api_key(settings)
	if kind in ("payout.paid", "payout.reconciliation_completed"):
		record_payout(settings, stripe.Payout.retrieve(obj["id"]))
		return {"status": "processed"}
	if kind == "payment_intent.succeeded":
		intent = stripe.PaymentIntent.retrieve(obj["id"], expand=["latest_charge.balance_transaction"])
		check_charge(settings, intent, report_unknown=False)
		return {"status": "processed"}
	return {"status": "ignored"}
