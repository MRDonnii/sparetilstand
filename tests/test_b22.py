"""0.1.0b22: "Start når det er billigst" for machines (forslag 8) and "Når ingen er hjemme" per row (forslag 9)."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest
import voluptuous as vol
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from custom_components.sparetilstand.const import DOMAIN
from custom_components.sparetilstand.machines import latest_ts, machine_icon

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

DISH = "switch.dishwasher"
FRIDGE = "switch.fridge"
MACH_OPTS = {**OPTIONS, "custom_parts": [
    {"id": "dish", "entity": DISH, "name": "Opvaskemaskine", "value": "off"},
    {"id": "fridge", "entity": FRIDGE, "name": "Køleskab", "value": "off"},
]}


def _ents(call_list):
    out = []
    for c in call_list:
        e = c.data.get("entity_id")
        out += e if isinstance(e, list) else [e]
    return out


def _cheap_world(hass, a_h=3, b_h=5, base=2.0, low=0.5):
    """Prices: `base` everywhere, `low` from now+a_h to now+b_h (whole quarters)."""
    now = dt_util.now().replace(second=0, microsecond=0)
    q = now - timedelta(minutes=now.minute % 15)
    a, b = q + timedelta(hours=a_h), q + timedelta(hours=b_h)
    set_world(hass, price_fn=lambda s: low if a <= s < b else base)
    return a, b


def _hhmm(dt):
    return dt_util.as_local(dt).strftime("%H:%M")


async def _mach(hass, monkeypatch, calls, options=None):  # noqa: F811
    a, b = _cheap_world(hass)
    hass.states.async_set(DISH, "on")
    hass.states.async_set(FRIDGE, "on")
    _, eng = await setup(hass, monkeypatch, calls=calls, options=options or MACH_OPTS)
    await eng.async_run()
    return eng, a, b


# ---------------------------------------------------------------- pure helpers
def test_latest_ts_today_or_tomorrow():
    tz = dt_util.get_default_time_zone()
    now = dt_util.now().replace(hour=20, minute=0, second=0, microsecond=0)
    assert latest_ts("07:00", now.timestamp(), 120, tz) == (now + timedelta(hours=11)).timestamp()
    assert latest_ts("23.30", now.timestamp(), 120, tz) == (now + timedelta(hours=3, minutes=30)).timestamp()
    # not room for the program before 21.00 today -> tomorrow
    assert latest_ts("21:00", now.timestamp(), 120, tz) == (now + timedelta(hours=25)).timestamp()
    with pytest.raises(ValueError):
        latest_ts("25:00", now.timestamp(), 60, tz)


def test_machine_icon():
    assert machine_icon("Opvaskemaskine") == "mdi:dishwasher"
    assert machine_icon("Tørretumbler") == "mdi:tumble-dryer"
    assert machine_icon("Vaskemaskine") == "mdi:washing-machine"


# ---------------------------------------------------------------- Start når det er billigst
async def test_rows_get_the_button_but_not_the_fridge(hass, calls, monkeypatch):  # noqa: F811
    eng, _, _ = await _mach(hass, monkeypatch, calls)
    rows = {r["id"]: r for r in eng.cell_matrix()["raekker"]}
    assert rows["custom_dish"]["billigst"] == {"varighed_min": 120, "senest": "07:00", "job": None}
    assert "billigst" not in rows["custom_fridge"]
    assert "vaek" in rows["custom_dish"] and rows["custom_dish"]["vaek"] is None
    titles = [h["titel"] for h in eng.cell_matrix()["hjaelp"]]
    assert "Når ingen er hjemme" in titles and "Start når det er billigst" in titles


async def test_start_cheapest_off_waits_on_at_the_cheap_time_then_done(hass, calls, monkeypatch):  # noqa: F811
    eng, a, b = await _mach(hass, monkeypatch, calls)
    latest = dt_util.now() + timedelta(hours=8)
    res = await hass.services.async_call(DOMAIN, "start_billigst",
                                         {"del": "custom_dish", "varighed_min": 120, "senest": _hhmm(latest)},
                                         blocking=True, return_response=True)
    assert abs(dt_util.parse_datetime(res["start"]).timestamp() - a.timestamp()) < 1
    assert abs(dt_util.parse_datetime(res["slut"]).timestamp() - b.timestamp()) < 1
    assert "Starter kl." in res["tekst"] and "0,50 kr pr. kWh mod 2,00 kr nu" in res["tekst"]
    await eng.async_run()
    await hass.async_block_till_done()
    assert DISH in _ents(calls["homeassistant.turn_off"])
    j = eng.data["machine_jobs"]["custom_dish"]
    assert j["status"] == "venter"
    assert eng.data["machine_cfg"]["custom_dish"] == {"varighed_min": 120, "senest": _hhmm(latest)}
    # shown in the price graph and the card
    plan = hass.states.get("sensor.sparetilstand_plan").attributes["hvidevare_start"]
    assert plan[0]["del"] == "custom_dish" and plan[0]["plan_ikon"] == "dish"
    hass.states.async_set(DISH, "off")
    await eng.async_run()
    assert DISH not in _ents(calls["homeassistant.turn_on"])  # not yet
    j["start"] = time.time() - 5  # the cheap time has come
    await eng.async_run()
    assert DISH in _ents(calls["homeassistant.turn_on"])
    assert j["status"] == "koerer"
    hass.states.async_set(DISH, "on")
    j["slut"] = time.time() - 1
    await eng.async_run()
    assert "custom_dish" not in eng.data["machine_jobs"]


async def test_switched_on_by_hand_drops_the_plan(hass, calls, monkeypatch):  # noqa: F811
    eng, _, _ = await _mach(hass, monkeypatch, calls)
    await eng.start_cheapest("custom_dish", 60, _hhmm(dt_util.now() + timedelta(hours=8)))
    await eng.async_run()
    hass.states.async_set(DISH, "off")
    await eng.async_run()
    j = eng.data["machine_jobs"]["custom_dish"]
    assert j["set_slukket"] is True
    hass.states.async_set(DISH, "on")
    j["slukket_t"] = time.time() - 300
    n_on = len(calls["homeassistant.turn_on"])
    await eng.async_run()
    assert "custom_dish" not in eng.data["machine_jobs"]
    assert len(calls["homeassistant.turn_on"]) == n_on


async def test_cancel_and_start_now(hass, calls, monkeypatch):  # noqa: F811
    eng, _, _ = await _mach(hass, monkeypatch, calls)
    await eng.start_cheapest("custom_dish", 60, _hhmm(dt_util.now() + timedelta(hours=8)))
    await eng.async_run()
    await hass.services.async_call(DOMAIN, "annuller_billigst", {"del": "custom_dish", "start_nu": True}, blocking=True)
    assert "custom_dish" not in eng.data["machine_jobs"]
    assert DISH in _ents(calls["homeassistant.turn_on"])
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "annuller_billigst", {"del": "custom_dish"}, blocking=True)


async def test_errors(hass, calls, monkeypatch):  # noqa: F811
    eng, _, _ = await _mach(hass, monkeypatch, calls)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "start_billigst", {"del": "ventilation"}, blocking=True)
    eng.slots = []  # no prices known
    with pytest.raises(ValueError, match="ingen elpriser"):
        await eng.start_cheapest("custom_dish", 120, "07:00")
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(DOMAIN, "start_billigst", {"del": "custom_dish", "senest": "7 o'clock"}, blocking=True)
    assert not eng.data["machine_jobs"]


async def test_new_prices_move_the_start(hass, calls, monkeypatch):  # noqa: F811
    eng, a, _ = await _mach(hass, monkeypatch, calls)
    await eng.start_cheapest("custom_dish", 60, _hhmm(dt_util.now() + timedelta(hours=10)))
    await eng.async_run()
    j = eng.data["machine_jobs"]["custom_dish"]
    assert abs(j["start"] - a.timestamp()) < 1
    c, _ = _cheap_world(hass, a_h=6, b_h=7, low=0.1)  # cheaper later
    j["horisont"] = 0  # as if these prices are new
    await eng.async_run()
    assert abs(j["start"] - c.timestamp()) < 1 and j["pris"] == 0.1


async def test_job_survives_a_restart(hass, calls, monkeypatch):  # noqa: F811
    eng, _, _ = await _mach(hass, monkeypatch, calls)
    await eng.start_cheapest("custom_dish", 60, _hhmm(dt_util.now() + timedelta(hours=8)))
    await eng.async_run()
    await eng.async_save_now()
    entry = eng.entry
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.data["machine_jobs"]["custom_dish"]["status"] == "venter"


async def test_sparetilstand_leaves_a_planned_machine_alone(hass, calls, monkeypatch):  # noqa: F811
    now = dt_util.now()
    a, b = now - timedelta(hours=1), now + timedelta(hours=5)
    set_world(hass, price_fn=lambda s: 9.0 if a <= s < b else 0.5)
    hass.states.async_set(DISH, "on")
    hass.states.async_set(FRIDGE, "on")
    _, eng = await setup(hass, monkeypatch, calls=calls, options=MACH_OPTS)
    await eng.set_option("level", "Let")
    await eng.set_cell("custom_dish", "Let", "sluk")
    await eng.set_option("auto", True)
    await eng.async_run()
    assert eng.data["on"] is True and "custom_dish" in eng.data["saved"]
    assert "stik" in eng.data["saved"] and "switch.printer" in eng.data["saved"]["stik"]["off"]
    await eng.start_cheapest("custom_dish", 60, "23:59" if now.hour < 21 else "07:00")
    await eng.start_cheapest("stik:switch.printer", 60, "23:59" if now.hour < 21 else "07:00")
    await eng.async_run()
    # forgotten: the end of the period must not switch them on before their cheap time
    assert "custom_dish" not in eng.data["saved"]
    assert "switch.printer" not in (eng.data["saved"].get("stik") or {}).get("off", [])
    n_on = _ents(calls["homeassistant.turn_on"]).count(DISH)
    await eng.async_run()
    assert _ents(calls["homeassistant.turn_on"]).count(DISH) == n_on


# ---------------------------------------------------------------- Når ingen er hjemme
async def _running(hass, monkeypatch, calls):  # noqa: F811
    now = dt_util.now()
    a, b = now - timedelta(hours=1), now + timedelta(hours=5)
    set_world(hass, price_fn=lambda s: 9.0 if a <= s < b else 2.0)
    hass.states.async_set("zone.home", "2")
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("level", "Let")
    await eng.set_option("auto", True)
    await eng.async_run()
    assert eng.data["on"] is True
    return eng


async def _go_away(hass, eng, minutes_ago=40):
    hass.states.async_set("zone.home", "0")
    await eng.async_run()
    eng.data["away_since"] = time.time() - minutes_ago * 60
    await eng.async_run()


async def test_away_rules_only_after_the_delay_and_back_when_home(hass, calls, monkeypatch):  # noqa: F811
    eng = await _running(hass, monkeypatch, calls)
    assert "varme" not in eng.data["saved"] and "ventilation" not in eng.data["saved"]  # Let leaves them alone
    await hass.services.async_call(DOMAIN, "set_vaek", {"del": "varme:climate.heat_pump_living", "handling": "sluk"},
                                   blocking=True)
    await hass.services.async_call(DOMAIN, "set_vaek", {"del": "ventilation", "handling": "laveste"}, blocking=True)
    hass.states.async_set("zone.home", "0")
    await eng.async_run()
    assert eng.data["away_since"] and not eng.away_now()  # a short trip does not count yet
    assert "varme" not in eng.data["saved"]
    eng.data["away_since"] = time.time() - 31 * 60
    await eng.async_run()
    assert eng.away_rules_now()
    assert "varme" in eng.data["saved"] and "ventilation" in eng.data["saved"]
    assert eng.parts["ventilation"].mode_override is True
    # the table in the card still shows the level's own choices; the away choice is its own column
    rows = {r["id"]: r for r in eng.cell_matrix()["raekker"]}
    assert rows["varme:climate.heat_pump_living"]["celler"]["Let"] == "ror_ikke"
    assert rows["varme:climate.heat_pump_living"]["vaek"] == "sluk"
    assert eng.cell_matrix()["vaek"]["aktiv"] is True
    # someone comes home -> as the level again
    hass.states.async_set("zone.home", "1")
    await eng.async_run()
    assert not eng.data["away_since"]
    assert "varme" not in eng.data["saved"] or eng.data["saved"]["varme"].get("_restoring")


async def test_away_can_also_leave_a_row_alone(hass, calls, monkeypatch):  # noqa: F811
    eng = await _running(hass, monkeypatch, calls)
    assert "switch.printer" in eng.data["saved"]["stik"]["off"]
    await eng.set_away_cell("stik:switch.printer", "ror_ikke")
    await _go_away(hass, eng)
    assert "switch.printer" not in (eng.data["saved"].get("stik") or {}).get("off", [])


async def test_away_entity_option_and_delay_service(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("binary_sensor.house_away", "off")
    _, eng = await setup(hass, monkeypatch, calls=calls, options={**OPTIONS, "away_entity": "binary_sensor.house_away"})
    await hass.services.async_call(DOMAIN, "vaek_forsinkelse", {"minutter": 0}, blocking=True)
    await eng.set_away_cell("skaerm" if any(r["id"] == "skaerm" for r in eng.cell_rows()) else "ventilation", "sluk"
                            if any(r["id"] == "skaerm" for r in eng.cell_rows()) else "laveste")
    hass.states.async_set("binary_sensor.house_away", "on")
    await eng.async_run()
    assert eng.away_now()
    assert not eng.away_rules_now()  # Sparetilstand is not running
    assert "Sparetilstand kører" in eng.away_view()["tekst"]
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_vaek", {"del": "ventilation", "handling": "svagt"}, blocking=True)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_vaek", {"del": "nope", "handling": "sluk"}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_vaek", {"del": "ventilation", "handling": "standard"}, blocking=True)
    assert "ventilation" not in eng.away_cells()
    dele = hass.states.get("sensor.sparetilstand_dele").attributes
    assert dele["vaek"]["entity_id"] == "binary_sensor.house_away" and dele["vaek"]["forsinkelse_min"] == 0
