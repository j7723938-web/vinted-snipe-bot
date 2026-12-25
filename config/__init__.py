from config.settings import Settings, get_settings

__all__ = ["Settings", "get_settings"]

# Note: config.runtime (DB-backed live overrides) is intentionally NOT
# imported here, to avoid a circular import at package-load time (it depends
# on database.session, which does not depend on config.runtime). Import it
# directly where needed: `from config.runtime import get_poll_interval_seconds`.
