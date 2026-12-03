"""0.1.0b26 point 7: Sundhedstjek – daily and before a planned period; "Alt klar" or the list; ONE message before a
planned day when something is wrong; read only."""

from __future__ import annotations

import json
from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.sparetilstand import health as H
from custom_components.sparetilstand.const import DOMAIN, LEVEL_AUTO

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401


def _health_msgs(calls):
    return [c for c in calls["notify.mobile_app_example"] if (c.data.get("data") or {}).get("tag") == H.NOTIFY_TAG]


def _price(s):
    return 9.0 if 17 <= s.hour < 20 else 2.0


async def _eng(hass, monkeypatch, freezer, hour=10, dry=False):
    freezer.move_to(dt_util.now().replace(hour=hour, minute=0, second=0, microsecond=0))
    set_world(hass, price_fn=_price)
    _, eng = await setup(hass, monkeypatch, dry=dry)
    eng.data["auto"] = True
    await eng.set_option("level", LEVEL_AUTO)
    eng.compute_plan()
    return eng


async def test_all_ready(hass: HomeAssistant, calls, monkeypatch, freezer):  # noqa: F811
    eng = await _eng(hass, monkeypatch, freezer)
    res = await hass.services.async_call(DOMAIN, "sundhedstjek", {}, blocking=True, return_response=True)
    await hass.async_block_till_done()
    assert res["ok"], res["problemer"]
    assert hass.states.get("sensor.sparetilstand_sundhed").state == "Alt klar"
    assert hass.states.get("sensor.sparetilstand_dele").attributes["sundhed"]["ok"]
    assert eng.health.view()["tjekket"] > 5


async def test_problems_listed_and_read_only(hass: HomeAssistant, calls, monkeypatch, freezer):  # noqa: F811
    eng = await _eng(hass, monkeypatch, freezer)
    hass.states.async_set("switch.console", "unavailable")
    hass.states.async_remove("switch.tv_plug")
    hass.states.async_set("sensor.heat_pump_living_power", "unknown")
    saved = json.dumps(eng.data["saved"])
    res = eng.health.run_check()
    await hass.async_block_till_done()
    kinds = {p["entity_id"]: p["slags"] for p in res["problemer"]}
    assert kinds["switch.console"] == H.KIND_DOWN
    assert kinds["switch.tv_plug"] == H.KIND_GONE
    assert kinds.get("sensor.heat_pump_living_power") == H.KIND_EMPTY
    assert hass.states.get("sensor.sparetilstand_sundhed").state == f"{len(res['problemer'])} problemer"
    assert json.dumps(eng.data["saved"]) == saved
    assert not _health_msgs(calls)  # a manual check sends no message
    assert not calls["homeassistant.turn_off"]


def test_judge_meter():
    now = dt_util.utcnow()

    class S:
        def __init__(self, state, age_h=0.0):
            self.state = state
            self.last_updated = self.last_reported = now - timedelta(hours=age_h)

    t = now.timestamp()
    assert H.judge_meter(None, t) == H.KIND_GONE
    assert H.judge_meter(S("unavailable"), t) == H.KIND_DOWN
    assert H.judge_meter(S("abc"), t) == H.KIND_EMPTY
    assert H.judge_meter(S("12.5"), t) is None
    assert H.judge_meter(S("-3"), t, "energy") == H.KIND_ODD
    assert H.judge_meter(S("90000"), t, "power") == H.KIND_ODD
    assert H.judge_meter(S("nan"), t) == H.KIND_ODD
    assert H.judge_meter(S("5", age_h=30), t) == H.KIND_STALE
    assert H.judge_meter(S("5", age_h=20), t) is None


async def test_one_message_before_the_planned_day(hass: HomeAssistant, calls, monkeypatch, freezer):  # noqa: F811
    eng = await _eng(hass, monkeypatch, freezer, hour=13)
    hass.states.async_set("switch.console", "unavailable")
    tomorrow = (dt_util.now().date() + timedelta(days=1)).isoformat()
    assert tomorrow in eng.health._planned_days()  # noqa: SLF001
    await eng.health.tick()  # 13.00: not yet the daily check
    assert not _health_msgs(calls)
    freezer.move_to(dt_util.now().replace(hour=14, minute=5))
    await eng.health.tick()
    await hass.async_block_till_done()
    msgs = _health_msgs(calls)
    assert len(msgs) == 1
    m = msgs[0].data
    assert m["data"]["notification_icon"] == H.NOTIFY_ICON and m["title"]
    assert "I morgen" in m["message"] and "svarer ikke" in m["message"]
    # Later ticks, and the check before tomorrow's period, never send a second one for the same day.
    for t in ("15:00", "23:59"):
        hh, mm = t.split(":")
        freezer.move_to(dt_util.now().replace(hour=int(hh), minute=int(mm)))
        await eng.health.tick()
    freezer.move_to(dt_util.now().replace(hour=16, minute=30) + timedelta(days=1))
    await eng.health.tick()
    await hass.async_block_till_done()
    assert len(_health_msgs(calls)) == 1
    assert eng.health.view()["grund"] in ("foer_perioden", "dagligt")


async def test_no_message_when_all_ready_or_dry_run(hass: HomeAssistant, calls, monkeypatch, freezer):  # noqa: F811
    eng = await _eng(hass, monkeypatch, freezer, hour=14)
    await eng.health.tick()
    assert eng.health.view()["ok"] and not _health_msgs(calls)
    eng2 = eng
    eng2.data["dry_run"] = True
    eng2.data["sundhed"]["dag"] = ""
    hass.states.async_set("switch.console", "unavailable")
    await eng2.health.tick()
    await hass.async_block_till_done()
    assert not _health_msgs(calls)  # the dry run only writes it down
    assert any("sundhedsbesked" in x for x in eng2.dry_log)


async def test_check_before_period(hass: HomeAssistant, calls, monkeypatch, freezer):  # noqa: F811
    eng = await _eng(hass, monkeypatch, freezer, hour=10)
    eng.data["sundhed"] = {"dag": dt_util.now().date().isoformat()}  # the daily check is done
    freezer.move_to(dt_util.now().replace(hour=16, minute=15))  # 45 min before today's 17.00 period
    hass.states.async_set("switch.console", "unavailable")
    await eng.health.tick()
    await hass.async_block_till_done()
    assert eng.health.view()["grund"] == "foer_perioden"
    msgs = _health_msgs(calls)
    assert len(msgs) == 1 and "I dag" in msgs[0].data["message"]
