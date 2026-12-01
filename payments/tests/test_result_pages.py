"""The payment result pages follow `redirect_to` only to a path on this site."""

from urllib.parse import urlencode

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils import set_request
from frappe.website.serve import get_response_content

from payments.utils.redirect import safe_redirect_to

REJECTED = (
	"javascript:alert(1)",
	"//evil.example/phish",
	"https://evil.example/",
	"/\\evil.example",
	"\\\\evil.example",
	"/path\nLocation: evil",
	"/\tevil",
	"evil.example",
	"",
	None,
	["/list"],
)

ACCEPTED = ("/", "/orders", "/orders/ORD-1?paid=1#top", "/path:with:colons")


class UnitTestSafeRedirect(UnitTestCase):
	def test_rejects_other_origins_schemes_and_control_characters(self):
		for value in REJECTED:
			with self.subTest(value=value):
				self.assertEqual(safe_redirect_to(value), "/")
		self.assertEqual(safe_redirect_to("//evil.example", default="/home"), "/home")

	def test_accepts_a_relative_path(self):
		for value in ACCEPTED:
			with self.subTest(value=value):
				self.assertEqual(safe_redirect_to(value), value)


class TestResultPages(IntegrationTestCase):
	"""Render the pages the way a browser reaches them."""

	def setUp(self):
		self.todo = frappe.get_doc({"doctype": "ToDo", "description": "Pay"}).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.rollback()

	def render(self, page, **query):
		if page == "payment-success":
			query.update(doctype="ToDo", docname=self.todo.name)
		set_request(method="GET", path=f"/{page}?{urlencode(query)}")
		frappe.local.form_dict = frappe._dict(query)
		return get_response_content(page)

	def test_other_origins_fall_back_to_the_home_page(self):
		for page in ("payment-success", "payment-failed", "payment-cancel"):
			for value, marker in {
				"javascript:alert(document.domain)": "javascript:",
				"//evil.example/phish": "evil.example",
			}.items():
				with self.subTest(page=page, value=value):
					html = self.render(page, redirect_to=value)
					self.assertNotIn(marker, html)
					self.assertIn('href="/"', html)

	def test_a_path_with_quotes_is_escaped_not_spliced(self):
		# A valid path, but one that breaks out of the attribute or the script string if echoed raw.
		value = "/ok' onmouseover='alert(1)"
		for page in ("payment-success", "payment-failed", "payment-cancel"):
			with self.subTest(page=page):
				html = self.render(page, redirect_to=value)
				self.assertNotIn(value, html)
				self.assertNotIn("/ok'", html)
				self.assertIn('href="/ok&#39; onmouseover=&#39;alert(1)"', html)
				if page == "payment-success":
					self.assertIn('var redirect_to = "/ok\\u0027 onmouseover=\\u0027alert(1)";', html)

	def test_a_relative_path_is_followed(self):
		html = self.render("payment-success", redirect_to="/orders/ORD-1?paid=1")
		self.assertIn('href="/orders/ORD-1?paid=1"', html)
		self.assertIn('var redirect_to = "/orders/ORD-1?paid=1";', html)
		self.assertIn("if (true)", html)

	def test_no_redirect_means_no_auto_redirect(self):
		html = self.render("payment-success")
		self.assertIn('href="/"', html)
		self.assertIn("if (false)", html)

	def test_a_rejected_redirect_does_not_auto_redirect(self):
		html = self.render("payment-success", redirect_to="//evil.example")
		self.assertIn("if (false)", html)
		self.assertNotIn("evil.example", html)
