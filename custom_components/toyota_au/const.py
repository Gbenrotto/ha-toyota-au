"""Constants for the Toyota AU integration."""

DOMAIN = "toyota_au"

CONF_PROFILE = "profile"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_GUID = "guid"
CONF_OTP = "otp"
CONF_SCAN_INTERVAL_MIN = "scan_interval_minutes"

DEFAULT_SCAN_INTERVAL_MIN = 15
MIN_SCAN_INTERVAL_MIN = 5
MAX_SCAN_INTERVAL_MIN = 720

# Put your completed profile here: <config>/toyota_au_profile.json
PROFILE_FILENAME = "toyota_au_profile.json"

# Consecutive failed polls (non-credential causes) before raising a repair.
FAILURES_BEFORE_REPAIR = 6
ISSUE_PROFILE_OUTDATED = "profile_outdated"

MANUFACTURER = "Toyota"
