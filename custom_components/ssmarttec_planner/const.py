"""Constants for the SSmartTec Smart Home Planner integration."""

DOMAIN = "ssmarttec_planner"
VERSION = "0.6.3"
DEFAULT_URL = "https://smarthome.ssmarttec.com"
CONF_KEY = "key"
CONF_LINK_ID = "link_id"
CONF_USER_ID = "user_id"
CONF_ADMIN_USER = "admin_user"   # the one SSmartTec support login the planner made here (0.6.0)
CONF_TABLET_USERS = "tablet_users"  # shared wall-tablet logins the planner made (0.6.2)
CONF_MADE_USERS = "made_users"   # household logins the planner made (only these can have their password reset)
SYSTEM_USER_NAME = "SSmartTec Smart Home Planner"
LONG_POLL_S = 20
SIGNAL_STATE = DOMAIN + "_state_{}"
BUNDLE_FILE = ".ssmarttec_planner_bundle.json"   # left in /config by a server bundle's onboard.py (one time)
