import json
import secrets

import frappe
from frappe import _


def generate_otp() -> str:
	return f"{secrets.randbelow(900000) + 100000:06d}"


def store_otp(identifier: str, otp: str, user: str = "", expiry: int = 300) -> None:
	data = {"otp": otp, "user": user}
	frappe.cache.set_value(f"otp_login:{identifier}", data, expires_in_sec=expiry)


def get_stored_otp(identifier: str) -> str | None:
	data = frappe.cache.get_value(f"otp_login:{identifier}")
	if isinstance(data, dict):
		return data.get("otp")
	return data


def get_stored_user(identifier: str) -> str | None:
	data = frappe.cache.get_value(f"otp_login:{identifier}")
	if isinstance(data, dict):
		return data.get("user")
	return None


def delete_stored_otp(identifier: str) -> None:
	frappe.cache.delete_value(f"otp_login:{identifier}")


def check_rate_limit(identifier: str, ip_address: str | None = None) -> bool:
	key = frappe.cache.make_key(f"otp_login_rate:{identifier}")
	count = frappe.cache.incrby(key, 1)
	if count == 1:
		frappe.cache.expire(key, 900)
	if count > 5:
		return False

	# Limit requests from a single client too, so rotating identifiers cannot
	# bypass the per-identifier limit.
	if ip_address:
		ip_key = frappe.cache.make_key(f"otp_login_ip_rate:{ip_address}")
		ip_count = frappe.cache.incrby(ip_key, 1)
		if ip_count == 1:
			frappe.cache.expire(ip_key, 900)
			return True
		return ip_count <= 20

	return True


def check_failure_count(identifier: str) -> bool:
	key = frappe.cache.make_key(f"otp_login_fail:{identifier}")
	count = frappe.cache.incrby(key, 1)
	if count == 1:
		frappe.cache.expire(key, 300)
	return count <= 5


def find_user_by_identifier(identifier: str, user_field: str | None = None) -> str | None:
	identifier = identifier.strip().lower()

	if user_field:
		fields = [user_field]
	else:
		fields = ["email", "username", "phone", "mobile_no"]

	for field in fields:
		matches = frappe.get_all(
			"User",
			filters={field: identifier, "enabled": 1, "name": ("!=", "Guest")},
			fields=["name"],
			limit=2,
		)
		if len(matches) == 1:
			return matches[0].name
		if len(matches) > 1:
			return None

	return None


def send_otp_email(email: str, otp: str) -> None:
	site_name = (
		frappe.get_website_settings("app_name")
		or frappe.get_system_settings("app_name")
		or _("Frappe")
	)
	subject = _("Login Verification Code from {0}").format(site_name)

	frappe.sendmail(
		subject=subject,
		recipients=email,
		template="otp_login_code",
		args={"otp": otp, "site_name": site_name},
		now=True,
	)


def send_otp_http(identifier: str, otp: str, channel_name: str | None = None) -> bool:
	"""Send OTP to all enabled HTTP channels, or a specific one if channel_name is given."""
	from frappe_otp_login.otp_login.doctype.otp_login_settings.otp_login_settings import (
		OTPLoginSettings,
	)

	channels = OTPLoginSettings.get_enabled_channels()
	if channel_name:
		channels = [c for c in channels if c.channel_name == channel_name]
	if not channels:
		return False

	sent = False
	for channel in channels:
		try:
			send_http_request(channel, identifier, otp)
			sent = True
		except Exception:
			frappe.log_error(
				title=f"OTP Login: HTTP channel '{channel.channel_name}' failed",
				message=frappe.get_traceback(),
			)
	return sent


def send_http_request(channel, identifier: str, otp: str) -> None:
	"""Send a single HTTP request for a channel using the requests library."""
	import requests

	site_name = (
		frappe.get_website_settings("app_name")
		or frappe.get_system_settings("app_name")
		or _("Frappe")
	)

	# Render URL with identifier template
	try:
		url = frappe.render_template(channel.url, {"identifier": identifier})
	except Exception:
		url = channel.url.replace("{{ identifier }}", identifier)

	# Render message template
	template = channel.message_template or "Your OTP is {{ otp }}"
	try:
		body = frappe.render_template(template, {"otp": otp, "identifier": identifier, "site_name": site_name})
	except Exception:
		body = template.replace("{{ otp }}", otp).replace("{{ identifier }}", identifier).replace("{{ site_name }}", site_name)

	# Build headers
	headers = {}
	for p in (channel.get("parameters") or []):
		if p.is_header:
			headers[p.key] = p.value

	# Auth headers
	if channel.auth_type == "Bearer":
		headers["Authorization"] = f"Bearer {channel.get_password('auth_token') or ''}"
	elif channel.auth_type == "API Key":
		headers[channel.get("auth_header_name") or "X-API-Key"] = channel.get_password("auth_token") or ""
	elif channel.auth_type == "Basic":
		import base64
		user = channel.auth_username or ""
		pwd = channel.get_password("auth_password") or ""
		headers["Authorization"] = f"Basic {base64.b64encode(f'{user}:{pwd}'.encode()).decode()}"

	placement = channel.identifier_placement or "Query Parameter"
	add_identifier = placement in ("Query Parameter", "POST Parameter")
	identifier_key = channel.recipient_param or "recipient"
	otp_key = channel.otp_param or "otp"
	try:
		static_params = json.loads(channel.get("static_params") or "{}")
		if not isinstance(static_params, dict):
			raise ValueError
	except (TypeError, ValueError) as exc:
		raise ValueError("Static request parameters must be a JSON object") from exc

	if channel.method == "GET":
		params = {}
		if placement == "Query Parameter":
			params[identifier_key] = identifier
		params[otp_key] = otp
		for p in (channel.get("parameters") or []):
			if not p.is_header:
				params[p.key] = p.value
		params.update(static_params)
		resp = requests.get(url, params=params, headers=headers, timeout=10)
		_validate_response(channel, resp)

	elif channel.method == "POST":
		content_type = channel.content_type or "application/json"

		if content_type == "Raw (text/plain)":
			headers.setdefault("Content-Type", "text/plain")
			resp = requests.post(url, data=body.encode("utf-8"), headers=headers, timeout=10)

		elif content_type == "application/x-www-form-urlencoded":
			headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
			form_data = {}
			if placement == "POST Parameter":
				form_data[identifier_key] = identifier
			form_data[otp_key] = otp
			for p in (channel.get("parameters") or []):
				if not p.is_header:
					form_data[p.key] = p.value
			form_data.update(static_params)
			resp = requests.post(url, data=form_data, headers=headers, timeout=10)

		else:  # application/json
			headers.setdefault("Content-Type", "application/json")
			json_data = {}
			if placement == "POST Parameter":
				json_data[identifier_key] = identifier
			json_data[otp_key] = otp
			for p in (channel.get("parameters") or []):
				if not p.is_header:
					json_data[p.key] = p.value
			json_data.update(static_params)
			if channel.message_template:
				json_data["message"] = body
			resp = requests.post(url, json=json_data, headers=headers, timeout=10)

		_validate_response(channel, resp)


def _validate_response(channel, response) -> None:
	response.raise_for_status()
	path = channel.get("response_success_path")
	if not path:
		return

	try:
		value = response.json()
		for key in path.split("."):
			value = value[key]
	except (ValueError, KeyError, TypeError) as exc:
		raise ValueError("SMS provider response did not contain the configured success field") from exc

	if str(value) != str(channel.get("response_success_value")):
		raise ValueError("SMS provider did not report success")
