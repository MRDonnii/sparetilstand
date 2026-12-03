"""0.1.0b21: rows whose meter is calculated by Powercalc and still has no history – the baseline and today's saving
worked out backwards from the lamps'/screen's state history (fixed and linear mode, groups, partial statistics)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sparetilstand import backfill as BF
from custom_components.sparetilstand import estimate as E
from custom_components.sparetilstand.const import DOMAIN

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

H = 3600.0
T0 = 1_800_000_000.0 - 1_800_000_000.0 % H  # a whole hour


# ---------------------------------------------------------------------------------------------- the watts rules
def test_fixed_mode_screen_on_off():
    m = BF.leaf_model({"entity_id": "light.screen", "mode": "fixed", "fixed": {"power": 4.0}, "standby_power": 0.0})
    assert m and m["mode"] == "fixed"
    assert BF.power_w(m, "on", {}) == 4.0 and BF.power_w(m, "off", {}) == 0.0
    changes = [(T0 - 100, "on", {}), (T0 + 2.5 * H, "off", {}), (T0 + 4 * H, "on", {})]
    hours = BF.calc_hourly(m, changes, T0, T0 + 5 * H)
    assert hours == {T0: 0.004, T0 + H: 0.004, T0 + 2 * H: 0.002, T0 + 3 * H: 0.0, T0 + 4 * H: 0.004}
    assert BF.calc_between(m, changes, T0 + 0.5 * H, T0 + 3 * H) == pytest.approx(0.008)
    assert BF.calc_between(m, changes[1:], T0, T0 + 3 * H) is None  # the history does not reach back


def test_linear_mode_with_brightness_and_standby():
    m = BF.leaf_model({"entity_id": "light.lamp", "mode": "linear", "standby_power": 0.3,
                       "linear": {"min_power": 0.5, "max_power": 9.0}})
    assert BF.power_w(m, "on", {"brightness": 255}) == pytest.approx(9.0)
    assert BF.power_w(m, "on", {"brightness": 128}) == pytest.approx(0.5 + 8.5 * 128 / 255)
    assert BF.power_w(m, "off", {}) == pytest.approx(0.3)
    assert BF.power_w(m, "unavailable", {}) == pytest.approx(0.3)
    # Calibrate list, multiply factor and standby when on.
    m2 = BF.leaf_model({"entity_id": "light.strip", "mode": "linear", "multiply_factor": 2, "standby_power_on": 0.4,
                        "linear": {"calibrate": ["1 -> 1", "100 -> 3", "255 -> 10"]}})
    assert BF.power_w(m2, "on", {"brightness": 100}) == pytest.approx(3 * 2 + 0.4)
    assert BF.power_w(m2, "on", {"brightness": 177.5}) == pytest.approx(6.5 * 2 + 0.4, rel=0.01)
    # Brightness changes inside an hour are followed.
    ch = [(T0, "on", {"brightness": 255}), (T0 + 1800, "on", {"brightness": 0}), (T0 + 2700, "off", {})]
    kwh = BF.calc_between(m, ch, T0, T0 + H)
    assert kwh == pytest.approx((9.0 * 1800 + 0.5 * 900 + 0.3 * 900) / H / 1000)


def test_unknown_modes_are_left_alone():
    assert BF.leaf_model({"entity_id": "light.hue", "manufacturer": "signify", "model": "LCT001"}) is None
    assert BF.leaf_model({"entity_id": "light.x", "mode": "lut"}) is None
    assert BF.leaf_model({"entity_id": "light.x", "mode": "fixed", "fixed": {"power": "{{ 3 * 2 }}"}}) is None
    assert BF.leaf_model({"entity_id": "light.x", "mode": "linear", "linear": {"min_power": 1}}) is None
    assert BF.leaf_model({"entity_id": "switch.x", "mode": "linear", "linear": {"max_power": 5}}) is None


def test_meter_readings_and_reset():
    read = BF.readings([(T0, "5.0", {"unit_of_measurement": "kWh"}), (T0 + 600, "5.2", {}), (T0 + 1200, "0.1", {}),
                        (T0 + 1800, "unknown", {}), (T0 + 2400, "0.3", {})], True)
    assert BF.meter_between(read, True, T0, T0 + H) == pytest.approx(0.2 + 0.1 + 0.2)
    assert BF.meter_between(read, True, T0 - 10, T0 + H) is None
    wread = BF.readings([(T0, "1000", {"unit_of_measurement": "W"}), (T0 + 1800, "0.5", {"unit_of_measurement": "kW"})],
                        False)
    assert BF.meter_between(wread, False, T0, T0 + H) == pytest.approx(0.5 + 0.25)


def test_combine_group_with_an_old_member_and_new_lamps():
    """A group: one member with long statistics (kept), one new lamp (worked out); the group's own statistics win
    from their first full hour."""
    hours = [T0 + i * H for i in range(6)]
    old = {"real": {h: 0.01 for h in hours}, "first": hours[0], "old": True, "model": None}
    new = {"real": {hours[5]: 0.5}, "first": hours[5], "old": False, "model": {"x": 1},
           "calc": {h: 0.002 for h in hours}}
    meter = {"real": {hours[4]: 0.0, hours[5]: 0.03}, "first": hours[4], "old": False, "leaves": [old, new]}
    rows, n = BF.combine_hours([meter], hours)
    assert rows[hours[0]] == pytest.approx(0.012) and rows[hours[4]] == pytest.approx(0.012)  # first hour: parts
    assert rows[hours[5]] == pytest.approx(0.03) and n == 5  # the group's own full hour
    # A member without a rule and without statistics for an hour: that hour is not guessed.
    old2 = {**old, "real": {h: 0.01 for h in hours[2:]}, "first": hours[2], "old": False}
    rows, _ = BF.combine_hours([{**meter, "leaves": [old2, new]}], hours)
    assert hours[0] not in rows and rows[hours[3]] == pytest.approx(0.012)
    # Hours when Sparetilstand saved are left out.
    rows, _ = BF.combine_hours([meter], hours, [[hours[1], hours[3]]])
    assert hours[1] not in rows and hours[2] not in rows and hours[3] in rows


def test_measured_before_and_after_the_meters_first_reading():
    m = BF.leaf_model({"entity_id": "light.lamp", "mode": "fixed", "fixed": {"power": 10.0}})
    leaf = {"model": m, "changes": [(T0 - H, "on", {})], "read": [], "energy": True}
    meter = {"read": [(T0 + 2 * H, 0.0), (T0 + 3 * H, 0.004)], "energy": True, "leaves": [leaf]}
    kwh, calc = BF.measured_between([meter], T0, T0 + 3 * H)
    assert calc and kwh == pytest.approx(0.02 + 0.004)
    assert BF.measured_between([meter], T0 + 2 * H, T0 + 3 * H) == (pytest.approx(0.004), False)


def test_gap_values_by_price_slot_and_uncovered():
    class S:
        def __init__(self, s, e, p):
            self.s, self.e, self.p = s, e, p

    tz = dt_util.UTC
    prof = {f"h{h}": 0.1 for h in range(24)}
    m = BF.leaf_model({"entity_id": "light.lamp", "mode": "fixed", "fixed": {"power": 40.0}})
    meters = [{"read": [], "energy": True,
               "leaves": [{"model": m, "changes": [(T0, "on", {}), (T0 + H, "off", {})], "read": []}]}]
    slots = [S(T0, T0 + H, 4.0), S(T0 + H, T0 + 2 * H, 2.0)]
    v = BF.gap_values(meters, prof, slots, T0, T0 + 2 * H, tz, lambda p: p, 9.0)
    assert v["b"] == pytest.approx(0.2) and v["a"] == pytest.approx(0.04) and v["calc"]
    assert v["bk"] == pytest.approx(0.1 * 4 + 0.1 * 2) and v["ak"] == pytest.approx(0.04 * 4)
    assert BF.uncovered(0, 10, [[2, 4], [6, 7]]) == [(0, 2), (4, 6), (7, 10)]
    acc = E.new_acc()
    E.prepend_session(acc, "d", T0, T0 + 2 * H, v, 1.0, T0 + 2 * H)
    assert acc["s"]["start"] == T0 and E.today(acc, "d")[0] == pytest.approx(0.16)
    E.undo_backfill(acc["s"])
    assert E.today(acc, "d") == (0.0, 0.0)


# ---------------------------------------------------------------------------------------------- engine
def _pc_entry(hass, title, data):
    e = MockConfigEntry(domain="powercalc", title=title, data=data)
    e.add_to_hass(hass)
    return e


def _pc_sensor(hass, entry, object_id, state, unit="kWh"):
    er.async_get(hass).async_get_or_create("sensor", "powercalc", f"uid-{object_id}", suggested_object_id=object_id,
                                           config_entry=entry)
    hass.states.async_set(f"sensor.{object_id}", state, {"unit_of_measurement": unit, "device_class": "energy",
                                                         "state_class": "total_increasing"})


def _history(timelines):
    async def fake(_hass, ids, start, end):
        out = {}
        for eid in ids:
            ch = sorted(timelines.get(eid, []), key=lambda x: x[0])
            before = [c for c in ch if c[0] <= start]
            rows = [(start, before[-1][1], before[-1][2])] if before else []
            rows += [c for c in ch if start < c[0] <= end]
            out[eid] = rows
        return out

    return fake


async def _world(hass, monkeypatch, freezer, calls):  # noqa: F811
    tz = dt_util.get_default_time_zone()
    now = datetime(2026, 6, 10, 15, 0, tzinfo=tz)
    freezer.move_to(now)
    set_world(hass)
    day0 = now.replace(hour=0).timestamp()
    at = lambda d, h: (now.replace(hour=0) - timedelta(days=d) + timedelta(hours=h)).timestamp()  # noqa: E731
    # Lights: a Powercalc group of a new dimmable lamp (linear 0.5–60.5 W) and an old lamp from a library profile
    # (no rule here, but 14 days of its own statistics, 0.01 kWh an hour).
    lamp = _pc_entry(hass, "Spisebord", {"sensor_type": "virtual_power", "entity_id": "light.dining", "mode": "linear",
                                         "linear": {"min_power": 0.5, "max_power": 60.5}, "standby_power": 0.0,
                                         "_energy_entity": "sensor.dining_energy"})
    hall = _pc_entry(hass, "Gang", {"sensor_type": "virtual_power", "entity_id": "light.hall",
                                    "manufacturer": "signify", "model": "LWB010"})
    group = _pc_entry(hass, "Lys i alt", {"sensor_type": "group", "group_type": "custom",
                                          "group_member_sensors": [lamp.entry_id, hall.entry_id]})
    _pc_sensor(hass, lamp, "dining_energy", "unknown")
    _pc_sensor(hass, hall, "hall_energy", "100.15")
    _pc_sensor(hass, group, "lights_total_energy", "0.005")
    screen = _pc_entry(hass, "Skærm", {"sensor_type": "virtual_power", "entity_id": "light.kitchen_screen",
                                       "mode": "fixed", "fixed": {"power": 4.0}, "standby_power": 0.0})
    _pc_sensor(hass, screen, "kitchen_screen_energy", "unknown")
    hass.states.async_set("light.dining", "off")
    hass.states.async_set("light.kitchen_screen", "off")
    tl: dict[str, list] = {"light.dining": [], "light.kitchen_screen": [], "sensor.hall_energy": []}
    for d in range(1, 16):
        tl["light.dining"] += [(at(d, 7), "on", {"brightness": 128}), (at(d, 9), "off", {}),
                               (at(d, 17), "on", {"brightness": 255}), (at(d, 21), "off", {})]
        tl["light.kitchen_screen"] += [(at(d, 6), "on", {}), (at(d, 22), "off", {})]
    tl["light.dining"] += [(at(0, 7), "on", {"brightness": 51}), (at(0, 8), "off", {})]
    tl["light.kitchen_screen"] += [(at(0, 6), "on", {}), (at(0, 10), "off", {})]
    tl["sensor.hall_energy"] = [(at(1, k), f"{100 + 0.01 * (k - 24):.2f}", {"unit_of_measurement": "kWh"})
                                for k in range(24, 24 + 24 + 15)]
    tl["sensor.lights_total_energy"] = [(at(0, 14), "0.0", {}), (at(0, 14.5), "0.005", {})]
    monkeypatch.setattr(BF, "read_history", _history(tl))
    opts = {**OPTIONS, "light_energy": "sensor.lights_total_energy", "screen_entities": ["light.kitchen_screen"],
            "energy_sources": {"skaerm": "sensor.kitchen_screen_energy"}}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    w_end = now.timestamp()

    async def fake_stats(ids, back, period, types):
        out = {}
        if "sensor.hall_energy" in ids:
            out["sensor.hall_energy"] = [{"start": w_end - k * H, "change": 0.01} for k in range(1, 15 * 24)]
        if "sensor.lights_total_energy" in ids:
            out["sensor.lights_total_energy"] = [{"start": w_end - H, "change": 0.005}]
        return out

    monkeypatch.setattr(eng, "_stats", fake_stats)
    hass.config.components.add("recorder")
    d = eng.data
    d.update(on=True, dry_run=False, light="Svagt", source="manuel")
    d["saved"]["lys"] = {"_t": at(0, 7)}
    d["saved"]["skaerm"] = {"_t": at(0, 10)}
    return eng, now, day0, at


async def test_engine_backcalc_baseline_and_todays_saving(hass, calls, monkeypatch, freezer):  # noqa: F811
    eng, now, _day0, at = await _world(hass, monkeypatch, freezer, calls)
    srcs = eng.row_sources(fresh=True)
    assert srcs["lys"]["ids"] == ["sensor.lights_total_energy"] and srcs["skaerm"]["ids"] == ["sensor.kitchen_screen_energy"]
    assert {"lys", "skaerm"} <= eng.active_rows()
    await eng.async_refresh_baselines(force=True)
    lamp_128 = (0.5 + 60 * 128 / 255) / 1000
    assert eng.baselines["lys"]["h7"] == pytest.approx(lamp_128 + 0.01, abs=1e-5)
    assert eng.baselines["lys"]["h18"] == pytest.approx(0.0605 + 0.01, abs=1e-5)
    assert eng.baselines["lys"]["h3"] == pytest.approx(0.01, abs=1e-5)
    assert eng.baselines["skaerm"]["h12"] == pytest.approx(0.004) and eng.baselines["skaerm"]["h23"] == 0.0
    assert eng.base_info["lys"] >= 13
    # Today's saving since the part was switched: lights from 07:00, screen from 10:00 (it is 15:00).
    s = eng.est()["acc"]["lys"]["s"]
    assert s["start"] == at(0, 7)
    base = 2 * (lamp_128 + 0.01) + 6 * 0.01
    used = 0.0125 + 0.07 + 0.005  # the lamp at 20 % for an hour, the old lamp's meter, then the group's own meter
    assert s["b"] == pytest.approx(base, abs=1e-4) and s["a"] == pytest.approx(used, abs=1e-4)
    sc = eng.est()["acc"]["skaerm"]["s"]
    assert sc["start"] == at(0, 10) and sc["b"] == pytest.approx(0.02) and sc["a"] == pytest.approx(0.0)
    eng.count_savings()
    price = 2.0
    assert eng.data["saved_today"] == pytest.approx((base - used + 0.02) * price, abs=0.002)
    rows = {r["id"]: r for r in eng.parts_list()}
    assert rows["lys"]["beregnet"] is True and rows["lys"]["beregnet_ud_fra"] == "beregnet ud fra lampernes historik"
    assert "(beregnet ud fra lampernes historik)" in rows["lys"]["metode"]
    assert rows["skaerm"]["beregnet_ud_fra"] == "beregnet ud fra skærmens historik"
    assert rows["lys"]["sparet_kr"] == pytest.approx((base - used) * price, abs=0.01)
    # Again (hourly refresh) and forced by the service: nothing is counted twice.
    await eng.async_refresh_baselines(force=True)
    await hass.services.async_call(DOMAIN, BF.SERVICE, {}, blocking=True)
    await hass.async_block_till_done()
    eng.count_savings()
    assert eng.est()["acc"]["lys"]["s"]["b"] == pytest.approx(base, abs=1e-4)
    assert eng.data["saved_today"] == pytest.approx((base - used + 0.02) * price, abs=0.002)
    # From here the session goes on as usual with the meter.
    freezer.move_to(now + timedelta(minutes=1))
    hass.states.async_set("sensor.lights_total_energy", "0.0052", {"unit_of_measurement": "kWh",
                                                                    "device_class": "energy",
                                                                    "state_class": "total_increasing"})
    eng.count_savings()
    s = eng.est()["acc"]["lys"]["s"]
    assert s["a"] == pytest.approx(used + 0.0002, abs=1e-4)


async def test_engine_backcalc_around_a_session_already_counted(hass, calls, monkeypatch, freezer):  # noqa: F811
    """A session counted earlier today (12–13): before it a finished part, after it the open session."""
    eng, _now, _day0, at = await _world(hass, monkeypatch, freezer, calls)
    eng.est()["hist"]["skaerm"] = [[at(0, 12), at(0, 13)]]
    await eng.async_refresh_baselines(force=True)
    acc = eng.est()["acc"]["skaerm"]
    assert acc["s"]["start"] == at(0, 13) and acc["s"]["b"] == pytest.approx(0.008)
    assert acc["d_kwh"] == pytest.approx(0.008) and [at(0, 10), at(0, 12)] in eng.est()["hist"]["skaerm"]
    assert E.today(acc, acc["day"])[0] == pytest.approx(0.016)
    await hass.services.async_call(DOMAIN, BF.SERVICE, {}, blocking=True)
    await hass.async_block_till_done()
    assert E.today(acc, acc["day"])[0] == pytest.approx(0.016)
    assert eng.est()["hist"]["skaerm"].count([at(0, 10), at(0, 12)]) == 1


async def test_engine_real_history_wins_and_dry_run_counts_nothing(hass, calls, monkeypatch, freezer):  # noqa: F811
    eng, _now, _day0, _at = await _world(hass, monkeypatch, freezer, calls)
    eng.data["dry_run"] = True
    await eng.async_refresh_baselines(force=True)
    assert eng.baselines["lys"]  # the usual use is still worked out
    assert not eng.est()["acc"].get("lys", {}).get("s") and eng.data.get("saved_today", 0) == 0
    # A meter with 14 days of its own statistics is not worked out from history.
    eng.data["dry_run"] = False
    eng.data["on"] = False
    w_end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0).timestamp()

    async def full_stats(ids, back, period, types):
        return {i: [{"start": w_end - k * H, "change": 0.02} for k in range(1, 15 * 24)] for i in ids}

    asked = []

    async def no_history(_hass, ids, start, end):
        asked.append(set(ids))
        return {}

    eng.backfill.cache.clear()
    monkeypatch.setattr(eng, "_stats", full_stats)
    monkeypatch.setattr(BF, "read_history", no_history)
    await eng.async_refresh_baselines(force=True)
    assert eng.baselines["lys"]["h7"] == pytest.approx(0.02)
    assert "lys" not in eng.backfill.rows and not asked
    assert "historik)" not in eng.method_text("lys", eng.row_sources()["lys"])
