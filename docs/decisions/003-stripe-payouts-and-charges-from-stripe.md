# 003 — Stripe payouts and charges, read from Stripe

**Date:** 2026-12-11
**Status:** Accepted 2026-12-11; implemented 2026-12-11 (uncommitted)
**Related:** 001 (Unrecorded Payment), 002 §2 (PaymentIntents; no Stripe webhook yet)

## Context

To match a bank deposit to its charges, an app needs each charge's fee, net and payout. Asaas and
Braintree record that as the settlement on the charge's Integration Request, and Braintree hands
each disbursement to the `payment_gateway_disbursement` hook. Stripe records nothing and has no
webhook here. A consuming app that wants Stripe payouts has to call Stripe itself, from a webhook
it hosts, for its own charges only. If that webhook is missed, the payout is never recorded. A
charge that succeeded at Stripe while the site recorded nothing (browser closed during 3-D Secure,
a failed webhook) goes unnoticed, which is the failure 001 exists to catch.

## Decision

1. **Stripe records the settlement.** When an intent succeeds, its charge's balance transaction
   gives `processor_id` (the charge), `gross`, `fee`, `net` and `estimated_credit_date`
   (`available_on`). `credit_date` is set when a paid payout is seen to hold the charge.
2. **Each Stripe Settings record gets a webhook endpoint** with its own signing secret. It handles
   `payout.reconciliation_completed`, `payout.paid` (for manual payouts) and
   `payment_intent.succeeded`. The webhook is the fast path; item 4 is the safety net.
3. **Each payout is kept as a Gateway Payout record.** It holds the gateway, payout id, amount,
   currency, arrival date, status, and whether it is `automatic`. An automatic payout also holds
   its balance transactions: `kind` (charge, refund, fee, other), `processor_id`,
   `payment_intent`, `gross`, `fee`, `description`. A manual payout holds none, because Stripe
   cannot say what it contained. It also holds the **fees** for its period: the fee of every
   balance transaction Stripe created after the previous payout and up to this one, plus the
   net of Stripe's own fees and adjustments. That way an app can book them once, with the
   payout. The first period starts at the **Book payouts from** date on Stripe Settings. The
   record is unique per gateway and payout id. It is then
   handed to `payment_gateway_disbursement`, the hook Braintree already calls, with the new
   keyword argument `gateway_payout` (the record's name). Consumers ignore keyword arguments they
   don't know.
4. **payments books nothing.** An app that books the payout as a transfer between the processor's
   balance and the bank **claims** it: one atomic update sets `booked_by` and
   `booking_reference` only while they are empty. That way two apps taking charges through one
   account cannot both book the payout. Gateway Payout is read-only for staff; Booked and
   Not Booked are its list filters.
5. **A daily job looks back 30 days** for each Stripe Settings record. It lists paid payouts and
   hands on any the webhook missed. It fills in settlements that lack a fee. It checks every
   intent that succeeded more than an hour ago (item 6). A **Fetch from Stripe** button on Stripe
   Settings runs the same job for a date range staff choose.
6. **Charges the site may have missed:**
   - Intent names an `integration_request` that is not `Completed`: `settle()` it, so 001's
     `record_payment` records it or opens an Unrecorded Payment.
   - Intent names no request: call the new `payment_gateway_charge` hook (`gateway`, `intent`).
     An app returns True when the charge is its own and recorded, even if it has just recorded it
     now.
   - No app claims it: an **Unrecorded Payment with no request**, straight to Needs Attention,
     keyed by a new `processor_id` field so it is opened only once. Retry calls the hook again.
     Mark Resolved covers a charge made outside the site.
   - A per-account checkbox, **Check for charges this site did not take** (on by default), turns
     this off for a Stripe account shared with other software.
7. Webhook and daily job create a payout's record under a lock on its id, so both arriving at
   once cannot create it twice.

Rejected: webhook only (a missed event is lost for good); the daily job only (deposits would show
up a day late, while the webhook is cheap once set up); booking the payout here (this app has no
books).

## Consequences

Any app taking Stripe payments gets payouts and fees without calling Stripe itself, each payout is
booked once, and a lost Stripe charge reaches the same Unrecorded Payment list as any other. Staff
set up one more webhook per Stripe account. The daily job makes a few paged list calls per
account, well inside Stripe's rate limits.

Log Settings deletes Integration Requests after 30 days, the same as the look-back. A missed
payout older than that has to be fetched with the button, and its older charges match by intent id
only. On a Stripe account shared with other software, unknown charges need Mark Resolved or the
checkbox turned off. Open: refunds made in the Stripe dashboard reach the payout but no consuming
app.

## Found in implementation

- The payer's browser, the webhook and the daily check can all settle one payment within
  seconds. `settle()` locks the Integration Request and records the payment only if it isn't
  already Completed.
- A consuming app's charge hook may commit part way, which drops the savepoint around it. A
  failed hook's rollback tolerates that.
