"""Tests for review fixes and power-saving improvements (preheat price guard, cache tail, spread limit, staggered machines)."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from custom_components.sparetilstand import estimate as E
from custom_components.sparetilstand import plan as P

from .test_engine import OPTIONS, calls, price_list, set_world, setup  # noqa: F401

TZ = ZoneInfo("Europe/Copenhagen")


def test_build_plan_spread_triggers_on_intraday_swing():
    base = datetime(2026, 12, 6, 0, 0, tzinfo=TZ)
    # Day 1: flat around 1.50-2.50 kr (spread 1.00 < 2.00) -> does NOT trigger.
    # Day 2: 0.80 kr at night, 3.80 kr in the evening (spread 3.00 >= 2.00) -> effective limit = 0.80 + 2.00 = 2.80.
    slots: list[P.Slot] = []
    for h in range(24):
        s = (base + timedelta(hours=h)).timestamp()
        p = 2.50 if 17 <= h <= 21 else 1.50
        slots.append(P.Slot(s, s + 3600, p))
    for h in range(24, 48):
        s = (base + timedelta(hours=h)).timestamp()
        p = 3.80 if 17 <= (h - 24) <= 21 else 0.80
        slots.append(P.Slot(s, s + 3600, p))

    cfg = P.PlanSettings(limit=5.0, min_hours=2.0, always=8.0, spread=2.0)
    plan = P.build_plan(slots, cfg, TZ)
    running_days = [p["dag"] for p in plan["perioder"] if p["kor"]]
    assert running_days == ["2026-12-07"]


def test_best_start_avoids_overlap_within_tolerance():
    t0 = datetime(2026, 12, 6, 0, 0, tzinfo=TZ).timestamp()
    # Hour 0: 1.00, Hour 1: 1.05, Hour 2: 2.50
    slots = [
        P.Slot(t0, t0 + 3600, 1.00),
        P.Slot(t0 + 3600, t0 + 7200, 1.05),
        P.Slot(t0 + 7200, t0 + 10800, 2.50),
    ]
    # With an existing machine in hour 0, hour 1 is only 0.05 dearer (<= 0.10) -> chosen.
    res = E.best_start(slots, t0, t0 + 10800, 3600, avoid=[(t0, t0 + 3600)], avoid_tol=0.10)
    assert res is not None and res[0] == t0 + 3600

    # If the non-overlapping slot is much dearer (+1.50 > 0.10), still pick the cheapest (hour 0).
    res2 = E.best_start(slots, t0, t0 + 10800, 3600, avoid=[(t0, t0 + 7200)], avoid_tol=0.10)
    assert res2 is not None and res2[0] == t0


async def test_preheat_respects_price_and_dry_run(hass, calls, monkeypatch):
    # Price is 9.00 kr right now, and next period starts in 1 hour (also expensive).
    set_world(hass, price_fn=lambda s: 9.0)
    opts = {**OPTIONS, "preheat_climates": ["climate.heat_pump_living"], "preheat_hours": 2, "preheat_degrees": 1.0}
    _, eng = await setup(hass, monkeypatch, dry=True, options=opts, calls=calls)
    eng.data["auto"] = True
    eng.data["preheat_on"] = True
    # Even if a future period exists, expensive current price must NOT preheat, and dry_run must not mutate preheat dict.
    await eng.handle_preheat()
    assert eng.data["preheat"] == {}
    assert calls["climate.set_temperature"] == []

    # Now make current hour cheap (2.0 kr) and a period starting in 1 hour (9.0 kr).
    from homeassistant.util import dt as dt_util

    now = dt_util.now()
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    target_h = (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    hass.states.async_set(
        "sensor.example_price",
        "2.0",
        {"prices": price_list(day0, 48, lambda s: 9.0 if target_h <= s < target_h + timedelta(hours=5) else 2.0)},
    )
    eng.compute_plan()
    # In dry_run: still must not store state in eng.data["preheat"].
    await eng.handle_preheat()
    assert eng.data["preheat"] == {}

    # When not in dry_run: preheats and records in eng.data["preheat"].
    eng.data["dry_run"] = False
    await eng.handle_preheat()
    assert "climate.heat_pump_living" in eng.data["preheat"]
    assert len(calls["climate.set_temperature"]) == 1
