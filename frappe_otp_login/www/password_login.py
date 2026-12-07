import frappe
from frappe import _

from frappe.www.login import get_context as get_native_login_context

no_cache = True


def get_context(context):
	get_native_login_context(context)
	context["title"] = _("ورود با رمز عبور")
	return context
