"""Where a payment result page may send the payer next.

Gateways append `redirect_to` to the result page URL, so it arrives from the query
string and anyone can craft it. Only a path on this site is ever followed.
"""

import re
from urllib.parse import urlsplit

import frappe

# ASCII control characters, which browsers strip from URLs before parsing them.
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


def safe_redirect_to(value, default="/"):
	"""Return `value` when it is a same-origin relative path, else `default`.

	Accepts "/path?query#fragment" only: a single leading slash, no backslashes, no
	control characters and no scheme or host, so neither "//evil.example" nor
	"javascript:" nor "/\\evil.example" gets through.
	"""
	if not isinstance(value, str) or not value.startswith("/") or value.startswith("//"):
		return default
	if "\\" in value or CONTROL_CHARACTERS.search(value):
		return default
	parts = urlsplit(value)
	if parts.scheme or parts.netloc:
		return default
	return value


def result_page_context(context):
	"""Put the sanitised redirect into a result page's context.

	`redirect_to` is always a safe path. `auto_redirect` says whether the page was
	asked to move on by itself, which it only does to a path that passed.
	"""
	requested = frappe.local.form_dict.get("redirect_to")
	context.redirect_to = safe_redirect_to(requested)
	context.auto_redirect = bool(requested) and context.redirect_to == requested
