"""0.1.0b15: a plug that joins the selection during a period (switched on by hand, a new label, a level change)
waits for two checks at least a minute apart like at the start, instead of being cut at the first low reading."""

from __future__ import annotations

from .test_engine import calls, set_world, setup  # noqa: F401


def offs(calls):  # noqa: F811
    out = []
    for c in calls["homeassistant.turn_off"]:
        e = c.data["entity_id"]
        out += e if isinstance(e, list) else [e]
    return out


async def test_new_plug_waits_a_minute(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("level", "Let")
    await eng.set_cell("stik:switch.tv_plug", "Let", "sluk")  # own cells -> the selection is used
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    assert "switch.tv_plug" not in offs(calls)  # off at the start: untouched
    eng.data["saved"]["stik"]["wait_t"] -= 120  # the last check was long ago
    # Switched on by hand, at rest for a moment (e.g. just before the PC is started).
    hass.states.async_set("sensor.tv_plug_power", "1")
    hass.states.async_set("switch.tv_plug", "on")
    await eng.async_run(periodic=True)
    await hass.async_block_till_done()
    assert "switch.tv_plug" not in offs(calls)
    assert "switch.tv_plug*" in eng.data["saved"]["stik"]["wait"]
    # In use a moment later: never cut.
    hass.states.async_set("sensor.tv_plug_power", "80")
    eng.data["saved"]["stik"]["wait_t"] -= 120
    await eng.async_run(periodic=True)
    assert "switch.tv_plug" not in offs(calls)
    # At rest at two checks a minute apart: cut.
    hass.states.async_set("sensor.tv_plug_power", "1")
    eng.data["saved"]["stik"]["wait_t"] -= 120
    await eng.async_run(periodic=True)
    assert "switch.tv_plug" not in offs(calls)
    eng.data["saved"]["stik"]["wait_t"] -= 120
    await eng.async_run(periodic=True)
    await hass.async_block_till_done()
    assert "switch.tv_plug" in offs(calls)
