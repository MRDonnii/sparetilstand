"""Engine: parts on/off with exact restore, level up/down, restart, manual override, dry run, notification."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from custom_components.sparetilstand.const import DOMAIN

PRICE = "sensor.example_price"
OPTIONS = {
    "price_entity": PRICE,
    "resolution": "quarter",
    "decor_controllers": ["input_boolean.decor_auto"],
    "decor_entities": ["light.outdoor_spot"],
    "plugs": ["switch.console", "switch.tv_plug"],
    "printer_plugs": ["switch.printer"],
    "printer_status": ["sensor.printer_status"],
    "heat_pumps": [
        {"climate": "climate.heat_pump_living", "supply": "switch.heat_pump_living_supply",
         "power": "sensor.heat_pump_living_power", "available": "binary_sensor.heat_pump_living_online",
         "flags": ["input_boolean.heat_pump_living_flag"]},
    ],
    "heat_extra_off": ["input_boolean.auto_heat_source"],
    "vent_mode": "select.vent_mode",
    "vent_normal": "number.vent_normal",
    "vent_max": "number.vent_max",
    "vent_min": "number.vent_min",
    "exhaust_auto": "input_boolean.exhaust_auto",
    "exhaust_switch": "switch.exhaust_fan",
    "exhaust_co2": "sensor.garage_co2",
    "exhaust_co2_limit_value": 1200,
    "exhaust_printer": True,
    "notify": ["notify.mobile_app_example"],
    "notify_url": "/dashboard-example/save",
}


def price_list(start, hours: int, fn):
    out = []
    for q in range(hours * 4):
        s = start + timedelta(minutes=15 * q)
        out.append({"start": s, "end": s + timedelta(minutes=15), "price": fn(s)})
    return out


def set_world(hass: HomeAssistant, price_fn=lambda s: 2.0):
    now = dt_util.now()
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    hass.states.async_set(PRICE, "2.0", {"prices": price_list(day0, 48, price_fn)})
    old = {"last_changed": None}
    for e, s in {
        "input_boolean.decor_auto": "on", "light.outdoor_spot": "on", "switch.console": "on", "switch.tv_plug": "off",
        "switch.printer": "on", "sensor.printer_status": "idle", "switch.heat_pump_living_supply": "on",
        "binary_sensor.heat_pump_living_online": "on", "input_boolean.heat_pump_living_flag": "on",
        "input_boolean.auto_heat_source": "on", "input_boolean.exhaust_auto": "on", "switch.exhaust_fan": "on",
        "sensor.garage_co2": "600", "select.vent_mode": "smart_auto", "number.vent_normal": "3", "number.vent_max": "4",
        "number.vent_min": "2", "sensor.console_power": "3", "sensor.outdoor_spot_power": "40",
        "sensor.heat_pump_living_power": "500",
    }.items():
        hass.states.async_set(e, s)
    hass.states.async_set("climate.heat_pump_living", "heat", {"temperature": 22})
    del old


@pytest.fixture
def calls(hass: HomeAssistant):
    out = {}
    for dom, srv in [("homeassistant", "turn_on"), ("homeassistant", "turn_off"), ("climate", "set_hvac_mode"),
                     ("climate", "set_temperature"), ("number", "set_value"), ("select", "select_option"),
                     ("notify", "mobile_app_example"), ("light", "turn_on")]:
        out[f"{dom}.{srv}"] = async_mock_service(hass, dom, srv)
    return out


def ids(call_list, i=-1):
    e = call_list[i].data["entity_id"]
    return sorted(e if isinstance(e, list) else [e])


async def setup(hass, monkeypatch, dry=False, options=None, calls=None):
    entry = MockConfigEntry(domain=DOMAIN, data={}, options=options or OPTIONS, entry_id="test")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    eng = entry.runtime_data
    eng._started = True  # noqa: SLF001

    async def _no_sleep(_s):
        return None

    monkeypatch.setattr(eng, "sleep", _no_sleep)
    eng.data["dry_run"] = dry
    if calls is not None:
        # The number/select/light platforms register their real services when they load; mock them again.
        for dom, srv in [("number", "set_value"), ("select", "select_option"), ("light", "turn_on")]:
            calls[f"{dom}.{srv}"] = async_mock_service(hass, dom, srv)
    return entry, eng


async def test_entities_created(hass, calls, monkeypatch):
    set_world(hass)
    await setup(hass, monkeypatch)
    for e in ["switch.sparetilstand", "switch.sparetilstand_auto", "switch.sparetilstand_provekorsel",
              "select.sparetilstand_niveau", "select.sparetilstand_lys_valg", "select.sparetilstand_hvornaar",
              "number.sparetilstand_pris_graense", "sensor.sparetilstand_plan", "sensor.sparetilstand_dele",
              "sensor.sparetilstand_tekst", "binary_sensor.sparetilstand_lys_blokeret", "text.sparetilstand_niveau_dele",
              "binary_sensor.sparetilstand_dyr_periode_nu", "sensor.sparetilstand_sparet_i_alt"]:
        assert hass.states.get(e) is not None, e
    # Starts in dry run.
    assert hass.states.get("switch.sparetilstand_provekorsel").state == "on"


async def test_let_on_off_exact_restore(hass, calls, monkeypatch):
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    assert set(eng.data["saved"]) >= {"pynt", "stik", "udsugning"}
    assert "varme" not in eng.data["saved"]
    off = [sorted(c.data["entity_id"]) for c in calls["homeassistant.turn_off"]]
    assert ["input_boolean.decor_auto"] in off and ["light.outdoor_spot"] in off
    # Printer idle -> off at once; console (3 W) not stable for 3 min yet -> waits; tv plug was off -> untouched.
    assert ["switch.printer"] in off
    assert eng.data["saved"]["stik"]["wait"] == ["switch.console*"]
    # The exhaust pause switches off its automation helper and the fan together.
    assert ["input_boolean.exhaust_auto", "switch.exhaust_fan"] in off
    # A check seconds later does not count; one a minute later (still at rest) switches it off.
    await eng.async_run(periodic=True)
    assert eng.data["saved"]["stik"]["wait"] == ["switch.console*"]
    eng.data["saved"]["stik"]["wait_t"] -= 120
    await eng.async_run(periodic=True)
    assert ["switch.console"] in [sorted(c.data["entity_id"]) for c in calls["homeassistant.turn_off"]]
    assert sorted(eng.data["saved"]["stik"]["off"]) == ["switch.console", "switch.printer"]

    await eng.set_on(False)
    await eng.async_run()
    on = [sorted(c.data["entity_id"]) for c in calls["homeassistant.turn_on"]]
    assert ["switch.console", "switch.printer"] in on
    assert ["light.outdoor_spot"] in on and ["input_boolean.decor_auto"] in on
    assert ["input_boolean.exhaust_auto"] in on
    assert eng.data["saved"] == {}
    assert not any(["switch.tv_plug"] == x for x in on)


async def test_exhaust_safety_override(hass, calls, monkeypatch):
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert eng.data["saved"]["udsugning"]["gp"] is True
    hass.states.async_set("sensor.garage_co2", "1500")
    await eng.async_run()
    assert eng.data["saved"]["udsugning"]["gp"] is False
    assert ["input_boolean.exhaust_auto"] in [ids(calls["homeassistant.turn_on"], i) for i in range(len(calls["homeassistant.turn_on"]))]


async def test_level_up_and_down_stepwise(hass, calls, monkeypatch):
    # Expensive all day so ventilation (only in expensive periods) takes part.
    set_world(hass, price_fn=lambda s: 6.0)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert "varme" not in eng.data["saved"] and "ventilation" not in eng.data["saved"]

    await eng.set_option("level", "Mellem")
    await eng.async_run()
    assert {"varme", "ventilation", "pynt", "lys"} <= set(eng.data["saved"])
    assert calls["climate.set_hvac_mode"][-1].data["hvac_mode"] == "off"
    # 0.1.0b12: the supply is cut only once the unit has stopped (mode off, little power) – not while it runs.
    assert ["switch.heat_pump_living_supply"] not in [ids(calls["homeassistant.turn_off"], i) for i in range(len(calls["homeassistant.turn_off"]))]
    hass.states.async_set("climate.heat_pump_living", "off", {"temperature": 22})
    hass.states.async_set("sensor.heat_pump_living_power", "6")
    await eng.async_run()
    assert ["switch.heat_pump_living_supply"] in [ids(calls["homeassistant.turn_off"], i) for i in range(len(calls["homeassistant.turn_off"]))]
    vent = {c.data["entity_id"]: c.data["value"] for c in calls["number.set_value"]}
    assert vent == {"number.vent_normal": 2, "number.vent_max": 3}  # one step down, never below min 2
    hass.states.async_set("switch.heat_pump_living_supply", "off")
    hass.states.async_set("input_boolean.auto_heat_source", "off")
    hass.states.async_set("number.vent_normal", "2")
    hass.states.async_set("number.vent_max", "3")
    hass.states.async_set("input_boolean.heat_pump_living_flag", "off")
    hass.states.async_set("climate.heat_pump_living", "off", {"temperature": 22})

    # Down to Let: heat + ventilation restored, decor stays off. The heat pump is put back in steps: supply on
    # first, the settings once it answers and has had 20 s to start.
    await eng.set_option("level", "Let")
    await eng.async_run()
    assert eng.data["saved"]["varme"].get("_restoring") is True
    assert "ventilation" not in eng.data["saved"]
    eng.data["saved"]["varme"]["rs"]["seen"] = {"climate.heat_pump_living": 1.0}
    await eng.async_run()
    assert "varme" not in eng.data["saved"] and "ventilation" not in eng.data["saved"]
    assert "pynt" in eng.data["saved"]
    assert calls["climate.set_hvac_mode"][-1].data == {"entity_id": "climate.heat_pump_living", "hvac_mode": "heat"}
    on = [ids(calls["homeassistant.turn_on"], i) for i in range(len(calls["homeassistant.turn_on"]))]
    assert ["switch.heat_pump_living_supply"] in on and ["input_boolean.auto_heat_source"] in on
    assert ["input_boolean.heat_pump_living_flag"] in on
    vent = [(c.data["entity_id"], c.data["value"]) for c in calls["number.set_value"]][-2:]
    # Going up: max first, then normal (the unit never sees normal > max).
    assert vent == [("number.vent_max", 4), ("number.vent_normal", 3)]


async def test_restart_keeps_saved_state(hass, calls, monkeypatch):
    set_world(hass)
    entry, eng = await setup(hass, monkeypatch)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert "pynt" in eng.data["saved"]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    eng2 = entry.runtime_data
    assert eng2 is not eng
    assert "pynt" in eng2.data["saved"] and eng2.data["on"] is True
    eng2._started = True  # noqa: SLF001
    await eng2.set_on(False)
    await eng2.async_run()
    assert ["light.outdoor_spot"] in [ids(calls["homeassistant.turn_on"], i) for i in range(len(calls["homeassistant.turn_on"]))]


async def test_plan_control_and_manual_override(hass, calls, monkeypatch):
    now = dt_util.now()
    start = now - timedelta(hours=1)
    end = now + timedelta(hours=5)
    set_world(hass, price_fn=lambda s: 9.0 if start <= s < end else 2.0)
    _, eng = await setup(hass, monkeypatch, dry=True)
    await eng.set_option("auto", True)
    await eng.async_run()
    assert eng.plan_active()
    assert eng.data["on"] is True and eng.data["source"] == "plan"
    # Manual off inside the period: pause for the rest of it.
    await eng.set_on(False)
    await eng.async_run()
    assert eng.data["on"] is False and eng.data["source"] == "manuel_fra"
    assert eng.data["pause_until"] > now.timestamp()
    assert not eng.plan_active()
    # Manual on again inside the period: it follows the plan again (so it also ends with the period).
    await eng.set_on(True)
    await eng.async_run()
    assert eng.data["on"] is True and eng.data["source"] == "plan" and eng.data["pause_until"] == 0
    assert eng.plan_active()


async def test_plan_turns_off_at_end_only_if_plan_turned_on(hass, calls, monkeypatch):
    set_world(hass)  # cheap
    _, eng = await setup(hass, monkeypatch, dry=True)
    eng.data.update(on=True, source="plan")
    await eng.async_run()
    assert eng.data["on"] is False and eng.data["source"] == "plan_slut"
    eng.data.update(on=True, source="manuel")
    await eng.async_run()
    assert eng.data["on"] is True


async def test_dry_run_touches_nothing(hass, calls, monkeypatch):
    set_world(hass, price_fn=lambda s: 6.0)
    _, eng = await setup(hass, monkeypatch, dry=True)
    await eng.set_option("level", "Fuld")
    await eng.set_on(True)
    await eng.async_run()
    assert all(len(v) == 0 for k, v in calls.items())
    assert eng.data["saved"] and all(v["_dry"] for v in eng.data["saved"].values())
    assert any("prøvekørsel" in x for x in eng.dry_log)
    assert hass.states.get("binary_sensor.sparetilstand_lys_blokeret").state == "off"
    # Leaving dry run applies for real.
    await eng.set_dry_run(False)
    await eng.async_run()
    assert calls["homeassistant.turn_off"]
    assert not any(v["_dry"] for v in eng.data["saved"].values())
    assert hass.states.get("binary_sensor.sparetilstand_lys_blokeret").state == "on"


async def test_auto_level_follows_price(hass, calls, monkeypatch):
    set_world(hass, price_fn=lambda s: 11.0)
    _, eng = await setup(hass, monkeypatch, dry=True)
    await eng.set_option("level", "Automatisk efter pris")
    await eng.set_on(True)
    await eng.async_run()
    assert eng.data["active_level"] == "Fuld"
    assert hass.states.get("sensor.sparetilstand_aktivt_niveau").state == "Fuld"
    # Price drops: the level is held for the hold time.
    eng.data["numbers"]["auto_hold_min"] = 30
    set_world(hass, price_fn=lambda s: 6.0)
    await eng.async_run()
    assert eng.data["active_level"] == "Fuld"
    eng.data["active_since"] -= 31 * 60
    await eng.async_run()
    assert eng.data["active_level"] == "Let"


async def test_notification_and_answer(hass, calls, monkeypatch, freezer):
    freezer.move_to(dt_util.now().replace(hour=14, minute=0))
    tomorrow = (dt_util.now() + timedelta(days=1)).date()
    set_world(hass, price_fn=lambda s: 9.0 if s.date() == tomorrow and 7 <= s.hour < 21 else 2.0)
    _, eng = await setup(hass, monkeypatch)
    await eng.async_run()
    sent = calls["notify.mobile_app_example"]
    assert len(sent) == 1
    data = sent[0].data
    assert data["title"] == "Dyr strøm i morgen"
    assert "fra kl. 07.00 til 21.00" in data["message"]
    assert data["data"]["notification_icon"] == "mdi:leaf" and data["data"]["color"]
    assert data["data"]["url"] == "/dashboard-example/save"
    assert data["data"]["actions"][0]["action"] == f"SPARETILSTAND_JA_{tomorrow.isoformat()}"
    await eng.async_run()
    assert len(sent) == 1  # once per day
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"SPARETILSTAND_JA_{tomorrow.isoformat()}"})
    await hass.async_block_till_done()
    assert eng.data["auto"] is True
    assert hass.states.get("sensor.sparetilstand_plan").attributes["blocks"]


async def test_services_and_matrix(hass, calls, monkeypatch):
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, dry=True)
    await hass.services.async_call(DOMAIN, "answer", {"answer": "SPRING", "date": "2026-12-24"}, blocking=True)
    assert eng.data["skip_day"] == "2026-12-24"
    await hass.services.async_call(DOMAIN, "start", {"level": "Let"}, blocking=True)
    assert eng.data["on"] is True and eng.data["level"] == "Let" and eng.data["light"] == "Normalt"
    await hass.services.async_call(DOMAIN, "stop", {}, blocking=True)
    assert eng.data["on"] is False
    await hass.services.async_call(
        "text", "set_value", {"entity_id": "text.sparetilstand_niveau_dele", "value": '{"Let":{"p":0,"x":1}}'}, blocking=True
    )
    assert eng.data["matrix"]["Let"]["p"] == 0 and "x" not in eng.data["matrix"]["Let"]
    dele = hass.states.get("sensor.sparetilstand_dele").attributes
    assert dele["niveau_dele"]["Let"]["p"] == 0
    assert {d["del"] for d in dele["dele"]} >= {"l", "p", "k", "u", "v", "e"}


async def test_forbidden_domain_refused(hass, calls, monkeypatch):
    lock_calls = async_mock_service(hass, "lock", "lock")
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    await eng.call("homeassistant", "turn_off", {"entity_id": ["lock.front_door"]})
    assert not calls["homeassistant.turn_off"] and not lock_calls


async def test_unload(hass, calls, monkeypatch):
    set_world(hass)
    entry, _ = await setup(hass, monkeypatch)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
