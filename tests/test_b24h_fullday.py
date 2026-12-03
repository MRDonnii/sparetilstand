"""0.1.0b24 hardening: one whole expensive period with every kind of part, against fake devices that really change
state. Automatisk with the level going up and down (Let <-> Fuld), Home Assistant restarting in the middle, a pause and
a resume, a person changing a device, "Sluk med bekræft" with an answer, a fridge with "Højst slukket" and a freezer
without, Adaptive Lighting rows together with a light profile (the AL config names a light group).

At the end every device must be exactly as before the period (what the person changed stays as the person set it),
no device may have been switched to and fro more than its story needs (no ping-pong), and the end report must be "ok".
Example data only."""

from __future__ import annotations

from collections import Counter
from datetime import timedelta

from homeassistant.core import Context
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from .test_b21_restore import CLIMATE_LISTS, Devices, assert_as_before, before
from .test_engine import OPTIONS, PRICE, price_list, set_world, setup

AL = "switch.adaptive_lighting_kitchen"
FRIDGE, FREEZER, FAN, GUEST = "switch.fridge", "switch.freezer", "fan.loft", "climate.guest_room"
CONSOLE_ROW = "stik:switch.console"
K1, K2, KG, KX = "light.kitchen_1", "light.kitchen_2", "light.kitchen_group", "light.kitchen_extra"

PARTS = [
    {"id": "al", "name": "AL køkken", "entity": AL, "value": "off", "levels": ["Mellem", "Fuld"], "auto_all": True,
     "only_if_unchanged": True, "no_power": True},
    {"id": "fridge", "name": "Køleskab", "entity": FRIDGE, "value": "off", "levels": ["Let", "Mellem", "Fuld"],
     "max_off_min": 60, "on_min": 15, "restore_cheap": True, "restore_max_h": 6, "temp_entity": "sensor.fridge_temp"},
    {"id": "freezer", "name": "Fryser", "entity": FREEZER, "value": "off", "levels": ["Fuld"]},
    {"id": "fan", "name": "Loftsvifte", "entity": FAN, "value": "20", "levels": ["Mellem", "Fuld"]},
    {"id": "guest", "name": "Gæsteværelse", "entity": GUEST, "value": "17", "levels": ["Let", "Mellem", "Fuld"]},
]
IDS = ["light.outdoor_spot", "switch.console", "switch.tv_plug", "switch.printer", "input_boolean.decor_auto",
       "input_boolean.exhaust_auto", "switch.exhaust_fan", "select.vent_mode", "number.vent_normal", "number.vent_max",
       "number.vent_min", "input_boolean.auto_heat_source", "input_boolean.heat_pump_living_flag",
       AL, FRIDGE, FREEZER, FAN, GUEST, K1, K2, KX]


def _price(hass, p: float) -> None:
    day0 = dt_util.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    hass.states.async_set(PRICE, str(p), {"prices": price_list(day0, 72, lambda s: p)})


def _world(hass) -> None:
    set_world(hass)
    reg = er.async_get(hass)
    al_entry = MockConfigEntry(domain="adaptive_lighting", data={}, options={"lights": [KG]}, entry_id="al_k")
    al_entry.add_to_hass(hass)
    assert reg.async_get_or_create("switch", "adaptive_lighting", "al-k", suggested_object_id="adaptive_lighting_kitchen",
                                   config_entry=al_entry).entity_id == AL
    hass.states.async_set(AL, "on", {"manual_control": []})
    for e in (K1, K2, KX):
        hass.states.async_set(e, "off")
    hass.states.async_set(KG, "off", {"entity_id": [K1, K2]})
    hass.states.async_set(FRIDGE, "on")
    hass.states.async_set("sensor.fridge_temp", "4")
    for e, v in (("number.vent_normal", "3.0"), ("number.vent_max", "4.0"), ("number.vent_min", "2.0")):
        hass.states.async_set(e, v)  # as the fake devices write numbers
    hass.states.async_set(FREEZER, "on")
    hass.states.async_set(FAN, "on", {"percentage": 40, "oscillating": True, "direction": "forward"})
    hass.states.async_set(GUEST, "heat", {**CLIMATE_LISTS, "temperature": 21, "fan_mode": "mid", "swing_mode": "both",
                                          "preset_mode": "eco"})
    hass.states.async_set("sensor.console_power", "120")  # the console is in use when the period starts
    hass.states.async_set("media_player.room", "idle")
    hass.states.async_set("sun.sun", "below_horizon", {"elevation": -20})
    _price(hass, 6.0)


async def _fast(eng) -> None:
    async def _now(_s):
        return None

    eng.verify.wait = _now
    eng._started = True  # noqa: SLF001

    async def _url(_text, make=True):
        return None

    eng.adv_audio_url = _url


async def _runs(hass, eng, dev, n: int = 3) -> None:
    for _ in range(n):
        await eng.async_run(periodic=True)
        dev.flush()
        await hass.async_block_till_done()


async def test_full_day_every_part_back_without_ping_pong(hass, monkeypatch, freezer):
    freezer.move_to(dt_util.now().replace(hour=7, minute=0, second=0, microsecond=0))
    _world(hass)
    for dom, srv in [("adaptive_lighting", "set_manual_control"), ("scene", "turn_on")]:
        async_mock_service(hass, dom, srv)
    entry, eng = await setup(hass, monkeypatch, dry=False, options={**OPTIONS, "custom_parts": PARTS})
    dev = Devices(hass)
    dev.install()
    await _fast(eng)
    was = before(hass, IDS)
    await eng.set_cell(CONSOLE_ROW, "Let", "sluk_bekraeft")
    await eng.set_cell(CONSOLE_ROW, "Mellem", "sluk_bekraeft")
    await eng.set_cell(CONSOLE_ROW, "Fuld", "sluk_bekraeft")
    await eng.set_profile("kitchen", {"lys": [K1, K2], "pct": 20, "niveauer": ["Let", "Mellem", "Fuld"]})
    await eng.set_option("profiles_on", True)
    await eng.set_number("auto_hold_min", 0)
    await eng.set_option("level", "Automatisk efter pris")

    # 07.00 – the period starts on Let (6 kr).
    await eng.set_on(True)
    await _runs(hass, eng, dev)
    assert eng.data["active_level"] == "Let"
    assert hass.states.get(FRIDGE).state == "off" and hass.states.get(GUEST).attributes["temperature"] == 17
    # L1: the AL row is "Mellem+Fuld + alle auto-niveauer": off on Let too (as the rooms' preset)
    assert hass.states.get(AL).state == "off"
    assert hass.states.get("switch.console").state == "on"  # in use: asked first

    # 07.10 – "Sluk nu" on the phone.
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"SPAREADV_SLUKNU:{CONSOLE_ROW}"})
    await hass.async_block_till_done()
    await _runs(hass, eng, dev)
    assert hass.states.get("switch.console").state == "off"
    hass.states.async_set("sensor.console_power", "0")

    # 08.00 – up to Fuld (9 kr): the freezer and the fan join.
    freezer.tick(timedelta(minutes=50))
    _price(hass, 9.0)
    await _runs(hass, eng, dev)
    assert eng.data["active_level"] == "Fuld"
    assert hass.states.get(FREEZER).state == "off" and hass.states.get(FAN).attributes["percentage"] == 20
    # 08.20 – the fridge has been off for 80 min (limit 60): on for 15 min, then off again.
    freezer.tick(timedelta(minutes=20))
    await _runs(hass, eng, dev)
    assert hass.states.get(FRIDGE).state == "on"
    freezer.tick(timedelta(minutes=16))
    await _runs(hass, eng, dev)
    assert hass.states.get(FRIDGE).state == "off"

    # 08.40 – a person sets the ceiling fan to 60 % in the app: theirs from now on.
    dev.put(FAN, "on", Context(user_id="person-1"), percentage=60)
    await hass.async_block_till_done()
    await _runs(hass, eng, dev)
    # An automation (e.g. the room's own) switches the AL switch on: the profile wins, it is switched off again once.
    dev.put(AL, "on", Context(parent_id="automation-room"))
    await hass.async_block_till_done()
    await _runs(hass, eng, dev)

    # 09.00 – Home Assistant restarts in the middle.
    freezer.tick(timedelta(minutes=20))
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    eng = entry.runtime_data
    dev.install()
    await _fast(eng)

    async def _no_sleep(_s):
        return None

    monkeypatch.setattr(eng, "sleep", _no_sleep)
    await _runs(hass, eng, dev)
    assert eng.data["on"]

    # 09.30 – down to Mellem (7 kr) and to Let (6 kr): the freezer comes back; AL stays off (profile).
    freezer.tick(timedelta(minutes=30))
    _price(hass, 7.0)
    await _runs(hass, eng, dev)
    assert eng.data["active_level"] == "Mellem"
    freezer.tick(timedelta(minutes=10))
    _price(hass, 6.0)
    await _runs(hass, eng, dev)
    assert eng.data["active_level"] == "Let"
    assert hass.states.get(FREEZER).state == "on" and hass.states.get(AL).state == "off"

    # 10.00 – pause for an hour (everything back at once, also the fridge that would wait for the cheapest hour) ...
    freezer.tick(timedelta(minutes=20))
    await eng.pause(1)
    dev.flush()
    await hass.async_block_till_done()
    await _runs(hass, eng, dev, 2)
    assert not eng.data["on"]
    assert hass.states.get(FRIDGE).state == "on" and hass.states.get(AL).state == "on"
    # ... and resumed: on again.
    await eng.resume()
    await hass.async_block_till_done()
    await eng.set_on(True)
    await _runs(hass, eng, dev)
    assert hass.states.get(FRIDGE).state == "off"

    # 11.00 – up to Fuld again, then the period ends (2 kr).
    freezer.tick(timedelta(minutes=30))
    _price(hass, 9.0)
    await _runs(hass, eng, dev)
    freezer.tick(timedelta(minutes=30))
    _price(hass, 2.0)
    await eng.set_on(False)
    await _runs(hass, eng, dev, 4)
    rep = eng.data.get("slut")
    if isinstance(rep, dict) and rep.get("status") == "venter":
        rep["t0"] -= 3600
    freezer.tick(timedelta(hours=7))  # the fridge's cheapest hour (at the latest 6 h)
    await _runs(hass, eng, dev, 3)
    eng._al_guard_t = 0.0  # noqa: SLF001
    await _runs(hass, eng, dev, 2)

    assert not eng.data["saved"], eng.data["saved"]
    assert_as_before(hass, was, skip=(FAN,))
    assert hass.states.get(FAN).attributes["percentage"] == 60  # the person's setting stays
    rep = eng.data.get("slut") or {}
    assert rep.get("status") == "ok", rep.get("fejl")
    assert not eng.verify.failed, eng.verify.failed

    # No ping-pong: count the switchings per device.
    flips = Counter()
    for dom, srv, data in dev.calls:
        ids = data.get("entity_id")
        for e in ids if isinstance(ids, list) else [ids]:
            if srv in ("turn_on", "turn_off"):
                flips[(e, srv)] += 1
    # AL: off at the start, off once more after the room's automation, on in the pause, off on resume, on at the end
    assert flips[(AL, "turn_off")] <= 3 and flips[(AL, "turn_on")] <= 2, flips
    assert flips[(FREEZER, "turn_off")] == 2 and flips[(FREEZER, "turn_on")] == 2, flips  # Fuld twice
    # the fridge: off, on/off for "Højst slukket", on in the pause, off again, on at the end
    assert flips[(FRIDGE, "turn_off")] <= 3 and flips[(FRIDGE, "turn_on")] <= 3, flips
    assert flips[("switch.console", "turn_off")] <= 2 and flips[("switch.console", "turn_on")] <= 2, flips
