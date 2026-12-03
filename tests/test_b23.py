"""0.1.0b23: the log book (what was switched off/on/put back/switched on by hand/asked/answered, when, by whom and
why – last 7 days, filter per device) and the month report (saved per month in kr + kWh from b18's real savings,
top devices, measured vs. not counted; in the card and as a phone message on the 1st, can be switched off)."""

from __future__ import annotations

import time
from datetime import datetime

from homeassistant.core import Context
from homeassistant.util import dt as dt_util

from custom_components.sparetilstand import logbook as L
from custom_components.sparetilstand import report as R
from custom_components.sparetilstand.const import DOMAIN

from .test_b11_confirm import CONSOLE, run, start
from .test_b21 import _expensive_now
from .test_engine import calls, set_world, setup  # noqa: F401


def _lines(eng, kind=None):
    return [e for e in eng.data["logbog"] if kind is None or e["type"] == kind]


def _local(y, m, d, h=12, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=dt_util.get_default_time_zone())


# ---------------------------------------------------------------------------------------------- log book: pure parts
def test_kind_of_service_calls():
    assert L.kind_of("homeassistant", "turn_off", {"entity_id": ["switch.a"]}, False) == L.K_OFF
    assert L.kind_of("climate", "set_hvac_mode", {"entity_id": "climate.x", "hvac_mode": "off"}, False) == L.K_OFF
    assert L.kind_of("climate", "set_temperature", {"entity_id": "climate.x", "temperature": 18}, False) == L.K_DOWN
    assert L.kind_of("light", "turn_on", {"entity_id": "light.a", "brightness_pct": 30}, False) == L.K_DOWN
    assert L.kind_of("scene", "turn_on", {"entity_id": "scene.a"}, False) == L.K_ON
    assert L.kind_of("select", "select_option", {"entity_id": "select.a", "option": "x"}, False) == L.K_CHANGED
    assert L.kind_of("homeassistant", "turn_on", {"entity_id": "switch.a"}, True) == L.K_BACK
    # Messages, speech and helper calls are not lines of their own.
    assert L.kind_of("notify", "mobile_app_x", {"message": "x"}, False) is None
    assert L.kind_of("media_player", "play_media", {"entity_id": "media_player.a"}, False) is None
    assert L.kind_of("scene", "create", {"scene_id": "x", "entity_id": "light.a"}, False) is None
    assert L.kind_of("homeassistant", "turn_off", {}, False) is None


async def test_same_thing_again_is_counted_and_old_lines_go(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    lb = eng.logbook
    now = time.time()
    lb.add(L.K_OFF, "Sparer", ["switch.a"], now=now - 8 * 86400)
    lb.add(L.K_OFF, "Sparer", ["switch.a"], now=now - 60)
    lb.add(L.K_OFF, "Sparer", ["switch.a"], now=now)
    lb.add(L.K_OFF, "Sparer", ["switch.b"], now=now)
    lst = eng.data["logbog"]
    assert len(lst) == 2  # the 8 days old one is gone, the repeat is counted
    assert lst[0]["n"] == 2 and lst[0]["enheder"] == ["switch.a"]
    # Filter per device, newest first.
    assert [e["enheder"] for e in lb.query("switch.b")] == [["switch.b"]]
    assert [e["enheder"] for e in lb.query()] == [["switch.b"], ["switch.a"]]
    assert {d["id"] for d in lb.devices()} == {"switch.a", "switch.b"}


# ---------------------------------------------------------------------------------------------- log book: real runs
async def test_logbook_records_saving_and_putting_back(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    on = _lines(eng, L.K_MAIN_ON)
    assert len(on) == 1 and on[0]["af"] == L.WHO_PERSON  # switched on in the test = by hand
    off = _lines(eng, L.K_OFF)
    ids = {x for e in off for x in e["enheder"]}
    assert {"switch.printer", "light.outdoor_spot", "input_boolean.decor_auto"} <= ids
    assert all(e["af"] == L.WHO_SELF and e["hvem"] == "Sparetilstand" for e in off)
    assert all(e["hvorfor"].startswith("Sparer på niveau") for e in off)
    assert any("Slukket:" in e["tekst"] for e in off)

    await eng.set_on(False)
    await eng.async_run()
    await hass.async_block_till_done()
    back = _lines(eng, L.K_BACK)
    assert {"switch.printer", "light.outdoor_spot"} <= {x for e in back for x in e["enheder"]}
    assert all(e["hvorfor"] == "Slået fra i hånden" for e in back)
    assert len(_lines(eng, L.K_MAIN_OFF)) == 1
    # The sensor shows the newest first, with a time and the devices for the filter.
    st = hass.states.get("sensor.sparetilstand_logbog")
    assert st is not None and int(st.state) == len(eng.data["logbog"])
    assert st.attributes["poster"][0]["type"] in (L.K_BACK, L.K_MAIN_OFF)
    assert "klokken" in st.attributes["poster"][0]
    assert any(d["id"] == "switch.printer" for d in st.attributes["enheder"])
    # The service gives every line of one device (for the card's filter).
    res = await hass.services.async_call(DOMAIN, "logbog", {"entity_id": "switch.printer"}, blocking=True,
                                         return_response=True)
    kinds = [e["type"] for e in res["poster"]]
    assert kinds[0] == L.K_BACK and L.K_OFF in kinds
    assert all("switch.printer" in e["enheder"] for e in res["poster"])


async def test_dry_run_writes_no_lines(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, dry=True)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    assert eng.data["logbog"] == []


async def test_person_named_on_main_switch_and_override(hass, calls, monkeypatch, hass_admin_user):  # noqa: F811
    set_world(hass)
    hass.states.async_set("person.example", "home", {"user_id": hass_admin_user.id, "friendly_name": "Eksempel"})
    _, eng = await setup(hass, monkeypatch)
    await eng.set_option("level", "Let")
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.sparetilstand"}, blocking=True,
                                   context=Context(user_id=hass_admin_user.id))
    await eng.async_run(periodic=True)
    await hass.async_block_till_done()
    on = _lines(eng, L.K_MAIN_ON)
    assert on and on[-1]["hvem"] == "Eksempel" and on[-1]["af"] == L.WHO_PERSON
    # The printer was switched off; the person switches it on again by hand.
    assert "switch.printer" in {x for e in _lines(eng, L.K_OFF) for x in e["enheder"]}
    hass.states.async_set("switch.printer", "off")
    await eng.async_run(periodic=True)
    await hass.async_block_till_done()
    hass.states.async_set("switch.printer", "on", context=Context(user_id=hass_admin_user.id))
    await hass.async_block_till_done()
    ov = _lines(eng, L.K_OVERRIDE)
    assert ov and ov[-1]["enheder"] == ["switch.printer"] and ov[-1]["hvem"] == "Eksempel"
    assert "slukkes ikke igen" in ov[-1]["hvorfor"]
    # Switched on by an automation (no user): "udefra".
    eng.logbook.on_override("switch.other", Context())
    assert _lines(eng, L.K_OVERRIDE)[-1]["af"] == L.WHO_OTHER


async def test_plan_start_and_end_are_by_sparetilstand(hass, calls, monkeypatch):  # noqa: F811
    _expensive_now(hass)
    _, eng = await setup(hass, monkeypatch)
    await eng.set_option("auto", True)
    await eng.async_run()
    await hass.async_block_till_done()
    assert eng.data["on"] and eng.data["source"] == "plan"
    on = _lines(eng, L.K_MAIN_ON)
    assert on[-1]["af"] == L.WHO_SELF and on[-1]["hvorfor"] == L.SOURCE_WHY["plan"]
    # A pause from the card: one line "Pause", and what is put back says why.
    await eng.pause(1, by="kort")
    await hass.async_block_till_done()
    p = _lines(eng, L.K_PAUSE)
    assert len(p) == 1 and p[0]["tekst"].startswith("Pause til kl.")
    assert all(e["hvorfor"] == L.SOURCE_WHY["pause"] for e in _lines(eng, L.K_BACK))
    await eng.resume()
    assert len(_lines(eng, L.K_RESUME)) == 1


async def test_asked_and_answered_are_written(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, states={"sensor.console_power": "120"})
    await run(hass, eng)
    asked = _lines(eng, L.K_ASKED)
    assert len(asked) == 1 and asked[0]["enheder"] == ["switch.console"] and asked[0]["af"] == L.WHO_SELF
    await eng.adv_answer(CONSOLE, "LADKOER")
    ans = _lines(eng, L.K_ANSWERED)
    assert len(ans) == 1 and "Lad den køre" in ans[0]["tekst"] and ans[0]["hvorfor"] == "Svar fra kortet"
    await eng.adv_answer(CONSOLE, "UDSAET", eng.adv_period_id())
    assert _lines(eng, L.K_ANSWERED)[-1]["hvorfor"] == "Svar fra telefonen"


# ---------------------------------------------------------------------------------------------- month report
def _acc(kwh, kr):
    return {"day": "", "d_kwh": 0.0, "d_kr": 0.0, "t_kwh": kwh, "t_kr": kr}


async def _month_eng(hass, monkeypatch, calls):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    rows = list(eng.row_sources())
    assert len(rows) >= 2
    return eng, rows


async def test_month_report_counts_from_the_month_start(hass, calls, monkeypatch):  # noqa: F811
    eng, rows = await _month_eng(hass, monkeypatch, calls)
    acc = eng.est()["acc"]
    a, b = rows[0], rows[1]
    acc[a] = _acc(10.0, 20.0)
    acc[b] = _acc(1.0, 2.0)
    eng.month.tick(_local(2026, 12, 3))  # first time: counts from today
    m = eng.data["maaned"]
    assert m["cur"] == "2026-12" and m["fra"] == "2026-12-03"
    acc[a] = _acc(14.0, 30.5)
    # An open session counts too (b18: baseline minus measured).
    acc[b] = {**_acc(1.0, 2.0), "s": {"b": 2.0, "a": 1.0, "bk": 6.0, "ak": 3.0, "ts": 0, "start": 0}}
    cur = eng.month.current()
    assert cur["kr"] == 13.5 and cur["kwh"] == 5.0
    assert [x["id"] for x in cur["enheder"]] == [a, b]
    assert cur["linjer"][0].startswith("Fra 3. december 2026 til nu")
    assert "Mest sparet:" in cur["linjer"][1]
    # The month ends: the report is kept and the new month starts from the totals at that time.
    eng.month.tick(_local(2027, 1, 1, 0, 1))
    m = eng.data["maaned"]
    assert m["cur"] == "2027-01" and m["fra"] is None
    dec = m["hist"][-1]
    assert dec["maaned"] == "2026-12" and dec["faerdig"] and dec["kr"] == 13.5 and dec["navn"] == "december 2026"
    acc[a] = _acc(15.0, 32.5)
    jan = eng.month.current()
    assert jan["kr"] == 2.0 and jan["linjer"][0].startswith("Indtil nu i januar 2027")
    st = hass.states.get("sensor.sparetilstand_maanedsrapport")
    assert st is not None


async def test_month_message_on_the_first_once_and_can_be_off(hass, calls, monkeypatch):  # noqa: F811
    eng, rows = await _month_eng(hass, monkeypatch, calls)
    acc = eng.est()["acc"]
    acc[rows[0]] = _acc(0.0, 0.0)
    eng.month.tick(_local(2026, 12, 3))
    acc[rows[0]] = _acc(3.0, 7.25)
    eng.month.tick(_local(2027, 1, 1, 0, 5))
    await hass.async_block_till_done()
    assert not calls["notify.mobile_app_example"]  # not at night
    eng.month.tick(_local(2027, 1, 1, 9, 30))
    await hass.async_block_till_done()
    sent = [c for c in calls["notify.mobile_app_example"] if c.data.get("title") == "Sparetilstand i december 2026"]
    assert len(sent) == 1
    assert "7,25 kr" in sent[0].data["message"]
    d = sent[0].data["data"]
    assert d["notification_icon"] == R.REPORT_ICON and d["notification_icon_color"] == "white" and d["color"]
    eng.month.tick(_local(2027, 1, 1, 10, 0))
    await hass.async_block_till_done()
    assert len([c for c in calls["notify.mobile_app_example"] if c.data.get("title", "").startswith("Sparetilstand i ")]) == 1
    # Switched off: no message next month.
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.sparetilstand_maanedsrapport"},
                                   blocking=True)
    assert eng.data["month_report"] is False
    eng.month.tick(_local(2027, 2, 1, 9, 30))
    await hass.async_block_till_done()
    assert not [c for c in calls["notify.mobile_app_example"] if c.data.get("title") == "Sparetilstand i januar 2027"]
    assert eng.data["maaned"]["hist"][-1]["maaned"] == "2027-01"  # still kept for the card


async def test_month_report_service_and_not_counted(hass, calls, monkeypatch):  # noqa: F811
    eng, rows = await _month_eng(hass, monkeypatch, calls)
    eng.month.tick(_local(2026, 12, 1))
    res = await hass.services.async_call(DOMAIN, "maanedsrapport", {}, blocking=True, return_response=True)
    assert res["denne_maaned"]["maaned"] == "2026-12" and res["push"] is True
    assert res["denne_maaned"]["linjer"][0].startswith("Indtil nu i december 2026")  # from the 1st: the whole month
    # Rows without a meter are listed as not counted (same rule as Sparet i dag).
    srcs = eng.row_sources()
    nc = [r for r, v in srcs.items() if not v["ids"] and not eng.no_power(r)]
    if nc:
        assert res["denne_maaned"]["ikke_maalt"]


def test_build_texts():
    rows = {"a": {"navn": "Varmepumper", "kr": 12.5, "kwh": 3.0, "maalt": True, "beregnet": False},
            "b": {"navn": "Lys", "kr": 2.0, "kwh": 1.0, "maalt": True, "beregnet": True},
            "c": {"navn": "Tom", "kr": 0.0, "kwh": 0.0, "maalt": True, "beregnet": False}}
    rep = R.build("2026-11", rows, ["Pynt"], None, done=True)
    assert rep["kr"] == 14.5 and [x["navn"] for x in rep["enheder"]] == ["Varmepumper", "Lys"]
    assert rep["linjer"][0] == "I november 2026 har Sparetilstand sparet ca. 14,50 kr (4 kWh)."
    assert rep["linjer"][1] == "Mest sparet: Varmepumper 12,50 kr og Lys 2,00 kr."
    assert "Målt med en rigtig måler: 12,50 kr" in rep["linjer"][2]
    assert rep["linjer"][3] == "Ikke talt med (ingen måler): Pynt."
    empty = R.build("2026-11", {}, [], None)
    assert empty["linjer"] == ["Indtil nu i november 2026 er der ikke sparet noget, der kan måles."]
