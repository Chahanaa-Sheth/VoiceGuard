"""Safety guard for the destructive integration-test setup."""

from sqlalchemy.engine import make_url


class UnsafeTestDatabaseError(Exception):
    """Raised when the configured test database might not be a throwaway one."""


def ensure_safe_test_database(url: str) -> str:
    """Return the database name, or raise unless it ends with ``_test``.

    The integration suite DROPs and recreates the public schema, so it must never
    run against a database that is not explicitly a test database.
    """
    name = make_url(url).database or ""
    if not name.endswith("_test") or name == "_test":
        raise UnsafeTestDatabaseError(
            f"Refusing to run: test database name {name!r} must end with '_test'."
        )
    return name
