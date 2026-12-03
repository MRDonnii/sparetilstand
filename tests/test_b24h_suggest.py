"""0.1.0b24: suggestions/timers review reproductions."""
import asyncio
from datetime import timedelta

from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from .test_engine import calls, set_world, setup  # noqa: F401


async def test_timers_registered_after_stop_leak(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    eng._started = False
    gate = asyncio.Event()

    async def slow(*a, **k):
        await gate.wait()

    monkeypatch.setattr(eng, "async_refresh_baselines", slow)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=40))
    await asyncio.sleep(0.05)
    await asyncio.wait_for(eng.async_stop(), 10)          # unload / options reload while _go is still running
    assert eng._unsubs == []
    gate.set()
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()
    assert eng._unsubs == [], "6-hourly + 10 min suggestion timers registered after stop and never cancelled"


async def test_no_recorder_wipes_list_and_blocks_a_week(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    d = eng._sugg()
    d["liste"] = [{"entity_id": "switch.x", "handling": "sluk"}]
    d["graenser"] = {"niveauer": [], "graenser": [1.0]}
    res = await eng.async_suggest(reason="uge")
    assert d["liste"], f"good suggestions wiped by a run without recorder/prices ({res}); due again in a week: {eng.suggest_due()}"
