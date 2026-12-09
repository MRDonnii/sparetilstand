"""0.1.0b3: ventilation lowest step + safety, light profiles, savings in the parts list, day report, empty house,
pre-heating and machine tips."""

from __future__ import annotations

import time

import pytest

from custom_components.sparetilstand import lightprofiles as LP
from custom_components.sparetilstand.parts import ESC_NORMAL, ESC_SAVE, ESC_STEP, vent_need, vent_targets
from custom_components.sparetilstand.plan import Slot

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

VENT = {**OPTIONS, "vent_save_mode": "lowest", "vent_lowest": 1, "vent_co2": ["sensor.co2_bedroom"],
        "vent_co2_limit": 1000, "vent_hum": ["sensor.bath_humidity"], "vent_hum_limit": 65,
        "vent_boost": ["sensor.vent_boost_left"]}


# ---------------------------------------------------------------------------------------------- ventilation
def test_vent_need_hysteresis():
    t = 10_000.0
    assert vent_need([("x", 800)], [("bad", 50)], None, 1000, 65, 0, "", 0, t) == (ESC_SAVE, "", False)
    esc, why, fresh = vent_need([("x", 800)], [("bad", 71)], None, 1000, 65, 0, "", 0, t)
    assert (esc, fresh) == (ESC_STEP, True) and why == "fugt bad 71 %"
    # 63 % is under the limit but inside the 5 % margin: stays up.
    assert vent_need([], [("bad", 63)], None, 1000, 65, ESC_STEP, why, t - 3600, t)[0] == ESC_STEP
    # Clearly under, but less than 10 minutes since the last high reading: stays up.
    assert vent_need([], [("bad", 55)], None, 1000, 65, ESC_STEP, why, t - 60, t)[0] == ESC_STEP
    assert vent_need([], [("bad", 55)], None, 1000, 65, ESC_STEP, why, t - 700, t)[0] == ESC_SAVE
    # CO2 the same way, and the unit's own boost always wins.
    assert vent_need([("sove", 1050)], [], None, 1000, 65, 0, "", 0, t)[1] == "CO2 sove 1050 ppm"
    assert vent_need([("sove", 950)], [], None, 1000, 65, ESC_STEP, "c", t - 3600, t)[0] == ESC_STEP
    assert vent_need([], [], "boost", 1000, 65, 0, "", 0, t)[0] == ESC_NORMAL


def test_vent_targets_lowest_and_step():
    saved = {"n": 4, "x": 6, "mi": 2, "l": 0, "mini": 2}
    assert vent_targets(saved, ESC_SAVE, True, 1) == {"n": 1, "x": 1, "mi": 1, "l": 0}
    assert vent_targets(saved, ESC_STEP, True, 1) == {"n": 3, "x": 5, "mi": 2, "l": 0}
    assert vent_targets(saved, ESC_NORMAL, True, 1) == {"n": 4, "x": 6, "mi": 2, "l": 0}
    # "One step down" mode: high CO2/humidity -> run normally.
    assert vent_targets(saved, ESC_SAVE, False, 1) == {"n": 3, "x": 5, "mi": 2, "l": 0}
    assert vent_targets(saved, ESC_STEP, False, 1) == {"n": 4, "x": 6, "mi": 2, "l": 0}
    # Manual mode.
    assert vent_targets({"n": 0, "x": 0, "mi": 0, "l": 4, "mini": 1}, ESC_SAVE, True, 1)["l"] == 1


def vent_world(hass, co2="700", hum="50", boost="0"):
    hass.states.async_set("sensor.co2_bedroom", co2)
    hass.states.async_set("sensor.bath_humidity", hum)
    hass.states.async_set("sensor.vent_boost_left", boost)
    hass.states.async_set("number.vent_normal", "4")
    hass.states.async_set("number.vent_max", "6")
    hass.states.async_set("number.vent_min", "2")


def vent_calls(calls):
    return [(c.data["entity_id"], c.data["value"]) for c in calls["number.set_value"]]


async def test_vent_lowest_safe_order_safety_and_exact_restore(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass, price_fn=lambda s: 9.0)
    vent_world(hass)
    _, eng = await setup(hass, monkeypatch, options=VENT, calls=calls)
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    assert "ventilation" in eng.data["saved"]
    # Down: min first, then normal, then max (never min > max).
    assert vent_calls(calls) == [("number.vent_min", 1), ("number.vent_normal", 1), ("number.vent_max", 1)]
    row = next(r for r in eng.parts_list() if r["id"] == "ventilation")
    assert row["status"] == "Trin 1 nu" and row["gor"] == "Laveste trin (1) – går op ved høj CO2/fugt"
    # Humidity in the bathroom: one step down from the original instead.
    for e, v in (("number.vent_min", "1"), ("number.vent_normal", "1"), ("number.vent_max", "1")):
        hass.states.async_set(e, v)
    hass.states.async_set("sensor.bath_humidity", "71")
    n = len(calls["number.set_value"])
    await eng.async_run(periodic=True)
    assert vent_calls(calls)[n:] == [("number.vent_max", 5), ("number.vent_normal", 3), ("number.vent_min", 2)]
    row = next(r for r in eng.parts_list() if r["id"] == "ventilation")
    assert row["status"].startswith("Trin 3 – fugt") and row["status"].endswith("71 %")
    # Still 63 %: no change (hysteresis).
    for e, v in (("number.vent_min", "2"), ("number.vent_normal", "3"), ("number.vent_max", "5")):
        hass.states.async_set(e, v)
    hass.states.async_set("sensor.bath_humidity", "63")
    n = len(calls["number.set_value"])
    await eng.async_run(periodic=True)
    assert vent_calls(calls)[n:] == []
    # The unit's own boost: back to normal values.
    hass.states.async_set("sensor.vent_boost_left", "540")
    await eng.async_run(periodic=True)
    assert ("number.vent_max", 6) in vent_calls(calls)[n:] and ("number.vent_normal", 4) in vent_calls(calls)[n:]
    # Off: everything exactly back (from what is set now).
    for e, v in (("number.vent_min", "2"), ("number.vent_normal", "1"), ("number.vent_max", "1")):
        hass.states.async_set(e, v)
    n = len(calls["number.set_value"])
    await eng.set_on(False)
    await eng.async_run(periodic=True)
    assert vent_calls(calls)[n:] == [("number.vent_max", 6), ("number.vent_normal", 4)]
    assert "ventilation" not in eng.data["saved"]


# ---------------------------------------------------------------------------------------------- light profiles
def test_profile_rules():
    prof = LP.normalise({
        "spisestue": {"lys": ["light.spots"], "pct": 25},
        "bad": {"lys": ["light.bad"], "pct": 10, "altid": True, "mork": False},
        "tom": {"lys": []},
        "bad_value": {"lys": ["switch.x"], "pct": "abc"},
    })
    assert prof["spisestue"]["mork"] is True and prof["spisestue"]["niveauer"] == ["Mellem", "Fuld"]
    assert prof["bad_value"]["lys"] == [] and prof["bad_value"]["pct"] == 25
    assert LP.active_rooms(prof, "Normalt", "Let") == []
    assert LP.active_rooms(prof, "Svagt", "Mellem") == ["bad", "spisestue"]
    assert LP.active_rooms(prof, "Slukket", "Fuld") == ["bad"]
    assert LP.is_dark(prof["spisestue"], "above_horizon", None) is False
    assert LP.is_dark(prof["spisestue"], "below_horizon", None) is True
    assert LP.is_dark({**prof["spisestue"], "lux": "sensor.l", "lux_max": 30}, "above_horizon", 12) is True
    assert LP.is_dark(prof["bad"], "above_horizon", None) is True
    s = LP.suggest("badevaerelse", "Badeværelse", [("light.spots_bad", "Spots"), ("light.loft", "Loft")])
    assert s["altid"] is True and s["pct"] == 10


async def test_room_on_profile_and_dry_run(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("sun.sun", "below_horizon")
    hass.states.async_set("light.dining_spots", "off")
    _, eng = await setup(hass, monkeypatch, dry=True, calls=calls)
    await eng.set_profile("dining", {"lys": ["light.dining_spots"], "pct": 25})
    await eng.set_option("profiles_on", True)
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    # Dry run: the room automations must keep working normally -> no rooms in the gate.
    assert eng.profile_rooms() == []
    assert hass.states.get("binary_sensor.sparetilstand_lysprofil").attributes["rum"] == []
    res = await eng.turn_on_room("dining", test=True)
    assert res["handled"] and res["lys"] == ["light.dining_spots"] and res["procent"] == 25
    assert calls["light.turn_on"] == []
    # Real: on dimly.
    await eng.set_dry_run(False)
    await eng.async_run(periodic=True)
    assert eng.profile_rooms() == ["dining"]
    res = await eng.turn_on_room("dining")
    # b9: straight to the preset (no fade), AL manual control set every time.
    assert calls["light.turn_on"][-1].data == {"entity_id": ["light.dining_spots"], "brightness_pct": 25, "transition": 1}  # 2026-12-08: soft 1 s fade for all lamps (Z2M)
    # A lamp with colour temperature is turned on warm white in the same call.
    hass.states.async_set("light.dining_spots", "off", {"supported_color_modes": ["color_temp", "xy"]})
    await eng.turn_on_room("dining")
    assert calls["light.turn_on"][-1].data == {"entity_id": ["light.dining_spots"], "brightness_pct": 25,
                                                "color_temp_kelvin": 2400, "transition": 1}
    hass.states.async_set("light.dining_spots", "off")
    # Daytime: not dark -> nothing.
    hass.states.async_set("sun.sun", "above_horizon")
    n = len(calls["light.turn_on"])
    res = await eng.turn_on_room("dining")
    assert res["lys"] == [] and len(calls["light.turn_on"]) == n
    # Fuld (light Slukket): only "altid" rooms.
    await eng.set_option("light", "Slukket")
    assert eng.profile_rooms() == []
    await eng.set_profile("dining", {"altid": True})
    assert eng.profile_rooms() == ["dining"]


# ---------------------------------------------------------------------------------------------- savings in the card
async def test_parts_list_has_numbers_and_forecast(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass, price_fn=lambda s: 9.0 if 7 <= s.hour < 21 else 1.0)
    hass.states.async_set("sensor.console_energy", "12.5", {"device_class": "energy", "unit_of_measurement": "kWh",
                                                           "state_class": "total_increasing"})
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("auto", True)
    src = eng.row_sources(fresh=True)
    assert src["switch.console"]["ids"] == ["sensor.console_energy"] and src["switch.console"]["kind"] == "energy"
    assert src["pynt"]["ids"] == ["sensor.outdoor_spot_power"] and src["pynt"]["kind"] == "power"
    eng.baselines = {"switch.console": {f"h{h}": 0.01 for h in range(24)}}
    eng.compute_plan()
    eng.compute_forecast()
    row = next(r for r in eng.parts_list() if r["id"] == "switch.console")
    assert row["forventet_kwh"] > 0 and row["forventet_kr"] == pytest.approx(row["forventet_kwh"] * 9.0, rel=0.01)
    assert row["kilde"] == "sensor.console_energy" and "samme timer" in row["metode"]
    other = next(r for r in eng.parts_list() if r["id"] == "pynt")
    assert other["forventet_kr"] is None and "historik" in other["metode"]
    summ = eng.summary()
    assert summ["fase"] in ("forventet", "sparet") and summ["forventet_kr"] == pytest.approx(row["forventet_kr"], abs=0.02)


async def test_day_report_and_away_full(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    eng.est()["acc"] = {
        "varme0": {"day": "x", "d_kwh": 0, "d_kr": 0, "t_kwh": 0, "t_kr": 0},
    }
    eng.data["saved_today"] = 23.4
    eng._sources = {"varme0": {"part": "varme", "ids": ["s"], "kind": "energy", "heat": True, "how": "auto"},  # noqa: SLF001
                    "lys": {"part": "lys", "ids": [], "kind": "energy", "heat": False, "how": "auto"}}
    eng._sources_t = time.time()  # noqa: SLF001
    from homeassistant.util import dt as dt_util

    day = dt_util.now().date().isoformat()
    eng.est()["acc"]["varme0"] = {"day": day, "d_kwh": 3.0, "d_kr": 11.0, "t_kwh": 3, "t_kr": 11}
    assert eng.report_text().startswith("Sparetilstand sparede ca. 23,40 kr i dag")
    assert "mest på varmepumperne (11,00 kr)" in eng.report_text()
    # Empty house -> Fuld (only when switched on).
    hass.states.async_set("zone.home", "0")
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    assert eng.target_level() == "Let"
    await eng.set_option("away_full", True)
    assert eng.target_level() == "Fuld"
    hass.states.async_set("zone.home", "2")
    assert eng.target_level() == "Let"


async def test_preheat_raises_and_restores(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    opts = {**OPTIONS, "preheat_climates": ["climate.bedroom"], "preheat_degrees": 1.0, "preheat_hours": 2,
            "preheat_max": 22.5}
    hass.states.async_set("climate.bedroom", "heat", {"temperature": 21.0})
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    eng.compute_plan()
    now = time.time()
    from homeassistant.util import dt as dt_util

    from custom_components.sparetilstand.plan import _iso

    tz = dt_util.get_default_time_zone()
    eng.plan = {"perioder": [{"start": _iso(now + 3600, tz), "slut": _iso(now + 7200, tz), "kor": True, "dag": "x",
                              "niveauer": []}], "dyre": []}
    monkeypatch.setattr(eng, "compute_plan", lambda: None)
    eng.data["auto"] = True
    await eng.handle_preheat()
    assert calls["climate.set_temperature"] == []  # switched off by default
    await eng.set_option("preheat_on", True)
    await eng.handle_preheat()
    assert calls["climate.set_temperature"][-1].data == {"entity_id": "climate.bedroom", "temperature": 22.0}
    hass.states.async_set("climate.bedroom", "heat", {"temperature": 22.0})
    assert eng.preheat_original("climate.bedroom", 22.0) == 21.0
    # The period starts: back to 21.
    eng.plan["perioder"][0]["start"] = _iso(now - 10, tz)
    await eng.handle_preheat()
    assert calls["climate.set_temperature"][-1].data == {"entity_id": "climate.bedroom", "temperature": 21.0}
    assert eng.data["preheat"] == {}


async def test_machine_tip(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("machines_on", True)
    await hass.async_block_till_done()
    now = time.time()
    q0 = now - now % 900 + 900
    eng.slots = [Slot(q0 + i * 900, q0 + (i + 1) * 900, 8.0 if i < 20 else 2.0) for i in range(60)]
    monkeypatch.setattr(eng, "planned_periods", lambda: [{"dag": "x"}])
    from homeassistant.util import dt as dt_util

    usual = (dt_util.now().hour + 1) % 24  # the usual start falls in the expensive hours
    eng.machine_info = {"sensor.dishwasher_power": {"dur": 7200, "kwh": 1.0, "usual": usual, "n": 5}}
    eng.data["machines_on"] = False
    assert eng.machine_suggestions() == []  # off by default
    eng.data["machines_on"] = True
    tips = eng.machine_suggestions()
    assert tips and tips[0]["navn"] == "Opvaskeren" and tips[0]["besparelse_kr"] > 1
    assert tips[0]["tekst"].startswith("Start efter kl.")
