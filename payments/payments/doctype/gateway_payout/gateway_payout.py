# Copyright (c) 2026, Frappe Technologies and contributors
# For license information, please see license.txt

"""A payout the processor sent to the bank (decisions/003 §3–4).

This app books nothing. An app that keeps the books claims a payout before it
books it, so two apps taking payments through one processor account cannot
both book the same bank credit:

	from payments.payments.doctype.gateway_payout.gateway_payout import claim, booked

	if claim(gateway_payout, "my_app"):
		entry = book_the_transfer(...)
		booked(gateway_payout, entry)

`release` gives a payout back when its booking is undone.
"""

import frappe
from frappe.model.document import Document
from frappe.utils import now_datetime


class GatewayPayout(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from payments.payments.doctype.gateway_payout_transaction.gateway_payout_transaction import (
			GatewayPayoutTransaction,
		)

		adjustment_total: DF.Currency
		amount: DF.Currency
		arrival_date: DF.Date | None
		automatic: DF.Check
		booked_by: DF.Data | None
		booked_on: DF.Datetime | None
		booking_reference: DF.Data | None
		created_at_processor: DF.Datetime | None
		currency: DF.Link | None
		fee_total: DF.Currency
		gateway: DF.Data | None
		payout_id: DF.Data | None
		period_start: DF.Datetime | None
		reconciled_on: DF.Date | None
		status: DF.Data | None
		transactions: DF.Table[GatewayPayoutTransaction]
	# end: auto-generated types

	pass


def claim(gateway_payout: str, booked_by: str) -> bool:
	"""Take `gateway_payout` for booking by `booked_by` (an app name). True when
	this call took it; False when another app already has it."""
	# One conditional UPDATE: of two callers at once, only one changes the row.
	frappe.db.sql(
		"""update `tabGateway Payout` set booked_by = %s, booked_on = %s
		where name = %s and ifnull(booked_by, '') = ''""",
		(booked_by, now_datetime(), gateway_payout),
	)
	return frappe.db._cursor.rowcount == 1


def booked(gateway_payout: str, booking_reference: str | None):
	"""Record what the payout was booked as (a journal entry, an outbox row)."""
	frappe.db.set_value("Gateway Payout", gateway_payout, "booking_reference", booking_reference)


def release(gateway_payout: str, booked_by: str):
	"""Undo a claim, so the payout can be booked again."""
	if frappe.db.get_value("Gateway Payout", gateway_payout, "booked_by") != booked_by:
		return
	frappe.db.set_value(
		"Gateway Payout",
		gateway_payout,
		{"booked_by": None, "booked_on": None, "booking_reference": None, "reconciled_on": None},
	)


def reconciled(gateway_payout: str, date):
	"""The bank reconciliation matched the booked payout (or no longer does: None)."""
	frappe.db.set_value("Gateway Payout", gateway_payout, "reconciled_on", date)
