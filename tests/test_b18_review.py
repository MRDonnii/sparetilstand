"""0.1.0b18: regression tests for the six problems found in the b17 review (the reproductions, turned around)."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock

import pytest
from homeassistant.core import HassJob, HassJobType
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from custom_components.sparetilstand.engine import Engine
from custom_components.sparetilstand.parts import ESC_SAVE, ESC_STEP, CustomPart


@pytest.fixture
def eng(hass):
    entry = MockConfigEntry(domain="sparetilstand", data={}, options={})
    entry.add_to_hass(hass)
    engine = Engine(hass, entry)
    engine.data["dry_run"] = False
    engine.save = lambda: None
    engine.run_later = lambda _s: None
    return engine


async def test_failed_custom_restore_is_kept_and_retried(hass, eng):
    cfg = {"id": "appliance", "entity": "switch.appliance", "value": "off"}
    part = CustomPart(eng, cfg)
    hass.states.async_set("switch.appliance", "off")
    saved = {"cfg": cfg, "prev": {"s": "on"}, "_dry": False}
    eng.data["saved"][part.key] = saved
    eng.call = AsyncMock(return_value=False)
    await eng._step(part.key, part, saved, False, {})
    assert eng.data["saved"][part.key].get("rf_t0")  # kept: tried again next run
    eng.call = AsyncMock(return_value=True)
    await eng._step(part.key, part, eng.data["saved"][part.key], False, {})
    eng.call.assert_awaited_once_with("homeassistant", "turn_on", {"entity_id": "switch.appliance"})
    assert part.key not in eng.data["saved"]


async def test_failed_plug_restore_is_kept(hass, eng):
    part = eng.parts["stik"]
    hass.states.async_set("switch.console", "off")
    saved = {"off": ["switch.console"], "_dry": False}
    eng.data["saved"][part.key] = saved
    eng.call = AsyncMock(return_value=False)
    await eng._step(part.key, part, saved, False, {})
    assert eng.data["saved"][part.key]["off"] == ["switch.console"]


async def test_restore_gives_up_after_the_retry_time(hass, eng):
    part = eng.parts["stik"]
    hass.states.async_set("switch.console", "off")
    saved = {"off": ["switch.console"], "_dry": False, "rf_t0": time.time() - 7 * 3600}
    eng.data["saved"][part.key] = saved
    eng.call = AsyncMock(return_value=False)
    await eng._step(part.key, part, saved, False, {})
    assert part.key not in eng.data["saved"]


async def test_failed_ventilation_safety_raise_is_retried(hass, eng):
    eng.options.update(vent_mode="select.mode", vent_normal="number.normal", vent_max="number.maximum",
                       vent_min="number.minimum", vent_save_mode="lowest", vent_co2=["sensor.co2"], vent_co2_limit=1200)
    for entity, state in {"select.mode": "smart_auto", "number.normal": "1", "number.maximum": "1",
                          "number.minimum": "1", "sensor.co2": "1500"}.items():
        hass.states.async_set(entity, state)
    part = eng.parts["ventilation"]
    saved = {"m": "smart_auto", "n": 3, "x": 4, "mi": 2, "mini": 2, "esc": ESC_SAVE}
    eng.call = AsyncMock(return_value=False)
    saved = await part.keep({}, saved)
    assert saved["esc"] == ESC_STEP and saved.get("pw")
    eng.call.reset_mock()
    eng.call.return_value = True
    saved = await part.keep({}, saved)
    assert eng.call.await_count > 0  # the controller is back and CO2 is still high: written again
    assert not saved.get("pw")


async def test_heat_supply_not_cut_while_still_running(hass, eng):
    eng.options["heat_pumps"] = [{"climate": "climate.pump", "supply": "switch.supply", "power": "sensor.pump_power"}]
    hass.states.async_set("climate.pump", "heat")
    hass.states.async_set("switch.supply", "on")
    hass.states.async_set("sensor.pump_power", "800")
    eng.call = AsyncMock(return_value=True)
    rows = [{"id": "climate.pump", "sup": "switch.supply", "q": "on", "ps": time.time() - 121}]
    await eng.parts["varme"]._cut_supply(rows)
    eng.call.assert_not_awaited()
    # Stopped but the meter cannot be read: not taken as "low".
    hass.states.async_set("climate.pump", "off")
    hass.states.async_set("sensor.pump_power", "unavailable")
    await eng.parts["varme"]._cut_supply(rows)
    eng.call.assert_not_awaited()
    hass.states.async_set("sensor.pump_power", "2")
    await eng.parts["varme"]._cut_supply(rows)
    eng.call.assert_awaited_once_with("homeassistant", "turn_off", {"entity_id": ["switch.supply"]})


async def test_protected_group_member_is_left_out(hass, eng):
    eng.options["never_touch"] = ["light.protected"]
    hass.states.async_set("light.protected", "on")
    hass.states.async_set("light.other", "on")
    hass.states.async_set("light.group", "on", {"entity_id": ["light.protected", "light.other"]})
    calls = async_mock_service(hass, "light", "turn_off")
    assert await eng.call("light", "turn_off", {"entity_id": "light.group"})
    assert calls[-1].data["entity_id"] == "light.other"


async def test_protected_light_is_never_dimmed(hass, eng):
    eng.options["never_touch"] = ["light.protected"]
    hass.states.async_set("light.protected", "on", {"brightness": 255})
    calls = async_mock_service(hass, "light", "turn_on")
    assert not await eng.call("light", "turn_on", {"entity_id": "light.protected", "brightness_pct": 10})
    assert not calls


async def test_dimming_listener_is_a_callback(eng):
    assert HassJob(eng._on_service_call).job_type is HassJobType.Callback


async def test_original_state_saved_before_apply(hass, eng):
    cfg = {"id": "appliance", "entity": "switch.appliance", "value": "off"}
    part = CustomPart(eng, cfg)
    hass.states.async_set("switch.appliance", "on")
    eng.store.async_save = AsyncMock()

    async def interrupted_call(*_args):
        assert eng.data["saved"][part.key]["prev"] == {"s": "on"}
        assert eng.data["saved"][part.key].get("_pending")
        eng.store.async_save.assert_awaited()
        raise asyncio.CancelledError("process interrupted during device operation")

    eng.call = interrupted_call
    with pytest.raises(asyncio.CancelledError):
        await eng._step(part.key, part, None, True, {})
    assert eng.data["saved"][part.key]["prev"] == {"s": "on"}  # after a restart it is put back
