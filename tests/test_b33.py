"""0.1.0b33: at the end of a period "off" is shown before anything is put back, Adaptive Lighting rows come back
last, and a put-back an automation undoes is tried once more and is a warning in the end report. Example data only."""
from __future__ import annotations

import time
from unittest.mock import AsyncMock

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Context

from .test_b20 import eng, run_tasks, service  # noqa: F401 - fixture
from .test_b21_restore import BASE, cells, runs, start
from .test_engine import set_world

AL = "switch.adaptive_lighting_kitchen"
PLUG = "switch.example_plug"


async def test_off_is_shown_before_put_back_and_al_comes_last(hass, monkeypatch):
    set_world(hass)
    hass.states.async_set(AL, "on")
    hass.states.async_set(PLUG, "on")
    cfg = [{"id": "al", "entity": AL, "value": "off"}, {"id": "plug", "entity": PLUG, "value": "off"}]
    _, eng, dev = await start(hass, monkeypatch, dict(BASE, custom_parts=cfg))
    await cells(eng, {"custom_al": {"Let": "vaerdi", "Mellem": "vaerdi", "Fuld": "vaerdi"},
                      "custom_plug": {"Let": "vaerdi", "Mellem": "vaerdi", "Fuld": "vaerdi"}})
    await eng.set_option("level", "Fuld")
    await eng.set_on(True)
    await runs(eng, dev)
    assert hass.states.get(AL).state == "off" and hass.states.get(PLUG).state == "off"
    assert hass.states.get("switch.sparetilstand").state == "on"

    order: list[tuple[str, str]] = []
    real_call = eng.call

    async def call(domain, service, data, *a, **kw):
        ids = data.get("entity_id")
        for e in ids if isinstance(ids, list) else [ids]:
            if e in (AL, PLUG):
                order.append((e, hass.states.get("switch.sparetilstand").state))
        return await real_call(domain, service, data, *a, **kw)

    async def wait(_s):
        order.append(("wait", hass.states.get("switch.sparetilstand").state))

    monkeypatch.setattr(eng, "call", call)
    monkeypatch.setattr(eng, "publish_wait", wait)
    await eng.set_on(False)
    await runs(eng, dev, 3)
    assert hass.states.get(AL).state == "on" and hass.states.get(PLUG).state == "on"
    assert [x[0] for x in order][:1] == ["wait"], order
    assert all(state == "off" for _, state in order), order  # "off" was shown before anything came back
    assert [x[0] for x in order if x[0] != "wait"] == [PLUG, AL], order  # Adaptive Lighting last
    assert hass.states.get("binary_sensor.sparetilstand_lysprofil").state == "off"


async def _put_back_then_automation(hass, eng, fixed: bool):
    """A put-back of an PLUG switch at the end of a period; a room automation switches it off right after."""
    hass.states.async_set(PLUG, "off")
    eng.data["on"] = False
    eng.verify.start_report()
    turn_on = service(hass, "homeassistant", "turn_on",
                      (lambda call: hass.states.async_set(PLUG, "on")) if fixed else None)
    hass.bus.async_listen(EVENT_STATE_CHANGED, eng.verify.on_state)
    await eng.call("homeassistant", "turn_on", {"entity_id": PLUG}, back=True)
    hass.states.async_set(PLUG, "on")
    await hass.async_block_till_done()
    hass.states.async_set(PLUG, "off", context=Context(parent_id="automation-room-lights"))
    await hass.async_block_till_done()
    return turn_on


async def test_changed_by_automation_is_tried_once_more_and_then_ok(hass, eng):  # noqa: F811
    turn_on = await _put_back_then_automation(hass, eng, fixed=True)
    assert PLUG in eng.verify.second and PLUG in eng.verify.warns
    eng.data["slut"]["t0"] -= 60
    await eng.verify.check_report()
    assert eng.data["slut"]["status"] == "venter"  # waits for the extra try
    await run_tasks(eng)
    assert len(turn_on) == 2 and hass.states.get(PLUG).state == "on"
    assert not eng.verify.warns and not eng.verify.second
    await eng.verify.check_report()
    assert eng.data["slut"]["status"] == "ok"


async def test_changed_by_automation_again_is_a_warning_not_all_ok(hass, eng):  # noqa: F811
    await _put_back_then_automation(hass, eng, fixed=False)
    await run_tasks(eng)
    eng.data["slut"]["t0"] -= 60
    await eng.verify.check_report()
    rep = eng.data["slut"]
    assert rep["status"] == "fejl" and rep["fejl"][0]["advarsel"] is True
    assert "automation" in rep["fejl"][0]["tekst"]
    assert not any("alt er sat tilbage" in str(x) for x in eng.data.get("log") or [])


async def test_person_change_is_theirs_no_second_try(hass, eng):  # noqa: F811
    hass.states.async_set(AL, "off")
    eng.data["on"] = False
    eng.verify.start_report()
    turn_on = service(hass, "homeassistant", "turn_on", lambda call: hass.states.async_set(AL, "on"))
    hass.bus.async_listen(EVENT_STATE_CHANGED, eng.verify.on_state)
    await eng.call("homeassistant", "turn_on", {"entity_id": AL}, back=True)
    await hass.async_block_till_done()
    hass.states.async_set(AL, "off", context=Context(user_id="person"))
    await hass.async_block_till_done()
    await run_tasks(eng)
    assert len(turn_on) == 1 and not eng.verify.warns and AL in eng.verify.left
    eng.data["slut"]["t0"] -= 60
    await eng.verify.check_report()
    assert eng.data["slut"]["status"] == "ok"


async def test_al_guard_counts_from_period_end(hass, eng):  # noqa: F811
    hass.states.async_set(AL, "off")
    eng.data["on"] = False
    eng.data["al_watch"] = {AL: {"want": "on", "t": time.time() - 7 * 3600, "n": 0}}  # noted 7 h ago
    eng.verify.start_report()
    turn_on = service(hass, "homeassistant", "turn_on")
    eng.al_note()
    await eng.al_guard()
    assert len(turn_on) == 1 and AL in eng.data["al_watch"]  # not given up at once
    eng.data["al_watch"][AL]["off_t"] = time.time() - 7 * 3600
    eng._al_guard_t = 0.0  # noqa: SLF001
    await eng.al_guard()
    assert AL not in eng.data["al_watch"] and AL in eng.verify.warns  # given up: a warning in the end report
