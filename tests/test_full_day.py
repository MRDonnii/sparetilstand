"""A whole expensive day, minute by minute, against a fake house whose devices really change state.

Prices are shaped like a real DK1 winter day (2,33-10,26 kr, over 5 kr from 07.15 to 21.15). The level follows
the price (Let/Mellem/Fuld, held at least 30 minutes), the user pauses and resumes in the middle, HA restarts
twice (once cleanly while a heat pump is being put back, once like a power cut), the price sensor drops out for
20 minutes, and at the end every device must be exactly as it was before the period.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.sparetilstand.const import DOMAIN
from custom_components.sparetilstand.engine import Engine

TZ = "Europe/Copenhagen"
PRICE = "sensor.dk1_price"

OPTIONS: dict[str, Any] = {
    "price_entity": PRICE,
    "resolution": "quarter",
    # Lights
    "light_ambient": ["input_boolean.stemningslys"],
    "dim_areas": ["stue"],
    "light_automations": ["automation.lys_stue"],
    # Decoration
    "decor_controllers": ["input_boolean.julelys_auto"],
    "decor_entities": ["switch.julelys", "light.udendors"],
    # Screen
    "screen_entities": ["switch.kiosk_skaerm"],
    "screen_presence": "binary_sensor.kiosk_presence",
    "screen_automations": ["automation.kiosk_skaerm_taend"],
    # Plugs and 3D printer
    "plugs": ["switch.tv_stik", "switch.pc_stik", "switch.lader_stik"],
    "plug_label": "",
    "printer_plugs": ["switch.printer_stik"],
    "printer_status": ["sensor.printer_status"],
    # Heat pumps: one running with availability sensor, one already off without
    "heat_pumps": [
        {"climate": "climate.vp_stue", "supply": "switch.vp_stue_strom", "power": "sensor.vp_stue_power",
         "available": "binary_sensor.vp_stue_online", "flags": ["input_boolean.vp_stue_stille"]},
        {"climate": "climate.vp_kontor", "supply": "switch.vp_kontor_strom"},
    ],
    "heat_extra_off": ["input_boolean.billigste_varme"],
    # Ventilation: lowest step, CO2 and humidity safety
    "vent_mode": "select.vent_mode",
    "vent_normal": "number.vent_normal",
    "vent_max": "number.vent_max",
    "vent_min": "number.vent_min",
    "vent_save_mode": "lowest",
    "vent_lowest": 1,
    "vent_co2": ["sensor.co2_stue"],
    "vent_co2_limit": 1000,
    "vent_hum": ["sensor.fugt_bad"],
    "vent_hum_limit": 65,
    "vent_boost": ["sensor.vent_boost_tilbage"],
    # Exhaust with CO2 safety and the printer
    "exhaust_auto": "input_boolean.udsugning_auto",
    "exhaust_switch": "switch.udsugning",
    "exhaust_co2": "sensor.garage_co2",
    "exhaust_co2_limit_value": 1200,
    "exhaust_printer": True,
    # Own parts: the PC power profile on every level, a floor heating set point on Fuld (not while guests)
    "custom_parts": [
        {"id": "pcprof", "entity": "select.kiosk_power_profile", "name": "Kiosk strømprofil", "value": "Strømbesparelse",
         "levels": ["Let", "Mellem", "Fuld"]},
        {"id": "gulv", "entity": "number.gulvvarme_setpunkt", "name": "Gulvvarme", "value": "19", "levels": ["Fuld"],
         "busy_entity": "binary_sensor.gaester", "busy_states": ["on"]},
    ],
    "notify": ["notify.mobile_app_test"],
}

# Devices whose state must be exactly as before the period afterwards: entity -> attributes that matter too.
RESTORED = {
    "input_boolean.stemningslys": [], "automation.lys_stue": [], "input_boolean.julelys_auto": [], "switch.julelys": [],
    "light.udendors": [], "automation.kiosk_skaerm_taend": [], "switch.tv_stik": [], "switch.pc_stik": [],
    "switch.lader_stik": [], "switch.printer_stik": [], "climate.vp_stue": ["temperature"],
    "switch.vp_stue_strom": [], "input_boolean.vp_stue_stille": [], "climate.vp_kontor": ["temperature"],
    "switch.vp_kontor_strom": [], "input_boolean.billigste_varme": [], "select.vent_mode": [], "number.vent_normal": [],
    "number.vent_max": [], "number.vent_min": [], "input_boolean.udsugning_auto": [], "switch.udsugning": [],
    "select.kiosk_power_profile": [], "number.gulvvarme_setpunkt": [],
}

SUPPLY = {"switch.vp_stue_strom": ("climate.vp_stue", "binary_sensor.vp_stue_online"),
          "switch.vp_kontor_strom": ("climate.vp_kontor", None)}
PLUG_POWER = {"switch.tv_stik": "sensor.tv_stik_power", "switch.pc_stik": "sensor.pc_stik_power",
              "switch.lader_stik": "sensor.lader_stik_power"}


def price_at(t: datetime) -> float:
    """kr/kWh for the quarter starting at t (local time)."""
    if t.date() != DAY:
        return 2.5
    m = t.hour * 60 + t.minute
    table = [
        (0, 300, 2.33), (300, 435, 4.2), (435, 465, 6.5), (465, 480, 7.8), (480, 495, 7.2), (495, 540, 8.0),
        (540, 960, 6.2), (960, 1020, 8.5), (1020, 1110, 10.26), (1110, 1200, 8.5), (1200, 1275, 6.0), (1275, 1440, 4.0),
    ]
    for a, b, p in table:
        if a <= m < b:
            return p + (0.03 if m % 30 else 0)  # a little ripple, like real prices
    return 2.5


DAY = datetime(2026, 12, 3).date()


class House:
    """Fake devices: service calls change their state like real ones would."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.calls: list[tuple[str, str, dict]] = []
        self.notes: list[dict] = []
        self.cut: dict[str, tuple[str, dict]] = {}
        self.boot_s = 90

    def set(self, e: str, state: Any, context: Context | None = None, **attrs: Any) -> None:
        st = self.hass.states.get(e)
        a = dict(st.attributes) if st else {}
        a.update(attrs)
        self.hass.states.async_set(e, str(state), a, context=context)

    def state(self, e: str) -> str | None:
        st = self.hass.states.get(e)
        return st.state if st else None

    def register(self) -> None:
        for dom, srv in [("homeassistant", "turn_on"), ("homeassistant", "turn_off"), ("light", "turn_on"),
                         ("light", "turn_off"), ("climate", "set_hvac_mode"), ("climate", "set_temperature"),
                         ("number", "set_value"), ("select", "select_option"), ("notify", "mobile_app_test")]:
            self.hass.services.async_register(dom, srv, self._handle)

    async def _handle(self, call: ServiceCall) -> None:
        data = dict(call.data)
        self.calls.append((call.domain, call.service, data))
        if call.domain == "notify":
            self.notes.append(data)
            return
        ids = data.get("entity_id")
        for e in ids if isinstance(ids, list) else [ids]:
            self._apply(call, e, data)

    def _apply(self, call: ServiceCall, e: str, data: dict) -> None:
        dom, srv = call.domain, call.service
        if srv in ("turn_on", "turn_off") and dom in ("homeassistant", "light"):
            on = srv == "turn_on"
            attrs: dict[str, Any] = {}
            if e.startswith("light.") and on:
                if "brightness_pct" in data:
                    attrs["brightness"] = round(data["brightness_pct"] * 255 / 100)
                elif "brightness" in data:
                    attrs["brightness"] = data["brightness"]
            self.set(e, "on" if on else "off", context=call.context, **attrs)
            if e in SUPPLY:
                self._supply(e, on)
            if e in PLUG_POWER:
                self.set(PLUG_POWER[e], self.plug_w.get(e, 3) if on else 0)
            if e == "switch.printer_stik":
                self.set("sensor.printer_status", "idle" if on else "offline")
            return
        if dom == "climate":
            if self.state(e) == "unavailable":
                raise HomeAssistantError(f"{e} is unavailable")
            if srv == "set_hvac_mode":
                self.set(e, data["hvac_mode"])
                pw = "sensor." + e.split(".", 1)[1] + "_power"
                if data["hvac_mode"] == "off" and self.hass.states.get(pw) is not None:
                    self.set(pw, 8)  # the compressor stops (0.1.0b12 cuts the supply only then)
            else:
                self.set(e, self.state(e), temperature=data["temperature"])
            return
        if dom == "number":
            self.set(e, float(data["value"]))
            return
        if dom == "select":
            opts = self.hass.states.get(e).attributes.get("options", [])
            if data["option"] not in opts:
                raise HomeAssistantError("bad option")
            self.set(e, data["option"])

    def _supply(self, sw: str, on: bool) -> None:
        climate, avail = SUPPLY[sw]
        if not on:
            st = self.hass.states.get(climate)
            self.cut[climate] = (st.state, dict(st.attributes))
            self.hass.states.async_set(climate, "unavailable", {})
            if avail:
                self.set(avail, "off")
            return

        def _back(_now: Any) -> None:
            if self.state(sw) != "on":
                return
            state, attrs = self.cut.pop(climate, ("off", {}))
            self.hass.states.async_set(climate, state, attrs)
            if avail:
                self.set(avail, "on")

        async_call_later(self.hass, self.boot_s, _back)


def build_world(hass: HomeAssistant, house: House) -> None:
    house.plug_w = {"switch.tv_stik": 3, "switch.pc_stik": 85, "switch.lader_stik": 2}
    day0 = dt_util.start_of_local_day(datetime(2026, 12, 3, 12, tzinfo=dt_util.get_default_time_zone()))
    prices = []
    for q in range(48 * 4):
        s = day0 + timedelta(minutes=15 * q)
        prices.append({"start": s, "end": s + timedelta(minutes=15), "price": price_at(s)})
    house.prices = prices
    house.set(PRICE, price_at(dt_util.now()), prices=prices, unit_of_measurement="kr/kWh")
    for e, s in {
        "input_boolean.stemningslys": "on", "automation.lys_stue": "on", "input_boolean.julelys_auto": "on",
        "switch.julelys": "on", "light.udendors": "off", "switch.kiosk_skaerm": "on", "binary_sensor.kiosk_presence": "off",
        "automation.kiosk_skaerm_taend": "on", "switch.tv_stik": "on", "switch.pc_stik": "on", "switch.lader_stik": "off",
        "sensor.tv_stik_power": 3, "sensor.pc_stik_power": 85, "sensor.lader_stik_power": 0,
        "switch.printer_stik": "on", "sensor.printer_status": "printing", "switch.vp_stue_strom": "on",
        "binary_sensor.vp_stue_online": "on", "input_boolean.vp_stue_stille": "off", "sensor.vp_stue_power": 600,
        "switch.vp_kontor_strom": "on", "input_boolean.billigste_varme": "on", "select.vent_mode": "smart_auto",
        "number.vent_normal": 3.0, "number.vent_max": 4.0, "number.vent_min": 2.0, "sensor.co2_stue": 650,
        "sensor.fugt_bad": 50, "sensor.vent_boost_tilbage": 0, "input_boolean.udsugning_auto": "on",
        "switch.udsugning": "on", "sensor.garage_co2": 600, "binary_sensor.gaester": "off",
    }.items():
        house.set(e, s)
    house.set("climate.vp_stue", "heat", temperature=22, hvac_modes=["off", "heat", "cool"], min_temp=7, max_temp=35)
    house.set("climate.vp_kontor", "off", temperature=20, hvac_modes=["off", "heat", "cool"], min_temp=7, max_temp=35)
    house.set("select.kiosk_power_profile", "Ydelse", options=["Ydelse", "Balanceret", "Strømbesparelse"])
    house.set("number.gulvvarme_setpunkt", 22.0, min=5, max=35, step=0.5)
    # The living room light is in the area "stue" (dimmed on Svagt when an automation turns it on).
    area = ar.async_get(hass).async_create("Stue")
    reg = er.async_get(hass)
    ent = reg.async_get_or_create("light", "test", "stue_loft", suggested_object_id="stue_loft")
    reg.async_update_entity(ent.entity_id, area_id=area.id)
    house.set("light.stue_loft", "off")
    house.set("sensor.vent_power", 30)


def snapshot(hass: HomeAssistant) -> dict[str, tuple]:
    out = {}
    for e, attrs in RESTORED.items():
        st = hass.states.get(e)
        out[e] = (st.state, *(st.attributes.get(a) for a in attrs))
    return out


@pytest.fixture
async def world(hass: HomeAssistant, freezer, monkeypatch):
    await hass.config.async_set_time_zone(TZ)
    freezer.move_to(datetime(2026, 12, 3, 5, 0, tzinfo=dt_util.get_time_zone(TZ)))

    async def _no_sleep(self, _s):
        return None

    monkeypatch.setattr(Engine, "sleep", _no_sleep)
    house = House(hass)
    build_world(hass, house)
    entry = MockConfigEntry(domain=DOMAIN, data={}, options=OPTIONS, entry_id="fullday")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    house.register()  # after the platforms (number/select register their own services)
    eng: Engine = entry.runtime_data
    await eng.set_dry_run(False)
    # The day was written for the limits 7,50/10 kr (the defaults before 0.1.0b9, a user who kept them).
    eng.data["numbers"].update({"auto_mellem": 7.5, "auto_fuld": 10.0})
    await eng.set_option("level", "Automatisk efter pris")
    await eng.set_option("auto", True)
    await eng.set_option("varsel", False)
    return hass, freezer, house, entry


class Clock:
    def __init__(self, hass, freezer, house):
        self.hass, self.freezer, self.house = hass, freezer, house

    async def to(self, hh: int, mm: int = 0, ss: int = 0, step: int = 60) -> None:
        tz = dt_util.get_time_zone(TZ)
        target = datetime(2026, 12, 3, hh, mm, ss, tzinfo=tz)
        while dt_util.now() < target:
            left = (target - dt_util.now()).total_seconds()
            self.freezer.tick(timedelta(seconds=min(step, left)))
            # The price sensor's state follows the price (its list stays the same).
            if self.hass.states.get(PRICE).state != "unavailable":
                self.house.set(PRICE, price_at(dt_util.now()))
            async_fire_time_changed(self.hass)
            await self.hass.async_block_till_done()


def eng_of(entry) -> Engine:
    return entry.runtime_data


async def test_full_expensive_day(world):
    hass, freezer, house, entry = world
    clock = Clock(hass, freezer, house)
    S = house.state

    # ---- night: cheap, nothing happens; the plan for the day is known
    await clock.to(6, 0, step=600)
    eng = eng_of(entry)
    periods = [p for p in eng.plan["perioder"] if p["dag"] == "2026-12-03"]
    assert len(periods) == 1 and periods[0]["kor"]
    assert periods[0]["start"].startswith("2026-12-03T07:15") and periods[0]["slut"].startswith("2026-12-03T21:15")
    assert eng.data["on"] is False and eng.data["saved"] == {}
    await clock.to(7, 10, step=300)
    before = snapshot(hass)
    assert not [c for c in house.calls if c[0] != "notify"]

    # ---- 07.15 the plan starts on Let
    await clock.to(7, 16)
    assert eng.data["on"] is True and eng.data["source"] == "plan" and eng.data["active_level"] == "Let"
    assert S("switch.julelys") == "off" and S("input_boolean.julelys_auto") == "off" and S("light.udendors") == "off"
    assert S("switch.kiosk_skaerm") == "off" and S("automation.kiosk_skaerm_taend") == "off"
    assert S("select.kiosk_power_profile") == "Strømbesparelse"
    assert S("climate.vp_stue") == "heat"  # heat pumps only from Mellem
    assert hass.states.get("binary_sensor.sparetilstand_skaerm_blokeret").state == "on"
    assert hass.states.get("binary_sensor.sparetilstand_lys_blokeret").state == "off"
    # Printer printing: its plug waits, and the exhaust keeps running for it.
    assert S("switch.printer_stik") == "on" and S("input_boolean.udsugning_auto") == "on"
    # The PC uses 85 W: waits; the TV (3 W, steady) is switched off; the charger was off and stays untouched.
    assert S("switch.pc_stik") == "on" and S("switch.lader_stik") == "off"
    await clock.to(7, 20)
    assert S("switch.tv_stik") == "off"

    # ---- 07.45 Mellem: heat pumps and ventilation down, lights dim
    await clock.to(7, 46)
    assert eng.data["active_level"] == "Mellem"
    assert S("climate.vp_stue") == "unavailable" and S("switch.vp_stue_strom") == "off"
    assert S("switch.vp_kontor_strom") == "off" and S("input_boolean.billigste_varme") == "off"
    assert (S("number.vent_normal"), S("number.vent_max"), S("number.vent_min")) == ("1.0", "1.0", "1.0")
    assert S("input_boolean.stemningslys") == "off"
    # An automation turns the living room light on at full: it is capped at 20 %.
    ctx = Context(parent_id="automation_lys_stue")
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.stue_loft", "brightness": 255},
                                   blocking=True, context=ctx)
    await clock.to(7, 46, 30, step=5)
    assert hass.states.get("light.stue_loft").attributes["brightness"] == 51
    # A person turning it up (no automation context) is left alone.
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.stue_loft", "brightness": 200}, blocking=True)
    await clock.to(7, 47, step=5)
    assert hass.states.get("light.stue_loft").attributes["brightness"] == 200
    # High CO2 in the living room: the ventilation goes one step up from the saving, at once (sensor trigger).
    house.set("sensor.co2_stue", 1100)
    await clock.to(7, 48)
    assert S("number.vent_normal") == "2.0"
    house.set("sensor.co2_stue", 700)

    # ---- 08.00 a 15-minute dip under 7,50 kr: Mellem is held (30 minutes)
    await clock.to(8, 10)
    assert eng.data["active_level"] == "Mellem"
    assert S("climate.vp_stue") == "unavailable"

    # ---- 09.00 back to Let: heat pumps come back when they answer; HA restarts in the middle of it
    await clock.to(9, 0, 30, step=30)
    assert eng.data["active_level"] == "Let"
    assert S("switch.vp_stue_strom") == "on" and S("climate.vp_stue") == "unavailable"
    assert eng.data["saved"]["varme"].get("_restoring") is True
    assert (S("number.vent_normal"), S("number.vent_max"), S("number.vent_min")) == ("3.0", "4.0", "2.0")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    house.register()
    eng = eng_of(entry)
    assert eng.data["saved"]["varme"].get("_restoring") is True
    await clock.to(9, 5)
    assert "varme" not in eng.data["saved"]
    assert S("climate.vp_stue") == "heat" and hass.states.get("climate.vp_stue").attributes["temperature"] == 22
    assert S("climate.vp_kontor") == "off" and S("input_boolean.vp_stue_stille") == "off"
    # 0.1.0b9: "Automatisk efter pris" keeps one light choice on every level: the ambient light stays off on Let.
    assert S("input_boolean.billigste_varme") == "on" and S("input_boolean.stemningslys") == "off"
    # Still saving on Let.
    assert S("switch.julelys") == "off" and S("select.kiosk_power_profile") == "Strømbesparelse"

    # ---- 10.00 the PC is left idle: its plug goes off after two quiet checks
    await clock.to(10, 0, step=300)
    house.plug_w["switch.pc_stik"] = 85
    house.set("sensor.pc_stik_power", 4)
    await clock.to(10, 6)
    assert S("switch.pc_stik") == "off"

    # ---- 11.00 the print is done: printer plug off, and the exhaust may pause now
    await clock.to(11, 0, step=300)
    house.set("sensor.printer_status", "finish")
    await clock.to(11, 5)
    assert S("switch.printer_stik") == "on"  # 0.1.0b12: 10 minutes to cool down after the print
    await clock.to(11, 12)
    assert S("switch.printer_stik") == "off"
    assert S("input_boolean.udsugning_auto") == "off" and S("switch.udsugning") == "off"

    # ---- 12.30 the user switches it off: everything back, the rest of the period is paused
    await clock.to(12, 30, step=300)
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.sparetilstand"}, blocking=True)
    await clock.to(12, 32)
    assert eng.data["on"] is False and eng.data["saved"] == {}
    for e in ("switch.julelys", "input_boolean.julelys_auto", "switch.tv_stik", "switch.pc_stik", "switch.printer_stik",
              "input_boolean.udsugning_auto", "switch.udsugning", "automation.kiosk_skaerm_taend"):
        assert S(e) == before[e][0], e
    assert S("select.kiosk_power_profile") == "Ydelse"
    await clock.to(13, 0, step=300)
    assert eng.data["on"] is False  # paused: the plan does not switch it back on

    # ---- 13.30 the user switches it on again: it follows the plan again (and ends with the period)
    await clock.to(13, 30, step=300)
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.sparetilstand"}, blocking=True)
    await clock.to(13, 31)
    assert eng.data["on"] is True and eng.data["source"] == "plan"
    assert S("switch.julelys") == "off"

    # ---- 14.00 garage CO2 high: the exhaust runs at once (automation and fan), pauses again when it is fine
    await clock.to(14, 0, step=300)
    house.set("sensor.garage_co2", 1300)
    await clock.to(14, 1)
    assert S("input_boolean.udsugning_auto") == "on" and S("switch.udsugning") == "on"
    await clock.to(14, 30, step=300)
    house.set("sensor.garage_co2", 700)
    await clock.to(14, 32)
    assert S("input_boolean.udsugning_auto") == "off"

    # ---- 16.00 Mellem, 17.00 Fuld: lights stay dim (auto), floor heating waits for the guests to leave
    await clock.to(16, 0, step=300)
    await clock.to(16, 2)
    assert eng.data["active_level"] == "Mellem" and S("switch.vp_stue_strom") == "off"
    house.set("binary_sensor.gaester", "on")
    await clock.to(17, 1)
    assert eng.data["active_level"] == "Fuld"
    # 0.1.0b9: the light stays "Svagt" (presets) on the automatic Fuld/Høj level too – no jump to "Slukket".
    assert hass.states.get("binary_sensor.sparetilstand_lys_blokeret").state == "off"
    assert S("automation.lys_stue") == "on" and eng.data["light"] == "Svagt"
    assert S("number.gulvvarme_setpunkt") == "22.0"  # in use: waits
    house.set("binary_sensor.gaester", "off")
    await clock.to(17, 21)
    assert S("number.gulvvarme_setpunkt") == "19.0"

    # ---- 17.30 HA stops like a power cut (no clean save): everything is known again after the start
    await clock.to(17, 30)
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)  # the delayed save is written
    await hass.async_block_till_done()

    async def _no_save(self):
        return None

    import custom_components.sparetilstand.engine as engine_mod

    real_save = engine_mod.Engine.async_save_now
    engine_mod.Engine.async_save_now = _no_save
    try:
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        engine_mod.Engine.async_save_now = real_save
    house.register()
    eng = eng_of(entry)
    assert eng.data["on"] is True and {"varme", "ventilation", "lys", "custom_gulv", "custom_pcprof"} <= set(eng.data["saved"])
    await clock.to(17, 32)
    assert eng.data["active_level"] == "Fuld" and S("automation.lys_stue") == "on"

    # ---- 17.40 guests again while saving: the floor heating is put back until they have been gone 5 minutes
    house.set("binary_sensor.gaester", "on")
    await clock.to(17, 41)
    assert S("number.gulvvarme_setpunkt") == "22.0"
    house.set("binary_sensor.gaester", "off")
    await clock.to(17, 44)
    assert S("number.gulvvarme_setpunkt") == "22.0"
    await clock.to(17, 47)
    assert S("number.gulvvarme_setpunkt") == "19.0"

    # ---- 18.30 Mellem again (Fuld held 90 min): lights may turn on dimmed, floor heating back
    await clock.to(18, 31)
    assert eng.data["active_level"] == "Mellem"
    assert S("automation.lys_stue") == "on" and S("number.gulvvarme_setpunkt") == "22.0"

    # ---- 19.00-19.20 the price sensor is gone: the period goes on from the remembered prices
    house.hass.states.async_set(PRICE, "unavailable", {})
    await clock.to(19, 20)
    assert eng.data["on"] is True and eng.data["active_level"] == "Mellem"
    assert not eng.prices_live()
    house.set(PRICE, price_at(dt_util.now()), prices=house.prices, unit_of_measurement="kr/kWh")
    await clock.to(19, 22)
    assert eng.prices_live()

    # ---- 20.00 Let, 21.15 the end: everything exactly as before
    await clock.to(20, 5)
    assert eng.data["active_level"] == "Let"
    await clock.to(21, 16)
    assert eng.data["on"] is False and eng.data["source"] == "plan_slut"
    await clock.to(21, 20)
    assert eng.data["saved"] == {}
    after = snapshot(hass)
    diff = {e: (before[e], after[e]) for e in before if before[e] != after[e]}
    assert diff == {}
    # The one documented exception: a screen with a presence sensor stays off while nobody is there.
    assert S("switch.kiosk_skaerm") == "off" and S("binary_sensor.kiosk_presence") == "off"
    assert hass.states.get("binary_sensor.sparetilstand_skaerm_blokeret").state == "off"
    assert hass.states.get("binary_sensor.sparetilstand_lys_blokeret").state == "off"
    # Nothing is touched after the period.
    n = len(house.calls)
    await clock.to(23, 50, step=600)
    assert len(house.calls) == n
    # No call ever went to a forbidden or unknown device.
    assert all(not str(c[2].get("entity_id", "")).startswith(("lock.", "alarm_control_panel.")) for c in house.calls)


async def test_prices_gone_before_the_start_never_start(world):
    """No prices from the sensor at the start time: the plan does not start from remembered prices."""
    hass, freezer, house, entry = world
    clock = Clock(hass, freezer, house)
    await clock.to(7, 0, step=600)
    hass.states.async_set(PRICE, "unavailable", {})
    await clock.to(8, 0)
    eng = eng_of(entry)
    assert eng.data["on"] is False and eng.data["saved"] == {}
    assert house.state("switch.julelys") == "on"
    # Back: it starts.
    house.set(PRICE, price_at(dt_util.now()), prices=house.prices)
    await clock.to(8, 2)
    assert eng.data["on"] is True


async def test_prices_gone_for_good_end_the_period_on_time(world):
    """The sensor dies during the period: the period still ends at its planned end and everything is put back,
    and a repair issue tells the user after 30 minutes."""
    from homeassistant.helpers import issue_registry as ir

    hass, freezer, house, entry = world
    clock = Clock(hass, freezer, house)
    await clock.to(7, 10, step=600)
    before = snapshot(hass)
    await clock.to(7, 20)
    eng = eng_of(entry)
    assert eng.data["on"] is True
    hass.states.async_set(PRICE, "unavailable", {})
    await clock.to(8, 0)
    assert eng.data["on"] is True
    assert ir.async_get(hass).async_get_issue(DOMAIN, "no_prices_fullday") is not None
    await clock.to(21, 25, step=300)
    assert eng.data["on"] is False and eng.data["saved"] == {}
    assert {e: v for e, v in snapshot(hass).items() if v != before[e]} == {}


async def test_removing_a_custom_part_while_saving_puts_it_back(world):
    hass, freezer, house, entry = world
    clock = Clock(hass, freezer, house)
    await clock.to(7, 20, step=600)
    assert house.state("select.kiosk_power_profile") == "Strømbesparelse"
    opts = dict(entry.options)
    opts["custom_parts"] = [c for c in opts["custom_parts"] if c["id"] != "pcprof"]
    hass.config_entries.async_update_entry(entry, options=opts)
    await hass.async_block_till_done()
    house.register()
    await clock.to(7, 22)
    assert house.state("select.kiosk_power_profile") == "Ydelse"
    assert "custom_pcprof" not in eng_of(entry).data["saved"]


async def test_renamed_entity_is_followed(world):
    """A device renamed in HA while it is switched off by the mode is still switched back on afterwards."""
    hass, freezer, house, entry = world
    clock = Clock(hass, freezer, house)
    reg = er.async_get(hass)
    hass.states.async_remove("switch.julelys")
    ent = reg.async_get_or_create("switch", "test", "julelys", suggested_object_id="julelys")
    house.set("switch.julelys", "on")
    assert ent.entity_id == "switch.julelys"
    await clock.to(7, 20, step=600)
    assert house.state("switch.julelys") == "off"
    reg.async_update_entity("switch.julelys", new_entity_id="switch.juletrae")
    house.set("switch.juletrae", "off")
    hass.states.async_remove("switch.julelys")
    await hass.async_block_till_done()
    house.register()
    await clock.to(7, 22)
    assert "switch.juletrae" in entry.options["decor_entities"] and "switch.julelys" not in entry.options["decor_entities"]
    assert eng_of(entry).data["saved"]["pynt"]["ent"].get("switch.juletrae") == "on"
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.sparetilstand"}, blocking=True)
    await clock.to(7, 24)
    assert house.state("switch.juletrae") == "on"


async def test_diagnostics_redacted_and_repair_flow(world):
    from homeassistant.helpers import issue_registry as ir

    from custom_components.sparetilstand.diagnostics import async_get_config_entry_diagnostics
    from custom_components.sparetilstand.repairs import async_create_fix_flow

    hass, freezer, house, entry = world
    clock = Clock(hass, freezer, house)
    await clock.to(7, 20, step=600)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = str(diag)
    assert "mobile_app_test" not in text and diag["options"]["notify"] == "**REDACTED**"
    assert diag["prices_live"] is True and diag["missing_entities"] == []
    # A device disappears for good: after the grace time a fixable issue; the fix removes it from the settings.
    hass.states.async_remove("switch.lader_stik")
    await clock.to(7, 40)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "missing_entities_fullday")
    assert issue is not None and issue.is_fixable
    flow = await async_create_fix_flow(hass, issue.issue_id, issue.data)
    flow.hass = hass
    res = await flow.async_step_init()
    assert res["step_id"] == "confirm"
    await flow.async_step_confirm({})
    await hass.async_block_till_done()
    house.register()
    assert "switch.lader_stik" not in entry.options["plugs"] and "switch.tv_stik" in entry.options["plugs"]


async def test_state_changes_are_rate_limited(world):
    """A sensor that changes every second must not run the engine every second."""
    hass, freezer, house, entry = world
    clock = Clock(hass, freezer, house)
    await clock.to(7, 20, step=600)
    eng = eng_of(entry)
    runs = 0
    real = eng.async_run

    async def counting(*a, **kw):
        nonlocal runs
        runs += 1
        await real(*a, **kw)

    eng.async_run = counting
    for i in range(60):
        house.set("sensor.co2_stue", 700 + i)
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert runs <= 8  # 60 changes in a minute -> at most one run per 10 s (+ the minute tick)


async def test_dry_run_switched_on_mid_period_puts_back_for_real(world):
    """Dry run switched on while heat pumps are off: they are put back for real (waiting until they answer)."""
    hass, freezer, house, entry = world
    clock = Clock(hass, freezer, house)
    await clock.to(7, 50, step=600)
    eng = eng_of(entry)
    assert house.state("climate.vp_stue") == "unavailable"
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.sparetilstand_provekorsel"}, blocking=True)
    await clock.to(7, 51)
    assert house.state("switch.vp_stue_strom") == "on" and house.state("switch.julelys") == "on"
    await clock.to(7, 55)
    assert house.state("climate.vp_stue") == "heat" and house.state("select.kiosk_power_profile") == "Ydelse"
    assert all(v.get("_dry") for v in eng.data["saved"].values())
    # In dry run nothing real is touched afterwards.
    n = len(house.calls)
    await clock.to(9, 0, step=300)
    assert len(house.calls) == n


async def test_unload_is_clean(world):
    hass, freezer, house, entry = world
    clock = Clock(hass, freezer, house)
    await clock.to(7, 20, step=600)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    n = len(house.calls)
    house.set("sensor.co2_stue", 1500)
    await clock.to(9, 0, step=300)
    assert len(house.calls) == n
