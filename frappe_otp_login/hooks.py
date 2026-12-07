app_name = "frappe_otp_login"
app_title = "ورود با کد پیامکی"
app_publisher = "Clearent"
app_description = "ورود پیش‌فرض با کد یک‌بارمصرف و امکان ورود با رمز"
app_email = "dev@clearent.in"
app_license = "GPL-3.0-or-later"

after_install = "frappe_otp_login.setup.after_install"
before_uninstall = "frappe_otp_login.setup.before_uninstall"

web_include_js = ["/assets/frappe_otp_login/js/login_button.js"]

# Keep the standard password form available under /password_login. The
# default-route redirect is enabled only after the SMS channel is configured.

add_to_apps_screen = [
	{
		"name": "otp_login",
		"logo": "/assets/frappe_otp_login/images/logo.svg",
		"title": "OTP Login",
		"route": "/app/otp-login-settings",
		"has_permission": "frappe_otp_login.api.has_app_permission"
	}
]
