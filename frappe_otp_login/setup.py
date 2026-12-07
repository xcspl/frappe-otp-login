import frappe


def after_install():
	"""Create OTP Login Settings singleton with preset channels.
	Idempotent: safe to call multiple times."""
	if frappe.db.exists("OTP Login Settings", "OTP Login Settings"):
		settings = frappe.get_single("OTP Login Settings")
	else:
		settings = frappe.new_doc("OTP Login Settings")

	settings = frappe.get_single("OTP Login Settings")
	settings.enabled = 1
	settings.make_otp_default = 0
	settings.email_enabled = 1
	settings.email_search_field = "email"
	settings.resend_cooldown = 30

	# Add preset channels only if none exist (idempotent)
	existing_names = {c.channel_name for c in settings.http_channels}

	if "ntfy.sh" not in existing_names:
		ntfy = settings.append("http_channels")
		ntfy.channel_name = "ntfy.sh"
		ntfy.enabled = 0
		ntfy.method = "POST"
		ntfy.url = "https://ntfy.sh/{{ identifier }}"
		ntfy.auth_type = "None"
		ntfy.identifier_label = "Subscribed Topic"
		ntfy.user_field = "email"
		ntfy.identifier_placement = "URL Path"
		ntfy.content_type = "Raw (text/plain)"
		ntfy.message_template = "Your OTP code is {{ otp }}"

	if "Generic Indian SMS Provider" not in existing_names:
		sms = settings.append("http_channels")
		sms.channel_name = "Generic Indian SMS Provider"
		sms.enabled = 0
		sms.method = "GET"
		sms.url = "https://api.example.com/sendotp"
		sms.auth_type = "None"
		sms.content_type = "application/x-www-form-urlencoded"
		sms.identifier_label = "Phone Number"
		sms.user_field = "phone"
		sms.identifier_placement = "Query Parameter"
		sms.recipient_param = "mobiles"
		sms.otp_param = "message"
		sms.message_template = "{{ otp }} is your OTP for {{ site_name }}"

	settings.save(ignore_permissions=True)

	# Frappe 17 renamed Desktop Icon.type to icon_type.
	icon_meta = frappe.get_meta("Desktop Icon")
	icon_type_field = "icon_type" if icon_meta.has_field("icon_type") else "type"
	if icon_meta.has_field(icon_type_field):
		for icon in frappe.get_all(
			"Desktop Icon",
			filters={"app": "frappe_otp_login", icon_type_field: ("is", "not set")},
			fields=["name"],
		):
			frappe.db.set_value("Desktop Icon", icon.name, icon_type_field, "App")

	frappe.db.commit()


def configure_qasedak_sms():
	"""Configure OTPoffice from the already-saved SMS Settings without exposing its API key."""
	sms_settings = frappe.get_doc("SMS Settings", "SMS Settings")
	if sms_settings.sms_gateway_url != "https://api.smsapp.ir/v2/send/verify":
		frappe.throw("درگاه ذخیره‌شده با درگاه پیامک OTPoffice مطابقت ندارد؛ تنظیمات تغییری نکرد.")

	api_key = next(
		(
			parameter.value
			for parameter in sms_settings.parameters
			if parameter.parameter.lower() == "apikey" and parameter.header
		),
		None,
	)
	if not api_key:
		frappe.throw("سربرگ apikey در تنظیمات SMS پیدا نشد؛ تنظیمات تغییری نکرد.")

	settings = frappe.get_single("OTP Login Settings")
	settings.enabled = 1
	settings.email_enabled = 0
	channel = next((c for c in settings.http_channels if c.channel_name == "OTPoffice"), None)
	if not channel:
		channel = settings.append("http_channels", {})
	channel.channel_name = "OTPoffice"
	channel.enabled = 1
	channel.identifier_label = "شماره موبایل"
	channel.user_field = "mobile_no"
	channel.method = "POST"
	channel.url = sms_settings.sms_gateway_url
	channel.identifier_placement = "POST Parameter"
	channel.recipient_param = sms_settings.receiver_parameter or "receptor"
	channel.content_type = "application/x-www-form-urlencoded"
	channel.otp_param = sms_settings.message_parameter or "param1"
	channel.auth_type = "API Key"
	channel.auth_header_name = "apikey"
	channel.auth_token = api_key
	channel.message_template = "{{ otp }}"
	channel.static_params = '{"type":"1","template":"OTPoffice"}'
	channel.response_success_path = "result"
	channel.response_success_value = "success"
	channel.set("parameters", [])

	settings.save(ignore_permissions=True)
	return {"configured": True, "channel": "OTPoffice", "default_login_redirect": False}


def send_test_qasedak_sms(user: str) -> dict:
	"""Send one real OTP to an enabled user's saved mobile number and report only a masked result."""
	user_doc = frappe.get_doc("User", user)
	phone = user_doc.mobile_no
	if not user_doc.enabled or not phone:
		frappe.throw("کاربر فعال یا شماره موبایل ثبت‌شده پیدا نشد.")

	settings = frappe.get_single("OTP Login Settings")
	channel = next(
		(c for c in settings.http_channels if c.channel_name == "OTPoffice" and c.enabled),
		None,
	)
	if not channel:
		frappe.throw("کانال OTPoffice فعال نیست.")

	from frappe_otp_login.utils import generate_otp, send_http_request, store_otp

	code = generate_otp()
	store_otp(phone, code, user)
	try:
		send_http_request(channel, phone, code)
	except Exception as exc:
		frappe.cache.delete_value(f"otp_login:{phone}")
		raise frappe.ValidationError("درگاه پیامک، ارسال آزمایشی OTP را نپذیرفت.") from exc

	return {"provider_accepted": True, "phone_suffix": phone[-4:]}


def enable_otp_default_login() -> dict:
	"""Make OTP the /login default while retaining the native password form."""
	settings = frappe.get_single("OTP Login Settings")
	if not settings.enabled or not any(c.enabled for c in settings.http_channels):
		frappe.throw("ابتدا یک کانال OTP فعال کنید.")

	settings.make_otp_default = 1
	settings.save(ignore_permissions=True)
	return {"default_login": "/otp_login", "password_login": "/password_login"}


def before_uninstall():
	"""Cleanup before bench uninstall-app removes the app."""
	clear_otp_redis_keys()
	delete_desktop_icon()


def clear_otp_redis_keys():
	"""Remove OTP codes, rate-limit counters, and failure counters from Redis."""
	try:
		prefix = frappe.cache.make_key("otp_login")
		cursor = 0
		deleted = 0
		while True:
			cursor, keys = frappe.cache.scan(cursor, match=f"{prefix}*", count=100)
			if keys:
				frappe.cache.delete(*keys)
				deleted += len(keys)
			if cursor == 0:
				break
		if deleted:
			print(f"Cleared {deleted} OTP Redis keys")
	except Exception:
		pass


def delete_desktop_icon():
	try:
		frappe.db.delete("Desktop Icon", {"app": "frappe_otp_login"})
		frappe.db.commit()
	except Exception:
		pass
