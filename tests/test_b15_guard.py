"""0.1.0b15: quiet time before "not in use", "off at most" (fridge/freezer), meter settings from the card, the help
texts, and a device that was already off is not switched on at the end."""

from __future__ import annotations

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError

from custom_components.sparetilstand.const import DOMAIN

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401


def ids(calls, srv):  # noqa: F811
    out = []
    for c in calls[f"homeassistant.{srv}"]:
        e = c.data["entity_id"]
        out += e if isinstance(e, list) else [e]
    return out


async def test_dishwasher_waits_for_a_quiet_quarter(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.opvask", "on")
    hass.states.async_set("sensor.opvask_power", "1800")
    parts = [{"id": "ov", "entity": "switch.opvask", "name": "Opvaskemaskine", "value": "off",
              "busy_entity": "sensor.opvask_power", "busy_above": 5}]
    _, eng = await setup(hass, monkeypatch, dry=False, options=dict(OPTIONS, custom_parts=parts), calls=calls)
    cp = eng.parts["custom_ov"]
    assert cp.rest_s() == 900
    await eng.set_cell("custom_ov", "Let", "sluk")
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert "switch.opvask" not in ids(calls, "turn_off")
    hass.states.async_set("sensor.opvask_power", "1")  # a pause in the program
    cp._busy_t -= 600  # noqa: SLF001 - ten quiet minutes
    await eng.async_run()
    assert "switch.opvask" not in ids(calls, "turn_off")
    cp._busy_t -= 301  # noqa: SLF001 - a quiet quarter
    await eng.async_run()
    assert "switch.opvask" in ids(calls, "turn_off")


async def test_freezer_off_at_most(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.fryser", "on")
    parts = [{"id": "fr", "entity": "switch.fryser", "name": "Fryser", "value": "off", "max_off_min": 60, "on_min": 20}]
    _, eng = await setup(hass, monkeypatch, dry=False, options=dict(OPTIONS, custom_parts=parts), calls=calls)
    await eng.set_cell("custom_fr", "Let", "sluk")
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert ids(calls, "turn_off").count("switch.fryser") == 1
    own = Context(id=list(eng._own_ctx)[-1])  # noqa: SLF001
    hass.states.async_set("switch.fryser", "off", context=own)
    s = eng.data["saved"]["custom_fr"]
    s["ot"] -= 59 * 60
    await eng.async_run()
    assert "switch.fryser" not in ids(calls, "turn_on")
    s = eng.data["saved"]["custom_fr"]
    s["ot"] -= 61
    await eng.async_run()
    assert ids(calls, "turn_on").count("switch.fryser") == 1  # on again after an hour
    hass.states.async_set("switch.fryser", "on", context=Context(id=list(eng._own_ctx)[-1]))  # noqa: SLF001
    await hass.async_block_till_done()
    assert eng.overridden() == set()  # our own switch-on is not "by hand"
    s = eng.data["saved"]["custom_fr"]
    assert s.get("cyc")
    s["cyc"] -= 19 * 60
    await eng.async_run()
    assert ids(calls, "turn_off").count("switch.fryser") == 1
    eng.data["saved"]["custom_fr"]["cyc"] -= 61
    await eng.async_run()
    assert ids(calls, "turn_off").count("switch.fryser") == 2  # off again after 20 min
    assert "cyc" not in eng.data["saved"]["custom_fr"]
    help_row = next(r for r in eng.cell_matrix()["raekker"] if r["id"] == "custom_fr")
    assert "højst slukket 60 minutter" in help_row["forklaring"]["sluk"]


async def test_already_off_is_not_switched_on_at_the_end(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.lampe", "off")
    parts = [{"id": "la", "entity": "switch.lampe", "value": "off"}]
    _, eng = await setup(hass, monkeypatch, dry=False, options=dict(OPTIONS, custom_parts=parts), calls=calls)
    await eng.set_cell("custom_la", "Let", "sluk")
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    await eng.set_on(False)
    await eng.async_run()
    assert "switch.lampe" not in ids(calls, "turn_on")


async def test_meter_from_the_card_and_help(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.vask", "on", {"friendly_name": "Vaskemaskine"})
    hass.states.async_set("sensor.vask_watt", "0")
    entry, eng = await setup(hass, monkeypatch, dry=False, calls=calls)
    res = await hass.services.async_call(DOMAIN, "tilfoej_enhed", {"entity_id": "switch.vask", "navn": "Vaskemaskine",
                                         "maaler": "sensor.vask_watt", "under_watt": 3, "max_slukket_min": 0},
                                         blocking=True, return_response=True)
    await hass.async_block_till_done()
    cfg = next(c for c in entry.options["custom_parts"] if c["entity"] == "switch.vask")
    assert cfg["busy_entity"] == "sensor.vask_watt" and cfg["busy_above"] == 3 and "max_off_min" not in cfg
    await hass.services.async_call(DOMAIN, "ret_enhed", {"del": res["del"], "hvile_min": 30, "max_slukket_min": 45},
                                   blocking=True)
    await hass.async_block_till_done()
    cfg = next(c for c in entry.options["custom_parts"] if c["entity"] == "switch.vask")
    assert cfg["busy_rest_min"] == 30 and cfg["max_off_min"] == 45
    eng = entry.runtime_data
    m = eng.cell_matrix()
    row = next(r for r in m["raekker"] if r["id"] == res["del"])
    assert "30 minutter" in row["forklaring"]["sluk"] and "sensor.vask_watt" in row["info"]
    assert row["vagt"]["maaler"] == "sensor.vask_watt" and row["vagt"]["hvile_min"] == 30
    assert set(row["forklaring"]) == {a["id"] for a in row["handlinger"]}
    assert any(h["titel"] == "Alt sættes tilbage" for h in m["hjaelp"])
    # Every row has a text for every choice it offers.
    for r in m["raekker"]:
        assert set(r["forklaring"]) == {a["id"] for a in r["handlinger"]}, r["id"]
    await hass.services.async_call(DOMAIN, "ret_enhed", {"del": res["del"], "maaler": ""}, blocking=True)
    await hass.async_block_till_done()
    cfg = next(c for c in entry.options["custom_parts"] if c["entity"] == "switch.vask")
    assert "busy_entity" not in cfg and "busy_above" not in cfg
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "ret_enhed", {"del": "stik:switch.console", "hvile_min": 3},
                                       blocking=True)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "ret_enhed", {"del": res["del"], "maaler": "sensor.missing"},
                                       blocking=True)


async def test_restart_mid_period_does_not_switch_a_metered_device_on(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.kaffe", "on")
    hass.states.async_set("sensor.kaffe_power", "1")
    parts = [{"id": "ka", "entity": "switch.kaffe", "name": "Kaffemaskine", "value": "off",
              "busy_entity": "sensor.kaffe_power", "busy_above": 5}]
    entry, eng = await setup(hass, monkeypatch, dry=False, options=dict(OPTIONS, custom_parts=parts), calls=calls)
    await eng.set_cell("custom_ka", "Let", "sluk")
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    eng.parts["custom_ka"]._busy_t -= 120  # noqa: SLF001
    await eng.async_run()
    assert "switch.kaffe" in ids(calls, "turn_off")
    hass.states.async_set("switch.kaffe", "off", context=Context(id=list(eng._own_ctx)[-1]))  # noqa: SLF001
    hass.states.async_set("sensor.kaffe_power", "unavailable")
    await eng.async_save_now()
    assert await hass.config_entries.async_reload(entry.entry_id)  # like a restart
    await hass.async_block_till_done()
    eng = entry.runtime_data
    eng._started = True  # noqa: SLF001
    await eng.async_run()
    hass.states.async_set("sensor.kaffe_power", "0")
    await eng.async_run()
    assert "switch.kaffe" not in ids(calls, "turn_on")
    assert "custom_ka" in eng.data["saved"]


async def test_fridge_no_limit_stays_off_all_period(hass, calls, monkeypatch):  # noqa: F811
    """0.1.0b21: "Ingen grænse" (no max_off_min, or 0 from the card) – off the whole period, on again only when the
    period ends (not in a cheap hour afterwards, no pause on the way)."""
    set_world(hass)
    hass.states.async_set("switch.fridge", "on")
    parts = [{"id": "fr", "entity": "switch.fridge", "name": "Køleskab", "value": "off", "max_off_min": 240, "on_min": 60}]
    _, eng = await setup(hass, monkeypatch, dry=False, options=dict(OPTIONS, custom_parts=parts), calls=calls)
    await hass.services.async_call(DOMAIN, "ret_enhed", {"del": "custom_fr", "max_slukket_min": 0}, blocking=True)
    await hass.async_block_till_done()
    eng = hass.config_entries.async_get_entry("test").runtime_data
    eng._started = True  # noqa: SLF001
    cfg = next(c for c in eng.options["custom_parts"] if c["id"] == "fr")
    assert "max_off_min" not in cfg and not eng.parts["custom_fr"].max_off_s()
    await eng.set_cell("custom_fr", "Let", "sluk")
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert ids(calls, "turn_off").count("switch.fridge") == 1
    own = Context(id=list(eng._own_ctx)[-1])  # noqa: SLF001
    hass.states.async_set("switch.fridge", "off", context=own)
    await hass.async_block_till_done()
    eng.data["saved"]["custom_fr"]["ot"] = eng.data["saved"]["custom_fr"].get("ot", 0) - 10 * 3600  # off for 10 h
    await eng.async_run()
    assert "switch.fridge" not in ids(calls, "turn_on")  # no limit: still off
    await eng.set_on(False)
    await eng.async_run()
    assert ids(calls, "turn_on").count("switch.fridge") == 1  # on at the end of the period, at once
