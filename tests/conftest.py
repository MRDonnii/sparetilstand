"""Shared fixtures."""

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def no_off_publish_wait(monkeypatch):
    """0.1.0b33: the short wait after showing "off" (before putting back) is not needed in the tests."""
    from custom_components.sparetilstand import engine as engine_mod

    monkeypatch.setattr(engine_mod, "OFF_PUBLISH_S", 0.0)
    yield
