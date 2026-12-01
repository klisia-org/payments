# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: MIT. See LICENSE

from payments.utils.redirect import result_page_context

no_cache = True


def get_context(context):
	result_page_context(context)
