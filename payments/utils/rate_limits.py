"""Request limits for the guest payment endpoints.

Both limits count requests per client IP (Frappe's default) over a one-minute
window, so a payer who retries a few times is never refused.
"""

# Browser calls a payer makes while checking out: initiate, confirm, poll.
PAYER_LIMIT = {"limit": 30, "seconds": 60}

# Callbacks and webhooks the gateway itself sends. The number is deliberately
# high: a gateway retries anything that gets a 4xx/5xx and some disable an
# endpoint that keeps failing, so a legitimate burst (a batch of settlements,
# a backlog replayed after an outage) must never trip it. It only stops a flood.
GATEWAY_LIMIT = {"limit": 600, "seconds": 60}
