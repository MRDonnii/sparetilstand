"""0.1.0b29: today worked out again with today's rules (5-minute statistics), a device that does not answer is never
taken as switched off, one checked list of price intervals (time-weighted hours), parts put back a few seconds apart."""

from __future__ import annotations

from datetime import UTC, datetime

from homeassistant.util import dt as dt_util

from custom_components.sparetilstand import estimate as E
from custom_components.sparetilstand import plan as P
from custom_components.sparetilstand.verify import expectation

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

T0 = 1_800_000_000.0 - (1_800_000_000.0 % 300)


def test_worked_out_weights_partial_steps_and_counts_nothing_without_data():
    measured = {T0: 0.0, T0 + 300: 0.001}  # 0 kWh, then 12 W for 5 min; T0 + 600 missing
    v = E.worked_out(T0 + 150, T0 + 900, lambda t: 0.012, measured, lambda t: 2.0)
    # baseline 12 W for 750 s = 0.0025 kWh; measured: half of the first step (0) + 0.001 + the missing step = baseline
    assert abs(v["b"] - 0.0025) < 1e-6
    assert abs(v["a"] - (0.0 + 0.001 + 0.001)) < 1e-6
    assert abs(v["bk"] - 0.005) < 1e-6
    rows = E.five_minute_kwh({"a": [{"start": T0, "change": 0.002}], "b": [{"start": T0, "change": 0.001},
                                                                           {"start": T0 + 300, "change": 0.5}]}, "energy")
    assert rows == {T0: 0.003}  # a step only when every meter has it
    pw = E.five_minute_kwh({"p": [{"start": T0, "mean": 120.0}]}, "power")
    assert abs(pw[T0] - 0.01) < 1e-9


def test_switch_that_does_not_answer_is_not_off():
    want = expectation("switch", "turn_off", {"entity_id": "switch.a"})["switch.a"]
    assert not want.get("off")
    hp = expectation("climate", "set_hvac_mode", {"entity_id": "climate.x", "hvac_mode": "off"})["climate.x"]
    assert hp.get("off")  # a heat pump whose supply is cut next may stop answering


def test_price_intervals_checked_once():
    s = [P.Slot(T0 + 900, T0 + 1800, 2.0), P.Slot(T0, T0 + 1200, 1.0), P.Slot(T0, T0 + 900, 9.0),
         P.Slot(T0 + 1800, T0 + 1800, 3.0), P.Slot(T0 + 2700, T0 + 3600, float("nan"))]
    c = P.clean_slots(s)
    assert [(x.s - T0, x.e - T0, x.p) for x in c] == [(0, 900, 1.0), (900, 1800, 2.0)]
    h0 = T0 - (T0 % 3600)
    hours = P.to_hours([P.Slot(h0, h0 + 2700, 1.0), P.Slot(h0 + 2700, h0 + 3600, 5.0)])
    assert len(hours) == 1 and abs(hours[0].p - 2.0) < 1e-9  # 45 min at 1 kr + 15 min at 5 kr
    assert P.merge_slots([P.Slot(T0, T0 + 900, 1.0)], [P.Slot(T0, T0 + 900, 7.0)])[0].p == 1.0


async def test_recalc_today_replaces_the_standby_rows_once(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("sensor.washer_energy", "10", {"unit_of_measurement": "kWh", "device_class": "energy",
                                                         "state_class": "total_increasing"})
    hass.states.async_set("switch.washer", "off")
    opts = {**OPTIONS, "energy_sources": {"custom_ws": "sensor.washer_energy"},
            "custom_parts": [{"id": "ws", "entity": "switch.washer", "name": "Vaskemaskine", "value": "off"}]}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    hass.config.components.add("recorder")
    eng.row_sources(fresh=True)
    eng.baselines["custom_ws"] = E.flat_profile(48)
    eng.standby["custom_ws"] = 0.0  # it uses nothing when idle
    day = dt_util.now().date().isoformat()
    now = dt_util.utcnow().timestamp()
    start = max(dt_util.start_of_local_day().timestamp(), now - 3600)
    acc = eng.est()["acc"]
    # Counted earlier today with the old rule (its programmes' average as "usual"): 0.04 kWh / 0.2 kr closed + open.
    eng.est()["hist"]["custom_ws"] = [[start - 40000, start - 30], [start, start + 600]]  # + yesterday's window
    acc["custom_ws"] = {**E.new_acc(), "day": day, "k": "spar", "d_kwh": 0.008, "d_kr": 0.04, "t_kwh": 1.008, "t_kr": 5.04,
                        # 0.1.0b30: yesterday's moved-machine window that ended this morning does not stop it
                        "last_post": {"k": "udskudt", "dk": 0.07, "dkr": 0.5, "kr": 0.0, "end": start, "day": day},
                        "s": {"b": 0.03, "a": 0.0, "bk": 0.16, "ak": 0.0, "r": 10.0, "ts": now, "start": start + 900}}

    async def fake_stats(ids, back, period, types):
        t = start - (start % 300)
        return {"sensor.washer_energy": [{"start": t + i * 300, "change": 0.0} for i in range(int((now - t) // 300) + 1)]}

    monkeypatch.setattr(eng, "_stats", fake_stats)
    total_before = eng.data.get("saved_total") or 0
    eng.count_savings()
    total_before = eng.data["saved_total"]
    done = await eng.recalc_today()
    assert "custom_ws" in done and done["custom_ws"][1] == 0.0
    assert E.today(acc["custom_ws"], day) == (0.0, 0.0)
    assert abs(acc["custom_ws"]["t_kwh"] - 1.0) < 1e-6 and abs(acc["custom_ws"]["t_kr"] - 5.0) < 1e-6
    assert abs((total_before - eng.data["saved_total"]) - 0.2) < 0.02  # only the correction
    assert eng.data["count_rules"] == 30
    again = await eng.recalc_today()
    assert again == {}  # nothing counted twice


async def test_plugs_put_back_a_few_seconds_apart_at_the_end_of_a_period(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr(eng, "sleep", fake_sleep)
    part = eng.parts["stik"]
    await part.restore({"periodic": True, "haste": False}, {"off": ["switch.console", "switch.printer"]})
    on = [c.data["entity_id"] for c in calls["homeassistant.turn_on"]]
    assert on[-2:] == [["switch.console"], ["switch.printer"]] and slept == [3.0]
    await part.restore({"periodic": False}, {"off": ["switch.console", "switch.printer"]})
    assert calls["homeassistant.turn_on"][-1].data["entity_id"] == ["switch.console", "switch.printer"]


_ = (UTC, datetime)
