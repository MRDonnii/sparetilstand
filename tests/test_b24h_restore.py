"""0.1.0b24: put-back review reproductions (regressions)."""
from __future__ import annotations

from homeassistant.core import Context

from .test_b21_restore import BASE, cells, finish, runs, start
from .test_engine import set_world

AL = "switch.adaptive_lighting_bryggers"


async def _al_world(hass, monkeypatch, al_state="on", ent=AL):
    set_world(hass)
    hass.states.async_set(ent, al_state)
    cfg = [{"id": "al", "entity": ent, "value": "off", "only_if_unchanged": True}]
    entry, eng, dev = await start(hass, monkeypatch, dict(BASE, custom_parts=cfg))
    await cells(eng, {"custom_al": {"Let": "ror_ikke", "Mellem": "vaerdi", "Fuld": "vaerdi"}})
    return entry, eng, dev


async def test_A_orig_overwritten_by_automation_after_level_down_up(hass, monkeypatch):
    """Level down restores AL; an automation (YAML AL-vagt) switches it off again; level up takes it again ->
    the 'state from before' is now OFF and the end of the period leaves AL off."""
    _, eng, dev = await _al_world(hass, monkeypatch)
    eng._al_guard_t = 1e18  # isolate the b21 restore path (b22 guard looked at separately)
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await runs(eng, dev)
    assert hass.states.get(AL).state == "off"
    await eng.set_option("level", "Let")
    await runs(eng, dev)
    assert hass.states.get(AL).state == "on"  # put back mid-period (the on half of the ping-pong)
    hass.states.async_set(AL, "off", context=Context(parent_id="automation-al-vagt"))
    await hass.async_block_till_done()
    await eng.set_option("level", "Mellem")
    await runs(eng, dev)
    prev = eng.data["saved"]["custom_al"]["prev"]
    await finish(eng, dev)
    assert prev == {"s": "on"}, f"orig overwritten: {prev}"
    assert hass.states.get(AL).state == "on"


async def test_A2_same_with_b22_guard(hass, monkeypatch):
    """Same, with the b22 al_guard active: does the end state come back, and what does the end report say?"""
    _, eng, dev = await _al_world(hass, monkeypatch)
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await runs(eng, dev)
    await eng.set_option("level", "Let")
    await runs(eng, dev)
    hass.states.async_set(AL, "off", context=Context(parent_id="automation-al-vagt"))
    await hass.async_block_till_done()
    await eng.set_option("level", "Mellem")
    await runs(eng, dev)
    eng._al_guard_t = 0.0  # hours have passed: the guard may run at the end
    rep = await finish(eng, dev)
    print("LOG", [l for l in eng.data.get("log", [])][-12:] if isinstance(eng.data.get("log"), list) else None)
    print("REPORT", rep)
    assert hass.states.get(AL).state == "on"


async def test_B_guard_fights_on_after_period_when_switched_on_during_it(hass, monkeypatch):
    """AL was off before (e.g. night/film). During the period an automation switches it on (the override rule says:
    left alone). After the period the b22 guard switches it OFF again, and keeps doing so every 5 min for 6 h
    whenever the automation turns it back on -> on/off ping-pong."""
    _, eng, dev = await _al_world(hass, monkeypatch, al_state="off")
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await runs(eng, dev)
    hass.states.async_set(AL, "on", context=Context(parent_id="automation-lysstyring-global"))
    await hass.async_block_till_done()
    await runs(eng, dev)
    assert "custom_al" not in eng.data["saved"]  # forgotten: the person/automation wins
    await eng.set_on(False)
    flips = 0
    for _ in range(3):  # three guard rounds after the period
        eng._al_guard_t = 0.0
        await runs(eng, dev, 1)
        if hass.states.get(AL).state == "off":
            flips += 1
            hass.states.async_set(AL, "on", context=Context(parent_id="automation-lysstyring-global"))
            await hass.async_block_till_done()
    assert flips == 0, f"guard switched AL off {flips} times after the period"


async def test_C_guard_misses_renamed_al_switch(hass, monkeypatch):
    """The b22 guard only looks at entity ids that start with switch.adaptive_lighting; a renamed AL switch
    (e.g. switch.badevaerelse_spejl_adaptive_lighting_badevaerelse_spejl) is not guarded (A happens unguarded)."""
    ent = "switch.badevaerelse_spejl_adaptive_lighting_badevaerelse_spejl"
    _, eng, dev = await _al_world(hass, monkeypatch, ent=ent)
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await runs(eng, dev)
    await eng.set_option("level", "Let")
    await runs(eng, dev)
    hass.states.async_set(ent, "off", context=Context(parent_id="automation-al-vagt"))
    await hass.async_block_till_done()
    await eng.set_option("level", "Mellem")
    await runs(eng, dev)
    eng._al_guard_t = 0.0
    await finish(eng, dev)
    assert hass.states.get(ent).state == "on"


async def test_D_fridge_waits_for_cheap_hour_past_max_off_and_too_warm(hass, monkeypatch):
    """A fridge with 'Højst slukket' 60 min (and a temperature sensor) that also has 'sæt tilbage i billigste time':
    after the period it waits for the cheapest hour with no regard to max_off or the temperature."""
    import time as _t

    from custom_components.sparetilstand.parts import CustomPart

    from .test_restore_cheap import T0, FakeEngine, _slots

    now = [T0]
    monkeypatch.setattr(_t, "time", lambda: now[0])
    hass.states.async_set("switch.fridge", "off")
    hass.states.async_set("sensor.fridge_temp", "12")  # well over 8 °C
    eng = FakeEngine(hass, _slots(T0, [4.0] * 20 + [1.0] * 8))  # cheapest hour 5 h from now
    part = CustomPart(eng, {"id": "f", "name": "Køleskab", "entity": "switch.fridge", "value": "off",
                            "max_off_min": 60, "restore_cheap": True, "restore_max_h": 6,
                            "temp_entity": "sensor.fridge_temp"})
    saved = {"cfg": part.cfg, "prev": {"s": "on"}, "ot": T0 - 50 * 60, "v": "off"}
    left = await part.restore({}, saved)
    assert left is None and hass.states.get("switch.fridge").state == "on"  # too warm: back at once
    # Cold enough, but off for longer than "Højst slukket" while it waits for the cheap hour: back now too.
    hass.states.async_set("switch.fridge", "off")
    hass.states.async_set("sensor.fridge_temp", "4")
    left = await part.restore({}, saved)
    assert left is not None and left.get("rt")  # 50 min off: waits for the cheap hour
    now[0] = T0 + 20 * 60
    left = await part.restore({}, left)
    assert hass.states.get("switch.fridge").state == "on", (
        f"fridge off {(now[0] - saved['ot']) / 60:.0f} min (max 60) at 12 °C, waiting until rt={left and left.get('rt')}")


async def test_E_switch_off_check_retries_after_the_part_was_put_back(hass, monkeypatch):
    """The read-back check of a switch-off stays 'current' for the whole period. If the level drops (or a pause /
    'Lad den køre') before the device has followed the off-call, the put-back sees 'on' == before and makes no call,
    so no new check replaces the old one – which then retries turn_off on a device nothing holds any more. It stays
    off after the period."""
    import asyncio

    set_world(hass)
    hass.states.async_set("switch.heater", "on")
    cfg = [{"id": "heater", "entity": "switch.heater", "value": "off"}]
    _, eng, dev = await start(hass, monkeypatch, dict(BASE, custom_parts=cfg))
    await cells(eng, {"custom_heater": {"Let": "ror_ikke", "Mellem": "vaerdi", "Fuld": "vaerdi"}})
    eng.data["check_on"] = True
    gate = asyncio.Event()

    async def wait(_s):
        await gate.wait()

    eng.verify.wait = wait
    await eng.set_option("level", "Mellem")
    dev.lag = True  # the plug is slow: the off-call has not landed yet
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    dev.queue.clear()  # ... and it is lost (Zigbee drop)
    assert hass.states.get("switch.heater").state == "on"
    dev.lag = False
    await eng.set_option("level", "Let")  # level drops: the part is put back (state already 'on' -> no call)
    await runs(eng, dev, 2)
    assert "custom_heater" not in eng.data["saved"]
    gate.set()  # the old switch-off check wakes up
    await hass.async_block_till_done()
    for _ in range(5):
        await asyncio.sleep(0)
    await hass.async_block_till_done()
    await eng.set_on(False)
    await runs(eng, dev, 2)
    assert hass.states.get("switch.heater").state == "on", "old check switched it off; nothing puts it back"
