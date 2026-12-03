"""0.1.0b26 point 9: Kopiér opsætning – export, check (changes nothing), map or skip unknown devices, apply; never
the phones blindly, never while something is switched off, never a shorter never-touch list; a backup first."""

from __future__ import annotations

import json

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.sparetilstand import setupio as S
from custom_components.sparetilstand.const import DOMAIN

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

OPTS = {**OPTIONS, "never_touch": ["switch.router"],
        "custom_parts": [{"id": "dish", "entity": "switch.dishwasher", "name": "Opvask", "value": "off"}]}


async def _eng(hass, monkeypatch, options=None):
    set_world(hass)
    hass.states.async_set("switch.dishwasher", "off")
    entry, eng = await setup(hass, monkeypatch, options=options or OPTS)
    return entry, eng


async def _export(hass):
    r = await hass.services.async_call(DOMAIN, "eksporter_opsaetning", {}, blocking=True, return_response=True)
    return r["opsaetning"]


def test_remap_pure():
    m = {"switch.a": "switch.b", "switch.gone": "", "stue": "living"}
    v = {"stik:switch.a": {"Let": "sluk"}, "stik:switch.gone": {"Let": "sluk"}, "x": ["switch.a", "switch.gone"],
         "parts": [{"entity": "switch.gone", "id": "g"}, {"entity": "switch.a", "id": "a"}], "s": "switch.gone"}
    out = S.remap(v, m)
    assert out == {"stik:switch.b": {"Let": "sluk"}, "x": ["switch.b"], "parts": [{"entity": "switch.b", "id": "a"}]}
    assert S.remap({"rum:stue": {"Let": "svagt"}}, {"stue": "living"}) == {"rum:living": {"Let": "svagt"}}
    assert S.entities_in({"stik:switch.a": 1, "y": ["light.b", "Mellem", "notify.x"]}) == {"switch.a", "light.b"}


async def test_export_content(hass: HomeAssistant, calls, monkeypatch):  # noqa: F811
    _, eng = await _eng(hass, monkeypatch)
    eng.data["cells"] = {"stik:switch.console": {"Fuld": "sluk"}}
    doc = await _export(hass)
    assert doc[S.FORMAT_KEY] == S.FORMAT_VERSION
    assert "notify" not in doc["indstillinger"] and "notify_url" not in doc["indstillinger"]
    assert doc["beskeder"]["telefoner"] == ["notify.mobile_app_example"]
    assert doc["indstillinger"]["never_touch"] == ["switch.router"]
    assert doc["tilstand"]["cells"] == {"stik:switch.console": {"Fuld": "sluk"}}
    for k in ("saved", "on", "dry_run", "est", "logbog", "price_cache"):
        assert k not in doc["tilstand"]
    json.dumps(doc)  # JSON-safe (the card downloads it as a file)


async def test_check_lists_missing_and_changes_nothing(hass: HomeAssistant, calls, monkeypatch):  # noqa: F811
    entry, eng = await _eng(hass, monkeypatch)
    doc = await _export(hass)
    doc["indstillinger"]["plugs"] = ["switch.console", "switch.tv_plug", "switch.garage_heater"]
    doc["indstillinger"]["dim_areas"] = ["vaerksted"]
    doc["tilstand"]["cells"] = {"stik:switch.garage_heater": {"Fuld": "sluk"}}
    hass.states.async_set("switch.garage_heater_2", "on")
    before = (json.dumps(eng.data, sort_keys=True, default=str), dict(entry.options))
    r = await hass.services.async_call(DOMAIN, "importer_opsaetning", {"opsaetning": json.dumps(doc)},
                                       blocking=True, return_response=True)
    assert [m["entity_id"] for m in r["mangler"]] == ["switch.garage_heater", "switch.router"]
    assert r["mangler"][0]["forslag"] == ["switch.garage_heater_2"]
    assert r["mangler"][1]["kun_roer_aldrig"]  # only on the never-touch list: kept, no choice needed
    assert [a["id"] for a in r["rum_mangler"]] == ["vaerksted"]
    assert set(r["uafklarede"]) == {"switch.garage_heater", "vaerksted"} and not r["kan_anvendes"]
    assert (json.dumps(eng.data, sort_keys=True, default=str), dict(entry.options)) == before
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "importer_opsaetning", {"opsaetning": doc, "anvend": True},
                                       blocking=True, return_response=True)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "importer_opsaetning", {"opsaetning": "{\"x\": 1}"},
                                       blocking=True, return_response=True)


async def test_apply_with_map_and_skip(hass: HomeAssistant, calls, monkeypatch):  # noqa: F811
    entry, eng = await _eng(hass, monkeypatch)
    doc = await _export(hass)
    doc["indstillinger"]["plugs"] = ["switch.console", "switch.garage_heater", "switch.old_lamp"]
    doc["indstillinger"]["never_touch"] = ["switch.freezer"]
    doc["indstillinger"]["custom_parts"] = [{"id": "x", "entity": "switch.old_lamp", "value": "off"}]
    doc["indstillinger"]["some_token"] = "secret"
    doc["beskeder"]["telefoner"] = ["notify.mobile_app_other_phone"]
    doc["tilstand"]["cells"] = {"stik:switch.garage_heater": {"Fuld": "sluk"}, "stik:switch.old_lamp": {"Let": "sluk"}}
    doc["tilstand"]["numbers"] = {"pris_graense": 99, "standby_watt": 22}
    doc["tilstand"]["level_names"] = {"Fuld": "Maks"}
    hass.states.async_set("switch.garage_heater_2", "on")
    hass.states.async_set("switch.freezer", "on")
    kort = {"switch.garage_heater": "switch.garage_heater_2", "switch.old_lamp": ""}
    r = await hass.services.async_call(DOMAIN, "importer_opsaetning",
                                       {"opsaetning": doc, "kort": kort, "anvend": True},
                                       blocking=True, return_response=True)
    await hass.async_block_till_done()
    assert r["anvendt"] and r["sprunget_over"] == ["switch.old_lamp"]
    eng = entry.runtime_data  # reloaded with the new settings
    o = dict(entry.options)
    assert o["plugs"] == ["switch.console", "switch.garage_heater_2"]
    assert o["custom_parts"] == []
    assert o["never_touch"] == ["switch.router", "switch.freezer"]  # never shorter
    assert o["notify"] == ["notify.mobile_app_example"]  # the phones of this house stay
    assert "some_token" not in o
    assert eng.data["cells"] == {"stik:switch.garage_heater_2": {"Fuld": "sluk"}}
    assert eng.data["numbers"]["pris_graense"] == 30.0  # held inside its limits
    assert eng.data["numbers"]["standby_watt"] == 22
    assert eng.data["level_names"] == {"Fuld": "Maks"}
    assert eng.data["dry_run"] is False  # the dry run switch is not taken from the file
    # The setup from before is kept as a backup.
    b = await hass.services.async_call(DOMAIN, "eksporter_opsaetning", {"fra_backup": True}, blocking=True,
                                       return_response=True)
    assert b["opsaetning"]["indstillinger"]["plugs"] == OPTS["plugs"]


async def test_phones_only_when_asked_and_existing(hass: HomeAssistant, calls, monkeypatch):  # noqa: F811
    entry, _eng_ = await _eng(hass, monkeypatch)
    doc = await _export(hass)
    doc["beskeder"]["telefoner"] = ["notify.mobile_app_example", "notify.mobile_app_not_here"]
    r = await hass.services.async_call(DOMAIN, "importer_opsaetning",
                                       {"opsaetning": doc, "anvend": True, "med_telefoner": True},
                                       blocking=True, return_response=True)
    await hass.async_block_till_done()
    assert r["telefoner"] == ["notify.mobile_app_example"]
    assert entry.options["notify"] == ["notify.mobile_app_example"]


async def test_import_refused_while_running(hass: HomeAssistant, calls, monkeypatch):  # noqa: F811
    _, eng = await _eng(hass, monkeypatch)
    doc = await _export(hass)
    eng.data["saved"] = {"stik": {"off": ["switch.console"], "_dry": False}}
    r = eng.setup_io.check(doc)
    assert r["spaerret"] and not r["kan_anvendes"]
    with pytest.raises(ServiceValidationError, match="Slå Sparetilstand fra"):
        await hass.services.async_call(DOMAIN, "importer_opsaetning", {"opsaetning": doc, "anvend": True},
                                       blocking=True, return_response=True)
    assert eng.data["saved"]["stik"]["off"] == ["switch.console"]
