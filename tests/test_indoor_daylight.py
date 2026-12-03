from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sparetilstand.engine import Engine


@pytest.mark.parametrize("day,elevation,lux,expected", [
    ("on", 2, None, False),
    ("off", 2, None, True),
    ("unavailable", 2, None, True),
    (None, 4, None, False),
    (None, 2, None, True),
    ("on", 8, 2, True),  # configured room lux takes priority
    ("off", -2, 100, False),
])
async def test_indoor_daylight_gate(hass, monkeypatch, day, elevation, lux, expected):
    entry = MockConfigEntry(domain="sparetilstand", data={}, options={"light_day_entity": "binary_sensor.day"})
    entry.add_to_hass(hass)
    eng = Engine(hass, entry)
    eng.data["dry_run"] = False
    profile = {"lys": ["light.x"], "pct": 10, "mork": True, "altid": False}
    if lux is not None:
        profile.update(lux="sensor.lux", lux_max=30)
        hass.states.async_set("sensor.lux", str(lux))
    monkeypatch.setattr(eng, "profiles", lambda: {"room": profile})
    monkeypatch.setattr(eng, "profile_rooms", lambda **kw: ["room"])
    monkeypatch.setattr(eng, "_al_manual", AsyncMock())
    eng.call = AsyncMock(return_value=True)
    hass.states.async_set("sun.sun", "above_horizon" if elevation >= 0 else "below_horizon", {"elevation": elevation})
    hass.states.async_set("light.x", "off", {"supported_color_modes": ["brightness"]})
    if day is not None:
        hass.states.async_set("binary_sensor.day", day)
    result = await eng.turn_on_room("room")
    assert bool(result["lys"]) == expected
    assert bool(eng.call.await_count) == expected


@pytest.mark.parametrize("group_state,expected_call", [("on", True), ("off", False)])
async def test_group_leaves_and_intentional_off_members(hass, monkeypatch, group_state, expected_call):
    from homeassistant.components.homeassistant.scene import DATA_PLATFORM
    from homeassistant.core import State

    entry = MockConfigEntry(domain="sparetilstand", data={}, options={})
    entry.add_to_hass(hass)
    eng = Engine(hass, entry)
    eng.data["dry_run"] = False
    profile = {"lys": ["light.group"], "pct": 10, "mork": False, "scene": "scene.preset"}
    monkeypatch.setattr(eng, "profiles", lambda: {"room": profile})
    monkeypatch.setattr(eng, "profile_rooms", lambda **kw: ["room"])
    monkeypatch.setattr(eng, "_al_manual", AsyncMock())
    eng.call = AsyncMock(return_value=True)
    hass.states.async_set("light.group", "on", {"entity_id": ["light.a", "light.b"]})
    hass.states.async_set("light.a", "on", {"brightness": 26})
    hass.states.async_set("light.b", "off")
    hass.states.async_set("scene.preset", "now", {"entity_id": ["light.group"]})
    hass.data[DATA_PLATFORM] = SimpleNamespace(entities={"scene.preset": SimpleNamespace(
        scene_config=SimpleNamespace(states={"light.group": State("light.group", group_state, {"brightness": 26})}))})
    await eng.turn_on_room("room")
    assert bool(eng.call.await_count) == expected_call
