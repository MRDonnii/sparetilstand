"""0.1.0b21 – "put everything back exactly as it was": per part type a whole period that enters on Let, goes to Høj
(Fuld) and Mellem (parts and devices leave and join), restarts in the middle and ends; afterwards every device must be
exactly as before the period – every field, also what was off before (and a heat pump whose supply was off), while what
a person changed during the period stays as the person set it. Example data only.

The devices are fakes that follow the calls like real ones and can be late ("lag": a call lands only at flush()), and a
device that gets its power back starts with its factory settings – so a put-back that has not landed yet, or a field
that is not put back, shows up here."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError

from custom_components.sparetilstand import parts as parts_mod
from custom_components.sparetilstand.parts import ORIG_KEY, put_back_fields
from custom_components.sparetilstand.verify import capture, diff, diff_text

from .test_engine import set_world, setup

PRICE = "sensor.example_price"
BASE = {"price_entity": PRICE, "resolution": "quarter", "notify": ["notify.mobile_app_example"]}
CLIMATE_LISTS = {
    "hvac_modes": ["off", "heat", "cool", "auto"], "fan_modes": ["low", "mid", "high", "auto"],
    "swing_modes": ["off", "vertical", "both"], "swing_horizontal_modes": ["off", "left", "right"],
    "preset_modes": ["none", "eco", "comfort"],
}
FACTORY_CLIMATE = {"temperature": 16, "fan_mode": "low", "swing_mode": "off", "swing_horizontal_mode": "off",
                   "preset_mode": "none"}


class Devices:
    """Fake devices. `boot` maps a supply switch to (climate, online sensor): power off -> both unavailable, power on ->
    the climate starts with its factory settings (mode off)."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.lag = False
        self.queue: list[Any] = []
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.boot: dict[str, tuple[str, str | None]] = {}

    # ---------------------------------------------------------------- helpers
    def put(self, e: str, state: str, ctx: Context | None = None, **attrs: Any) -> None:
        st = self.hass.states.get(e)
        a = dict(st.attributes) if st else {}
        a.update(attrs)
        self.hass.states.async_set(e, state, a, context=ctx)

    def later(self, fn: Any) -> None:
        if self.lag:
            self.queue.append(fn)
        else:
            fn()

    def flush(self) -> None:
        while self.queue:
            self.queue.pop(0)()

    def power(self, sup: str, on: bool, ctx: Context | None) -> None:
        c, online = self.boot[sup]
        if on:
            self.hass.states.async_set(c, "off", {**CLIMATE_LISTS, **FACTORY_CLIMATE}, context=ctx)
            if online:
                self.hass.states.async_set(online, "on")
        else:
            self.hass.states.async_set(c, "unavailable", {}, context=ctx)
            if online:
                self.hass.states.async_set(online, "off")

    def switch(self, e: str, on: bool, ctx: Context | None) -> None:
        dom = e.split(".")[0]
        if dom == "light":
            self.put(e, "on" if on else "off", ctx, **({"brightness": 255, "color_mode": "color_temp",
                                                         "color_temp_kelvin": 4000} if on else
                                                        {"brightness": None, "color_temp_kelvin": None}))
        elif dom == "fan":
            self.put(e, "on" if on else "off", ctx, **({"percentage": 100, "oscillating": False,
                                                         "direction": "reverse"} if on else {"percentage": 0}))
        else:
            self.put(e, "on" if on else "off", ctx)
        if e in self.boot:
            self.power(e, on, ctx)

    # ---------------------------------------------------------------- services
    def install(self) -> None:
        def reg(domain: str, service: str, effect: Any) -> None:
            async def handler(call: ServiceCall) -> None:
                ids = call.data.get("entity_id")
                ids = [ids] if isinstance(ids, str) else list(ids or [])
                self.calls.append((domain, service, dict(call.data)))
                for e in ids:
                    st = self.hass.states.get(e)
                    if e.startswith("climate.") and (st is None or st.state == "unavailable"):
                        raise HomeAssistantError(f"{e} is unavailable")
                    ctx = call.context
                    self.later(lambda e=e, ctx=ctx: effect(e, call.data, ctx))

            self.hass.services.async_register(domain, service, handler)

        reg("homeassistant", "turn_on", lambda e, d, c: self.switch(e, True, c))
        reg("homeassistant", "turn_off", lambda e, d, c: self.switch(e, False, c))

        def light_on(e: str, d: dict[str, Any], c: Context) -> None:
            self.switch(e, True, c) if self.hass.states.get(e).state != "on" else None
            extra = {k: d[k] for k in ("brightness", "color_temp_kelvin") if k in d}
            if extra:
                self.put(e, "on", c, **extra)

        reg("light", "turn_on", light_on)
        reg("light", "turn_off", lambda e, d, c: self.switch(e, False, c))
        reg("fan", "turn_on", lambda e, d, c: self.switch(e, True, c))
        reg("fan", "turn_off", lambda e, d, c: self.switch(e, False, c))

        def fan_pct(e: str, d: dict[str, Any], c: Context) -> None:
            if self.hass.states.get(e).state != "on":
                self.switch(e, True, c)
            self.put(e, "on", c, percentage=d["percentage"])

        reg("fan", "set_percentage", fan_pct)
        reg("fan", "oscillate", lambda e, d, c: self.put(e, self.hass.states.get(e).state, c, oscillating=d["oscillating"]))
        reg("fan", "set_direction", lambda e, d, c: self.put(e, self.hass.states.get(e).state, c, direction=d["direction"]))
        reg("climate", "set_hvac_mode", lambda e, d, c: self.put(e, d["hvac_mode"], c))
        for svc, key in (("set_fan_mode", "fan_mode"), ("set_swing_mode", "swing_mode"),
                         ("set_swing_horizontal_mode", "swing_horizontal_mode"), ("set_preset_mode", "preset_mode")):
            reg("climate", svc, lambda e, d, c, key=key: self.put(e, self.hass.states.get(e).state, c, **{key: d[key]}))
        reg("climate", "set_temperature", lambda e, d, c: self.put(
            e, self.hass.states.get(e).state, c,
            **{k: d[k] for k in ("temperature", "target_temp_low", "target_temp_high") if k in d}))
        for dom in ("number", "input_number"):
            reg(dom, "set_value", lambda e, d, c: self.put(e, str(float(d["value"])), c))
        for dom in ("select", "input_select"):
            reg(dom, "select_option", lambda e, d, c: self.put(e, str(d["option"]), c))
        reg("notify", "mobile_app_example", lambda e, d, c: None)
        reg("persistent_notification", "create", lambda e, d, c: None)
        reg("persistent_notification", "dismiss", lambda e, d, c: None)


def before(hass: HomeAssistant, ids: list[str]) -> dict[str, Any]:
    return {e: (hass.states.get(e).state, dict(hass.states.get(e).attributes)) for e in ids}


def assert_as_before(hass: HomeAssistant, was: dict[str, Any], skip: tuple[str, ...] = ()) -> None:
    for e, (state, attrs) in was.items():
        if e in skip:
            continue
        st = hass.states.get(e)
        assert st.state == state, f"{e}: {st.state} != {state}"
        for k, v in attrs.items():
            assert st.attributes.get(k) == v, f"{e}.{k}: {st.attributes.get(k)} != {v}"


async def start(hass, monkeypatch, options):
    entry, eng = await setup(hass, monkeypatch, dry=False, options=options)
    dev = Devices(hass)
    dev.install()
    eng.data["check_on"] = False  # the read-back checks run on real timers; the end report is checked here
    monkeypatch.setattr(parts_mod, "HEAT_START_S", 0.0)
    return entry, eng, dev


async def runs(eng, dev, n: int = 3, flush: bool = True) -> None:
    for _ in range(n):
        await eng.async_run(periodic=True)
        if flush:
            dev.flush()


async def restart(hass, monkeypatch, entry, eng, dev):
    """Reload the config entry in the middle of the period (like test_engine.test_restart_keeps_saved_state)."""
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    eng2 = entry.runtime_data
    assert eng2 is not eng and eng2.data["on"] is True
    eng2._started = True  # noqa: SLF001

    async def _no_sleep(_s):
        return None

    monkeypatch.setattr(eng2, "sleep", _no_sleep)
    dev.install()  # the platforms register their own services again on reload
    return eng2


async def finish(eng, dev):
    """End the period, let everything come back, and finish the end report."""
    dev.lag = False
    await eng.set_on(False)
    await runs(eng, dev, 4)
    rep = eng.data.get("slut")
    assert isinstance(rep, dict) and rep.get("status") == "venter", rep
    rep["t0"] -= 60
    await runs(eng, dev, 1)
    assert not eng.data["saved"], eng.data["saved"]
    return eng.data["slut"]


async def cells(eng, plan: dict[str, dict[str, str]]) -> None:
    for row, by_level in plan.items():
        for lv, act in by_level.items():
            await eng.set_cell(row, lv, act)


# ------------------------------------------------------------------------------------------------ heat pumps
HEAT = dict(BASE, heat_pumps=[
    {"climate": "climate.hp_living", "supply": "switch.hp_living_supply", "available": "binary_sensor.hp_living_online",
     "flags": ["input_boolean.hp_living_quiet"]},
    {"climate": "climate.hp_office", "supply": "switch.hp_office_supply"},
    {"climate": "climate.hp_workshop", "supply": "switch.hp_workshop_supply"},
], heat_extra_off=["input_boolean.auto_heat_source"])


def heat_world(hass):
    set_world(hass)
    hass.states.async_set("climate.hp_living", "heat", {
        **CLIMATE_LISTS, "temperature": 22, "fan_mode": "auto", "swing_mode": "vertical",
        "swing_horizontal_mode": "left", "preset_mode": "comfort"})
    for e, s in {"switch.hp_living_supply": "on", "binary_sensor.hp_living_online": "on",
                 "input_boolean.hp_living_quiet": "on", "input_boolean.auto_heat_source": "on",
                 # two units had no power before the period: they must stay without power
                 "switch.hp_office_supply": "off", "climate.hp_office": "unavailable",
                 "switch.hp_workshop_supply": "off", "climate.hp_workshop": "unavailable"}.items():
        hass.states.async_set(e, s)


HEAT_IDS = ["climate.hp_living", "switch.hp_living_supply", "binary_sensor.hp_living_online",
            "input_boolean.hp_living_quiet", "input_boolean.auto_heat_source", "switch.hp_office_supply",
            "climate.hp_office", "switch.hp_workshop_supply", "climate.hp_workshop"]


async def test_heat_pumps_every_field_and_supplies_back(hass, monkeypatch):
    heat_world(hass)
    entry, eng, dev = await start(hass, monkeypatch, HEAT)
    dev.boot = {"switch.hp_living_supply": ("climate.hp_living", "binary_sensor.hp_living_online"),
                "switch.hp_office_supply": ("climate.hp_office", None),
                "switch.hp_workshop_supply": ("climate.hp_workshop", None)}
    was = before(hass, HEAT_IDS)
    await cells(eng, {
        "varme:climate.hp_living": {"Let": "sluk", "Fuld": "ror_ikke", "Mellem": "sluk"},
        "varme:climate.hp_office": {"Let": "ror_ikke", "Fuld": "sluk", "Mellem": "sluk"},  # joins on a higher level
        "varme:climate.hp_workshop": {"Let": "ror_ikke", "Fuld": "sluk", "Mellem": "sluk"},
    })
    # Let: the living room unit off, then its supply cut once it has stopped.
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await runs(eng, dev)
    assert hass.states.get("switch.hp_living_supply").state == "off"
    assert hass.states.get("climate.hp_living").state == "unavailable"
    # Høj: the living room unit leaves the level (put back) while the devices are slow: the put-back has not landed
    # when Mellem takes it again – what is saved must still be the state from before the period.
    dev.lag = True
    await eng.set_option("level", "Fuld")
    await runs(eng, dev, 1, flush=False)
    dev.flush()  # the supply is on: the unit starts with its factory settings
    assert hass.states.get("climate.hp_living").attributes["fan_mode"] == "low"
    await runs(eng, dev, 2, flush=False)  # mode, preset, fan, swing and set point are sent (not landed yet)
    assert "ud" not in eng.data["saved"]["varme"]
    await eng.set_option("level", "Mellem")
    await runs(eng, dev, 1, flush=False)
    row = next(r for r in eng.data["saved"]["varme"]["u"] if r["id"] == "climate.hp_living")
    assert row["c"] == "heat" and row["t"] == 22 and row["q"] == "on" and row["fl"] == {"input_boolean.hp_living_quiet": "on"}
    assert row["a"]["fan_mode"] == "auto" and row["a"]["preset_mode"] == "comfort"
    assert row["a"]["swing_mode"] == "vertical" and row["a"]["swing_horizontal_mode"] == "left"
    office = next(r for r in eng.data["saved"]["varme"]["u"] if r["id"] == "climate.hp_office")
    assert office["q"] == "off" and office["c"] == "unavailable"
    dev.lag = False
    dev.flush()
    await runs(eng, dev)
    # A restart in the middle of the period keeps the state from before (it is on disk).
    eng = await restart(hass, monkeypatch, entry, eng, dev)
    assert eng.data[ORIG_KEY]["e"]["climate.hp_living"]["f"]["fan_mode"] == "auto"
    rep = await finish(eng, dev)
    assert_as_before(hass, was)
    # The supplies that were off before were never switched on.
    ons = [c for c in dev.calls if c[1] == "turn_on"]
    assert not any("switch.hp_office_supply" in str(c[2]) or "switch.hp_workshop_supply" in str(c[2]) for c in ons)
    assert rep["status"] == "ok" and not rep["fejl"], rep
    assert ORIG_KEY not in eng.data  # dropped once everything is back and the report is done


async def test_heat_pump_settings_lost_at_power_up_are_reported_field_by_field(hass, monkeypatch):
    """A unit that does not take a field back (here the swing) is listed in the end report, field by field, in plain
    Danish – and «Prøv igen» sends every field from before again."""
    heat_world(hass)
    _, eng, dev = await start(hass, monkeypatch, dict(HEAT, heat_pumps=HEAT["heat_pumps"][:1]))
    dev.boot = {"switch.hp_living_supply": ("climate.hp_living", "binary_sensor.hp_living_online")}
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await runs(eng, dev)
    assert hass.states.get("climate.hp_living").state == "unavailable"
    hass.services.async_remove("climate", "set_swing_mode")

    async def refuse(call):
        raise HomeAssistantError("not now")

    hass.services.async_register("climate", "set_swing_mode", refuse)
    monkeypatch.setattr(parts_mod, "HEAT_WAIT_MAX_S", 0)  # give up at once (normally after hours)
    rep = await finish(eng, dev)
    assert rep["status"] == "fejl"
    texts = {x["entity"]: x["tekst"] for x in rep["fejl"]}
    assert texts["climate.hp_living"] == "lameller op/ned skulle være «vertical», men er «off»"
    assert hass.states.get("climate.hp_living").attributes["fan_mode"] == "auto"  # the rest is back
    dev.install()  # the unit takes it now
    assert await eng.verify.retry() == 1
    dev.flush()
    assert hass.states.get("climate.hp_living").attributes["swing_mode"] == "vertical"


# ------------------------------------------------------------------------------------------------ ventilation
VENT = dict(BASE, vent_mode="select.vent_mode", vent_normal="number.vent_normal", vent_max="number.vent_max",
            vent_min="number.vent_min")


async def test_ventilation_steps_back_after_level_changes_and_restart(hass, monkeypatch):
    set_world(hass, price_fn=lambda s: 9.0)  # expensive all day
    entry, eng, dev = await start(hass, monkeypatch, VENT)
    ids = ["select.vent_mode", "number.vent_normal", "number.vent_max", "number.vent_min"]
    was = before(hass, ids)
    await cells(eng, {"ventilation": {"Let": "trin_ned", "Fuld": "ror_ikke", "Mellem": "laveste"}})
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await runs(eng, dev)
    assert hass.states.get("number.vent_normal").state == "2.0"
    dev.lag = True
    await eng.set_option("level", "Fuld")  # left alone on Høj: put back (late)
    await runs(eng, dev, 1, flush=False)
    assert "ventilation" not in eng.data["saved"]
    await eng.set_option("level", "Mellem")  # lowest step: taken again before the put-back landed
    await runs(eng, dev, 1, flush=False)
    v = eng.data["saved"]["ventilation"]
    assert (v["n"], v["x"], v["mi"]) == (3, 4, 2)
    dev.lag = False
    dev.flush()
    await runs(eng, dev)
    eng = await restart(hass, monkeypatch, entry, eng, dev)
    rep = await finish(eng, dev)
    assert_as_before(hass, was, skip=("number.vent_normal", "number.vent_max", "number.vent_min"))
    for e in ("number.vent_normal", "number.vent_max", "number.vent_min"):
        assert float(hass.states.get(e).state) == float(was[e][0]), e
    assert rep["status"] == "ok", rep


# ------------------------------------------------------------------------------------------------ plugs
PLUGS = dict(BASE, printer_plugs=["switch.printer", "switch.printer_two", "switch.printer_three"],
             printer_status=["sensor.printer_status"])


async def test_plugs_back_and_a_person_wins(hass, monkeypatch):
    set_world(hass)
    for e, s in {"switch.printer": "on", "switch.printer_two": "off", "switch.printer_three": "off",
                 "sensor.printer_status": "idle"}.items():
        hass.states.async_set(e, s)
    entry, eng, dev = await start(hass, monkeypatch, PLUGS)
    was = before(hass, ["switch.printer", "switch.printer_three"])
    await cells(eng, {"stik:switch.printer": {"Let": "sluk", "Fuld": "ror_ikke", "Mellem": "sluk"},
                      "stik:switch.printer_three": {"Let": "ror_ikke", "Fuld": "sluk", "Mellem": "sluk"}})
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await runs(eng, dev)
    assert hass.states.get("switch.printer").state == "off"
    dev.lag = True
    await eng.set_option("level", "Fuld")
    await runs(eng, dev, 1, flush=False)
    await eng.set_option("level", "Mellem")
    await runs(eng, dev, 1, flush=False)
    dev.lag = False
    dev.flush()
    await runs(eng, dev)
    assert hass.states.get("switch.printer").state == "off"  # taken again once it was on
    # A person switches the plug that was off before on during the period: it stays on (as the person set it).
    hass.states.async_set("switch.printer_two", "on", context=Context(user_id="example-user"))
    await hass.async_block_till_done()
    await runs(eng, dev)
    assert hass.states.get("switch.printer_two").state == "on"
    eng = await restart(hass, monkeypatch, entry, eng, dev)
    rep = await finish(eng, dev)
    assert_as_before(hass, was)  # on before -> on; off before (printer_three) -> still off
    assert hass.states.get("switch.printer_two").state == "on"
    assert rep["status"] == "ok", rep


# ------------------------------------------------------------------------------------------------ decoration
DECOR = dict(BASE, decor_controllers=["input_boolean.decor_auto"],
             decor_entities=["light.outdoor_spot", "light.garden_string"])


async def test_decoration_back_also_what_was_off(hass, monkeypatch):
    set_world(hass)
    hass.states.async_set("sun.sun", "below_horizon")
    hass.states.async_set("light.outdoor_spot", "on", {"brightness": 255, "color_mode": "color_temp",
                                                       "color_temp_kelvin": 4000})
    hass.states.async_set("light.garden_string", "off")
    entry, eng, dev = await start(hass, monkeypatch, DECOR)
    was = before(hass, ["input_boolean.decor_auto", "light.outdoor_spot", "light.garden_string"])
    await cells(eng, {"pynt:light.outdoor_spot": {"Let": "sluk", "Fuld": "ror_ikke", "Mellem": "sluk"},
                      "pynt:light.garden_string": {"Let": "ror_ikke", "Fuld": "sluk", "Mellem": "sluk"}})
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await runs(eng, dev)
    assert hass.states.get("light.outdoor_spot").state == "off"
    dev.lag = True
    await eng.set_option("level", "Fuld")
    await runs(eng, dev, 1, flush=False)
    await eng.set_option("level", "Mellem")
    await runs(eng, dev, 1, flush=False)
    assert eng.data["saved"]["pynt"]["ent"]["light.outdoor_spot"] == "on"
    assert eng.data["saved"]["pynt"]["ent"]["light.garden_string"] == "off"
    dev.lag = False
    dev.flush()
    await runs(eng, dev)
    eng = await restart(hass, monkeypatch, entry, eng, dev)
    rep = await finish(eng, dev)
    assert_as_before(hass, was)
    assert rep["status"] == "ok", rep


# ------------------------------------------------------------------------------------------------ screens
SCREEN = dict(BASE, screen_entities=["light.kiosk_screen", "light.hall_screen"])


async def test_screens_back_also_what_was_off(hass, monkeypatch):
    set_world(hass)
    hass.states.async_set("light.kiosk_screen", "on", {"brightness": 255, "color_mode": "color_temp",
                                                       "color_temp_kelvin": 4000})
    hass.states.async_set("light.hall_screen", "off")
    entry, eng, dev = await start(hass, monkeypatch, SCREEN)
    was = before(hass, ["light.kiosk_screen", "light.hall_screen"])
    await cells(eng, {"skaerm:light.kiosk_screen": {"Let": "sluk", "Fuld": "ror_ikke", "Mellem": "sluk"},
                      "skaerm:light.hall_screen": {"Let": "ror_ikke", "Fuld": "sluk", "Mellem": "sluk"}})
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await runs(eng, dev)
    assert hass.states.get("light.kiosk_screen").state == "off"
    dev.lag = True
    await eng.set_option("level", "Fuld")
    await runs(eng, dev, 1, flush=False)
    await eng.set_option("level", "Mellem")
    await runs(eng, dev, 1, flush=False)
    assert eng.data["saved"]["skaerm"]["s"] == {"light.kiosk_screen": "on", "light.hall_screen": "off"}
    dev.lag = False
    dev.flush()
    await runs(eng, dev)
    eng = await restart(hass, monkeypatch, entry, eng, dev)
    rep = await finish(eng, dev)
    assert_as_before(hass, was)
    assert rep["status"] == "ok", rep


# ------------------------------------------------------------------------------------------------ exhaust
EXHAUST = dict(BASE, exhaust_auto="input_boolean.exhaust_auto", exhaust_switch="switch.exhaust_fan",
               exhaust_co2="sensor.garage_co2", exhaust_co2_limit_value=1200)


async def test_exhaust_back_after_pause_release_and_restart(hass, monkeypatch):
    set_world(hass)
    entry, eng, dev = await start(hass, monkeypatch, EXHAUST)
    was = before(hass, ["input_boolean.exhaust_auto", "switch.exhaust_fan"])
    await cells(eng, {"udsugning": {"Let": "sluk", "Fuld": "ror_ikke", "Mellem": "sluk"}})
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await runs(eng, dev)
    assert hass.states.get("switch.exhaust_fan").state == "off"
    dev.lag = True
    await eng.set_option("level", "Fuld")
    await runs(eng, dev, 1, flush=False)
    await eng.set_option("level", "Mellem")
    await runs(eng, dev, 1, flush=False)
    sv = eng.data["saved"]["udsugning"]
    assert sv["ga"] == "on" and sv["gs"] == "on"
    dev.lag = False
    dev.flush()
    await runs(eng, dev)
    eng = await restart(hass, monkeypatch, entry, eng, dev)
    rep = await finish(eng, dev)
    assert_as_before(hass, was)
    assert rep["status"] == "ok", rep


# ------------------------------------------------------------------------------------------------ light helpers
LIGHT = dict(BASE, light_ambient=["input_boolean.ambient_living", "input_boolean.ambient_off"],
             light_automations=["automation.light_motion", "automation.light_night"])


async def test_light_helpers_and_automations_back(hass, monkeypatch):
    set_world(hass)
    for e, s in {"input_boolean.ambient_living": "on", "input_boolean.ambient_off": "off",
                 "automation.light_motion": "on", "automation.light_night": "off"}.items():
        hass.states.async_set(e, s)
    entry, eng, dev = await start(hass, monkeypatch, LIGHT)
    was = before(hass, list(LIGHT["light_ambient"]) + list(LIGHT["light_automations"]))
    await eng.set_option("level", "Let")
    await eng.set_option("light", "Svagt")
    await eng.set_on(True)
    await runs(eng, dev)
    assert hass.states.get("input_boolean.ambient_living").state == "off"
    await eng.set_option("level", "Fuld")  # Slukket: the automations join
    await runs(eng, dev)
    assert hass.states.get("automation.light_motion").state == "off"
    dev.lag = True
    await eng.set_option("light", "Normalt")  # the whole light part is put back (late) ...
    await runs(eng, dev, 1, flush=False)
    assert "lys" not in eng.data["saved"]
    await eng.set_option("level", "Mellem")  # ... and taken again (Svagt) before it landed
    await runs(eng, dev, 1, flush=False)
    assert eng.data["saved"]["lys"]["amb"] == {"input_boolean.ambient_living": "on", "input_boolean.ambient_off": "off"}
    dev.lag = False
    dev.flush()
    await runs(eng, dev)
    eng = await restart(hass, monkeypatch, entry, eng, dev)
    rep = await finish(eng, dev)
    assert_as_before(hass, was)
    assert rep["status"] == "ok", rep


# ------------------------------------------------------------------------------------------------ own devices
CUSTOM = [
    {"id": "loft_fan", "entity": "fan.loft", "value": "off"},
    {"id": "sofa", "entity": "light.sofa", "value": "off"},
    {"id": "dehum", "entity": "select.dehumidifier_mode", "value": "eco"},
    {"id": "floor", "entity": "number.floor_heat", "value": "18"},
    {"id": "guest", "entity": "climate.guest_room", "value": "off"},
    {"id": "night", "entity": "automation.night_routine", "value": "off"},
    {"id": "boost", "entity": "input_boolean.boost", "value": "off"},
    {"id": "heater", "entity": "switch.heater", "value": "off"},
]
CUSTOM_IDS = ["fan.loft", "light.sofa", "select.dehumidifier_mode", "number.floor_heat", "climate.guest_room",
              "automation.night_routine", "input_boolean.boost", "switch.heater"]


def custom_world(hass):
    set_world(hass)
    hass.states.async_set("fan.loft", "on", {"percentage": 40, "oscillating": True, "direction": "forward",
                                             "preset_mode": None})
    hass.states.async_set("light.sofa", "on", {"brightness": 120, "color_mode": "color_temp",
                                               "color_temp_kelvin": 2700})
    hass.states.async_set("select.dehumidifier_mode", "normal", {"options": ["normal", "eco", "dry"]})
    hass.states.async_set("number.floor_heat", "21.0", {"step": 0.5})
    hass.states.async_set("climate.guest_room", "heat", {**CLIMATE_LISTS, "temperature": 21, "fan_mode": "mid",
                                                         "swing_mode": "both", "preset_mode": "eco"})
    hass.states.async_set("automation.night_routine", "on")
    hass.states.async_set("input_boolean.boost", "off")  # off before: stays off
    hass.states.async_set("switch.heater", "off")  # off before; a person switches it on during the period


async def test_own_devices_every_field_back_and_a_person_wins(hass, monkeypatch):
    custom_world(hass)
    entry, eng, dev = await start(hass, monkeypatch, dict(BASE, custom_parts=CUSTOM))
    was = before(hass, CUSTOM_IDS)
    plan = {f"custom_{c['id']}": {"Let": "vaerdi", "Fuld": "ror_ikke", "Mellem": "vaerdi"} for c in CUSTOM}
    plan["custom_dehum"] = {"Let": "ror_ikke", "Fuld": "vaerdi", "Mellem": "vaerdi"}  # joins on Høj
    await cells(eng, plan)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await runs(eng, dev)
    assert hass.states.get("fan.loft").state == "off" and hass.states.get("light.sofa").state == "off"
    assert hass.states.get("number.floor_heat").state == "18.0" and hass.states.get("climate.guest_room").state == "off"
    assert hass.states.get("select.dehumidifier_mode").state == "normal"
    dev.lag = True
    await eng.set_option("level", "Fuld")  # all but the dehumidifier are put back (late); it joins
    await runs(eng, dev, 1, flush=False)
    dev.flush()
    dev.lag = True
    await runs(eng, dev, 1, flush=False)
    await eng.set_option("level", "Mellem")  # taken again before the put-back landed
    await runs(eng, dev, 1, flush=False)
    saved = eng.data["saved"]
    assert saved["custom_loft_fan"]["prev"] == {"s": "on", "percentage": 40, "oscillating": True, "direction": "forward"}
    assert saved["custom_sofa"]["prev"] == {"s": "on", "brightness": 120, "color_mode": "color_temp",
                                            "color_temp_kelvin": 2700}
    assert saved["custom_guest"]["prev"]["s"] == "heat" and saved["custom_guest"]["prev"]["fan_mode"] == "mid"
    assert saved["custom_floor"]["prev"] == {"s": "21.0"}
    dev.lag = False
    dev.flush()
    await runs(eng, dev)
    # A person switches the heater (off before) on during the period: it is left on, also at the end.
    hass.states.async_set("switch.heater", "on", context=Context(user_id="example-user"))
    await hass.async_block_till_done()
    await runs(eng, dev)
    assert hass.states.get("switch.heater").state == "on"
    eng = await restart(hass, monkeypatch, entry, eng, dev)
    rep = await finish(eng, dev)
    assert_as_before(hass, was, skip=("switch.heater",))
    assert hass.states.get("switch.heater").state == "on"
    assert rep["status"] == "ok", rep


# ------------------------------------------------------------------------------------------------ building blocks
def test_capture_and_diff_text(hass):
    hass.states.async_set("climate.x", "heat", {"temperature": 22, "fan_mode": "auto", "swing_mode": "both",
                                                "preset_mode": "eco", "fan_modes": ["auto"], "current_temperature": 20})
    f = capture(hass.states.get("climate.x"))
    assert f == {"s": "heat", "temperature": 22, "fan_mode": "auto", "swing_mode": "both", "preset_mode": "eco"}
    hass.states.async_set("climate.x", "off", {"temperature": 20, "fan_mode": "low", "swing_mode": "both",
                                               "preset_mode": "eco"})
    assert diff_text("climate.x", diff(f, hass.states.get("climate.x"))) == "skulle være «varme», men er slukket"
    hass.states.async_set("climate.x", "heat", {"temperature": 20, "fan_mode": "low", "swing_mode": "both",
                                                "preset_mode": "eco"})
    assert diff_text("climate.x", diff(f, hass.states.get("climate.x"))) == (
        "temperatur skulle være 22 °C, men er 20 °C; blæser skulle være «auto», men er «low»")
    hass.states.async_set("light.x", "on", {"brightness": 128, "color_mode": "hs", "hs_color": (30.0, 50.0)})
    lf = capture(hass.states.get("light.x"))
    assert lf == {"s": "on", "brightness": 128, "color_mode": "hs", "hs_color": [30.0, 50.0]}
    hass.states.async_set("light.x", "off")
    assert diff_text("light.x", diff(lf, hass.states.get("light.x"))) == "skulle være tændt, men er slukket"


async def test_put_back_order_mode_first_set_point_last(hass, monkeypatch):
    _, eng, dev = await start(hass, monkeypatch, BASE)
    hass.states.async_set("climate.y", "off", {**CLIMATE_LISTS, **FACTORY_CLIMATE})
    want = {"s": "cool", "temperature": 24, "fan_mode": "high", "swing_mode": "both", "preset_mode": "eco",
            "swing_horizontal_mode": "right"}
    assert await put_back_fields(eng, "climate.y", want)
    order = [c[1] for c in dev.calls if c[2].get("entity_id") == "climate.y"]
    assert order == ["set_hvac_mode", "set_preset_mode", "set_fan_mode", "set_swing_mode", "set_swing_horizontal_mode",
                     "set_temperature"]
    assert diff(want, hass.states.get("climate.y")) == []
    # Back to "off": the fields first, the mode last.
    dev.calls.clear()
    assert await put_back_fields(eng, "climate.y", {"s": "off", "temperature": 19, "fan_mode": "low"})
    assert [c[1] for c in dev.calls] == ["set_fan_mode", "set_temperature", "set_hvac_mode"]
    # A value the unit does not offer is not asked for; an unavailable unit is tried later.
    dev.calls.clear()
    assert await put_back_fields(eng, "climate.y", {"s": "off", "fan_mode": "turbo"})
    assert dev.calls == []
    hass.states.async_set("climate.y", "unavailable")
    assert not await put_back_fields(eng, "climate.y", {"s": "heat"})


@pytest.mark.parametrize("person", [False, True])
async def test_taken_again_after_it_was_back(hass, monkeypatch, person):
    """Taken again after the put-back landed: the state from before still counts – unless a person changed it after it
    was back (then the person's state counts, and is what is put back at the end)."""
    custom_world(hass)
    _, eng, dev = await start(hass, monkeypatch, dict(BASE, custom_parts=CUSTOM[3:4]))
    await cells(eng, {"custom_floor": {"Let": "vaerdi", "Fuld": "ror_ikke", "Mellem": "vaerdi"}})
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await runs(eng, dev)
    await eng.set_option("level", "Fuld")
    await runs(eng, dev)
    assert hass.states.get("number.floor_heat").state == "21.0"
    if person:
        hass.states.async_set("number.floor_heat", "22.5", context=Context(user_id="example-user"))
    await eng.set_option("level", "Mellem")
    await runs(eng, dev)
    assert eng.data["saved"]["custom_floor"]["prev"] == {"s": "22.5" if person else "21.0"}
    await finish(eng, dev)
    assert hass.states.get("number.floor_heat").state == ("22.5" if person else "21.0")
