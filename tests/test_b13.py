"""0.1.0b13: the rest of the code review – a price gap never ends a running period, heat pumps switched on by hand are
left alone, nothing is written after unload, own parts that change entity or are removed while unreachable are put
back, new levels copy the level below, notifications only count when sent, forecast prices never beat real ones, and
the smaller items (answers checked, "Sluk nu" bound to its period, whole day past midnight, AL parts, decoration in
daylight, totals, dry-run blocking, ambient light per room)."""

from __future__ import annotations

from datetime import timedelta

import voluptuous as vol
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.sparetilstand import plan as P
from custom_components.sparetilstand.const import DEFAULT_MATRIX, DOMAIN, LEVEL_4, LEVEL_5

from .test_b10_devices import reloaded
from .test_b11_confirm import CONSOLE, start
from .test_config_flow import go, make_entry
from .test_engine import OPTIONS, PRICE, calls, price_list, set_world, setup  # noqa: F401


def _ids(call_list):
    out = []
    for c in call_list:
        e = c.data.get("entity_id")
        out += e if isinstance(e, list) else [e]
    return out


def _noon(freezer):
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    return dt_util.now()


# ------------------------------------------------------------------------------------------------ (2) price gap
async def test_price_gap_keeps_the_running_period(hass, calls, monkeypatch, freezer):  # noqa: F811
    now = _noon(freezer)
    today = now.date()
    set_world(hass, price_fn=lambda s: 6.0 if s.date() == today and 9 <= s.hour < 14 else 2.0)  # 5 h over 5 kr
    _, eng = await setup(hass, monkeypatch, calls=calls)
    eng.data["auto"] = True
    await eng.async_run()
    assert eng.data["on"] and eng.data["source"] == "plan"
    assert eng.data["run_period"]["start"].startswith(f"{today.isoformat()}T09:00")
    nine = now.replace(hour=9).timestamp()
    assert min(x[0] for x in eng.data["price_cache"]) <= nine  # kept from midnight, not only the last hour
    # The price sensor disappears: the day is worked out from the cache – same period, still on.
    hass.states.async_remove(PRICE)
    await eng.async_run()
    assert eng.data["on"] and eng.current_block() is not None
    assert P.hhmm(eng.current_block()["start"]) == "09.00"
    # Even without any remembered prices the running period keeps its start/end ...
    eng.data["price_cache"] = []
    await eng.async_run()
    assert eng.data["on"] and eng.frozen_period_active()
    # ... and ends when it ends.
    freezer.move_to(now.replace(hour=14, minute=5))
    await eng.async_run()
    assert not eng.data["on"] and "run_period" not in eng.data


def test_old_rule_lost_the_day_and_the_new_cache_keeps_it():
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Europe/Copenhagen")
    from datetime import datetime

    day0 = datetime(2026, 12, 3, tzinfo=tz)
    s = P.parse_price_list(price_list(day0, 24, lambda t: 6.0 if 17 <= t.hour < 21 else 2.0))
    cfg = P.PlanSettings(limit=5, min_hours=4, always=8)
    now = datetime(2026, 12, 3, 20, 0, tzinfo=tz).timestamp()
    old = P.build_plan([x for x in s if x.e > now - 3600], cfg, tz)["perioder"]
    new = P.build_plan([x for x in s if x.e > day0.timestamp() - 86400], cfg, tz)["perioder"]
    assert [p["kor"] for p in old] == [False]  # what b12 did with a gap: the period stopped
    assert [(P.hhmm(p["start"]), p["kor"]) for p in new] == [("17.00", True)]


# ------------------------------------------------------------------------------------------------ (16) forecast
async def test_forecast_never_overrides_real_prices(hass, calls, monkeypatch, freezer):  # noqa: F811
    now = _noon(freezer)
    day0 = now.replace(hour=0)
    guesses = price_list(day0, 72, lambda s: 9.0)
    hass.states.async_set(PRICE, "2.0", {"prices": price_list(day0, 24, lambda s: 2.0), "forecast": guesses})
    _, eng = await setup(hass, monkeypatch, calls=calls)
    eng.data["auto"] = True
    eng.compute_plan()
    assert P.price_at(eng.slots, now.timestamp()) == 2.0
    assert eng.real_end == (day0 + timedelta(days=1)).timestamp()
    assert P.price_at(eng.slots, (now + timedelta(days=1)).timestamp()) == 9.0  # only after the real prices
    assert not eng.tomorrow_has_prices()  # guesses are not tomorrow's prices
    # The real prices stop at 11.00: the guesses from then on never start the plan.
    hass.states.async_set(PRICE, "2.0", {"prices": price_list(day0, 11, lambda s: 2.0), "forecast": guesses})
    await eng.async_run()
    assert eng.current_block() is not None and not eng.data["on"]
    assert not eng.real_price_now()


# ------------------------------------------------------------------------------------------------ (6) heat pump by hand
async def test_heat_pump_switched_on_by_hand_is_left_alone(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    c, sup = "climate.heat_pump_living", "switch.heat_pump_living_supply"
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    hass.states.async_set(c, "off", {"temperature": 22})
    hass.states.async_set("sensor.heat_pump_living_power", "4")
    await eng.async_run(periodic=True)
    assert eng.data["saved"]["varme"]["u"][0].get("so")  # seen off after our switch-off
    hass.states.async_set(sup, "off")
    await eng.async_run(periodic=True)
    # A person switches it on again: supply on, then heat.
    hass.states.async_set(sup, "on")
    hass.states.async_set(c, "heat", {"temperature": 23})
    modes, offs = len(calls["climate.set_hvac_mode"]), len(calls["homeassistant.turn_off"])
    for _ in range(3):
        await eng.async_run(periodic=True)
    saved = eng.data["saved"]["varme"]
    assert saved["man"] == [c] and saved["u"] == []
    assert len(calls["climate.set_hvac_mode"]) == modes  # not switched off again
    assert sup not in _ids(calls["homeassistant.turn_off"][offs:])  # power not cut again
    # The period ends: it is not "put back" either (it stays as the person set it).
    await eng.set_on(False)
    await eng.async_run()
    assert len(calls["climate.set_hvac_mode"]) == modes and "varme" not in eng.data["saved"]


async def test_heat_pump_in_dry_run_is_never_taken_as_by_hand(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, dry=True, calls=calls)
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    for _ in range(2):
        await eng.async_run(periodic=True)
    assert "man" not in eng.data["saved"]["varme"] and eng.data["saved"]["varme"]["u"]


# ------------------------------------------------------------------------------------------------ (9) stopping
async def test_nothing_runs_or_saves_after_unload(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    entry, eng = await setup(hass, monkeypatch, calls=calls)
    seen = {}
    real_stop = eng.async_stop

    async def stop():
        seen["state"] = hass.states.get("switch.sparetilstand")
        await real_stop()

    monkeypatch.setattr(eng, "async_stop", stop)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    # The platforms went first: the entities were gone (or unavailable) when the engine stopped.
    assert seen["state"] is None or seen["state"].state == "unavailable"
    assert eng._stopping  # noqa: SLF001
    ran = []

    async def _run(_periodic):
        ran.append(1)

    monkeypatch.setattr(eng, "_run", _run)
    eng.save()
    assert eng.store._data is None  # noqa: SLF001 - no stale write queued after the reload
    eng.request_run("x")
    eng.run_later(1)
    await eng.async_run()
    await hass.async_block_till_done()
    assert ran == [] and eng._later is None  # noqa: SLF001

    async def _coro():
        ran.append(2)

    eng.task(_coro())
    await hass.async_block_till_done()
    assert ran == []


async def test_remove_entry_puts_back_and_stops(hass, hass_storage, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    entry, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert "pynt" in eng.data["saved"]
    await eng.async_save_now()
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert "light.outdoor_spot" in _ids(calls["homeassistant.turn_on"])
    assert f"{DOMAIN}.test" not in hass_storage


# ------------------------------------------------------------------------------------------------ (10) entity changed
async def test_custom_part_changing_entity_puts_the_old_one_back(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.fan1", "on")
    hass.states.async_set("switch.fan2", "on")
    part = {"id": "a", "entity": "switch.fan1", "value": "off", "levels": ["Let", "Mellem", "Fuld"], "no_power": True}
    entry, eng = await setup(hass, monkeypatch, options=dict(OPTIONS, custom_parts=[part]), calls=calls)
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await eng.async_run()
    assert "switch.fan1" in _ids(calls["homeassistant.turn_off"])
    await eng.async_save_now()
    hass.states.async_set("switch.fan1", "off")
    hass.config_entries.async_update_entry(entry, options=dict(OPTIONS, custom_parts=[{**part, "entity": "switch.fan2"}]))
    eng = await reloaded(hass, entry, monkeypatch, calls)
    await eng.async_run()
    assert "switch.fan1" in _ids(calls["homeassistant.turn_on"])  # the old entity is put back
    assert "switch.fan2" in _ids(calls["homeassistant.turn_off"])  # the new one saves
    assert eng.data["saved"]["custom_a"]["cfg"]["entity"] == "switch.fan2"
    assert not any("~" in k for k in eng.data["saved"])


# ------------------------------------------------------------------------------------------------ (11) removed unreachable
async def test_removing_an_unreachable_device_keeps_it_until_it_is_back(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.fan1", "on")
    part = {"id": "a", "entity": "switch.fan1", "value": "off", "levels": ["Let", "Mellem", "Fuld"], "no_power": True}
    entry, eng = await setup(hass, monkeypatch, options=dict(OPTIONS, custom_parts=[part]), calls=calls)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert "custom_a" in eng.data["saved"] and "light.outdoor_spot" in eng.data["saved"]["pynt"]["ent"]
    hass.states.async_set("switch.fan1", "unavailable")
    hass.states.async_set("light.outdoor_spot", "unavailable")
    await hass.services.async_call(DOMAIN, "fjern_enhed", {"del": "custom_a"}, blocking=True)
    eng = await reloaded(hass, entry, monkeypatch, calls)
    await hass.services.async_call(DOMAIN, "fjern_enhed", {"del": "pynt:light.outdoor_spot"}, blocking=True)
    eng = await reloaded(hass, entry, monkeypatch, calls)
    assert entry.options["custom_parts"] == [] and entry.options["decor_entities"] == []
    saved = eng.data["saved"]
    assert saved["custom_a"]["rs"] and "light.outdoor_spot" not in saved["pynt"]["ent"]
    rm = "custom_rm_light_outdoor_spot"
    assert saved[rm]["prev"] == {"s": "on"}
    await eng.async_run()
    assert {"custom_a", rm} <= set(eng.data["saved"])  # still unreachable: kept
    hass.states.async_set("switch.fan1", "off")
    hass.states.async_set("light.outdoor_spot", "off")
    await eng.async_run()
    assert "switch.fan1" in _ids(calls["homeassistant.turn_on"])
    assert "light.outdoor_spot" in _ids(calls["light.turn_on"])
    assert "custom_a" not in eng.data["saved"] and rm not in eng.data["saved"]


# ------------------------------------------------------------------------------------------------ (12) new levels
async def test_new_levels_copy_the_level_below(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    ar.async_get(hass).async_create("Stue")
    _, eng = await setup(hass, monkeypatch, options=dict(OPTIONS, dim_areas=["stue"]), calls=calls)
    assert DEFAULT_MATRIX[LEVEL_4]["l"] == "Svagt" and DEFAULT_MATRIX[LEVEL_5]["l"] == "Svagt"
    await eng.set_cell("stik:switch.console", "Fuld", "ror_ikke")
    await eng.set_cell("varme:climate.heat_pump_living", "Fuld", "ror_ikke")
    await eng.set_cell("rum:stue", "Fuld", "slukket")
    eng.data["matrix"]["Fuld"].update(p=0, l="Slukket")
    await eng.set_levels(count=5, check=False)
    for lv in (LEVEL_4, LEVEL_5):
        row = eng.data["matrix"][lv]
        assert row["p"] == 0 and row["l"] == "Svagt"  # a copy of Høj, but the light never "Slukket"
        assert eng.cell("stik:switch.console", lv) == "ror_ikke"
        assert eng.cell("varme:climate.heat_pump_living", lv) == "ror_ikke"
        assert eng.cells()["rum:stue"][lv] == "svagt"
    # Levels the user had set up before are not copied again.
    await eng.set_cell("stik:switch.console", LEVEL_4, "sluk")
    await eng.set_levels(count=3, check=False)
    await eng.set_levels(count=5, check=False)
    assert eng.cell("stik:switch.console", LEVEL_4) == "sluk"


async def test_existing_level_rows_are_kept(hass, hass_storage, calls, monkeypatch):  # noqa: F811
    m = {lv: dict(r) for lv, r in DEFAULT_MATRIX.items()}
    m[LEVEL_4]["l"] = m[LEVEL_5]["l"] = "Slukket"
    hass_storage[f"{DOMAIN}.test"] = {"version": 1, "minor_version": 1, "key": f"{DOMAIN}.test",
                                      "data": {"matrix": m, "level_count": 5}}
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    assert eng.data["matrix"][LEVEL_4]["l"] == "Slukket" and eng.data["levels_seen"] == 5


# ------------------------------------------------------------------------------------------------ (13) flow warning
async def test_editing_a_part_on_hidden_levels_warns(hass):
    hass.states.async_set("switch.example_fan", "on")
    entry = await make_entry(hass)
    part = {"id": "x", "entity": "switch.example_fan", "value": "off", "levels": [LEVEL_4], "levels_n": 5}
    hass.config_entries.async_update_entry(entry, options={**entry.options, "custom_parts": [part]})
    await hass.async_block_till_done()
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await go(hass, flow, "custom")
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "custom_edit"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"part": "x"})
    assert flow["step_id"] == "custom_entity" and flow["errors"] == {"levels": "levels_hidden"}
    key = next(k for k in flow["data_schema"].schema if str(k) == "levels")
    assert key.default is vol.UNDEFINED  # not every level preselected
    bad = await hass.config_entries.options.async_configure(flow["flow_id"], {"entity": "switch.example_fan", "levels": []})
    assert bad["errors"] == {"levels": "levels_missing"}


# ------------------------------------------------------------------------------------------------ (15) sent or not
async def test_notification_counts_only_when_sent(hass, calls, monkeypatch, freezer):  # noqa: F811
    freezer.move_to(dt_util.now().replace(hour=14, minute=0))
    tomorrow = (dt_util.now() + timedelta(days=1)).date()
    set_world(hass, price_fn=lambda s: 9.0 if s.date() == tomorrow and 7 <= s.hour < 21 else 2.0)
    _, eng = await setup(hass, monkeypatch, dry=True, calls=calls)
    sent = calls["notify.mobile_app_example"]
    await eng.async_run()
    await eng.async_run()
    assert sent == [] and eng.data["notified_for"] < tomorrow.isoformat()
    assert eng.data["dry_notified_for"] == tomorrow.isoformat()
    assert sum("besked for" in line for line in eng.dry_log) == 1  # written down once, not every minute
    # A failing service: not sent, tried again.
    real = eng.call

    async def failing(domain, service, data):
        return False if domain == "notify" else await real(domain, service, data)

    monkeypatch.setattr(eng, "call", failing)
    await eng.set_dry_run(False)
    await eng.async_run()
    await hass.async_block_till_done()
    assert eng.data["notified_for"] < tomorrow.isoformat()
    monkeypatch.setattr(eng, "call", real)
    await eng.async_run()
    assert len(sent) == 1 and eng.data["notified_for"] == tomorrow.isoformat()


async def test_day_report_counts_only_when_sent(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, dry=True, calls=calls)
    await eng.send_report("2026-12-03")
    assert eng.est()["report_day"] == ""
    await eng.set_dry_run(False)
    await eng.send_report("2026-12-03")
    assert eng.est()["report_day"] == "2026-12-03" and len(calls["notify.mobile_app_example"]) == 1


# ------------------------------------------------------------------------------------------------ LOW items
async def test_answers_are_checked(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    before = dict(eng.data)
    for a in ("SPARETILSTAND_BOGUS_2026-12-24", "SPARETILSTAND_SPRING_notadate", "SPAREADV_SLUKNU:stik:switch.unknown",
              "SPAREADV_HACK:" + CONSOLE):
        hass.bus.async_fire("mobile_app_notification_action", {"action": a})
    await hass.async_block_till_done()
    assert eng.data["skip_day"] == before["skip_day"] and eng.data.get("adv_run", {}) == {}
    hass.bus.async_fire("mobile_app_notification_action", {"action": "SPARETILSTAND_SPRING_2026-12-24"})
    await hass.async_block_till_done()
    assert eng.data["skip_day"] == "2026-12-24"


async def test_sluk_nu_is_bound_to_its_period(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, states={"sensor.console_power": "120"})
    await eng.async_run(periodic=True)
    await hass.async_block_till_done()
    actions = [a["action"] for a in calls["notify.mobile_app_example"][-1].data["data"]["actions"]]
    pid = eng.adv_period_id()
    assert actions[0] == f"SPAREADV_SLUKNU:{CONSOLE}@{pid}" and actions[2] == f"SPAREADV_IKKEIDAG:{CONSOLE}"
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"SPAREADV_SLUKNU:{CONSOLE}@123"})
    await hass.async_block_till_done()
    assert not eng.data["adv_run"][CONSOLE].get("now")  # from an older period: ignored
    hass.bus.async_fire("mobile_app_notification_action", {"action": actions[0]})
    await hass.async_block_till_done()
    assert eng.data["adv_run"][CONSOLE].get("now") or "switch.console" in _ids(calls["homeassistant.turn_off"])


def test_whole_day_goes_on_past_midnight():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Europe/Copenhagen")
    day0 = datetime(2026, 12, 3, tzinfo=tz)
    s = P.parse_price_list(price_list(day0, 48, lambda t: 9.0 if (t.day == 3 and t.hour >= 22) or (t.day == 4 and t.hour < 2)
                                      else 2.0))
    plan = P.build_plan(s, P.PlanSettings(limit=5, min_hours=4, always=8, when="Hele dagen"), tz)["perioder"]
    assert len(plan) == 1 and plan[0]["start"].startswith("2026-12-03T00:00") and plan[0]["slut"].startswith("2026-12-04T02:00")
    assert P.time_span(plan[0]["start"], plan[0]["slut"]) == "hele dagen og til kl. 02.00 natten efter"
    assert P.time_span("2026-12-03T00:00:00+01:00", "2026-12-04T00:00:00+01:00") == "hele dagen"


async def test_preheat_put_back_when_the_climate_answers_again(hass, calls, monkeypatch):  # noqa: F811
    import time

    from custom_components.sparetilstand.plan import _iso

    set_world(hass)
    opts = {**OPTIONS, "preheat_climates": ["climate.bedroom"], "preheat_degrees": 1.0, "preheat_hours": 2}
    hass.states.async_set("climate.bedroom", "heat", {"temperature": 21.0})
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    now = time.time()
    tz = dt_util.get_default_time_zone()
    eng.plan = {"perioder": [{"start": _iso(now + 3600, tz), "slut": _iso(now + 7200, tz), "kor": True, "dag": "x",
                              "niveauer": []}], "dyre": []}
    monkeypatch.setattr(eng, "compute_plan", lambda: None)
    eng.data["auto"] = True
    await eng.set_option("preheat_on", True)
    await eng.handle_preheat()
    hass.states.async_set("climate.bedroom", "unavailable")
    eng.plan["perioder"][0]["start"] = _iso(now - 10, tz)
    n = len(calls["climate.set_temperature"])
    await eng.handle_preheat()
    assert len(calls["climate.set_temperature"]) == n and "climate.bedroom" in eng.data["preheat"]
    hass.states.async_set("climate.bedroom", "heat", {"temperature": 22.0})
    await eng.handle_preheat()
    assert calls["climate.set_temperature"][-1].data == {"entity_id": "climate.bedroom", "temperature": 21.0}
    assert eng.data["preheat"] == {}


async def test_adaptive_lighting_parts_only_put_back_if_unchanged(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    reg = er.async_get(hass)
    al = reg.async_get_or_create("switch", "adaptive_lighting", "stue", suggested_object_id="adaptive_lighting_stue").entity_id
    hass.states.async_set(al, "on")
    hass.states.async_set("switch.plain", "on")
    parts = [{"id": "al", "entity": al, "value": "off", "levels": ["Let", "Mellem", "Fuld"]},
             {"id": "pl", "entity": "switch.plain", "value": "off", "levels": ["Let", "Mellem", "Fuld"]}]
    _, eng = await setup(hass, monkeypatch, options=dict(OPTIONS, custom_parts=parts), calls=calls)
    assert eng.parts["custom_al"].only_if_unchanged() and not eng.parts["custom_pl"].only_if_unchanged()
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    hass.states.async_set(al, "on")  # another automation switched AL on again during the period
    hass.states.async_set("switch.plain", "off")
    put_back = []
    for k in ("custom_al", "custom_pl"):
        part = eng.parts[k]

        async def _pb(prev, _k=k):
            put_back.append(_k)
            return True

        monkeypatch.setattr(part, "_put_back", _pb)
    await eng.set_on(False)
    await eng.async_run()
    assert put_back == ["custom_pl"]
    reg.async_get_or_create("switch", "adaptive_lighting", "new", suggested_object_id="al_new")
    hass.states.async_set("switch.al_new", "on")
    res = await hass.services.async_call(DOMAIN, "tilfoej_enhed", {"entity_id": "switch.al_new"}, blocking=True,
                                         return_response=True)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await hass.async_block_till_done()
    cfg = next(c for c in entry.options["custom_parts"] if c["entity"] == "switch.al_new")
    assert res["del"] and cfg["only_if_unchanged"] is True and cfg["no_power"] is True


async def test_decoration_lights_stay_off_in_daylight(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    hass.states.async_set("sun.sun", "above_horizon")
    n = len(calls["homeassistant.turn_on"])
    await eng.set_on(False)
    await eng.async_run()
    back = _ids(calls["homeassistant.turn_on"][n:])
    assert "input_boolean.decor_auto" in back and "light.outdoor_spot" not in back


async def test_totals_use_state_class_total(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    await setup(hass, monkeypatch, calls=calls)
    for e in ("sensor.sparetilstand_sparet_i_alt",):
        assert hass.states.get(e).attributes["state_class"] == "total"
    parts = [s for s in hass.states.async_all("sensor") if s.entity_id.startswith("sensor.sparetilstand_sparet_")
             and s.entity_id.endswith(("_kr", "_kwh"))]
    assert all(s.attributes.get("state_class") == "total" for s in parts)


async def test_no_room_blocked_in_dry_run(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    ar.async_get(hass).async_create("Stue")
    _, eng = await setup(hass, monkeypatch, dry=True, options=dict(OPTIONS, dim_areas=["stue"]), calls=calls)
    await eng.set_option("level", "Fuld")
    await eng.set_cell("rum:stue", "Fuld", "slukket")
    await eng.set_on(True)
    await eng.async_run()
    assert eng.blocked_rooms() == []
    eng.data["dry_run"] = False
    assert eng.blocked_rooms() == ["stue"]


# ------------------------------------------------------------------------------------------------ HA side: ambient per room
async def test_ambient_off_only_in_common_rooms(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    areas = ar.async_get(hass)
    areas.async_create("Stue")
    areas.async_create("Kid1")
    amb = ["input_boolean.ambient_global", "input_boolean.ambient_kid1", "input_boolean.ambient_stue"]
    for e in amb:
        hass.states.async_set(e, "on")
    opts = dict(OPTIONS, light_ambient=amb, dim_areas=["stue"])
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    assert eng.entity_area("input_boolean.ambient_kid1") == "kid1" and eng.entity_area("input_boolean.ambient_global") is None
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await eng.async_run()
    off = _ids(calls["homeassistant.turn_off"])
    assert "input_boolean.ambient_global" in off and "input_boolean.ambient_stue" in off
    assert "input_boolean.ambient_kid1" not in off  # a child's room keeps its night light
    await eng.set_on(False)
    await eng.async_run()
    eng.options["light_ambient_rooms"] = ["kid1"]
    assert eng.ambient_may_off("input_boolean.ambient_kid1") and not eng.ambient_may_off("input_boolean.ambient_stue")


async def test_period_over_midnight_goes_on_when_the_sensor_rolls_over(hass, calls, monkeypatch, freezer):  # noqa: F811
    """At midnight the sensor's "today" list becomes the new day: yesterday's prices from the cache keep the period
    22-02 whole (4 h), so it is not cut to 00-02 (2 h, too short) and switched off."""
    freezer.move_to(dt_util.now().replace(hour=23, minute=0, second=0, microsecond=0))
    now = dt_util.now()
    day0 = now.replace(hour=0)
    fn = lambda s: 9.0 if s >= day0 + timedelta(hours=22) and s < day0 + timedelta(hours=26) else 2.0  # noqa: E731
    hass.states.async_set(PRICE, "2.0", {"prices": price_list(day0, 48, fn)})
    _, eng = await setup(hass, monkeypatch, calls=calls)
    eng.data["auto"] = True
    eng.data["numbers"]["altid_over"] = 50.0
    await eng.async_run()
    assert eng.data["on"]
    freezer.move_to(now + timedelta(hours=2))  # 01.00: the sensor now lists the new day only
    hass.states.async_set(PRICE, "2.0", {"prices": price_list(day0 + timedelta(days=1), 24, fn)})
    await eng.async_run()
    assert eng.data["on"] and P.hhmm(eng.current_block()["start"]) == "22.00"
    assert all(P.ts(p["slut"]) > dt_util.start_of_local_day().timestamp() for p in eng.plan["perioder"])
