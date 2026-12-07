"""0.1.0b40 tests: calmer ventilation mode switches (VENT_MODE_HOLD_S) and 30-day recorder history fallback in whatif.py."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from custom_components.sparetilstand.parts import VENT_MODE_HOLD_S
from custom_components.sparetilstand.whatif import _slots_from_changes, simulate_what_if

from .test_b3 import VENT, vent_calls, vent_world
from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

TZ = ZoneInfo("Europe/Copenhagen")


async def test_vent_mode_change_waits_for_hold_time(hass, calls, monkeypatch):  # noqa: F401
    set_world(hass, price_fn=lambda s: 9.0)
    vent_world(hass)
    _, eng = await setup(hass, monkeypatch, options=VENT, calls=calls)
    await eng.set_cell("ventilation", "Let", "trin_ned")
    await eng.set_cell("ventilation", "Mellem", "laveste")
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    assert eng.data["saved"]["ventilation"]["lm"] is True
    n = len(calls["number.set_value"])

    # Switch to Auto mode and drop price so level drops to Let -> hold time prevents immediate ping-pong on Dantherm.
    eng.data["level"] = "Automatisk efter pris"
    eng.data["active_since"] = time.time() - 2400
    set_world(hass, price_fn=lambda s: 5.5)
    await eng.async_run(periodic=True)
    assert vent_calls(calls)[n:] == []
    assert eng.data["saved"]["ventilation"]["lm"] is True

    # After VENT_MODE_HOLD_S (45 min) -> now switches calmly to one step down.
    eng.data["saved"]["ventilation"]["lm_t"] -= VENT_MODE_HOLD_S + 5
    await eng.async_run(periodic=True)
    assert eng.data["saved"]["ventilation"]["lm"] is False
    assert len(vent_calls(calls)[n:]) > 0


def test_slots_from_changes_builds_hourly_slots():
    base = datetime(2026, 12, 1, 0, 0, tzinfo=TZ).timestamp()
    changes = [(base + h * 3600, str(1.5 + (h % 3))) for h in range(24)]
    slots = _slots_from_changes(changes, base + 24 * 3600)
    assert len(slots) == 24
    assert slots[0].p == 1.5
    assert slots[1].p == 2.5


async def test_what_if_falls_back_to_recorder_history(hass, calls, monkeypatch):  # noqa: F401
    set_world(hass, price_fn=lambda s: 2.0)
    _, eng = await setup(hass, monkeypatch, options=OPTIONS, calls=calls)
    base = datetime(2026, 11, 20, 0, 0, tzinfo=TZ).timestamp()
    changes = [(base + h * 3600, "6.0" if 17 <= (h % 24) <= 20 else "1.5") for h in range(24 * 10)]

    async def _no_stats(*_a, **_kw):
        return {}

    async def _fake_changes(*_a, **_kw):
        return {"sensor.example_price": changes}

    monkeypatch.setattr(eng, "_stats", _no_stats)
    monkeypatch.setattr(eng, "_read_changes", _fake_changes)
    prof = {f"h{h}": 0.2 for h in range(24)}
    eng.baselines = {row: prof for row in eng.row_sources()}

    res = await simulate_what_if(eng, days=30)
    assert res["ok"] is True
    assert res["kilde"] == "historik"
    assert res["dage"] >= 9.0


async def test_room_actions_follows_active_level_in_auto(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass, price_fn=lambda s: 5.5)
    opts = {**OPTIONS, "dim_areas": ["stue"]}
    _, eng = await setup(hass, monkeypatch, dry=False, options=opts, calls=calls)
    eng.data["profiles"] = {"stue": {"lys": ["light.outdoor_spot"], "pct": 25}}
    eng.data["profiles_on"] = True
    await eng.set_cell("rum:stue", "Let", "normalt")
    await eng.set_cell("rum:stue", "Mellem", "preset")
    eng.data["level"] = "Automatisk efter pris"
    eng.data["active_level"] = "Let"
    eng.data["on"] = True
    assert eng.room_actions("Let").get("stue") == "normalt"
    assert "stue" not in eng.profile_rooms()
    eng.data["active_level"] = "Mellem"
    assert eng.room_actions("Mellem").get("stue") == "preset"
    assert "stue" in eng.profile_rooms()
