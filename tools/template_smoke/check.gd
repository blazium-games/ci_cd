extends SceneTree

func _initialize() -> void:
	var crashes = Engine.get_singleton("CrashReporter")
	var analytics = Engine.get_singleton("Analytics")
	if crashes == null or analytics == null:
		printerr("The export template lacks a reporting singleton.")
		quit(1)
		return
	if crashes.is_enabled() or analytics.is_enabled():
		printerr("Reporting must remain disabled for an unconfigured project.")
		quit(1)
		return
	ProjectSettings.set_setting("application/analytics/enabled", true)
	ProjectSettings.set_setting("application/analytics/require_user_consent", true)
	analytics.set_consent(true)
	if not crashes.is_breakpad_enabled() or not analytics.is_enabled():
		printerr("Native reporting support is missing from the export template.")
		quit(1)
		return
	analytics.set_consent(false)
	print("Native reporting available and off by default")
	quit()
