"""0.1.0b8: screen "off the whole period" mode, plan shown again right after a restart."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.util import dt as dt_util

from .test_engine import OPTIONS, PRICE, calls, ids, price_list, set_world, setup  # noqa: F401

SCREEN = {**OPTIONS, "screen_entities": ["light.screen"], "screen_presence": "binary_sensor.room_presence",
          "screen_busy": ["binary_sensor.remote_desktop"]}


def _offs(calls):  # noqa: F811
    return [ids(calls["homeassistant.turn_off"], i) for i in range(len(calls["homeassistant.turn_off"]))]


def screen_world(hass, present="on"):
    set_world(hass)
    hass.states.async_set("light.screen", "on")
    hass.states.async_set("binary_sensor.room_presence", present)
    hass.states.async_set("binary_sensor.remote_desktop", "off")


async def test_screen_absent_mode_keeps_screen_while_present(hass, calls, monkeypatch):  # noqa: F811
    screen_world(hass)
    _, eng = await setup(hass, monkeypatch, options=SCREEN)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    assert "skaerm" in eng.data["saved"]
    assert ["light.screen"] not in _offs(calls)
    assert hass.states.get("binary_sensor.sparetilstand_skaerm_blokeret").state == "on"


async def test_screen_always_mode_off_whole_period(hass, calls, monkeypatch, freezer):  # noqa: F811
    screen_world(hass)
    _, eng = await setup(hass, monkeypatch, options={**SCREEN, "screen_mode": "always"})
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    # Off at the start although somebody is in the room.
    assert ["light.screen"] in _offs(calls)
    n = len(_offs(calls))
    # Woken by touch: stays on for a while ...
    hass.states.async_set("light.screen", "on")
    await eng.async_run(periodic=True)
    assert _offs(calls)[n:].count(["light.screen"]) == 0
    # ... and goes off again after 2 minutes.
    freezer.tick(timedelta(seconds=130))
    await eng.async_run(periodic=True)
    assert ["light.screen"] in _offs(calls)[n:]
    # Not while the remote desktop is in use.
    n = len(_offs(calls))
    hass.states.async_set("light.screen", "off")
    hass.states.async_set("light.screen", "on")
    hass.states.async_set("binary_sensor.remote_desktop", "on")
    freezer.tick(timedelta(seconds=300))
    await eng.async_run(periodic=True)
    assert ["light.screen"] not in _offs(calls)[n:]
    # Afterwards the screen is put back as it was at the start (on, somebody present).
    hass.states.async_set("binary_sensor.remote_desktop", "off")
    hass.states.async_set("light.screen", "off")
    await eng.set_on(False)
    await eng.async_run()
    assert ["light.screen"] in [ids(calls["homeassistant.turn_on"], i) for i in range(len(calls["homeassistant.turn_on"]))]


async def test_plan_appears_when_prices_arrive_after_start(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_remove(PRICE)
    _, eng = await setup(hass, monkeypatch)
    eng._started = False  # noqa: SLF001  (just after a restart: the first run has not happened yet)
    assert eng.plan["perioder"] == []
    day0 = dt_util.now().replace(hour=0, minute=0, second=0, microsecond=0)
    hass.states.async_set(PRICE, "2.0", {"prices": price_list(day0, 48, lambda s: 9.0 if 17 <= s.hour < 20 else 1.0)})
    await hass.async_block_till_done()
    assert eng.plan["perioder"], "the plan must be computed as soon as the prices are there"
    assert hass.states.get("sensor.sparetilstand_plan").state not in ("0", "unknown")
