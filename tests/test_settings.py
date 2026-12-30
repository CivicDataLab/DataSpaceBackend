"""
Test settings for Django tests.
"""

import os
import sys

# Add the project root directory to Python path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, project_root)

# The real settings require the S3 storage variables; give the suite harmless
# values so it boots without a .env. STORAGES is swapped for memory below.
os.environ.setdefault("STORAGE_BUCKET", "test-bucket")
os.environ.setdefault("STORAGE_REGION", "ap-south-1")
os.environ.setdefault("STORAGE_ENV", "test")

from DataSpace.settings import *

# Tests never reach S3: both media storages (and the default) live in memory.
STORAGES = {
    **STORAGES,  # noqa: F405 — imported via ``from DataSpace.settings import *``
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "public": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "private": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
}

# Use an in-memory SQLite database for testing
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

# Data tables live in a second Postgres database. Tests that build them
# (marked ``data_db``) run only when TEST_DATA_DB_URL points at a Postgres
# server; pytest-django creates and drops its own database there. The router
# keeps every Django model out of it, as in production.
_TEST_DATA_DB_URL = os.environ.get("TEST_DATA_DB_URL")
if _TEST_DATA_DB_URL:
    DATABASES["data_db"] = {
        **env.db_url_config(_TEST_DATA_DB_URL),  # noqa: F405 — from DataSpace.settings
        "TEST": {"NAME": "test_dataspace_data_db"},
    }
    DATABASE_ROUTERS = ["tests.data_index.routers.DataDbTestRouter"]

# Disable debug mode
DEBUG = True

# Use a faster password hasher during tests
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]


# Disable migrations during tests
class DisableMigrations:
    def __contains__(self, item):
        return True

    def __getitem__(self, item):
        return None


MIGRATION_MODULES = DisableMigrations()

# Disable celery tasks during tests
CELERY_ALWAYS_EAGER = True
CELERY_EAGER_PROPAGATES_EXCEPTIONS = True

# NOTE: We intentionally do NOT override INSTALLED_APPS — the real settings
# already define AUTH_USER_MODEL = "authorization.User", so the
# ``authorization`` app must be present for Django to bootstrap. Trimming the
# list to a "minimal" set previously broke every test with
# ``ImproperlyConfigured: AUTH_USER_MODEL refers to model 'authorization.User'
# that has not been installed``. Use ``MIGRATION_MODULES`` above to keep
# tests fast instead of stripping apps.

# Drop middleware that requires live external services (Keycloak / rate
# limiter / activity stream) so unit tests can boot without network access.
MIDDLEWARE = [
    m
    for m in MIDDLEWARE  # noqa: F405 — imported via ``from DataSpace.settings import *``
    if m
    not in {
        "authorization.middleware.KeycloakAuthenticationMiddleware",
        "authorization.middleware.activity_consent.ActivityConsentMiddleware",
        "api.middleware.rate_limit.rate_limit_middleware",
        "api.middleware.request_validator.RequestValidationMiddleware",
    }
]

# Elasticsearch is optional during unit tests — point the DSL at a dummy host
# so module import doesn't try to connect.
ELASTICSEARCH_DSL = {
    "default": {"hosts": "localhost:9200"},
}

# Deterministic layers must never reach a real cluster. The default real-time
# signal processor tries to push to Elasticsearch whenever a model (or a
# related model, e.g. User/Geography) is saved, which errors without a live
# cluster. Swap in the no-op processor so DB tests stay hermetic.
ELASTICSEARCH_DSL_SIGNAL_PROCESSOR = "django_elasticsearch_dsl.signals.BaseSignalProcessor"

# The real cache is Redis at the Docker hostname "redis". Outside Docker every
# cache call waited ~4s on a failed DNS lookup before IGNORE_EXCEPTIONS hid it,
# which made the suite take ~10 minutes. tests/conftest.py clears it per test.
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# Disable real Keycloak calls in tests.
KEYCLOAK_SERVER_URL = "http://localhost:8080"
KEYCLOAK_REALM = "test"
KEYCLOAK_CLIENT_ID = "test-client"
KEYCLOAK_CLIENT_SECRET = "test-secret"
