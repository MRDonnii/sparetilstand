"""0.1.0b18: real savings – kinds of rows (spar / indhent / udskudt), trimmed mean for machines, away hours left out,
heat pumps in full, rows without a meter not counted, the house meter as a check."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from custom_components.sparetilstand import estimate as E

H = 3600.0
T0 = 1_800_000_000.0  # any fixed time


def _run(acc, t0, t1, *, active, base, watt, price, kind, step=60.0, day="d1"):
    """Tick a power meter (W) from t0 to t1 every `step` s; returns the last closed result."""
    closed = None
    t = t0
    while t <= t1:
        c = E.tick(acc, t, day, active, base, watt, False, price, kind=kind)
        closed = c or closed
        t += step
    return closed


def test_plain_counts_baseline_minus_measured():
    acc = E.new_acc()
    _run(acc, T0, T0 + H, active=True, base=0.5, watt=100, price=4.0, kind=E.KIND_PLAIN)
    E.tick(acc, T0 + H + 60, "d1", False, 0.5, 100, False, 4.0)
    kwh, kr = E.today(acc, "d1")
    assert abs(kwh - 0.4) < 0.01 and abs(kr - 1.6) < 0.05


def test_rebound_subtracts_the_extra_use_afterwards_at_that_price():
    acc = E.new_acc()
    _run(acc, T0, T0 + H, active=True, base=0.5, watt=0, price=4.0, kind=E.KIND_REBOUND)
    E.tick(acc, T0 + H + 60, "d1", False, 0.5, 0, False, 4.0, kind=E.KIND_REBOUND)
    assert acc.get("p") and abs(acc["p"]["dk"] - 0.5) < 0.01
    kr0 = E.today(acc, "d1")[1]
    assert abs(kr0 - 2.0) < 0.05  # shown at once, before the catch-up
    # Catch-up: 1 kW for 12 min (0.2 kWh) over a baseline of 0 at 1 kr, then back to normal for an hour.
    _run(acc, T0 + H + 120, T0 + H + 840, active=False, base=0.0, watt=1000, price=1.0, kind=E.KIND_REBOUND)
    closed = _run(acc, T0 + H + 900, T0 + 3 * H, active=False, base=0.0, watt=0, price=1.0, kind=E.KIND_REBOUND)
    assert closed and closed.get("post") and not acc.get("p")
    kwh, kr = E.today(acc, "d1")
    assert abs(kwh - 0.3) < 0.02 and abs(kr - 1.8) < 0.05
    assert acc["last_post"]["k"] == E.KIND_REBOUND and abs(acc["last_post"]["extra_kr"] - 0.2) < 0.02


def test_rebound_window_ends_at_the_latest_after_max_time():
    acc = E.new_acc()
    _run(acc, T0, T0 + H, active=True, base=0.5, watt=0, price=4.0, kind=E.KIND_REBOUND)
    _run(acc, T0 + H + 60, T0 + 10 * H, active=False, base=0.5, watt=500, price=1.0, kind=E.KIND_REBOUND, step=300)
    assert not acc.get("p")  # never "rose" above its normal: ended at 8 h
    kwh = E.today(acc, "d1")[0]
    assert abs(kwh - 0.5) < 0.02


def test_shifted_counts_only_the_price_difference():
    acc = E.new_acc()
    _run(acc, T0, T0 + 2 * H, active=True, base=0.5, watt=0, price=4.0, kind=E.KIND_SHIFTED)
    E.tick(acc, T0 + 2 * H + 60, "d1", False, 0.0, 0, False, 4.0, kind=E.KIND_SHIFTED)
    assert E.today(acc, "d1") == (0.0, 0.0)  # moved, nothing saved yet
    # Later the machine runs 1.2 kWh at 1 kr (baseline 0 then).
    _run(acc, T0 + 3 * H, T0 + 3 * H + 1.2 * H, active=False, base=0.0, watt=1000, price=1.0, kind=E.KIND_SHIFTED)
    _run(acc, T0 + 4.3 * H, T0 + 5.5 * H, active=False, base=0.0, watt=0, price=1.0, kind=E.KIND_SHIFTED)
    assert not acc.get("p")
    kwh, kr = E.today(acc, "d1")
    assert kwh == 0.0 and abs(kr - 1.0 * (4.0 - 1.0)) < 0.1  # 1 kWh moved x 3 kr cheaper


def test_shifted_that_never_ran_counts_nothing():
    acc = E.new_acc()
    _run(acc, T0, T0 + H, active=True, base=0.5, watt=0, price=4.0, kind=E.KIND_SHIFTED)
    _run(acc, T0 + H + 60, T0 + 16 * H, active=False, base=0.0, watt=0, price=1.0, kind=E.KIND_SHIFTED, step=600)
    assert not acc.get("p") and E.today(acc, "d1") == (0.0, 0.0) and E.total(acc) == (0.0, 0.0)


def test_shifted_run_at_a_dearer_time_counts_as_a_loss():
    acc = E.new_acc()
    _run(acc, T0, T0 + H, active=True, base=1.0, watt=0, price=2.0, kind=E.KIND_SHIFTED)
    _run(acc, T0 + H + 60, T0 + 2 * H, active=False, base=0.0, watt=1000, price=3.0, kind=E.KIND_SHIFTED)
    _run(acc, T0 + 2 * H + 60, T0 + 4 * H, active=False, base=0.0, watt=0, price=3.0, kind=E.KIND_SHIFTED)
    assert E.today(acc, "d1")[1] < 0


def test_active_again_ends_the_window():
    acc = E.new_acc()
    _run(acc, T0, T0 + H, active=True, base=0.5, watt=0, price=4.0, kind=E.KIND_REBOUND)
    E.tick(acc, T0 + H + 60, "d1", False, 0.5, 0, False, 4.0, kind=E.KIND_REBOUND)
    c = E.tick(acc, T0 + H + 120, "d1", True, 0.5, 0, False, 4.0, kind=E.KIND_REBOUND)
    assert c and c["post"] and not acc.get("p")


def test_trimmed_mean_keeps_a_machine_that_runs_some_days():
    tz = UTC
    rows = {}
    for d in range(14):
        ts = datetime(2026, 11, 1 + d, 18, tzinfo=tz).timestamp()
        rows[ts] = 1.0 if d % 3 == 0 else 0.0  # 5 of 14 days
    assert E.profile(rows, tz)["h18"] == 0.0  # the median hides the machine
    assert 0.2 < E.profile(rows, tz, method="trim")["h18"] < 0.45


def test_on_intervals_from_state_changes():
    iv = E.on_intervals([(10, "off"), (20, "on"), (30, "off"), (40, "on")], 0, 50)
    assert iv == [[20, 30], [40, 50]]
    assert E.on_intervals([(5, "on")], 10, 20) == [[10, 20]]


def test_kind_from_text():
    assert E.kind_from_text("Opvaskemaskine", "switch.kokkenet_opvaskemaskine") == E.KIND_SHIFTED
    assert E.kind_from_text("Tørretumbler") == E.KIND_SHIFTED
    assert E.kind_from_text("Køleskab i garagen") == E.KIND_REBOUND
    assert E.kind_from_text("Kaffemaskine", "switch.kaffe") is None


def test_heat_pump_price_is_full():
    assert E.effective_price(4.0, False, 3.0, 0.6) == 4.0
    assert E.effective_price(4.0, True, 3.0, 0.6) == 4.0 - 1.8


def test_day_change_keeps_a_rebound_window_and_counts_it_in_the_total():
    acc = E.new_acc()
    _run(acc, T0, T0 + H, active=True, base=0.5, watt=0, price=4.0, kind=E.KIND_REBOUND)
    E.tick(acc, T0 + H + 60, "d1", False, 0.5, 0, False, 4.0, kind=E.KIND_REBOUND)
    E.tick(acc, T0 + H + 120, "d2", False, 0.5, 0, False, 4.0, kind=E.KIND_REBOUND)
    assert acc.get("p")  # still open after midnight
    assert E.today(acc, "d2") == (0.0, 0.0)
    assert E.total(acc)[1] > 1.5


_ = timedelta


# ---------------------------------------------------------------------------------------------- engine level
from .test_engine import OPTIONS, calls, set_world, setup  # noqa: E402, F401


async def test_engine_kinds_not_measured_and_house_line(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.dishwasher", "on")
    hass.states.async_set("sensor.dishwasher_energy", "10", {"unit_of_measurement": "kWh", "device_class": "energy",
                                                             "state_class": "total_increasing"})
    hass.states.async_set("switch.fridge", "on")
    hass.states.async_set("switch.compressor", "on")
    hass.states.async_set("sensor.house_power", "500", {"unit_of_measurement": "W", "device_class": "power",
                                                        "state_class": "measurement"})
    opts = {**OPTIONS, "main_meter": "sensor.house_power",
            "energy_sources": {"custom_dw": "sensor.dishwasher_energy"},
            "custom_parts": [{"id": "dw", "entity": "switch.dishwasher", "name": "Opvaskemaskine", "value": "off"},
                             {"id": "fr", "entity": "switch.fridge", "name": "Køleskab", "value": "off"},
                             {"id": "cp", "entity": "switch.compressor", "name": "Kompressor", "value": "off"}]}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    srcs = eng.row_sources(fresh=True)
    assert eng.savings_kind("custom_dw", srcs["custom_dw"]) == E.KIND_SHIFTED
    assert eng.savings_kind("custom_fr", srcs["custom_fr"]) == E.KIND_REBOUND
    assert eng.savings_kind("custom_cp", srcs["custom_cp"]) == E.KIND_PLAIN
    if "ventilation" in srcs:
        assert eng.savings_kind("ventilation", srcs["ventilation"]) == E.KIND_REBOUND
    heat = [r for r, v in srcs.items() if v["part"] == "varme"]
    assert all(not eng.heat_replaced(srcs[r]) for r in heat)  # full price by default
    eng.data["spartype"] = {"custom_cp": E.KIND_REBOUND}
    assert eng.savings_kind("custom_cp", srcs["custom_cp"]) == E.KIND_REBOUND
    # The house meter while saving: usual 0,8 kWh, used 0,5 kWh.
    day = __import__("homeassistant.util.dt", fromlist=["now"]).now().date().isoformat()
    eng.est()["house"] = {"day": day, "b": 0.8, "a": 0.5}
    s = eng.summary()
    assert "Kompressor" in s["ikke_maalt"] and "Køleskab" in s["ikke_maalt"]
    assert "Opvaskemaskine" not in s["ikke_maalt"]
    assert s["hovedmaaler"] == {"plejer_kwh": 0.8, "brugte_kwh": 0.5, "forskel_kwh": 0.3}
    assert any(x.startswith("Mangler måler, tælles ikke med") for x in s["linjer"])  # 0.1.0b26 wording
    assert any("hovedmåleren" in x and "0,30 kWh mindre" in x for x in s["linjer"])
    assert "mangler måler" in s["forklaring"] and "fjernvarme" not in s["forklaring"]
    # A moved machine gets no forecast.
    eng.compute_forecast()
    assert (eng.forecast.get("rows") or {}).get("custom_dw") is None
