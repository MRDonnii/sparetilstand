"""0.1.0b11: the integration makes its own dashboard "Sparetilstand" with the power save card for its own entities."""

from __future__ import annotations

import pytest
from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.exceptions import ServiceValidationError
from homeassistant.setup import async_setup_component

from custom_components.sparetilstand.const import DOMAIN

from .test_engine import set_world, setup


async def _page(hass):
    return await hass.data[LOVELACE_DATA].dashboards["sparetilstand"].async_load(False)


async def test_make_page_once_and_again_with_backup(hass, monkeypatch):
    assert await async_setup_component(hass, "lovelace", {})
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    assert eng.fresh_install is True
    await eng._first_page()  # noqa: SLF001 - what a new install does by itself after the start
    cfg = await _page(hass)
    card = cfg["views"][0]["cards"][0]
    assert card["type"] == "custom:ha-power-save-card" and card["entity"] == "switch.sparetilstand"
    assert card["parts"] == "sensor.sparetilstand_dele" and card["plan"] == "sensor.sparetilstand_plan"
    assert card["price_card"]["planned"][0]["entity"] == "sensor.sparetilstand_plan"
    assert any(s["entity"] == "number.sparetilstand_standby_watt" for s in card["settings"])
    assert eng.data["page_made"] is True
    assert "sparetilstand" in hass.data["frontend_panels"]  # in the sidebar like a page made by hand
    # Never overwritten without "genskab".
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "opret_side", {}, blocking=True, return_response=True)
    await hass.data[LOVELACE_DATA].dashboards["sparetilstand"].async_save({"views": [{"title": "Mine"}]})
    res = await hass.services.async_call(DOMAIN, "opret_side", {"genskab": True}, blocking=True, return_response=True)
    assert res["genskabt"] is True and eng.data["page_backup"] == {"views": [{"title": "Mine"}]}
    assert (await _page(hass))["views"][0]["cards"][0]["type"] == "custom:ha-power-save-card"


async def test_upgrade_does_not_make_a_page(hass, hass_storage, monkeypatch):
    hass_storage[f"{DOMAIN}.test"] = {"version": 1, "minor_version": 1, "key": f"{DOMAIN}.test", "data": {"on": False}}
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    assert eng.fresh_install is False
