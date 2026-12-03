"""0.1.0b24: robustness review reproductions (regressions)."""
import asyncio
from datetime import timedelta
from homeassistant.util import dt as dt_util
from .test_engine import OPTIONS, PRICE, calls, set_world, setup, price_list  # noqa: F401

TOMORROW = "sensor.example_price_tomorrow"

async def test_tomorrow_sensor_dropout_cuts_running_period_at_midnight(hass, calls, monkeypatch, freezer):  # noqa: F811
    """Period 21-02 runs. At 23:00 the separate tomorrow sensor goes unavailable (cloud hiccup). The cache holds the
    real prices to 02:00, but read_slots() overwrites the cache with today's list only (cache slots AFTER the live list
    are dropped). At 00:00:30 – before the today sensor rolls over – the plan switches off; at the rollover it starts
    again: a needless off/on flap (everything put back, re-applied, new session/start message)."""
    freezer.move_to(dt_util.now().replace(hour=22, minute=0, second=0, microsecond=0))
    now = dt_util.now()
    day0 = now.replace(hour=0)
    day1 = day0 + timedelta(days=1)
    fn = lambda s: 9.0 if day0 + timedelta(hours=21) <= s < day0 + timedelta(hours=26) else 2.0  # noqa: E731
    hass.states.async_set(PRICE, "2.0", {"prices": price_list(day0, 24, fn)})
    hass.states.async_set(TOMORROW, "on", {"prices": price_list(day1, 24, fn)})
    _, eng = await setup(hass, monkeypatch, calls=calls, options={**OPTIONS, "tomorrow_entity": TOMORROW})
    eng.data["dry_run"] = False
    eng.data["auto"] = True
    eng.data["numbers"]["altid_over"] = 50.0
    await eng.async_run()
    assert eng.data["on"] and eng.data["source"] == "plan"
    sess = eng.data["session"]
    cached_end = max(x[1] for x in eng.data["price_cache"])
    assert cached_end >= (day1 + timedelta(hours=2)).timestamp()
    freezer.move_to(now.replace(hour=23))
    hass.states.async_set(TOMORROW, "unavailable", {})
    await eng.async_run()
    print("cache end after dropout:", dt_util.utc_from_timestamp(max(x[1] for x in eng.data["price_cache"])))
    freezer.move_to(day1 + timedelta(seconds=30))  # today sensor not yet rolled over
    await eng.async_run()
    off_at_midnight = not eng.data["on"]
    freezer.move_to(day1 + timedelta(minutes=2))  # rolled over
    hass.states.async_set(PRICE, "2.0", {"prices": price_list(day1, 24, fn)})
    await eng.async_run()
    print("off at 00:00:30:", off_at_midnight, "on at 00:02:", eng.data["on"], "new session:", eng.data["session"] != sess)
    assert not off_at_midnight, "running period was cut at midnight although the cache had the prices"


async def _fridge_engine(hass, monkeypatch, calls):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.fridge", "on")
    cfg = {"id": "fridge", "entity": "switch.fridge", "value": "off", "restore_cheap": True}
    _, eng = await setup(hass, monkeypatch, calls=calls, options={**OPTIONS, "custom_parts": [cfg]})
    eng.data["dry_run"] = False
    eng.data["cells"] = {"custom_fridge": {lv: "sluk" for lv in ("Let", "Mellem", "Fuld")}}
    eng.parts["custom_fridge"].restore_time = lambda now: now + 3 * 3600  # cheapest hour 3 h away
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    await hass.async_block_till_done()
    assert "custom_fridge" in eng.data["saved"], eng.data["saved"].keys()
    hass.states.async_set("switch.fridge", "off")
    return eng


async def test_pause_puts_back_at_once_without_race(hass, calls, monkeypatch):  # noqa: F811
    eng = await _fridge_engine(hass, monkeypatch, calls)
    await eng.pause(1)
    await hass.async_block_till_done()
    assert "custom_fridge" not in eng.data["saved"]


async def test_pause_haste_lost_when_a_state_run_slips_in(hass, calls, monkeypatch):  # noqa: F811
    """pause() releases the lock, awaits the disk write, then calls async_run with _haste=True. A state-change run
    (CO2/power sensors change every few seconds) that starts in that window takes the lock and puts back WITHOUT haste;
    pause's own run then only sets _dirty and _haste is reset in finally. A restore_cheap device stays off until its
    cheapest hour although the pause promised 'alt tændes igen med det samme'."""
    eng = await _fridge_engine(hass, monkeypatch, calls)
    orig = eng.async_save_now
    pynt = eng.parts["pynt"]
    orig_restore = pynt.restore

    async def slow_restore(ctx, saved):  # a real device answers in a second or two (Zigbee, cloud)
        await asyncio.sleep(0.2)
        return await orig_restore(ctx, saved)

    monkeypatch.setattr(pynt, "restore", slow_restore)

    async def save_and_state_change():
        hass.async_create_task(eng.async_run(reason="tick", periodic=True))  # the minute tick / a state run
        await orig()
        for _ in range(50):
            if eng._lock.locked():
                break
            await asyncio.sleep(0)  # the state run starts and takes the lock (it is mid-run when pause goes on)
        assert eng._lock.locked()

    monkeypatch.setattr(eng, "async_save_now", save_and_state_change)
    await eng.pause(1)
    await hass.async_block_till_done()
    left = eng.data["saved"].get("custom_fridge")
    print("fridge still saved after pause:", left, list(eng.dry_log)[:14])
    assert left is None, "fridge waits for the cheapest hour despite the pause"


async def test_exception_in_forecast_blocks_every_put_back(hass, calls, monkeypatch):  # noqa: F811
    """compute_forecast() (a display/estimate nicety, ~100 lines of estimate code over meters and the registry) runs
    unguarded at the top of _run, before the parts loop. If it raises (any bug or odd meter data), every run fails and
    nothing is ever put back – the parts stay switched off after the period ends."""
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    eng.data["dry_run"] = False
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert eng.data["saved"]

    def boom():
        raise ZeroDivisionError("odd meter data")

    monkeypatch.setattr(eng, "compute_forecast", boom)
    await eng.set_on(False)
    for _ in range(3):
        await eng.async_run(periodic=True)
    print("still saved (devices still off):", sorted(eng.data["saved"]))
    assert not eng.data["saved"]


async def _dst_world(hass, monkeypatch, calls, freezer, when, first_local, hours, fn, res="quarter"):  # noqa: F811
    await hass.config.async_set_time_zone("Europe/Copenhagen")
    tz = dt_util.get_time_zone("Europe/Copenhagen")
    freezer.move_to(first_local)
    start = dt_util.start_of_local_day(first_local)
    utc0 = dt_util.as_utc(start)
    items = []
    for q in range(hours * 4):
        s = utc0 + timedelta(minutes=15 * q)
        items.append({"start": s.astimezone(tz), "end": (s + timedelta(minutes=15)).astimezone(tz), "price": fn(s.astimezone(tz))})
    hass.states.async_set(PRICE, "2.0", {"prices": items})
    _, eng = await setup(hass, monkeypatch, calls=calls, options={**OPTIONS, "resolution": res})
    eng.data["auto"] = True
    eng.data["when"] = when
    eng.data["numbers"]["altid_over"] = 50.0
    eng.data["numbers"]["mindste_timer"] = 1.0
    eng.compute_plan()
    return eng, tz


async def test_dst_fall_back_plan_and_whole_day(hass, calls, monkeypatch, freezer):  # noqa: F811
    from datetime import datetime
    from custom_components.sparetilstand import plan as P
    tz = dt_util.get_time_zone("Europe/Copenhagen")
    fn = lambda s: 9.0 if s.date().isoformat() == "2026-10-25" and 1 <= s.hour < 5 else 2.0  # noqa: E731
    for res in ("quarter", "hour"):
        for when in ("Over prisgrænsen", "Hele dagen"):
            eng, tz = await _dst_world(hass, monkeypatch, calls, freezer, when,
                                       datetime(2026, 10, 24, 14, 0, tzinfo=tz), 72, fn, res)
            pp = [(p["start"], p["slut"], P.time_span(p["start"], p["slut"]), p["dag"]) for p in eng.plan["perioder"]]
            print(res, when, pp)
            await hass.config_entries.async_unload(eng.entry.entry_id)
            eng.entry.runtime_data = None
            hass.config_entries._entries.pop(eng.entry.entry_id)  # noqa: SLF001


async def test_stale_retry_button_switches_device_on_in_next_period(hass, calls, monkeypatch, freezer):  # noqa: F811
    """The end report of period 1 lists the printer plug as not back ('Prøv igen' on the push and on the card). The
    report (status 'fejl') stays in data['slut'] into the next period. Period 2 switches the plug off again; tapping the
    old 'Prøv igen' (or the card button still showing the old report) calls verify.retry(), which re-sends period 1's
    put-back – the plug is switched ON in the middle of the new expensive period."""
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    eng.data["dry_run"] = False
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert "switch.printer" in eng.data["saved"]["stik"]["off"]
    hass.states.async_set("switch.printer", "off")  # it followed
    await eng.set_on(False)  # period 1 ends; the put-back turn_on is not answered (state stays off)
    await eng.async_run()
    freezer.tick(timedelta(minutes=35))
    await eng.async_run()
    await eng.async_run()
    rep = eng.data.get("slut") or {}
    assert rep.get("status") == "fejl", rep
    assert any(x["entity"] == "switch.printer" for x in rep["fejl"])
    hass.states.async_set("switch.printer", "on")  # back later (someone switched it on)
    freezer.tick(timedelta(hours=3))
    await eng.set_on(True)  # period 2
    await eng.async_run()
    hass.states.async_set("switch.printer", "off")
    assert eng.data["on"] and "switch.printer" in eng.data["saved"]["stik"]["off"]
    n_on = len([c for c in calls["homeassistant.turn_on"] if "switch.printer" in str(c.data.get("entity_id"))])
    hass.bus.async_fire("mobile_app_notification_action", {"action": "SPARETJEK_IGEN"})  # the old push button
    await hass.async_block_till_done()
    ons = [c for c in calls["homeassistant.turn_on"] if "switch.printer" in str(c.data.get("entity_id"))]
    print("turn_on printer calls during period 2 after old retry:", len(ons) - n_on)
    hass.states.async_set("switch.printer", "on")  # it followed the retry
    offs0 = len([c for c in calls["homeassistant.turn_off"] if "switch.printer" in str(c.data.get("entity_id"))])
    for _ in range(3):
        freezer.tick(timedelta(minutes=1))
        await eng.async_run(periodic=True)
    offs1 = len([c for c in calls["homeassistant.turn_off"] if "switch.printer" in str(c.data.get("entity_id"))])
    print("engine switched it off again in the next 3 minutes:", offs1 > offs0, "saved:", eng.data["saved"].get("stik"))
    assert len(ons) == n_on, "old Prøv igen switched the printer on during the new period"


async def test_reload_leaves_no_old_listeners(hass, calls, monkeypatch, freezer):  # noqa: F811
    from pytest_homeassistant_custom_component.common import async_fire_time_changed
    set_world(hass)
    entry, old = await setup(hass, monkeypatch, calls=calls)
    await old.pause(1)
    old.request_run("x")
    old.run_later(5)
    runs = {"old": 0, "new": 0}
    orig_old = old._run  # noqa: SLF001

    async def count_old(periodic):
        runs["old"] += 1
        return await orig_old(periodic)

    monkeypatch.setattr(old, "_run", count_old)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    new = entry.runtime_data
    assert new is not old
    for _ in range(5):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    hass.states.async_set("sensor.garage_co2", "900")
    hass.bus.async_fire("mobile_app_notification_action", {"action": "SPAREPAUSE_SLUT"})
    await hass.async_block_till_done()
    print("old engine runs after reload:", runs["old"])
    assert runs["old"] == 0
