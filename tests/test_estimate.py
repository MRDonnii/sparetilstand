"""Savings per part: baseline (median of the same hours), expected saving with quarter/hour prices, measured
saving, missing history, learning and restore of the accumulated totals."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.sparetilstand import estimate as E
from custom_components.sparetilstand.plan import Slot, to_hours

TZ = ZoneInfo("Europe/Copenhagen")
DAY0 = datetime(2026, 11, 18, 0, 0, tzinfo=TZ)


def hour_rows(days: int, fn) -> list[dict]:
    out = []
    for d in range(days):
        for h in range(24):
            t = DAY0 + timedelta(days=d, hours=h)
            out.append({"start": t.timestamp(), "change": fn(d, h)})
    return out


def test_median_ignores_an_odd_day():
    # 14 days of 0.10 kWh at 18-19, one party day with 3 kWh: the median stays 0.10.
    rows = hour_rows(14, lambda d, h: 3.0 if (d == 5 and h == 18) else 0.10)
    base = E.hourly_rows({"sensor.a": rows}, {"sensor.a": "energy"})
    prof = E.profile(base, TZ)
    assert prof["h18"] == pytest.approx(0.10)
    # A mean would have been pulled up.
    assert sum(r["change"] for r in rows if datetime.fromtimestamp(r["start"], TZ).hour == 18) / 14 > 0.3


def test_power_mean_and_sum_of_meters_and_exclusions():
    p = [{"start": r["start"], "mean": 500.0} for r in hour_rows(5, lambda d, h: 0)]
    e = hour_rows(5, lambda d, h: 0.2)
    base = E.hourly_rows({"sensor.p": p, "sensor.e": e}, {"sensor.p": "power", "sensor.e": "energy"})
    assert all(v == pytest.approx(0.7) for v in base.values())  # 500 W for an hour = 0.5 kWh, + 0.2 kWh
    # Hours when Sparetilstand had the part off are left out of the baseline.
    off = [[(DAY0 + timedelta(hours=7)).timestamp(), (DAY0 + timedelta(hours=9)).timestamp()]]
    base2 = E.hourly_rows({"sensor.e": e}, {"sensor.e": "energy"}, off)
    assert (DAY0 + timedelta(hours=7)).timestamp() not in base2
    assert (DAY0 + timedelta(hours=8)).timestamp() not in base2
    assert (DAY0 + timedelta(hours=9)).timestamp() in base2


def test_same_weekday_and_too_few_samples():
    rows = hour_rows(14, lambda d, h: 1.0 if (DAY0 + timedelta(days=d)).weekday() == 2 else 0.2)
    prof = E.profile(E.hourly_rows({"s": rows}, {"s": "energy"}), TZ, same_weekday=True)
    wed = (DAY0 + timedelta(days=7 * 3, hours=10)).timestamp()  # a Wednesday 10:00
    thu = (DAY0 + timedelta(days=7 * 3 + 1, hours=10)).timestamp()
    assert E.kwh_per_hour(prof, wed, TZ) == pytest.approx(1.0)
    assert E.kwh_per_hour(prof, thu, TZ) == pytest.approx(0.2)
    # Only two days of history: no hour has 3 samples -> no baseline yet.
    assert E.profile(E.hourly_rows({"s": hour_rows(2, lambda d, h: 1)}, {"s": "energy"}), TZ) == {}


def test_missing_history_gives_none():
    assert E.expected({}, [], 0, 3600, TZ, lambda t: 1, lambda p: p) is None
    assert E.kwh_per_hour(None, 0, TZ) is None


def quarter_slots(start: datetime, hours: int, price_fn) -> list[Slot]:
    out = []
    for q in range(hours * 4):
        s = start + timedelta(minutes=15 * q)
        out.append(Slot(s.timestamp(), (s + timedelta(minutes=15)).timestamp(), price_fn(s)))
    return out


def test_expected_weights_each_quarter_by_its_price_and_hour_average_matches():
    prof = {f"h{h}": 0.4 for h in range(24)}  # 0.4 kWh every hour
    day = datetime(2026, 12, 3, 0, 0, tzinfo=TZ)
    slots = quarter_slots(day, 24, lambda s: 10.0 if s.minute == 0 else 2.0)
    a, b = (day + timedelta(hours=7)).timestamp(), (day + timedelta(hours=9)).timestamp()
    kwh, kr = E.expected(prof, slots, a, b, TZ, lambda t: 1.0, lambda p: p)
    assert kwh == pytest.approx(0.8)
    # 0.1 kWh per quarter; per hour 0.1*10 + 3*0.1*2 = 1.6 kr
    assert kr == pytest.approx(3.2)
    # With hourly prices (average of the quarters = 4 kr) the result is the same here.
    kwh_h, kr_h = E.expected(prof, to_hours(slots), a, b, TZ, lambda t: 1.0, lambda p: p)
    assert (kwh_h, kr_h) == (pytest.approx(0.8), pytest.approx(3.2))
    # A factor of 0 (part not switched at that time) gives 0; half way through the period counts half.
    assert E.expected(prof, slots, a, b, TZ, lambda t: 0.0, lambda p: p) == (0.0, 0.0)
    half = E.expected(prof, slots, a, b, TZ, lambda t: 1.0 if t < a + 3600 else 0.0, lambda p: p)
    assert half[0] == pytest.approx(0.4)


def test_heat_pump_price_subtracts_other_heat_source():
    assert E.effective_price(5.0, True, 3.0, 0.6) == pytest.approx(3.2)
    assert E.effective_price(1.0, True, 3.0, 0.6) == 0.0
    assert E.effective_price(5.0, False, 3.0, 0.6) == 5.0


def test_measured_saving_energy_meter_and_never_negative():
    acc = E.new_acc()
    t0 = 1_000_000.0
    day = "2026-12-03"
    E.tick(acc, t0, day, True, 0.6, 10.0, True, 4.0)  # session starts
    for i in range(1, 61):  # one hour, 1-minute ticks; the plug uses nothing while off
        E.tick(acc, t0 + 60 * i, day, True, 0.6, 10.0, True, 4.0)
    kwh, kr = E.today(acc, day)
    assert kwh == pytest.approx(0.6)
    assert kr == pytest.approx(2.4)
    closed = E.tick(acc, t0 + 3700, day, False, 0.6, 10.0, True, 4.0)
    assert closed is not None and "s" not in acc
    assert E.total(acc) == (pytest.approx(0.6), pytest.approx(2.4))
    # Using more than the baseline is not a negative saving.
    acc2 = E.new_acc()
    E.tick(acc2, t0, day, True, 0.1, 0.0, True, 4.0)
    E.tick(acc2, t0 + 60, day, True, 0.1, 1.0, True, 4.0)
    assert E.today(acc2, day) == (0.0, 0.0)


def test_power_meter_gap_and_new_day():
    acc = E.new_acc()
    t0 = 2_000_000.0
    E.tick(acc, t0, "d1", True, 1.0, 100.0, False, 2.0)  # 100 W used while "off" (the part is partly on)
    E.tick(acc, t0 + 60, "d1", True, 1.0, 100.0, False, 2.0)
    kwh, _ = E.today(acc, "d1")
    assert kwh == pytest.approx(1.0 / 60 - 0.1 / 60)
    # HA was down for an hour: the gap is not counted.
    E.tick(acc, t0 + 3700, "d1", True, 1.0, 100.0, False, 2.0)
    assert E.today(acc, "d1")[0] == pytest.approx(kwh)
    # New day: today starts from 0, the total keeps everything.
    E.tick(acc, t0 + 3760, "d2", True, 1.0, 100.0, False, 2.0)
    assert E.today(acc, "d2") == (0.0, 0.0)
    assert E.total(acc)[0] == pytest.approx(kwh)


def test_learning_share():
    assert E.learn(None, {"b": 1.0, "a": 0.25}) == pytest.approx(0.75)
    assert E.learn(0.75, {"b": 1.0, "a": 0.75}) == pytest.approx(0.5)
    assert E.learn(0.6, {"b": 0.001, "a": 0}) == 0.6


def test_machine_runs_and_best_start():
    base = 900.0 * 3334  # prices start on a whole quarter
    rows = [(base + i * 300, 2000.0 if 10 <= i < 22 else 0.5) for i in range(60)]
    runs = E.runs_from_5min(rows)
    assert len(runs) == 1 and runs[0][1] - runs[0][0] == 12 * 300
    assert runs[0][2] == pytest.approx(2.0)
    slots = [Slot(base + q * 900, base + (q + 1) * 900, 5.0 if q < 8 else 1.0) for q in range(16)]
    start, avg = E.best_start(slots, base, base + 16 * 900, 3600)
    assert start == base + 8 * 900 and avg == pytest.approx(1.0)


async def test_accumulated_totals_survive_a_restart(hass):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.sparetilstand.const import DOMAIN

    hass.states.async_set("sensor.example_price", "2.0", {"prices": []})
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={"price_entity": "sensor.example_price"}, entry_id="t1")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    eng = entry.runtime_data
    eng.est()["acc"]["switch.x"] = {"day": "2026-12-03", "d_kwh": 1.0, "d_kr": 4.0, "t_kwh": 9.0, "t_kr": 30.0}
    await eng.async_save_now()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    eng2 = entry.runtime_data
    assert eng2 is not eng
    assert eng2.est()["acc"]["switch.x"]["t_kr"] == 30.0
    assert eng2.est()["learn"] == {}
