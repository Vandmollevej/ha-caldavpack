"""Constants for iCloud Calendar."""

from __future__ import annotations

DOMAIN = "icloud_calendar"

CONF_APPLE_ID = "apple_id"
CONF_APP_PASSWORD = "app_password"
CONF_SERVER = "server"  # only used by tests; real setups always talk to iCloud
CONF_SCAN_INTERVAL = "scan_interval"  # seconds between checks for changes
CONF_CALENDARS = "calendars"  # hrefs of the calendars to show; missing = all of them

# What each calendar is for: a person (shown in the header) or a category (a shared view).
CONF_PROFILES = "profiles"  # {calendar path: {kind, name, color, icon, picture}}
PROFILE_KIND = "kind"
PROFILE_NAME = "name"
PROFILE_COLOR = "color"
PROFILE_ICON = "icon"
PROFILE_PICTURE = "picture"
PROFILE_DEFAULT_NEW = "default_new"  # pre-selected when a new event is created
KIND_PERSON = "person"
KIND_CATEGORY = "category"

CALDAV_URL = "https://caldav.icloud.com"

DEFAULT_SCAN_INTERVAL = 120
MIN_SCAN_INTERVAL = 30
MAX_SCAN_INTERVAL = 3600

# Events older than this are not downloaded (long-running series are still found).
HISTORY_DAYS = 730
# How far ahead the "next event" state of every calendar looks.
UPCOMING_DAYS = 45

SERVICE_REFRESH = "refresh"
