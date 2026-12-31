"""Constants for Czech water portals (USYS)."""
from datetime import timedelta

DOMAIN = "usys_water"

CONF_BASE_URL = "base_url"
CONF_DAILY_LIMIT = "daily_limit_l"
CONF_INTERVAL = "interval_hours"
CONF_LEAK_TOLERANCE = "leak_tolerance_l"
CONF_LEAK_WINDOW = "leak_window_hours"
CONF_METERS = "meters"
# Excluded instead of selected meters are stored, so that a replacement meter is
# picked up by itself.
CONF_EXCLUDED_METERS = "excluded_meters"
CONF_PRICE = "price_per_m3"
CONF_PRICE_DELETE = "prices_to_delete"
CONF_PRICE_FIRST = "price_from_beginning"
CONF_PRICE_FROM = "price_valid_from"
# History of prices, oldest first: {"from": UTC time or None, "price": number}.
# The first one has no start, so it covers all older water use.
CONF_PRICES = "prices"
CONF_UTILITY = "utility"

DEFAULT_INTERVAL = 6
MIN_INTERVAL = 1
MAX_INTERVAL = 24
# Added to every wait, so that installations do not call a portal all at once.
MAX_JITTER = timedelta(minutes=10)
# First wait after an error. Doubles up to the normal interval.
FIRST_RETRY = timedelta(minutes=30)
# A login that used to work gets one more attempt after this time, because a portal in
# trouble can look the same as a wrong password.
LOGIN_RETRY = timedelta(hours=2)
# Loads in a row without the older history before the user is told.
HISTORY_FAILURES = 3

# Suspected leak: no hour at or below the tolerance within the window.
DEFAULT_LEAK_WINDOW = 24
MIN_LEAK_WINDOW = 2
MAX_LEAK_WINDOW = 168
DEFAULT_LEAK_TOLERANCE = 0
# Older readings say nothing about the present, so warnings become unknown.
MAX_READING_AGE = timedelta(hours=24)

# Only utilities confirmed with a real account. Others can be entered by address.
UTILITIES = {"vak_beroun": ("VAK Beroun", "https://zakaznik.vakberoun.cz/")}
OTHER_UTILITY = "other"
