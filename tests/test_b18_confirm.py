"""0.1.0b18: a "Sluk med bekræft" device switched on during the period asks again (no hand rule for it); a plain
"Sluk" device keeps the b15/b17 rule (switched on by hand -> left alone until the period ends)."""

from __future__ import annotations

from homeassistant.core import Context

from .test_b11_confirm import CONSOLE, offs, run, start
from .test_engine import calls  # noqa: F401


async def _switch_on_by_hand(hass, watt="2"):
    hass.states.async_set("sensor.console_power", watt)
    hass.states.async_set("switch.console", "on", context=Context(user_id="person"))
    await hass.async_block_till_done()


async def test_confirm_row_switched_on_asks_again_once(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, states={"switch.console": "off", "sensor.console_power": "0"})
    await run(hass, eng)
    assert eng.data["adv_run"][CONSOLE].get("cut")
    assert not calls["notify.mobile_app_example"]
    await _switch_on_by_hand(hass)
    assert "switch.console" not in eng.overridden()  # no hand rule for "Sluk med bekræft"
    await run(hass, eng)
    n = calls["notify.mobile_app_example"]
    assert len(n) == 1 and "Sluk nu" in [a["title"] for a in n[0].data["data"]["actions"]]
    assert len(calls["media_player.play_media"]) == 1  # the speaker in the room, as at the start
    # Standby, many runs: never switched off without an answer, and not asked again.
    for _ in range(3):
        eng.data["saved"]["stik"]["wait_t"] = eng.data["saved"]["stik"].get("wait_t", 0) - 120
        await run(hass, eng)
    assert "switch.console" not in offs(calls)
    assert len(calls["notify.mobile_app_example"]) == 1
    # "Sluk nu" -> off; switched on again -> one new question.
    await eng.adv_answer(CONSOLE, "SLUKNU")
    await run(hass, eng)
    assert "switch.console" in offs(calls)
    hass.states.async_set("switch.console", "off")
    await run(hass, eng)
    await _switch_on_by_hand(hass)
    await run(hass, eng)
    assert len(calls["notify.mobile_app_example"]) == 2


async def test_confirm_row_let_it_run_until_off_and_on_again(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, states={"switch.console": "off", "sensor.console_power": "0"})
    await run(hass, eng)
    await _switch_on_by_hand(hass, "120")
    await run(hass, eng)
    assert len(calls["notify.mobile_app_example"]) == 1
    await eng.adv_answer(CONSOLE, "IKKEIDAG")
    for _ in range(3):
        await run(hass, eng)
    assert len(calls["notify.mobile_app_example"]) == 1 and "switch.console" not in offs(calls)
    hass.states.async_set("switch.console", "off")
    await run(hass, eng)
    await _switch_on_by_hand(hass, "120")
    await run(hass, eng)
    assert len(calls["notify.mobile_app_example"]) == 2  # off and on again: asked again


async def test_confirm_row_finish_then_off_after_use(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, states={"switch.console": "off", "sensor.console_power": "0"})
    await run(hass, eng)
    await _switch_on_by_hand(hass, "2")
    await run(hass, eng)
    await eng.adv_answer(CONSOLE, "FAERDIG")
    await run(hass, eng)
    assert "switch.console" not in offs(calls)  # just switched on, not used yet: not cut at once
    hass.states.async_set("sensor.console_power", "120")
    await run(hass, eng)
    hass.states.async_set("sensor.console_power", "2")
    for _ in range(3):
        eng.data["saved"]["stik"]["wait_t"] = eng.data["saved"]["stik"].get("wait_t", 0) - 120
        await run(hass, eng)
    assert "switch.console" in offs(calls)  # used and finished: switched off as asked


async def test_plain_off_row_keeps_the_hand_rule(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, states={"switch.console": "off", "sensor.console_power": "0"})
    for lv in ("Let", "Mellem", "Fuld"):
        await eng.set_cell(CONSOLE, lv, "sluk")
    await run(hass, eng)
    await _switch_on_by_hand(hass)
    assert "switch.console" in eng.overridden()
    for _ in range(3):
        eng.data["saved"]["stik"]["wait_t"] = eng.data["saved"]["stik"].get("wait_t", 0) - 120
        await run(hass, eng)
    assert "switch.console" not in offs(calls) and not calls["notify.mobile_app_example"]
