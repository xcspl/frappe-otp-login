import frappe
from frappe import _

from frappe_otp_login.utils import (
	check_failure_count,
	check_rate_limit,
	delete_stored_otp,
	find_user_by_identifier,
	generate_otp,
	get_stored_otp,
	get_stored_user,
	send_otp_email,
	send_otp_http,
	store_otp,
)


def has_app_permission():
	"""Permission check for desk icon visibility — System Manager only."""
	return "System Manager" in frappe.get_roles()


@frappe.whitelist(allow_guest=True)
def get_available_channels():
	"""Return list of enabled OTP channels for the login page."""
	from frappe_otp_login.otp_login.doctype.otp_login_settings.otp_login_settings import (
		OTPLoginSettings,
	)

	settings = frappe.get_single("OTP Login Settings")
	if not settings.enabled:
		return {"channels": [], "resend_cooldown": 30}

	channels = []
	resend_cooldown = settings.get("resend_cooldown") or 30

	if settings.email_enabled:
		channels.append({
			"type": "email",
			"name": "Email",
			"label": "Email",
			"identifier_label": "Email Address",
			"user_field": settings.email_search_field or "email",
		})

	for c in settings.http_channels:
		if c.enabled:
			channels.append({
				"type": "http",
				"name": c.channel_name,
				"label": "پیامک" if c.channel_name == "OTPoffice" else c.channel_name,
				"identifier_label": c.identifier_label or "Identifier",
				"user_field": c.user_field or "email",
			})

	return {"channels": channels, "resend_cooldown": resend_cooldown}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def send_otp(identifier: str, channel: str | None = None) -> dict:
	identifier = identifier.strip().lower()

	if not check_rate_limit(identifier, frappe.local.request_ip):
		frappe.throw(_("درخواست‌های زیادی ثبت شده است. ۱۵ دقیقه دیگر دوباره تلاش کنید."))

	settings = frappe.get_single("OTP Login Settings")
	if not settings.enabled or not channel:
		return {"message": _("If your details exist, you will receive an OTP.")}

	# Determine which User field to match against
	from frappe_otp_login.otp_login.doctype.otp_login_settings.otp_login_settings import _prefixed

	user_field = None
	if channel == "Email":
		if not settings.email_enabled:
			return {"message": _("If your details exist, you will receive an OTP.")}
		user_field = settings.email_search_field or "email"
	else:
		for c in settings.http_channels:
			if c.enabled and c.channel_name == channel:
				user_field = _prefixed(c.user_field or "email")
				break
		if not user_field:
			return {"message": _("If your details exist, you will receive an OTP.")}

	user = find_user_by_identifier(identifier, user_field)
	if not user:
		return {"message": _("If your details exist, you will receive an OTP.")}

	otp = generate_otp()
	store_otp(identifier, otp, user)

	sent = False

	if channel == "Email":
		user_email = frappe.db.get_value("User", user, "email")
		if user_email:
			try:
				send_otp_email(user_email, otp)
				sent = True
			except Exception:
				frappe.log_error(title="OTP Login: Email send failed", message=frappe.get_traceback())

	else:
		try:
			sent = send_otp_http(identifier, otp, channel_name=channel)
		except Exception:
			frappe.log_error(title="OTP Login: HTTP send failed", message=frappe.get_traceback())

	if not sent:
		delete_stored_otp(identifier)

	return {"message": _("If your details exist, you will receive an OTP.")}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def send_otp_via_channel(channel: str, identifier: str) -> dict:
	"""Send OTP via a specific channel. Channel name in the path."""
	return send_otp(identifier=identifier, channel=channel)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def verify_otp(identifier: str, otp: str) -> dict:
	identifier = identifier.strip().lower()
	otp = otp.strip()

	stored_otp = get_stored_otp(identifier)
	if not stored_otp:
		frappe.throw(_("کد ورود نامعتبر یا منقضی شده است. دوباره درخواست کد کنید."))

	if not check_failure_count(identifier):
		delete_stored_otp(identifier)
		frappe.throw(_("کد ورود نامعتبر یا منقضی شده است. دوباره درخواست کد کنید."))

	if stored_otp != otp:
		frappe.throw(_("کد ورود نامعتبر یا منقضی شده است. دوباره درخواست کد کنید."))

	user = get_stored_user(identifier)
	delete_stored_otp(identifier)

	if not user or not frappe.db.get_value("User", {"name": user, "enabled": 1}, "name"):
		frappe.throw(_("کد ورود نامعتبر یا منقضی شده است. دوباره درخواست کد کنید."))

	from frappe.auth import LoginManager

	frappe.local.login_manager = LoginManager()
	frappe.local.login_manager.login_as(user)

	# Determine redirect: Website Users → portal, System Users → desk
	user_type = frappe.db.get_value("User", user, "user_type")
	if user_type == "Website User":
		redirect_to = frappe.get_website_settings("home_page") or "/"
	else:
		redirect_to = "/desk"

	return {
		"message": "Logged In",
		"redirect_to": redirect_to,
	}
