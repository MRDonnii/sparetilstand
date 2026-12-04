"""0.1.0b20 – safety: check after every action (1), end report (2), downtime brake (3), fridge/freezer by
temperature (4). Example data only."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock

import pytest
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Context, ServiceCall
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sparetilstand.cells import apply_guard
from custom_components.sparetilstand.engine import Engine
from custom_components.sparetilstand.parts import FREEZER_MAX_C, FRIDGE_MAX_C, CustomPart, ScreenPart
from custom_components.sparetilstand.verify import ACTION_RETRY, NOTE_ID, expectation, matches


@pytest.fixture
def eng(hass):
    entry = MockConfigEntry(domain="sparetilstand", data={}, options={"notify": ["notify.mobile_app_example"]})
    entry.add_to_hass(hass)
    engine = Engine(hass, entry)
    engine.data["dry_run"] = False
    engine.save = lambda: None
    engine.run_later = lambda _s: None
    engine.tasks = []
    engine.task = lambda coro, name="": engine.tasks.append(coro)
    engine.verify.wait = AsyncMock()
    return engine


def service(hass, domain, name, effect=None):
    """Register a fake service; `effect(call)` may change the state like a real device."""
    seen: list[ServiceCall] = []

    async def handler(call: ServiceCall) -> None:
        seen.append(call)
        if effect is not None:
            effect(call)

    hass.services.async_register(domain, name, handler)
    return seen


async def run_tasks(eng):
    while eng.tasks:
        await eng.tasks.pop(0)


# ------------------------------------------------------------------------------------------------ 1. check after action
def test_expectation_and_matches(hass):
    assert expectation("homeassistant", "turn_off", {"entity_id": ["switch.a", "climate.x"]}) == {
        "switch.a": {"s": "off"}}  # 0.1.0b29: not done while it does not answer
    assert expectation("number", "set_value", {"entity_id": "number.fan_level", "value": 2}) == {
        "number.fan_level": {"n": 2.0}}
    assert expectation("climate", "set_hvac_mode", {"entity_id": "climate.x", "hvac_mode": "off"})["climate.x"]["off"]
    assert expectation("notify", "mobile_app_example", {"message": "x"}) == {}
    assert expectation("light", "turn_on", {"entity_id": "light.a", "brightness_pct": 20})["light.a"]["a"] == "brightness"
    hass.states.async_set("number.fan_level", "2.0", {"step": 1})
    assert matches(hass.states.get("number.fan_level"), {"n": 2.0})
    hass.states.async_set("climate.x", "heat", {"temperature": 21.5})
    assert matches(hass.states.get("climate.x"), {"a": "temperature", "v": 21.0, "tol": 0.5})
    assert not matches(hass.states.get("climate.x"), {"s": "off"})


async def test_retried_until_the_device_follows(hass, eng):
    hass.states.async_set("switch.plug", "on")
    eng.data["on"] = True

    def second_works(call):
        if len(seen) >= 2:
            hass.states.async_set("switch.plug", "off")

    seen = service(hass, "homeassistant", "turn_off", second_works)
    assert await eng.call("homeassistant", "turn_off", {"entity_id": ["switch.plug"]})
    await run_tasks(eng)
    assert len(seen) == 2  # the first call and one retry
    assert not eng.verify.failed and not eng.verify.checks


async def test_three_retries_then_one_message(hass, eng):
    hass.states.async_set("switch.plug", "on", {"friendly_name": "Stik"})
    hass.states.async_set("switch.lamp", "on", {"friendly_name": "Lampe"})
    eng.data["on"] = True
    seen = service(hass, "homeassistant", "turn_off")
    notes = service(hass, "persistent_notification", "create")
    pushes = service(hass, "notify", "mobile_app_example")
    await eng.call("homeassistant", "turn_off", {"entity_id": ["switch.plug", "switch.lamp"]})
    await run_tasks(eng)
    assert len(seen) == 1 + 3 * 2  # the first call, then three retries for each device
    assert set(eng.verify.failed) == {"switch.plug", "switch.lamp"}
    assert notes and notes[-1].data["notification_id"] == NOTE_ID
    eng.verify._push_due()  # noqa: SLF001 - cancel the timer and send now
    eng.verify._push_due = None  # noqa: SLF001
    await eng.verify._send_push()  # noqa: SLF001
    assert len(pushes) == 1  # one message for both
    assert "Stik" in pushes[0].data["message"] and "Lampe" in pushes[0].data["message"]
    assert pushes[0].data["data"]["actions"][0]["action"] == ACTION_RETRY
    # A device that failed rests: a new call is looked at once, without retries and without a new message.
    seen.clear()
    await eng.call("homeassistant", "turn_off", {"entity_id": "switch.plug"})
    await run_tasks(eng)
    assert len(seen) == 1
    assert eng.verify._push_list == []  # noqa: SLF001


async def test_person_change_stops_the_retries(hass, eng):
    hass.states.async_set("switch.plug", "on")
    eng.data["on"] = True
    seen = service(hass, "homeassistant", "turn_off")
    hass.bus.async_listen(EVENT_STATE_CHANGED, eng.verify.on_state)
    await eng.call("homeassistant", "turn_off", {"entity_id": "switch.plug"})
    hass.states.async_set("switch.plug", "on", {"x": 1}, context=Context(user_id="person"))
    await hass.async_block_till_done()
    await run_tasks(eng)
    assert len(seen) == 1 and not eng.verify.failed
    assert "switch.plug" in eng.verify.left


async def test_unavailable_after_off_counts_as_done(hass, eng):
    hass.states.async_set("climate.heat_pump", "heat")
    eng.data["on"] = True
    seen = service(hass, "climate", "set_hvac_mode",
                   lambda call: hass.states.async_set("climate.heat_pump", "unavailable"))
    await eng.call("climate", "set_hvac_mode", {"entity_id": ["climate.heat_pump"], "hvac_mode": "off"})
    await run_tasks(eng)
    assert len(seen) == 1 and not eng.verify.failed


async def test_switch_off_check_ends_with_the_period(hass, eng):
    hass.states.async_set("switch.plug", "on")
    eng.data["on"] = True
    seen = service(hass, "homeassistant", "turn_off")
    await eng.call("homeassistant", "turn_off", {"entity_id": "switch.plug"})
    eng.data["on"] = False  # the period ended before the first read-back
    await run_tasks(eng)
    assert len(seen) == 1 and not eng.verify.failed


async def test_no_check_when_switched_off(hass, eng):
    hass.states.async_set("switch.plug", "on")
    eng.data["on"] = True
    eng.data["check_on"] = False
    seen = service(hass, "homeassistant", "turn_off")
    await eng.call("homeassistant", "turn_off", {"entity_id": "switch.plug"})
    assert not eng.tasks and len(seen) == 1


# ------------------------------------------------------------------------------------------------ 2. end report
async def _end_of_period(hass, eng, works: bool):
    cfg = {"id": "appliance", "entity": "switch.appliance", "value": "off"}
    part = CustomPart(eng, cfg)
    hass.states.async_set("switch.appliance", "off", {"friendly_name": "Apparat"})
    eng.data["on"] = False
    eng.verify.start_report()
    saved = {"cfg": cfg, "prev": {"s": "on"}, "_dry": False}
    eng.data["saved"][part.key] = saved
    on = service(hass, "homeassistant", "turn_on",
                 (lambda call: hass.states.async_set("switch.appliance", "on")) if works else None)
    await eng._step(part.key, part, saved, False, {})  # noqa: SLF001 - the put-back of the run
    await run_tasks(eng)
    eng.data["slut"]["t0"] -= 60
    return on


async def test_end_report_all_ok_sends_nothing(hass, eng):
    await _end_of_period(hass, eng, works=True)
    pushes = service(hass, "notify", "mobile_app_example")
    await eng.verify.check_report()
    assert eng.data["slut"]["status"] == "ok" and eng.data["slut"]["ok"] == 1
    assert not pushes


async def test_end_report_failure_pushes_and_retry_sends_again(hass, eng):
    on = await _end_of_period(hass, eng, works=False)
    pushes = service(hass, "notify", "mobile_app_example")
    await eng.verify.check_report()
    rep = eng.data["slut"]
    assert rep["status"] == "fejl" and rep["fejl"][0]["navn"] == "Apparat"
    assert len(pushes) == 1 and pushes[0].data["data"]["actions"][0]["action"] == ACTION_RETRY
    on.clear()
    assert await eng.verify.retry() == 1
    assert len(on) == 1 and eng.data["slut"]["status"] == "venter"


async def test_end_report_waits_for_parts_still_being_put_back(hass, eng):
    eng.data["on"] = False
    eng.verify.start_report()
    eng.data["slut"]["t0"] -= 60
    eng.data["saved"]["heat"] = {"u": [], "rs": {"t0": time.time()}, "_dry": False}
    await eng.verify.check_report()
    assert eng.data["slut"]["status"] == "venter"
    eng.data["slut"]["t0"] -= 3600
    await eng.verify.check_report()
    assert eng.data["slut"]["status"] == "fejl"


async def test_end_report_dropped_when_a_new_period_starts(eng):
    eng.verify.start_report()
    eng.data["on"] = True
    await eng.verify.check_report()
    assert "slut" not in eng.data


# ------------------------------------------------------------------------------------------------ 3. downtime brake
def _running(eng, slut_in_s: float):
    from homeassistant.util import dt as dt_util

    eng.data.update(on=True, source="plan", session=1.0)
    end = time.time() + slut_in_s
    iso = lambda t: dt_util.as_local(dt_util.utc_from_timestamp(t)).isoformat()
    eng.data["run_period"] = {"start": iso(time.time() - 3600), "slut": iso(end)}
    return end


async def test_brake_after_a_long_downtime(hass, eng):
    end = _running(eng, 3600)
    eng.down_s = 3 * 3600
    assert eng.brake_reason() == "down"
    eng.async_run = AsyncMock()
    await eng.emergency_brake()
    assert eng.data["on"] is False and eng.data["source"] == "nedetid"
    assert abs(eng.data["pause_until"] - end) < 2  # the rest of the period is skipped
    eng.async_run.assert_awaited_once()


async def test_brake_when_the_period_ended_meanwhile(hass, eng):
    _running(eng, -60)
    eng.down_s = 120
    assert eng.brake_reason() == "ended"


async def test_no_brake_after_a_short_restart(hass, eng):
    _running(eng, 3600)
    eng.down_s = 120
    assert eng.brake_reason() is None
    eng.data["numbers"]["nedetid_timer"] = 0
    eng.down_s = 10 * 3600
    assert eng.brake_reason() is None  # 0 = only the period end


async def test_haste_skips_the_cheapest_hour(hass, eng):
    cfg = {"id": "fridge", "entity": "switch.fridge", "value": "off", "restore_cheap": True}
    part = CustomPart(eng, cfg)
    hass.states.async_set("switch.fridge", "off")
    eng.call = AsyncMock(return_value=True)
    part.restore_time = lambda now: now + 3 * 3600
    left = await part.restore({}, {"cfg": cfg, "prev": {"s": "on"}})
    assert left and "rt" in left
    assert await part.restore({"haste": True}, {"cfg": cfg, "prev": {"s": "on"}}) is None
    eng.call.assert_awaited_once()


async def test_max_off_counts_the_downtime_at_start(hass, eng):
    cfg = {"id": "fridge", "entity": "switch.fridge", "value": "off", "max_off_min": 60}
    eng.parts["custom_fridge"] = CustomPart(eng, cfg)
    hass.states.async_set("switch.fridge", "off")
    _running(eng, 3600)
    eng.down_s = 1800
    eng.data["saved"]["custom_fridge"] = {"cfg": cfg, "prev": {"s": "on"}, "ot": time.time() - 2 * 3600, "_dry": False}
    eng.call = AsyncMock(return_value=True)
    await eng.emergency_brake()
    eng.call.assert_awaited_once_with("homeassistant", "turn_on", {"entity_id": "switch.fridge"})
    assert eng.data["saved"]["custom_fridge"].get("cyc")


async def test_heartbeat_gives_the_downtime(hass):
    entry = MockConfigEntry(domain="sparetilstand", data={}, options={})
    entry.add_to_hass(hass)
    engine = Engine(hass, entry)
    engine.store.async_load = AsyncMock(return_value={"alive_t": time.time() - 7200, "on": True})
    await engine.async_load()
    assert 7100 < engine.down_s < 7300


async def test_saved_before_switching(hass, eng):
    """Every part writes what it must put back before it switches anything (crash window)."""
    hass.states.async_set("light.screen", "on")
    order: list[str] = []

    async def pre_save(key, saved):
        order.append(f"save:{key}")

    async def call(*_a, **_kw):
        order.append("call")
        return True

    eng.pre_save = pre_save
    eng.call = call
    eng.options["screen_entities"] = ["light.screen"]
    eng.options["screen_mode"] = "always"
    await ScreenPart(eng).apply({"light": "Svagt"})
    assert order[0] == "save:skaerm" and "call" in order


# ------------------------------------------------------------------------------------------------ 4. temperature
def _fridge(eng, hass, temp, **extra):
    cfg = {"id": "fridge", "entity": "switch.fridge", "value": "off", "temp_entity": "sensor.fridge_temp",
           "name": "Køleskab", **extra}
    hass.states.async_set("switch.fridge", "on")
    if temp is not None:
        hass.states.async_set("sensor.fridge_temp", str(temp))
    eng.call = AsyncMock(return_value=True)
    return CustomPart(eng, cfg)


async def test_default_limits(hass, eng):
    assert _fridge(eng, hass, 5).temp_limit() == FRIDGE_MAX_C
    assert _fridge(eng, hass, -20, name="Fryser i kælderen").temp_limit() == FREEZER_MAX_C
    assert _fridge(eng, hass, 5, temp_max=6).temp_limit() == 6


async def test_too_warm_is_not_switched_off(hass, eng):
    part = _fridge(eng, hass, 9.5)
    assert await part.apply({}) is None
    eng.call.assert_not_awaited()
    hass.states.async_set("sensor.fridge_temp", "5")
    assert await part.apply({}) is not None


async def test_warm_turns_on_and_holds_until_cold(hass, eng):
    part = _fridge(eng, hass, 4)
    saved = await part.apply({})
    hass.states.async_set("switch.fridge", "off")
    hass.states.async_set("sensor.fridge_temp", "8.5")
    eng.call.reset_mock()
    saved = await part.keep({}, saved)
    assert saved.get("th")
    eng.call.assert_awaited_once_with("homeassistant", "turn_on", {"entity_id": "switch.fridge"})
    hass.states.async_set("switch.fridge", "on")
    hass.states.async_set("sensor.fridge_temp", "7")  # under the limit, not yet the margin under it
    eng.call.reset_mock()
    saved = await part.keep({}, saved)
    assert saved.get("th")
    eng.call.assert_not_awaited()
    hass.states.async_set("sensor.fridge_temp", "5.5")
    saved = await part.keep({}, saved)
    assert not saved.get("th")
    eng.call.assert_awaited_once_with("homeassistant", "turn_off", {"entity_id": "switch.fridge"})


async def test_unreadable_sensor_turns_it_on(hass, eng):
    part = _fridge(eng, hass, 4)
    saved = await part.apply({})
    hass.states.async_set("switch.fridge", "off")
    hass.states.async_set("sensor.fridge_temp", "unavailable")
    eng.call.reset_mock()
    saved = await part.keep({}, saved)
    assert saved.get("th")
    eng.call.assert_awaited_once_with("homeassistant", "turn_on", {"entity_id": "switch.fridge"})


async def test_guard_fields(hass):
    hass.states.async_set("sensor.freezer_temp", "-18")
    cfg = apply_guard(hass, {"id": "x", "entity": "switch.freezer"},
                      {"temp_maaler": "sensor.freezer_temp", "temp_graense": -16})
    assert cfg["temp_entity"] == "sensor.freezer_temp" and cfg["temp_max"] == -16
    cfg = apply_guard(hass, cfg, {"temp_graense": ""})
    assert "temp_max" not in cfg
    cfg = apply_guard(hass, cfg, {"temp_maaler": ""})
    assert "temp_entity" not in cfg
    with pytest.raises(ValueError):
        apply_guard(hass, cfg, {"temp_maaler": "sensor.missing"})
