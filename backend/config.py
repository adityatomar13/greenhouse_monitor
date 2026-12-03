"""All settings come from environment variables so nothing secret lives in the code."""
import os

try:                      # optional: read a local .env file when python-dotenv is installed
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from .features import WARN_HIGH_C, HORIZON_MIN  # single source of truth for the shared threshold


def _f(name, default):
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


API_KEY = os.getenv("API_KEY", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
DB_PATH = os.getenv("DB_PATH", "data/monitor.db")

DEFAULT_NODE = os.getenv("NODE_ID", "rack1")
WEATHER_LAT = _f("WEATHER_LAT", 28.4744)
WEATHER_LON = _f("WEATHER_LON", 77.5040)
WEATHER_TTL_S = int(_f("WEATHER_TTL_S", 900))        # refresh outside weather every 15 min
DISPLAY_TZ = os.getenv("DISPLAY_TZ", "Asia/Kolkata")
RETENTION_DAYS = int(_f("RETENTION_DAYS", 30))
OFFLINE_AFTER_S = int(_f("OFFLINE_AFTER_S", 180))    # node counts as offline after 3 minutes of silence

DASHBOARD_USER = os.getenv("DASHBOARD_USER", "admin")
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "")

# Alert thresholds (see 09_thresholds_and_alert_policy). Tune for your equipment.
TEMP_WARN_HIGH = WARN_HIGH_C
TEMP_WARN_LOW = _f("TEMP_WARN_LOW", 18.0)
TEMP_CRIT_HIGH = _f("TEMP_CRIT_HIGH", 30.0)
RH_WARN_LOW = _f("RH_WARN_LOW", 35.0)
RH_WARN_HIGH = _f("RH_WARN_HIGH", 60.0)
RH_CRIT_LOW = _f("RH_CRIT_LOW", 20.0)
RH_CRIT_HIGH = _f("RH_CRIT_HIGH", 80.0)
DEW_LOW = _f("DEW_LOW", 5.5)
DEW_HIGH = _f("DEW_HIGH", 15.0)

HORIZON = HORIZON_MIN
