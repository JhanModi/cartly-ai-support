"""Fixtures for the Cartly app tests live in cartly_helpers.py (a unique module name, so it never
clashes with tests/blackbox/conftest.py when both directories run together)."""

from cartly_helpers import app, app_env, fake  # noqa: F401 - re-exported pytest fixtures
