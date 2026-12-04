"""0.1.0b26: only what is really saved – one list of rows for W, kr, kWh and "dele"; a removed part's open session is
closed (and not counted again the next day); a part that was already off and a machine that only waits save their
standby; parts that run by themselves use the mean; a short history is used; a watt given for a part without a
meter; rows without anything are listed as "mangler måler"; the W saved now comes from the same counting as the kr."""

from __future__ import annotations

from datetime import UTC, datetime

from homeassistant.util import dt as dt_util

from custom_components.sparetilstand import estimate as E

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

H = 3600.0
T0 = 1_800_000_000.0


# ---------------------------------------------------------------------------------------------- plain math
def test_today_counts_an_open_session_only_on_its_own_day():
    acc = E.new_acc()
    for i in range(61):
        E.tick(acc, T0 + i * 60, "d1", True, 0.5, 0, False, 4.0)
    assert E.today(acc, "d1")[0] > 0.45
    assert E.today(acc, "d2") == (0.0, 0.0)  # left open (part removed): not counted again the next day
    assert E.total(acc)[0] > 0.45


def test_close_all_counts_once_and_a_waiting_machine_saved_nothing():
    acc = E.new_acc()
    for i in range(61):
        E.tick(acc, T0 + i * 60, "d1", True, 0.5, 0, False, 4.0, kind=E.KIND_REBOUND)
    assert E.close_all(acc, T0 + H + 60)
    assert not acc.get("s") and not acc.get("p")  # no window: nothing measures it any more
    assert abs(E.today(acc, "d1")[1] - 2.0) < 0.05 and abs(E.total(acc)[1] - 2.0) < 0.05
    assert not E.close_all(acc, T0 + 2 * H)
    moved = E.new_acc()
    for i in range(61):
        E.tick(moved, T0 + i * 60, "d1", True, 0.5, 0, False, 4.0, kind=E.KIND_SHIFTED)
    assert E.close_all(moved, T0 + H + 60) and E.total(moved) == (0.0, 0.0)


def test_standby_mean_profile_and_flat_profile():
    rows = {T0 + i * H: (0.002 if i % 10 else 0.9) for i in range(100)}
    assert E.standby_w(rows, 0.1) == 2.0
    assert E.standby_w({}, 0.1) is None
    tz = UTC
    fridge = {datetime(2026, 11, d, 8, tzinfo=UTC).timestamp(): v for d, v in zip(range(1, 11), [0.0004] * 7 + [0.06] * 3, strict=True)}
    assert E.profile(fridge, tz)["h8"] == 0.0004  # the median hides the cooling
    assert abs(E.profile(fridge, tz, method="mean")["h8"] - 0.01828) < 1e-4
    one = {datetime(2026, 11, 1, 8, tzinfo=UTC).timestamp(): 0.05}
    assert "h8" not in E.profile(one, tz) and E.profile(one, tz, min_samples=1)["h8"] == 0.05
    assert E.flat_profile(40)["h13"] == 0.04 and len(E.flat_profile(40)) == 24


def test_tick_keeps_the_last_step():
    acc = E.new_acc()
    E.tick(acc, T0, "d1", True, 0.5, 100, False, 4.0)
    E.tick(acc, T0 + 60, "d1", True, 0.5, 100, False, 4.0)
    dt, b, a = acc["s"]["st"]
    assert dt == 60 and abs(b - 0.5 / 60) < 1e-6 and abs(a - 0.1 / 60) < 1e-6
    E.tick(acc, T0 + 1000, "d1", True, 0.5, 100, False, 4.0)  # a gap: no step counted, no old step kept
    assert "st" not in acc["s"]


# ---------------------------------------------------------------------------------------------- engine level
def _today() -> str:
    return dt_util.now().date().isoformat()


async def test_removed_part_is_closed_and_dele_add_up(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    now = dt_util.utcnow().timestamp()
    acc = eng.est()["acc"]
    acc["custom_gone"] = {"day": _today(), "d_kwh": 0.0, "d_kr": 0.0, "t_kwh": 0.0, "t_kr": 0.0, "k": "spar",
                          "navn": "TV/Anlæg",
                          "s": {"b": 0.107, "a": 0.0002, "bk": 0.59, "ak": 0.001, "r": 0.15, "ts": now - 60, "start": now - 6000}}
    acc["varme0"] = {"day": _today(), "d_kwh": 0.05, "d_kr": 0.32, "t_kwh": 0.05, "t_kr": 0.32, "k": "spar"}
    eng.count_savings()
    assert "s" not in acc["custom_gone"]
    g = eng.group_totals()
    assert abs(sum(v[1] for v in g.values()) - eng.data["saved_today"]) < 0.02
    assert abs(g["egne"][0] - 0.1068) < 0.001 and abs(g["egne"][1] - 0.59) < 0.01
    attrs = hass.states.get("sensor.sparetilstand_sparet_i_dag")
    assert attrs is not None
    rows = {r["id"]: r for r in eng.savings_rows()}
    assert rows["custom_gone"]["fjernet"] and rows["custom_gone"]["navn"] == "TV/Anlæg"
    # The next day it is not in "i dag" any more, but stays in the total once.
    assert E.today(acc["custom_gone"], "2099-01-01") == (0.0, 0.0)
    total = eng.data["saved_total"]
    eng.count_savings()
    assert eng.data["saved_total"] == total


async def test_heat_pump_that_was_off_only_saves_its_standby(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("sensor.heat_pump_living_power", "500", {"unit_of_measurement": "W", "device_class": "power"})
    _, eng = await setup(hass, monkeypatch, calls=calls)
    tz = dt_util.get_default_time_zone()
    now = dt_util.utcnow().timestamp()
    eng.baselines["varme0"] = E.flat_profile(500)
    src = eng.row_sources(fresh=True)["varme0"]
    eng.data["saved"]["varme"] = {"u": [{"id": "climate.heat_pump_living", "c": "heat", "q": "on", "pw": 480.0}], "w": 0, "wd": 480}
    assert abs(eng.count_base("varme0", src, now, tz) - 0.5) < 1e-6
    eng.data["saved"]["varme"]["u"][0].update(c="off", pw=1.8)
    assert abs(eng.count_base("varme0", src, now, tz) - 0.0018) < 1e-6
    del eng.data["saved"]["varme"]["u"][0]["pw"]  # saved before 0.1.0b26: the low hours of its history
    eng.standby["varme0"] = 2.5
    assert abs(eng.count_base("varme0", src, now, tz) - 0.0025) < 1e-6


async def test_waiting_machine_saves_standby_and_new_meter_uses_what_it_has(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    for e in ("sensor.dishwasher_energy", "sensor.coffee_energy"):
        hass.states.async_set(e, "10", {"unit_of_measurement": "kWh", "device_class": "energy", "state_class": "total_increasing"})
    hass.states.async_set("switch.dishwasher", "on")
    hass.states.async_set("switch.coffee", "on")
    opts = {**OPTIONS, "energy_sources": {"custom_dw": "sensor.dishwasher_energy", "custom_cf": "sensor.coffee_energy"},
            "custom_parts": [{"id": "dw", "entity": "switch.dishwasher", "name": "Opvaskemaskine", "value": "off"},
                             {"id": "cf", "entity": "switch.coffee", "name": "Kaffemaskine", "value": "off"}]}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    tz = dt_util.get_default_time_zone()
    now = dt_util.utcnow().timestamp()
    srcs = eng.row_sources(fresh=True)
    eng.baselines["custom_dw"] = E.flat_profile(300)  # trimmed mean with the programmes
    eng.standby["custom_dw"] = 0.4
    assert eng.count_kind("custom_dw", srcs["custom_dw"]) == E.KIND_PLAIN
    assert abs(eng.count_base("custom_dw", srcs["custom_dw"], now, tz) - 0.0004) < 1e-7
    assert "standby" in eng.method_text("custom_dw", srcs["custom_dw"])
    # A new meter: no hour yet, only its rest use from the little history it has.
    eng.baselines["custom_cf"] = {}
    eng.standby["custom_cf"] = 1.2
    assert abs(eng.count_base("custom_cf", srcs["custom_cf"], now, tz) - 0.0012) < 1e-7


async def test_watt_given_and_missing_meter(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.compressor", "on")
    hass.states.async_set("input_boolean.pump_save", "on")
    opts = {**OPTIONS, "custom_parts": [
        {"id": "cp", "entity": "switch.compressor", "name": "Kompressor", "value": "off", "watt": 750},
        {"id": "pm", "entity": "input_boolean.pump_save", "name": "Pumpe", "value": "off"}]}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    srcs = eng.row_sources(fresh=True)
    assert srcs["custom_cp"]["fixed_w"] == 750 and not srcs["custom_cp"]["ids"]
    assert "750 W" in eng.method_text("custom_cp", srcs["custom_cp"])
    assert "Mangler måler" in eng.method_text("custom_pm", srcs["custom_pm"])
    eng.data["on"] = True
    eng.data["dry_run"] = False
    monkeypatch.setattr(eng, "active_rows", lambda plist=None: {"custom_cp", "custom_pm"})
    for _ in range(3):
        eng.count_savings()
    s = eng.summary()
    assert "Kompressor" not in s["ikke_maalt"] and "Pumpe" in s["ikke_maalt"]
    rows = {r["id"]: r for r in eng.savings_rows()}
    assert rows["custom_pm"]["mangler_maaler"] and not rows["custom_cp"]["mangler_maaler"]
    assert eng.est()["acc"]["custom_cp"].get("s")  # counted against the 750 W


async def test_watts_now_follow_the_counting_and_heat_option(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    hass.states.async_set("sensor.heat_pump_living_power", "100", {"unit_of_measurement": "W", "device_class": "power"})
    eng.row_sources(fresh=True)
    eng.baselines["varme0"] = E.flat_profile(500)
    acc = eng.est()["acc"].setdefault("varme0", E.new_acc())
    day = _today()
    t = dt_util.utcnow().timestamp() - 1200
    for i in range(21):  # 500 W usual, 100 W measured
        E.tick(acc, t + i * 60, day, True, 0.5, 100, False, 2.0)
        eng._note_step("varme0", acc, t + i * 60)  # noqa: SLF001
    w = eng.row_watts()["varme0"]
    assert abs(w["plejer_w"] - 500) < 1 and abs(w["nu_w"] - 100) < 1 and abs(w["sparet_w"] - 400) < 1
    assert eng.saved_watts() == (400.0, 0.0)
    price = eng.price_now()
    assert abs(eng.kr_per_hour() - 0.4 * price) < 0.01  # heat pumps count in full by default
    eng.options = {**eng.options, "heat_replaced": True}
    eng._sources_t = 0  # noqa: SLF001
    cop, dh = eng.heat_costs()
    assert eng.saved_watts()[1] == 400.0
    assert abs(eng.kr_per_hour() - 0.4 * max(price - cop * dh, 0)) < 0.01


# ---------------------------------------------------------------------------------------------- 0.1.0b27
async def test_usual_watts_follow_the_rules_at_once(hass, calls, monkeypatch):  # noqa: F811
    """Right after a restart the W shown are the rules' usual use now, not an average of the session so far."""
    set_world(hass)
    hass.states.async_set("sensor.washer_energy", "10", {"unit_of_measurement": "kWh", "device_class": "energy",
                                                         "state_class": "total_increasing"})
    hass.states.async_set("sensor.washer_power", "0", {"unit_of_measurement": "W", "device_class": "power"})
    hass.states.async_set("switch.washer", "off")
    hass.states.async_set("sensor.heat_pump_living_power", "0", {"unit_of_measurement": "W", "device_class": "power"})
    opts = {**OPTIONS, "energy_sources": {"custom_ws": "sensor.washer_energy"},
            "custom_parts": [{"id": "ws", "entity": "switch.washer", "name": "Vaskemaskine", "value": "off"}]}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    eng.row_sources(fresh=True)
    eng.baselines["custom_ws"] = E.flat_profile(48)  # trimmed mean with the programmes
    eng.standby["custom_ws"] = 0.3
    eng.baselines["varme0"] = E.flat_profile(45)
    eng.standby["varme0"] = 1.8
    eng.data["saved"]["varme"] = {"u": [{"id": "climate.heat_pump_living", "c": "off", "q": "on"}], "w": 0, "wd": 0}
    now = dt_util.utcnow().timestamp()
    day = _today()
    acc = eng.est()["acc"]
    # Sessions from before the update, counted against the old (too high) usual use.
    for row in ("custom_ws", "varme0"):
        acc[row] = {**E.new_acc(), "day": day, "k": "udskudt" if row == "custom_ws" else "spar",
                    "s": {"b": 0.07, "a": 0.0, "bk": 0.4, "ak": 0.0, "r": 10.0, "ts": now - 30, "start": now - 5000}}
    w = eng.row_watts()
    assert w["custom_ws"]["plejer_w"] == 0.3 and w["custom_ws"]["nu_w"] == 0.0
    assert w["varme0"]["plejer_w"] == 1.8 and w["varme0"]["sparet_w"] == 1.8


async def test_new_meter_without_history_uses_what_it_drew(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("sensor.coffee_energy", "35", {"unit_of_measurement": "kWh", "device_class": "energy",
                                                         "state_class": "total_increasing"})
    hass.states.async_set("switch.coffee", "on")
    opts = {**OPTIONS, "energy_sources": {"custom_cf": "sensor.coffee_energy"},
            "custom_parts": [{"id": "cf", "entity": "switch.coffee", "name": "Kaffemaskine", "value": "off"}]}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    tz = dt_util.get_default_time_zone()
    now = dt_util.utcnow().timestamp()
    srcs = eng.row_sources(fresh=True)
    assert eng.count_base("custom_cf", srcs["custom_cf"], now, tz) == 0.0  # listed and counted, never left out
    eng.data["saved"]["custom_cf"] = {"cfg": {}, "prev": {"s": "on"}, "pw": 2.5}
    assert abs(eng.count_base("custom_cf", srcs["custom_cf"], now, tz) - 0.0025) < 1e-9


async def test_meters_missing_while_starting_are_looked_up_again_soon(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    opts = {**OPTIONS, "energy_sources": {"custom_cf": "sensor.coffee_energy"},
            "custom_parts": [{"id": "cf", "entity": "switch.coffee", "name": "Kaffemaskine", "value": "off"}]}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    eng.row_sources(fresh=True)  # switch.coffee does not exist yet
    assert eng._sources_t < __import__("time").time() - 200  # noqa: SLF001 - looked up again within 30 s
    hass.states.async_set("switch.coffee", "on")
    eng.row_sources(fresh=True)
    assert eng._sources_t > __import__("time").time() - 5  # noqa: SLF001


async def test_measured_watts_come_from_the_power_sensor_now(hass, calls, monkeypatch):  # noqa: F811
    """0.1.0b28: an energy total that has not moved for a while does not make "nu" 0 when a power sensor shows use."""
    set_world(hass)
    hass.states.async_set("sensor.heat_pump_living_power", "30", {"unit_of_measurement": "W", "device_class": "power"})
    _, eng = await setup(hass, monkeypatch, calls=calls)
    eng.row_sources(fresh=True)
    eng.baselines["varme0"] = E.flat_profile(85)
    acc = eng.est()["acc"].setdefault("varme0", E.new_acc())
    t = dt_util.utcnow().timestamp() - 1200
    for i in range(21):  # the counting saw 0 W (a meter that did not move)
        E.tick(acc, t + i * 60, _today(), True, 0.085, 0, False, 2.0)
        eng._note_step("varme0", acc, t + i * 60)  # noqa: SLF001
    w = eng.row_watts()["varme0"]
    assert w["nu_w"] == 30.0 and w["sparet_w"] == 55.0
