import os

SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]

# ---------- Branding ----------
APP_NAME = os.getenv("APP_NAME", "Dashboards")
APP_ICON = os.getenv("APP_ICON", "/static/assets/images/branding/blank.svg")
APP_ICON_WIDTH = int(os.getenv("APP_ICON_WIDTH", "0"))
LOGO_TARGET_PATH = "/dashboard/list/"
LOGO_TOOLTIP = APP_NAME
FAVICONS = [{"href": "/static/assets/images/branding/favicon.svg"}]

# Metadata DB: prefer Railway/Heroku-style DATABASE_URL (Postgres), fall back to local SQLite.
_db_url = os.getenv("DATABASE_URL", "").strip()
if _db_url:
    if _db_url.startswith("postgres://"):
        _db_url = _db_url.replace("postgres://", "postgresql://", 1)
    SQLALCHEMY_DATABASE_URI = _db_url
else:
    SQLALCHEMY_DATABASE_URI = "sqlite:////app/superset_home/superset.db"

ROW_LIMIT = 50000
SUPERSET_WEBSERVER_TIMEOUT = 120

WTF_CSRF_ENABLED = True
# Behind a proxy (Railway/Cloudflare/etc.) — trust X-Forwarded-* headers
ENABLE_PROXY_FIX = True
# Talisman handles CSP; leave off until we have time to scope it
TALISMAN_ENABLED = False

LANGUAGES = {
    "en": {"flag": "us", "name": "English"},
    "ru": {"flag": "ru", "name": "Russian"},
}
BABEL_DEFAULT_LOCALE = "ru"

FEATURE_FLAGS = {
    "DASHBOARD_NATIVE_FILTERS": True,
    "DASHBOARD_CROSS_FILTERS": True,
    "DASHBOARD_RBAC": True,
    "ENABLE_TEMPLATE_PROCESSING": True,
    "ALERT_REPORTS": False,
}

# When you grant the "Public" role access to a dashboard, anonymous viewers
# get whatever Gamma can do. Default Public has no permissions, so this is
# opt-in per-dashboard via Settings → List Roles → Public → Edit.
PUBLIC_ROLE_LIKE = "Gamma"

PREVENT_UNSAFE_DB_CONNECTIONS = False
