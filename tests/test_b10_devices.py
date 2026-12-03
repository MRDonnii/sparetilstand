"""0.1.0b10: the level table is per device; devices are added/removed by the user (services tilfoej_enhed /
fjern_enhed). Options change -> the entry reloads; the saved state must survive that."""

from __future__ import annotations

import pytest
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.sparetilstand.const import DOMAIN

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401


async def reloaded(hass, entry, monkeypatch, calls):  # noqa: F811
    """The engine after the reload that an options change starts."""
    await hass.async_block_till_done()
    eng = entry.runtime_data
    eng._started = True

    async def _no_sleep(_s):
        return None

    monkeypatch.setattr(eng, "sleep", _no_sleep)
    for dom, srv in [("number", "set_value"), ("select", "select_option"), ("light", "turn_on")]:
        calls[f"{dom}.{srv}"] = async_mock_service(hass, dom, srv)
    return eng


async def add(hass, **data):
    return await hass.services.async_call(DOMAIN, "tilfoej_enhed", data, blocking=True, return_response=True)


async def test_add_set_run_remove_while_saving(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("input_boolean.kiosk_profil", "on")
    hass.states.async_set("switch.fridge", "on")
    hass.states.async_set("sensor.fridge_power", "100", {"device_class": "power"})
    entry, eng = await setup(hass, monkeypatch, dry=False, calls=calls)
    res = await add(hass, entity_id="input_boolean.kiosk_profil", navn="Kiosk", handlinger={"Let": "ror_ikke"})
    kiosk = res["del"]
    eng = await reloaded(hass, entry, monkeypatch, calls)
    cfg = next(c for c in entry.options["custom_parts"] if c["entity"] == "input_boolean.kiosk_profil")
    assert cfg["no_power"] is True and cfg["value"] == "off" and cfg["levels"] == ["Let", "Mellem", "Fuld"]
    assert "busy_entity" not in cfg and eng.data["cells"] == {kiosk: {"Let": "ror_ikke"}}
    # A switch with a power sensor waits while in use (power at or over the standby limit).
    res = await add(hass, entity_id="switch.fridge", handlinger={"Fuld": "sluk"})
    fridge = res["del"]
    eng = await reloaded(hass, entry, monkeypatch, calls)
    cfg = next(c for c in entry.options["custom_parts"] if c["entity"] == "switch.fridge")
    assert cfg["busy_entity"] == "sensor.fridge_power" and cfg["busy_above"] == 15.0
    await eng.set_option("level", "Fuld")
    await eng.set_on(True)
    await eng.async_run()
    assert kiosk in eng.data["saved"] and fridge not in eng.data["saved"]  # the fridge is in use: it waits
    assert eng.parts[fridge].waiting
    hass.states.async_set("sensor.fridge_power", "3", {"device_class": "power"})
    eng.parts[fridge]._busy_t -= 61  # noqa: SLF001 - quiet for the rest time (0.1.0b15)
    await eng.async_run()
    assert fridge in eng.data["saved"]
    # The saved state survives the reload of another options change.
    hass.states.async_set("input_boolean.kiosk_profil", "off")
    hass.states.async_set("switch.fridge", "off")
    hass.states.async_set("input_boolean.extra", "on")
    await add(hass, entity_id="input_boolean.extra")
    eng = await reloaded(hass, entry, monkeypatch, calls)
    assert {kiosk, fridge} <= set(eng.data["saved"]) and eng.data["on"] is True
    # Removed while saving: put back first (on, as it was), then gone from the options and the table.
    await hass.services.async_call(DOMAIN, "fjern_enhed", {"del": kiosk}, blocking=True)
    assert calls["homeassistant.turn_on"][-1].data["entity_id"] == "input_boolean.kiosk_profil"
    eng = await reloaded(hass, entry, monkeypatch, calls)
    assert kiosk not in eng.data["saved"] and kiosk not in eng.data["cells"]
    assert all(c["entity"] != "input_boolean.kiosk_profil" for c in entry.options["custom_parts"])
    assert fridge in eng.data["saved"]
    await eng.async_run()
    assert fridge in eng.data["saved"]


async def test_refused_devices(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("lock.front", "locked")
    hass.states.async_set("sensor.temp", "20")
    hass.states.async_set("select.mode", "a", {"options": ["a", "b"]})
    await setup(hass, monkeypatch, dry=False, calls=calls)
    for data in ({"entity_id": "lock.front"}, {"entity_id": "sensor.temp"}, {"entity_id": "switch.console"},
                 {"entity_id": "select.mode"}, {"entity_id": "select.mode", "vaerdi": "x"},
                 {"entity_id": "input_boolean.decor_auto", "handlinger": {"Let": "laveste"}}):
        with pytest.raises(ServiceValidationError):
            await add(hass, **data)
    with pytest.raises(ServiceValidationError):  # not a device that can be removed
        await hass.services.async_call(DOMAIN, "fjern_enhed", {"del": "udsugning"}, blocking=True)
    res = await add(hass, entity_id="select.mode", vaerdi="b")
    assert res["del"].startswith("custom_")


async def test_screens_per_entity_and_classic_removal(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    for e in ("light.screen1", "light.screen2"):
        hass.states.async_set(e, "on")
    hass.states.async_set("climate.second", "heat", {"temperature": 21})
    opts = dict(OPTIONS, screen_entities=["light.screen1", "light.screen2"],
                heat_pumps=[*OPTIONS["heat_pumps"], {"climate": "climate.second"}])
    entry, eng = await setup(hass, monkeypatch, dry=False, options=opts, calls=calls)
    m = hass.states.get("sensor.sparetilstand_dele").attributes["del_matrix"]
    ids = [r["id"] for r in m["raekker"]]
    assert "lys" not in ids and "skaerm" not in ids and {"skaerm:light.screen1", "skaerm:light.screen2"} <= set(ids)
    rows = {r["id"]: r for r in m["raekker"]}
    assert rows["skaerm:light.screen1"]["kan_fjernes"] and not rows["udsugning"]["kan_fjernes"]
    assert rows["stik:switch.console"]["kan_fjernes"] and not rows["ventilation"]["kan_fjernes"]
    assert "lock" in m["kan_tilfoejes"]["forbudte"] and "switch" in m["kan_tilfoejes"]["domains"]
    await eng.set_cell("skaerm:light.screen2", "Fuld", "ror_ikke")
    await eng.set_option("level", "Fuld")
    await eng.set_on(True)
    await eng.async_run()
    assert set(eng.data["saved"]["skaerm"]["s"]) == {"light.screen1"}
    hass.states.async_set("light.screen1", "off")
    # The second screen joins the level while saving.
    await eng.set_cell("skaerm:light.screen2", "Fuld", "sluk")
    await eng.async_run()
    assert set(eng.data["saved"]["skaerm"]["s"]) == {"light.screen1", "light.screen2"}
    # Removing a screen and a heat pump while saving: put back first, then out of their lists.
    await hass.services.async_call(DOMAIN, "fjern_enhed", {"del": "skaerm:light.screen1"}, blocking=True)
    assert calls["homeassistant.turn_on"][-1].data["entity_id"] == ["light.screen1"]
    eng = await reloaded(hass, entry, monkeypatch, calls)
    assert entry.options["screen_entities"] == ["light.screen2"]
    assert set(eng.data["saved"]["skaerm"]["s"]) == {"light.screen2"}
    m = hass.states.get("sensor.sparetilstand_dele").attributes["del_matrix"]
    assert "skaerm" in [r["id"] for r in m["raekker"]]  # one screen left: one row
    await hass.services.async_call(DOMAIN, "fjern_enhed", {"del": "varme:climate.second"}, blocking=True)
    eng = await reloaded(hass, entry, monkeypatch, calls)
    assert [u["climate"] for u in entry.options["heat_pumps"]] == ["climate.heat_pump_living"]
    assert [r["id"] for r in eng.data["saved"]["varme"]["u"]] == ["climate.heat_pump_living"]
    await eng.async_run()
    assert "ud" not in eng.data["saved"]["varme"]
    await hass.services.async_call(DOMAIN, "fjern_enhed", {"del": "stik:switch.console"}, blocking=True)
    eng = await reloaded(hass, entry, monkeypatch, calls)
    assert "switch.console" not in entry.options["plugs"]
    assert "switch.console" not in eng.data["saved"].get("stik", {}).get("off", [])
