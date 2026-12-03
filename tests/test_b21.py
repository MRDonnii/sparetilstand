"""0.1.0b21: pause (1-4 hours / rest of the day, survives a restart, plan goes on by itself), skip a period, lock the
level for a day, the plan for tomorrow, the start message with pause buttons, the answer buttons "Sluk nu" /
"30 min mere" / "Lad den køre" (phone + card), one robust action handler – and the heat pump standby fix."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.util import dt as dt_util

from custom_components.sparetilstand.const import DOMAIN

from .test_b11_confirm import CONSOLE, asks, offs, run, start
from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401


def _expensive_now(hass):
    now = dt_util.now()
    a, b = now - timedelta(hours=1), now + timedelta(hours=5)
    set_world(hass, price_fn=lambda s: 9.0 if a <= s < b else 2.0)


async def _running(hass, monkeypatch, calls, options=None):  # noqa: F811
    _expensive_now(hass)
    entry, eng = await setup(hass, monkeypatch, calls=calls, options=options)
    await eng.set_option("level", "Let")
    await eng.set_option("auto", True)
    await eng.async_run()
    await hass.async_block_till_done()
    assert eng.data["on"] is True and eng.data["source"] == "plan"
    return entry, eng


def _starts(calls):  # noqa: F811
    return [c for c in calls["notify.mobile_app_example"] if c.data.get("title") == "Sparetilstand er i gang"]


# ---------------------------------------------------------------- heat pump standby (fix from the brother's "0,01")
async def test_stopped_heat_pump_without_supply_saves_nothing(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    opts = {**OPTIONS, "heat_pumps": [{"climate": "climate.heat_pump_living", "power": "sensor.heat_pump_living_power"}]}
    hass.states.async_set("climate.heat_pump_living", "off", {"temperature": 22})
    hass.states.async_set("sensor.heat_pump_living_power", "3.7")
    _, eng = await setup(hass, monkeypatch, calls=calls, options=opts)
    hass.states.async_set("climate.heat_pump_living", "off", {"temperature": 22})
    hass.states.async_set("sensor.heat_pump_living_power", "3.7")
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await eng.async_run()
    v = eng.data["saved"]["varme"]
    assert v["w"] == 0.0 and v["wd"] == 0.0
    assert eng.parts["varme"].watts(v) == (0.0, 0.0)


async def test_stopped_heat_pump_with_supply_saves_its_standby(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    hass.states.async_set("climate.heat_pump_living", "off", {"temperature": 22})
    hass.states.async_set("sensor.heat_pump_living_power", "3.7")
    hass.states.async_set("switch.heat_pump_living_supply", "on")
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await eng.async_run()
    assert eng.data["saved"]["varme"]["w"] == 3.7


# ---------------------------------------------------------------- pause
async def test_pause_puts_back_survives_restart_and_plan_goes_on(hass, calls, monkeypatch):  # noqa: F811
    entry, eng = await _running(hass, monkeypatch, calls)
    assert "pynt" in eng.data["saved"]
    res = await hass.services.async_call(DOMAIN, "pause", {"timer": 1}, blocking=True, return_response=True)
    await hass.async_block_till_done()
    assert res["pause_til"]
    assert eng.data["on"] is False and eng.data["source"] == "pause"
    assert "pynt" not in eng.data["saved"]  # everything is put back at once
    assert ["light.outdoor_spot"] in [c.data["entity_id"] if isinstance(c.data["entity_id"], list) else [c.data["entity_id"]]
                                      for c in calls["homeassistant.turn_on"]]
    assert not eng.plan_active()
    assert hass.states.get("sensor.sparetilstand_tekst").state.startswith("Pause til")
    assert hass.states.get("switch.sparetilstand").attributes["pause_til"]
    dele = hass.states.get("sensor.sparetilstand_dele").attributes
    assert dele["pause"]["genoptager"] == "plan" and dele["pause"]["resten_af_dagen"] is False
    # Still paused after a minute tick and after a restart (reload).
    await eng.async_run(periodic=True)
    assert eng.data["on"] is False
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    eng2 = entry.runtime_data
    eng2._started = True  # noqa: SLF001
    await eng2.async_run()
    assert eng2.data["on"] is False and eng2.pause_info() is not None
    # The pause time is over: the plan goes on by itself.
    eng2.data["pause"]["til"] = dt_util.now().timestamp() - 5
    eng2.data["pause_until"] = eng2.data["pause"]["til"]
    await eng2.async_run()
    assert eng2.data["on"] is True and eng2.data["source"] == "plan"
    assert eng2.data["pause"] is None and eng2.data["pause_until"] == 0.0


async def test_resume_now_and_rest_of_day(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await _running(hass, monkeypatch, calls)
    until = await eng.pause(rest_of_day=True)
    midnight = dt_util.start_of_local_day(dt_util.now() + timedelta(days=1)).timestamp()
    assert abs(until - midnight) < 2
    assert "resten af dagen" in eng.status_text()
    await hass.services.async_call(DOMAIN, "genoptag", {}, blocking=True)
    await hass.async_block_till_done()
    await eng.async_run()
    assert eng.data["on"] is True and eng.data["pause"] is None
    # timer 0 also ends a pause
    await eng.pause(2)
    await hass.services.async_call(DOMAIN, "pause", {"timer": 0}, blocking=True, return_response=True)
    await hass.async_block_till_done()
    await eng.async_run()
    assert eng.data["on"] is True


async def test_pause_of_a_mode_switched_on_by_hand_switches_it_on_again(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)  # cheap: no plan period
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    await eng.pause(1)
    assert eng.data["on"] is False and eng.data["pause"]["manuel"] is True
    eng.data["pause"]["til"] = dt_util.now().timestamp() - 1
    await eng.async_run()
    assert eng.data["on"] is True and eng.data["source"] == "manuel"


async def test_switch_on_by_hand_ends_the_pause(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await _running(hass, monkeypatch, calls)
    await eng.pause(3)
    await eng.set_on(True)
    await eng.async_run()
    assert eng.data["on"] is True and eng.data["pause"] is None and eng.data["source"] == "plan"


# ---------------------------------------------------------------- start message + phone buttons
async def test_start_message_pause_button_and_double_tap(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await _running(hass, monkeypatch, calls)
    eng.data["adv_quiet"] = {"fra": 0, "til": 0}
    await eng.async_run()
    await hass.async_block_till_done()
    sent = _starts(calls)
    assert len(sent) == 1
    acts = sent[0].data["data"]["actions"]
    assert [a["title"] for a in acts] == ["Pause 1 time", "Pause 2 timer", "Pause resten af dagen"]
    assert sent[0].data["data"]["notification_icon"] == "mdi:leaf" and sent[0].data["data"]["tag"] == "sparetilstand_start"
    await eng.async_run()
    assert len(_starts(calls)) == 1  # once per period
    # The same tap twice (and the old iOS event) acts once.
    hass.bus.async_fire("mobile_app_notification_action", {"action": acts[1]["action"]})
    hass.bus.async_fire("ios.notification_action_fired", {"actionName": acts[1]["action"]})
    await hass.async_block_till_done()
    assert eng.data["on"] is False and eng.pause_info() is not None
    first = eng.data["pause"]["til"]
    assert abs(first - (dt_util.now().timestamp() + 7200)) < 30
    confirm = [c for c in calls["notify.mobile_app_example"] if c.data.get("title") == "Sparetilstand holder pause"]
    assert len(confirm) == 1 and confirm[0].data["data"]["actions"][0]["title"] == "Fortsæt nu"
    # "Fortsæt nu" from the message
    hass.bus.async_fire("mobile_app_notification_action", {"action": confirm[0].data["data"]["actions"][0]["action"]})
    await hass.async_block_till_done()
    await eng.async_run()
    assert eng.data["on"] is True


async def test_pause_button_from_an_old_period_is_ignored(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await _running(hass, monkeypatch, calls)
    hass.bus.async_fire("mobile_app_notification_action", {"action": "SPAREPAUSE_1@123"})
    hass.bus.async_fire("mobile_app_notification_action", {"action": "SPAREPAUSE_9@123"})
    await hass.async_block_till_done()
    assert eng.data["on"] is True and eng.data.get("pause") is None


async def test_no_start_message_in_quiet_hours_or_when_off(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await _running(hass, monkeypatch, calls)
    n = len(_starts(calls))
    h = dt_util.now().hour
    eng.data["adv_quiet"] = {"fra": h, "til": (h + 1) % 24}
    eng.data["start_msg_for"] = 0
    await eng.async_run()
    assert len(_starts(calls)) == n
    await eng.set_option("start_msg", False)
    eng.data["adv_quiet"] = {"fra": 0, "til": 0}
    await eng.async_run()
    assert len(_starts(calls)) == n
    assert hass.states.get("switch.sparetilstand_startbesked").state == "off"


# ---------------------------------------------------------------- skip a period / lock the level / tomorrow
async def test_skip_running_period_and_undo(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await _running(hass, monkeypatch, calls)
    pid = eng.current_block()["id"]
    await hass.services.async_call(DOMAIN, "spring_periode", {"start": pid}, blocking=True)
    await hass.async_block_till_done()
    await eng.async_run()
    assert eng.data["on"] is False
    per = hass.states.get("sensor.sparetilstand_plan").attributes["perioder"]
    assert any(p["id"] == pid and p["sprunget_over"] for p in per)
    await hass.services.async_call(DOMAIN, "spring_periode", {"start": pid, "spring": False}, blocking=True)
    await hass.async_block_till_done()
    await eng.async_run()
    assert eng.data["on"] is True


async def test_lock_level_and_plan_for_tomorrow(hass, calls, monkeypatch, freezer):  # noqa: F811
    freezer.move_to(dt_util.now().replace(hour=14, minute=0))
    tomorrow = (dt_util.now() + timedelta(days=1)).date()
    set_world(hass, price_fn=lambda s: (12.0 if s.hour >= 17 else 7.0) if s.date() == tomorrow and 7 <= s.hour < 21 else 2.0)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("level", "Automatisk efter pris")
    await eng.set_option("auto", True)
    await eng.async_run()
    t = hass.states.get("sensor.sparetilstand_plan").attributes["i_morgen"]
    assert t["dag"] == tomorrow.isoformat() and t["dato"].endswith(("januar", "februar", "marts", "april", "maj", "juni",
                                                                     "juli", "august", "september", "oktober",
                                                                     "november", "december"))
    assert len(t["perioder"]) == 1 and t["perioder"][0]["korer"] is True
    assert len(t["perioder"][0]["niveauer"]) >= 2 and all(x["farve"] for x in t["perioder"][0]["niveauer"])
    assert t["niveau_enheder"] and [x["id"] for x in t["kan_laase"]] == ["Let", "Mellem", "Fuld"]
    assert t["tekst"].startswith("Kl. 07.00")
    # The day-before message names what each level switches off.
    msg = [c for c in calls["notify.mobile_app_example"] if c.data.get("title") == "Dyr strøm i morgen"][0].data["message"]
    assert "automatisk efter prisen" in msg and "pynt" in msg.lower()
    # Lock tomorrow at Let: one level for the whole period.
    await hass.services.async_call(DOMAIN, "laas_niveau", {"niveau": "Let"}, blocking=True)
    await hass.async_block_till_done()
    await eng.async_run()
    t = hass.states.get("sensor.sparetilstand_plan").attributes["i_morgen"]
    assert t["laast_niveau"] == "Let" and [x["niveau"] for x in t["perioder"][0]["niveauer"]] == ["Let"]
    built = eng.build_message(tomorrow.isoformat())
    assert "låst for dagen" in built[1]
    # Tomorrow, inside the period, the lock wins over the price.
    freezer.move_to(dt_util.now().replace(hour=18) + timedelta(days=1))
    await eng.async_run()
    assert eng.data["on"] is True and eng.data["active_level"] == "Let"
    # Remove the lock: by the price again.
    await hass.services.async_call(DOMAIN, "laas_niveau", {"dato": tomorrow.isoformat(), "niveau": ""}, blocking=True)
    await hass.async_block_till_done()
    await eng.async_run()
    assert eng.data["active_level"] == "Fuld"


async def test_skip_tomorrow_period_drops_its_saving(hass, calls, monkeypatch, freezer):  # noqa: F811
    freezer.move_to(dt_util.now().replace(hour=14, minute=0))
    tomorrow = (dt_util.now() + timedelta(days=1)).date()
    set_world(hass, price_fn=lambda s: 9.0 if s.date() == tomorrow and 7 <= s.hour < 21 else 2.0)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("auto", True)
    await eng.async_run()
    pid = eng.tomorrow["perioder"][0]["id"]
    await eng.skip_period(pid)
    await eng.async_run()
    p = eng.tomorrow["perioder"][0]
    assert p["sprunget_over"] is True and p["korer"] is False and eng.tomorrow["forventet_kr"] is None
    assert eng.tomorrow["tekst"] == ""


# ---------------------------------------------------------------- answer buttons
async def test_thirty_minutes_more_asks_again(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, states={"sensor.console_power": "120"})
    await run(hass, eng)
    assert len(asks(calls)) == 1
    q = hass.states.get("sensor.sparetilstand_dele").attributes["spoergsmaal"]
    assert q[0]["del"] == CONSOLE and [k["titel"] for k in q[0]["knapper"]] == ["Sluk nu", "30 min mere", "Lad den køre"]
    act = asks(calls)[0].data["data"]["actions"][1]["action"]
    hass.bus.async_fire("mobile_app_notification_action", {"action": act})
    await hass.async_block_till_done()
    await run(hass, eng)
    st = eng.data["adv_run"][CONSOLE]
    assert st.get("snooze") and eng.adv_row_info(CONSOLE)["status"] == "udsat"
    clears = [c for c in calls["notify.mobile_app_example"] if c.data.get("message") == "clear_notification"]
    assert clears and clears[0].data["data"]["tag"].startswith("sparetilstand_adv_")
    # Idle meanwhile: still left on (30 more minutes were asked for).
    hass.states.async_set("sensor.console_power", "3")
    for _ in range(2):
        eng.data["saved"]["stik"]["wait_t"] = eng.data["saved"]["stik"].get("wait_t", 0) - 120
        await run(hass, eng)
    assert "switch.console" not in offs(calls)
    # 30 minutes later, in use again: asked again (phone + speaker).
    hass.states.async_set("sensor.console_power", "120")
    eng.data["adv_run"][CONSOLE]["snooze"] = dt_util.now().timestamp() - 1
    await run(hass, eng)
    assert len(asks(calls)) == 2 and "switch.console" not in offs(calls)
    assert len(calls["media_player.play_media"]) == 2


async def test_card_answers_let_it_run_and_sluk_nu(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, states={"sensor.console_power": "120"})
    await run(hass, eng)
    await hass.services.async_call(DOMAIN, "svar_spoergsmaal", {"del": CONSOLE, "svar": "ladkoer"}, blocking=True)
    await hass.async_block_till_done()
    await run(hass, eng)
    assert eng.data["adv_run"][CONSOLE].get("skip")
    assert hass.states.get("sensor.sparetilstand_dele").attributes["spoergsmaal"] == []
    for _ in range(2):
        await run(hass, eng)
    assert len(asks(calls)) == 1 and "switch.console" not in offs(calls)


async def test_card_answer_sluk_nu(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, states={"sensor.console_power": "120"})
    await run(hass, eng)
    await hass.services.async_call(DOMAIN, "svar_spoergsmaal", {"del": CONSOLE, "svar": "SLUKNU"}, blocking=True)
    await hass.async_block_till_done()
    await run(hass, eng)
    assert "switch.console" in offs(calls)


async def test_old_buttons_still_work(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, states={"sensor.console_power": "120"})
    await run(hass, eng)
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"SPAREADV_IKKEIDAG:{CONSOLE}"})
    await hass.async_block_till_done()
    assert eng.data["adv_run"][CONSOLE].get("skip")


# ---------------------------------------------------------------- "Start nu – til strømmen er billig"
async def test_start_until_cheap(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass, price_fn=lambda s: 9.0)  # expensive all day, but no plan (auto off)
    entry, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("level", "Let")
    await hass.services.async_call(DOMAIN, "start_til_billig", {}, blocking=True)
    await hass.async_block_till_done()
    await eng.async_run()
    assert eng.data["on"] is True and eng.data["until_cheap"] is True
    assert "kører til strømmen er billig" in hass.states.get("sensor.sparetilstand_tekst").state
    assert hass.states.get("switch.sparetilstand").attributes["til_billig"] is True
    # survives a restart
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    eng = entry.runtime_data
    eng._started = True  # noqa: SLF001
    await eng.async_run()
    assert eng.data["on"] is True and eng.data["until_cheap"] is True
    # the price drops under the limit: off by itself, everything put back
    set_world(hass, price_fn=lambda s: 2.0)
    await eng.async_run()
    assert eng.data["on"] is False and eng.data["until_cheap"] is False and eng.data["source"] == "billig"
    assert "pynt" not in eng.data["saved"]


async def test_until_cheap_ends_when_switched_off_by_hand(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass, price_fn=lambda s: 9.0)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.start_until_cheap()
    await eng.async_run()
    await eng.set_on(False)
    await eng.async_run()
    assert eng.data["until_cheap"] is False
    await eng.set_on(True)  # a plain start by hand: no "til billig"
    set_world(hass, price_fn=lambda s: 2.0)
    await eng.async_run()
    assert eng.data["on"] is True


# ---------------------------------------------------------------- a preset scene with only a light group
async def test_room_scene_with_only_a_light_group(hass, calls, monkeypatch):  # noqa: F811
    from pytest_homeassistant_custom_component.common import async_mock_service

    set_world(hass)
    scene_on = async_mock_service(hass, "scene", "turn_on")
    _, eng = await setup(hass, monkeypatch, dry=False, calls=calls)
    hass.states.async_set("sun.sun", "below_horizon")
    hass.states.async_set("light.wc_spot", "off", {"entity_id": ["light.wc_2", "light.wc_3"]})
    hass.states.async_set("light.wc_2", "off")
    hass.states.async_set("light.wc_3", "off")
    hass.states.async_set("scene.sparetilstand_wc", "2026-12-03", {"entity_id": ["light.wc_spot"], "id": "swc"})
    await eng.set_profile("wc", {"lys": ["light.wc_spot"], "pct": 10, "niveauer": ["Let", "Mellem", "Fuld"]})
    await eng.set_option("profiles_on", True)
    await eng.set_option("level", "Automatisk efter pris")
    await eng.set_on(True)
    await eng.async_run()
    monkeypatch.setattr(eng.light_guard, "scene_wants_light", lambda _s: True)
    for targets in (None, {}):  # no per-lamp targets (provider scene) or none found for the group
        monkeypatch.setattr(eng.light_guard, "scene_targets", lambda _s, t=targets: t)
        n = len(scene_on)
        res = await eng.turn_on_room("wc")
        assert res.get("scene") == "scene.sparetilstand_wc", res
        assert sorted(res["sendt"]) == ["light.wc_2", "light.wc_3"]
        assert len(scene_on) == n + 1
    # The lamps are on: not sent again.
    hass.states.async_set("light.wc_2", "on", {"brightness": 26})
    hass.states.async_set("light.wc_3", "on", {"brightness": 26})
    n = len(scene_on)
    res = await eng.turn_on_room("wc")
    assert res["sendt"] == [] and len(scene_on) == n


async def test_scene_targets_expand_a_light_group(hass):
    from homeassistant.setup import async_setup_component

    from custom_components.sparetilstand.lightguard import LightGuard

    hass.states.async_set("light.wc_spot", "off", {"entity_id": ["light.wc_2", "light.wc_3"]})
    hass.states.async_set("light.wc_2", "off")
    hass.states.async_set("light.wc_3", "off")
    await async_setup_component(hass, "scene", {"scene": [{"name": "wc", "entities": {
        "light.wc_spot": {"state": "on", "brightness": 26}}}]})
    await hass.async_block_till_done()

    def expand(ids):
        found = set(ids)
        for e in list(ids):
            st = hass.states.get(e)
            if st and st.attributes.get("entity_id"):
                found |= expand(st.attributes["entity_id"])
        return found

    from types import SimpleNamespace
    eng = SimpleNamespace(hass=hass, _expand=expand, never_touch=set)
    assert sorted(LightGuard(eng).scene_targets("scene.wc")) == ["light.wc_2", "light.wc_3"]


async def test_fade_when_turning_on_presets(hass, calls, monkeypatch):  # noqa: F811
    """0.1.0b21: "Fade ved tænding" (default 1 s, 0-5 in half seconds) on the scene, the lamp fallback and the guard's
    retries – never on the dimming cap."""
    from pytest_homeassistant_custom_component.common import async_mock_service

    from custom_components.sparetilstand import lightprofiles as LP

    set_world(hass)
    scene_on = async_mock_service(hass, "scene", "turn_on")
    _, eng = await setup(hass, monkeypatch, dry=False, calls=calls)
    assert eng.fade_s() == 1 and hass.states.get("number.sparetilstand_fade_sek").state == "1.0"
    hass.states.async_set("sun.sun", "below_horizon")
    hass.states.async_set("scene.sparetilstand_k", "2026-12-03", {"entity_id": ["light.a"], "id": "sk"})
    from homeassistant.helpers import entity_registry as er

    hass.states.async_remove("light.a")
    assert er.async_get(hass).async_get_or_create("light", "hue", "a-uid", suggested_object_id="a").entity_id == "light.a"
    hass.states.async_set("light.a", "off")  # 0.1.0b24: a Hue lamp (others get no fade)
    await eng.set_profile("k", {"lys": ["light.a"], "pct": 10, "niveauer": ["Let", "Mellem", "Fuld"]})
    await eng.set_option("profiles_on", True)
    await eng.set_option("level", "Automatisk efter pris")
    await eng.set_on(True)
    await eng.async_run()
    await eng.turn_on_room("k")
    assert scene_on[-1].data["transition"] == 1
    await eng.set_number("fade_sek", 2.5)
    hass.states.async_set("light.a", "off")
    await eng.turn_on_room("k")
    assert scene_on[-1].data["transition"] == 2.5
    assert LP.call_groups({"pct": 10}, ["light.x"], set(), 2400, transition=eng.fade_s())[0]["transition"] == 2.5


# ---------------------------------------------------------------- Adaptive Lighting back as before
async def test_adaptive_lighting_switch_guarded_until_back(hass, calls, monkeypatch):  # noqa: F811
    from homeassistant.core import Context

    set_world(hass)
    al = "switch.adaptive_lighting_kitchen"
    hass.states.async_set(al, "on")
    parts = [{"id": "al1", "entity": al, "name": "AL køkken", "value": "off"}]
    _, eng = await setup(hass, monkeypatch, dry=False, options=dict(OPTIONS, custom_parts=parts), calls=calls)
    await eng.set_cell("custom_al1", "Let", "sluk")
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert al in [e for c in calls["homeassistant.turn_off"] for e in (c.data["entity_id"] if isinstance(c.data["entity_id"], list) else [c.data["entity_id"]])]
    hass.states.async_set(al, "off", context=Context(id=list(eng._own_ctx)[-1]))  # noqa: SLF001
    await hass.async_block_till_done()
    await eng.async_run()
    assert eng.data["al_watch"][al]["want"] == "on"
    # The period ends: put back – but the switch does not follow (stays off).
    await eng.set_on(False)
    await eng.async_run()
    eng.data["saved"].pop("custom_al1", None)  # the part gave up / finished; the guard takes over
    n = len(calls["homeassistant.turn_on"])
    eng._al_guard_t = 0  # noqa: SLF001 – five minutes later
    await eng.async_run()
    assert len(calls["homeassistant.turn_on"]) == n + 1 and calls["homeassistant.turn_on"][-1].data["entity_id"] == al
    await eng.async_run()
    assert len(calls["homeassistant.turn_on"]) == n + 1  # not again within 5 min
    hass.states.async_set(al, "on")
    eng._al_guard_t = 0  # noqa: SLF001
    await eng.async_run()
    assert al not in eng.data["al_watch"]  # back as before: no longer watched


async def test_light_profile_released_per_room_on_level_change(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, dry=False, calls=calls)
    released = []

    async def fake_al(lights, manual):
        if not manual:
            released.extend(lights)
        held = set(eng.data.get("al_manual") or [])
        eng.data["al_manual"] = sorted(held | set(lights)) if manual else sorted(held - set(lights))

    monkeypatch.setattr(eng, "_al_manual", fake_al)
    monkeypatch.setattr(eng, "profiles", lambda: {"a": {"lys": ["light.a"]}, "b": {"lys": ["light.b"]}})
    monkeypatch.setattr(eng, "profile_rooms", lambda **kw: ["a"])
    eng.data["al_manual"] = ["light.a", "light.b"]
    await eng.release_unused_profiles()
    assert released == ["light.b"] and eng.data["al_manual"] == ["light.a"]


async def test_profile_wins_over_al_row_no_ping_pong(hass, calls, monkeypatch):  # noqa: F811
    """Høj -> Let with the room's light profile in use: the room's AL switch stays off (the row says "leave" on
    Let and is "in use" by the level select) – no on/off ping-pong, no false "did not follow"."""
    from homeassistant.core import Context

    set_world(hass)
    al = "switch.adaptive_lighting_room"
    hass.states.async_set(al, "on")
    hass.states.async_set("select.level_now", "Fuld")
    parts = [{"id": "al1", "entity": al, "name": "AL rum", "value": "off",
              "busy_entity": "select.level_now", "busy_states": ["Let"]}]
    _, eng = await setup(hass, monkeypatch, dry=False, options=dict(OPTIONS, custom_parts=parts), calls=calls)
    monkeypatch.setattr(eng, "al_switches", lambda lights: {al: list(lights)})
    monkeypatch.setattr(eng, "profiles", lambda: {"room": {"lys": ["light.a"]}})
    rooms = {"v": []}
    monkeypatch.setattr(eng, "profile_rooms", lambda **kw: rooms["v"])
    eng.parts["custom_al1"]._busy_t = 0  # noqa: SLF001 – the quiet time after a start is over
    await eng.set_cell("custom_al1", "Fuld", "sluk")
    await eng.set_cell("custom_al1", "Let", "ror_ikke")
    await eng.set_option("level", "Fuld")
    await eng.set_on(True)
    await eng.async_run()

    def flips(name):
        return [c for c in calls[f"homeassistant.{name}"]
                if al in (c.data["entity_id"] if isinstance(c.data["entity_id"], list) else [c.data["entity_id"]])]

    assert len(flips("turn_off")) == 1
    hass.states.async_set(al, "off", context=Context(id=list(eng._own_ctx)[-1]))  # noqa: SLF001
    await hass.async_block_till_done()
    rooms["v"] = ["room"]  # Let uses the room's light profile
    hass.states.async_set("select.level_now", "Let")
    await eng.set_option("level", "Let")
    for _ in range(4):
        await eng.async_run(periodic=True)
    assert flips("turn_on") == [] and len(flips("turn_off")) == 1
    # The profile ends with the period: AL back as before.
    rooms["v"] = []
    await eng.set_on(False)
    await eng.async_run()
    assert len(flips("turn_on")) == 1
