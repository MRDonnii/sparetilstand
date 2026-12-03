"""0.1.0b12 safety: nothing is forgotten before it is really put back, sensors that cannot be read count as the safe
side, heat pump power is cut only once the unit has stopped, and "Rør aldrig disse" is never switched off."""

from __future__ import annotations

from custom_components.sparetilstand.parts import ESC_STEP

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401


def _fail_on(monkeypatch, eng, domains):
    real = eng.call

    async def call(domain, service, data, **_kw):
        if domain in domains:
            return False
        return await real(domain, service, data)

    monkeypatch.setattr(eng, "call", call)
    return real


async def _heat_on(hass, eng):
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    hass.states.async_set("climate.heat_pump_living", "off", {"temperature": 22})
    hass.states.async_set("sensor.heat_pump_living_power", "4")
    hass.states.async_set("switch.heat_pump_living_supply", "off")
    await eng.async_run(periodic=True)


async def test_heat_pump_kept_until_put_back(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await _heat_on(hass, eng)
    assert "varme" in eng.data["saved"]
    real = _fail_on(monkeypatch, eng, {"climate"})
    await eng.set_on(False)
    await eng.async_run()
    rs = eng.data["saved"]["varme"]["rs"]
    rs["seen"] = {"climate.heat_pump_living": 0.0}
    await eng.async_run()
    assert eng.data["saved"]["varme"].get("_restoring")  # the call failed: still remembered
    rs = eng.data["saved"]["varme"]["rs"]
    rs["t0"] -= 3600  # an hour later (past the old 10-minute limit): still kept
    await eng.async_run()
    assert "varme" in eng.data["saved"]
    monkeypatch.setattr(eng, "call", real)
    await eng.async_run()
    assert "varme" not in eng.data["saved"]
    assert calls["climate.set_hvac_mode"][-1].data["hvac_mode"] == "heat"


async def test_heat_pump_gives_up_after_six_hours(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await _heat_on(hass, eng)
    _fail_on(monkeypatch, eng, {"climate"})
    await eng.set_on(False)
    await eng.async_run()
    eng.data["saved"]["varme"]["rs"]["t0"] -= 6 * 3600 + 10
    await eng.async_run()
    assert "varme" not in eng.data["saved"]


async def test_supply_never_cut_while_the_unit_runs(hass, calls, monkeypatch):  # noqa: F811
    """0.1.0b18 (was "cut after two minutes at most"): the supply is only cut once the unit has stopped. A unit that
    never stops keeps its supply for the rest of the period, and the log says so."""
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    sup = "switch.heat_pump_living_supply"
    off = lambda: [c.data["entity_id"] for c in calls["homeassistant.turn_off"]]  # noqa: E731
    assert [sup] not in off() and sup not in off()
    row = eng.data["saved"]["varme"]["u"][0]
    row["ps"] -= 121  # the unit never reported "off": no longer cut after 2 minutes
    await eng.async_run(periodic=True)
    assert [sup] not in off() and sup not in off()
    row = eng.data["saved"]["varme"]["u"][0]
    row["ps"] -= 1000  # still running after 15 minutes: given up, supply stays on
    await eng.async_run(periodic=True)
    row = eng.data["saved"]["varme"]["u"][0]
    assert row.get("nc") and [sup] not in off() and sup not in off()
    assert any("stoppede ikke" in str(x) for x in eng.dry_log)


async def test_ventilation_kept_until_put_back(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass, price_fn=lambda s: 6.0)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await eng.async_run()
    assert "ventilation" in eng.data["saved"]
    hass.states.async_set("number.vent_normal", "unavailable")  # the controller is down
    await eng.set_on(False)
    await eng.async_run()
    assert eng.data["saved"]["ventilation"].get("rs")
    hass.states.async_set("number.vent_normal", "2")
    real = _fail_on(monkeypatch, eng, {"number"})
    await eng.async_run()
    assert "ventilation" in eng.data["saved"]  # reachable, but the call failed
    monkeypatch.setattr(eng, "call", real)
    await eng.async_run()
    assert "ventilation" not in eng.data["saved"]
    assert {c.data["entity_id"]: c.data["value"] for c in calls["number.set_value"]}["number.vent_normal"] == 3


async def test_unreadable_sensors_are_the_safe_side(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    opts = {**OPTIONS, "vent_co2": ["sensor.co2_bedroom"]}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    hass.states.async_set("sensor.co2_bedroom", "unavailable")
    vent = eng.parts["ventilation"]
    esc, why, _ = vent.safety({})
    assert esc == ESC_STEP and "føler" in why
    hass.states.async_set("sensor.garage_co2", "unknown")
    assert eng.parts["udsugning"].needed() is True
    hass.states.async_set("sensor.garage_co2", "500")
    assert eng.parts["udsugning"].needed() is False


async def test_busy_sensor_unavailable_is_busy(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    opts = {**OPTIONS,
            "custom_parts": [{"id": "pc", "entity": "switch.pc", "value": "off", "busy_entity": "sensor.pc_power",
                              "busy_above": 15}]}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    hass.states.async_set("sensor.pc_power", "unavailable")
    assert eng.parts["custom_pc"].busy() is True
    hass.states.async_set("sensor.pc_power", "3")
    assert eng.parts["custom_pc"].busy() is True  # 0.1.0b15: quiet for the rest time first
    eng.parts["custom_pc"]._busy_t -= 61  # noqa: SLF001
    assert eng.parts["custom_pc"].busy() is False


async def test_never_touch(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    opts = {**OPTIONS, "never_touch": ["switch.console"]}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    assert "switch.console" not in eng.plug_candidates()
    assert await eng.call("homeassistant", "turn_off", {"entity_id": ["switch.console", "switch.tv_plug"]}) is True
    assert calls["homeassistant.turn_off"][-1].data["entity_id"] == ["switch.tv_plug"]
    assert await eng.call("homeassistant", "turn_off", {"entity_id": "switch.console"}) is False
    # 0.1.0b18: switching it on is only allowed to put back what Sparetilstand itself switched off.
    assert await eng.call("homeassistant", "turn_on", {"entity_id": "switch.console"}) is False
    eng.data["saved"]["stik"] = {"off": ["switch.console"]}
    assert await eng.call("homeassistant", "turn_on", {"entity_id": "switch.console"}) is True  # putting back is fine
    eng.data["saved"].pop("stik")
    try:
        await eng.add_device("switch.console")
        raise AssertionError("should be refused")
    except ValueError as err:
        assert "Rør aldrig" in str(err)
