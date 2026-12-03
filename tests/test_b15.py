"""0.1.0b15: a plug that joins the selection during a period (switched on by hand, a new label, a level change)
waits for two checks at least a minute apart like at the start, instead of being cut at the first low reading."""

from __future__ import annotations

from homeassistant.core import Context

from .test_engine import calls, set_world, setup  # noqa: F401


def offs(calls):  # noqa: F811
    out = []
    for c in calls["homeassistant.turn_off"]:
        e = c.data["entity_id"]
        out += e if isinstance(e, list) else [e]
    return out


async def test_plug_that_joins_by_a_level_change_waits_a_minute(hass, calls, monkeypatch):  # noqa: F811
    """A plug that comes into the selection during the period (here: a level change) waits for two checks at least a
    minute apart, like at the start."""
    set_world(hass)
    hass.states.async_set("switch.tv_plug", "on")
    hass.states.async_set("sensor.tv_plug_power", "1")
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("level", "Let")
    await eng.set_cell("stik:switch.tv_plug", "Let", "ror_ikke")
    await eng.set_cell("stik:switch.tv_plug", "Mellem", "sluk")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    assert "switch.tv_plug" not in offs(calls)
    eng.data["saved"]["stik"]["wait_t"] -= 120
    await eng.set_option("level", "Mellem")
    await eng.async_run(periodic=True)
    assert "switch.tv_plug" not in offs(calls)
    assert "switch.tv_plug*" in eng.data["saved"]["stik"]["wait"]
    eng.data["saved"]["stik"]["wait_t"] -= 120
    await eng.async_run(periodic=True)
    await hass.async_block_till_done()
    assert "switch.tv_plug" in offs(calls)


async def test_switched_on_by_hand_is_left_on_until_the_period_ends(hass, calls, monkeypatch):  # noqa: F811
    """0.1.0b15 rule: a person switches a plug on during the period -> it is not switched off again until the period
    ends, also not at a level change."""
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("level", "Let")
    for lv in ("Let", "Mellem", "Fuld"):
        await eng.set_cell("stik:switch.tv_plug", lv, "sluk")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    assert "switch.tv_plug" not in offs(calls)  # off at the start: untouched
    hass.states.async_set("sensor.tv_plug_power", "1")
    hass.states.async_set("switch.tv_plug", "on", context=Context(user_id="person"))
    await hass.async_block_till_done()
    assert "switch.tv_plug" in eng.overridden()
    for lv in ("Let", "Mellem", "Fuld"):
        await eng.set_option("level", lv)
        for _ in range(3):
            eng.data["saved"]["stik"]["wait_t"] -= 120
            await eng.async_run(periodic=True)
    await hass.async_block_till_done()
    assert "switch.tv_plug" not in offs(calls)
    # Sparetilstand's own changes never count as by hand.
    await eng.set_on(False)
    await eng.async_run()
    assert eng.overridden() == set()
    assert "switch.tv_plug" not in calls_on(calls)  # it was off at the start: not switched on at the end either


def calls_on(calls):  # noqa: F811
    out = []
    for c in calls["homeassistant.turn_on"]:
        e = c.data["entity_id"]
        out += e if isinstance(e, list) else [e]
    return out


async def test_plug_we_switched_off_and_a_person_switched_on(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.tv_plug", "on")
    hass.states.async_set("sensor.tv_plug_power", "1", )
    _, eng = await setup(hass, monkeypatch, calls=calls)
    for lv in ("Let", "Mellem"):
        await eng.set_cell("stik:switch.tv_plug", lv, "sluk")
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    eng.data["saved"]["stik"]["wait_t"] -= 120
    await eng.async_run(periodic=True)
    assert "switch.tv_plug" in offs(calls)
    n = offs(calls).count("switch.tv_plug")
    # Our own switch-off (our context) is not by hand; then a person (no user, e.g. a wall switch) switches it on.
    hass.states.async_set("switch.tv_plug", "off", context=Context(id=list(eng._own_ctx)[-1]))  # noqa: SLF001
    await hass.async_block_till_done()
    assert eng.overridden() == set()
    hass.states.async_set("switch.tv_plug", "on")
    await hass.async_block_till_done()
    assert "switch.tv_plug" in eng.overridden()
    await eng.set_option("level", "Mellem")
    for _ in range(3):
        eng.data["saved"]["stik"]["wait_t"] -= 120
        await eng.async_run(periodic=True)
    assert offs(calls).count("switch.tv_plug") == n
    assert "switch.tv_plug" not in eng.data["saved"]["stik"].get("off", [])
    n_on = calls_on(calls).count("switch.tv_plug")
    await eng.set_on(False)
    await eng.async_run()
    assert calls_on(calls).count("switch.tv_plug") == n_on  # already on: nothing to put back


async def test_custom_part_switched_on_by_hand_stays_on(hass, calls, monkeypatch):  # noqa: F811
    from .test_b10_cells import opts

    set_world(hass)
    hass.states.async_set("input_boolean.pc", "on")
    _, eng = await setup(hass, monkeypatch, dry=False, options=opts(), calls=calls)
    for lv in ("Let", "Mellem", "Fuld"):
        await eng.set_cell("custom_pc", lv, "sluk")
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert calls["homeassistant.turn_off"][-1].data["entity_id"] == "input_boolean.pc"
    hass.states.async_set("input_boolean.pc", "off", context=Context(id=list(eng._own_ctx)[-1]))  # noqa: SLF001
    n = offs(calls).count("input_boolean.pc")
    hass.states.async_set("input_boolean.pc", "on", context=Context(user_id="person"))
    await hass.async_block_till_done()
    for lv in ("Mellem", "Fuld", "Let"):
        await eng.set_option("level", lv)
        await eng.async_run()
    assert offs(calls).count("input_boolean.pc") == n
    assert "custom_pc" not in eng.data["saved"]
    await eng.set_on(False)
    await eng.async_run()
    assert offs(calls).count("input_boolean.pc") == n and eng.overridden() == set()
