"""0.1.0b24: Start når det er billigst – review reproductions."""
import time
from datetime import timedelta
from homeassistant.util import dt as dt_util
from .test_b22 import _mach, _hhmm, _ents, DISH
from .test_engine import calls, setup, set_world  # noqa: F401


async def test_second_press_while_running_cuts_plug(hass, calls, monkeypatch):  # noqa: F811
    eng, a, b = await _mach(hass, monkeypatch, calls)
    late = _hhmm(dt_util.now() + timedelta(hours=8))
    await eng.start_cheapest("custom_dish", 120, late)
    await eng.async_run()
    hass.states.async_set(DISH, "off")
    eng.data["machine_jobs"]["custom_dish"]["start"] = time.time() - 5
    await eng.async_run()
    assert eng.data["machine_jobs"]["custom_dish"]["status"] == "koerer"
    hass.states.async_set(DISH, "on")
    n_off = len(calls["homeassistant.turn_off"])
    await eng.start_cheapest("custom_dish", 120, late)  # second press while the program runs
    await eng.async_run()
    assert len(calls["homeassistant.turn_off"]) == n_off, "plug cut mid-program"


async def test_dry_run_on_while_waiting_still_switches_the_plug_on(hass, calls, monkeypatch):  # noqa: F811
    eng, a, b = await _mach(hass, monkeypatch, calls)
    await eng.start_cheapest("custom_dish", 120, _hhmm(dt_util.now() + timedelta(hours=8)))
    await eng.async_run()
    assert DISH in _ents(calls["homeassistant.turn_off"])
    hass.states.async_set(DISH, "off")
    eng.data["dry_run"] = True
    eng.data["machine_jobs"]["custom_dish"]["start"] = time.time() - 5
    await eng.async_run()
    j = eng.data["machine_jobs"].get("custom_dish")
    assert j and j["status"] == "koerer"
    assert DISH in _ents(calls["homeassistant.turn_on"])  # 0.1.0b24: switched off for real -> on for real


