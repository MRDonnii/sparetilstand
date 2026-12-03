"""0.1.0b25: the overview – "Det er slukket lige nu" with "Tænd igen", the saving over time (per day, 400 days, year
view from the month reports) and the expected saving per price slot for the price charts."""

from __future__ import annotations

import time
from datetime import datetime, timedelta

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from custom_components.sparetilstand import overview as O
from custom_components.sparetilstand.const import DOMAIN

from .test_b11_confirm import offs, ons
from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401


def _row(eng, rid):
    return next((r for r in eng.overview.off_now() if r["id"] == rid), None)


async def _saving(hass, monkeypatch, calls, options=None):  # noqa: F811
    set_world(hass)
    for e, v in (options or {}).get("_states", {}).items():
        hass.states.async_set(e, v)
    opts = {k: v for k, v in (options or OPTIONS).items() if k != "_states"}
    _, eng = await setup(hass, monkeypatch, calls=calls, options=opts)
    eng.data["dry_run"] = False
    await eng.set_option("level", "Fuld")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    await hass.async_block_till_done()
    return eng


async def _run(hass, eng):
    await eng.async_run(periodic=True)
    await hass.async_block_till_done()


# ---------------------------------------------------------------------------------------------- 4. off right now
async def test_off_now_lists_each_device_with_its_status(hass, calls, monkeypatch):  # noqa: F811
    eng = await _saving(hass, monkeypatch, calls)
    rows = eng.overview.off_now()
    ids = {r["id"]: r for r in rows}
    assert "stik:switch.printer" in ids and ids["stik:switch.printer"]["status"] == O.ST_OFF
    assert ids["stik:switch.printer"]["kan_taendes"] is True and ids["stik:switch.printer"]["status_tekst"]
    assert "varme:climate.heat_pump_living" in ids and ids["varme:climate.heat_pump_living"]["status"] == O.ST_OFF
    assert ids["pynt"]["status"] == O.ST_OFF and ids["pynt"]["navn"] == "Pynt og udendørslys"
    # The sensor carries the same list and counts what is off.
    st = hass.states.get("sensor.sparetilstand_slukket_nu")
    assert st is not None and int(st.state) == eng.overview.summary()["slukket"] >= 3
    assert st.attributes["aktiv"] is True and len(st.attributes["liste"]) == len(rows)
    # Nothing when Sparetilstand is off and everything is back.
    await eng.set_on(False)
    await _run(hass, eng)
    await _run(hass, eng)
    assert [r for r in eng.overview.off_now() if r["status"] == O.ST_OFF] == []


async def test_release_plug_puts_it_back_and_leaves_it_for_the_period(hass, calls, monkeypatch):  # noqa: F811
    eng = await _saving(hass, monkeypatch, calls)
    assert "switch.printer" in offs(calls)
    n_on = len(ons(calls))
    await hass.services.async_call(DOMAIN, "taend_igen", {"del": "stik:switch.printer"}, blocking=True,
                                   context=Context(user_id="u1"))
    await hass.async_block_till_done()
    assert "switch.printer" in ons(calls)[n_on:]
    hass.states.async_set("switch.printer", "on")
    assert "switch.printer" not in eng.data["saved"]["stik"]["off"]
    assert "stik:switch.printer" in eng.data[O.KEY_RELEASED]
    # Shown as switched on (no button), and not switched off again by the next runs.
    r = _row(eng, "stik:switch.printer")
    assert r["status"] == O.ST_PERSON and r["kan_taendes"] is False and "Tændt igen" in r["tekst"]
    n_off = len(offs(calls))
    await _run(hass, eng)
    await _run(hass, eng)
    assert "switch.printer" not in offs(calls)[n_off:]
    # The period ends: the release is forgotten (next period saves again).
    await eng.set_on(False)
    await _run(hass, eng)
    assert O.KEY_RELEASED not in eng.data and "overstyret" not in eng.data


async def test_release_with_own_cells_is_not_switched_off_again(hass, calls, monkeypatch):  # noqa: F811
    """With own cells the plug group has a selection: the released plug is taken out of it."""
    eng = await _saving(hass, monkeypatch, calls)
    await eng.set_cell("stik:switch.printer", "Fuld", "sluk")
    await _run(hass, eng)
    await eng.overview.release("stik:switch.printer")
    hass.states.async_set("switch.printer", "on")
    n_off = len(offs(calls))
    await _run(hass, eng)
    await _run(hass, eng)
    assert "switch.printer" not in offs(calls)[n_off:]


async def test_release_heat_pump_unit(hass, calls, monkeypatch):  # noqa: F811
    eng = await _saving(hass, monkeypatch, calls)
    assert eng.data["saved"]["varme"]["u"]
    await eng.overview.release("varme:climate.heat_pump_living")
    await hass.async_block_till_done()
    sv = eng.data["saved"].get("varme") or {}
    assert not [r for r in sv.get("u") or [] if r.get("id") == "climate.heat_pump_living"]
    r = _row(eng, "varme:climate.heat_pump_living")
    assert r is not None and r["status"] in (O.ST_PERSON, O.ST_WAIT)


async def test_release_whole_part_decor(hass, calls, monkeypatch):  # noqa: F811
    eng = await _saving(hass, monkeypatch, calls)
    assert "pynt" in eng.data["saved"]
    n_on = len(ons(calls))
    await eng.overview.release("pynt")
    await hass.async_block_till_done()
    assert "pynt" not in eng.data["saved"]
    assert set(ons(calls)[n_on:]) >= {"light.outdoor_spot"}
    await _run(hass, eng)
    assert "pynt" not in eng.data["saved"]  # not switched off again this period
    assert _row(eng, "pynt")["status"] == O.ST_PERSON


async def test_release_own_part_waiting_for_cheapest_hour_goes_back_now(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.fridge", "on")
    cfg = {"id": "fridge", "entity": "switch.fridge", "value": "off", "restore_cheap": True}
    _, eng = await setup(hass, monkeypatch, calls=calls, options={**OPTIONS, "custom_parts": [cfg]})
    eng.data["dry_run"] = False
    eng.data["cells"] = {"custom_fridge": {lv: "sluk" for lv in ("Let", "Mellem", "Fuld")}}
    eng.parts["custom_fridge"].restore_time = lambda now: now + 3 * 3600
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await _run(hass, eng)
    hass.states.async_set("switch.fridge", "off")
    assert _row(eng, "custom_fridge")["status"] == O.ST_OFF
    # Sparetilstand stops: the fridge waits for the cheapest hour …
    await eng.set_on(False)
    await _run(hass, eng)
    r = _row(eng, "custom_fridge")
    assert r["status"] == O.ST_CHEAP and r["kan_taendes"] and "billigst" in r["tekst"]
    # … "Tænd igen" puts it back now.
    n_on = len(ons(calls))
    await eng.overview.release("custom_fridge")
    await hass.async_block_till_done()
    assert "switch.fridge" in ons(calls)[n_on:] and "custom_fridge" not in eng.data["saved"]


async def test_release_own_part_while_saving_stays_on(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("switch.fridge", "on")
    cfg = {"id": "fridge", "entity": "switch.fridge", "value": "off"}
    _, eng = await setup(hass, monkeypatch, calls=calls, options={**OPTIONS, "custom_parts": [cfg]})
    eng.data["dry_run"] = False
    eng.data["cells"] = {"custom_fridge": {lv: "sluk" for lv in ("Let", "Mellem", "Fuld")}}
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await _run(hass, eng)
    hass.states.async_set("switch.fridge", "off")
    await eng.overview.release("custom_fridge")
    await hass.async_block_till_done()
    hass.states.async_set("switch.fridge", "on")
    assert "custom_fridge" not in eng.data["saved"]
    n_off = len(offs(calls))
    await _run(hass, eng)
    await _run(hass, eng)
    assert "switch.fridge" not in offs(calls)[n_off:] and "custom_fridge" not in eng.data["saved"]
    assert _row(eng, "custom_fridge")["status"] == O.ST_PERSON


async def test_person_override_and_failure_are_shown(hass, calls, monkeypatch):  # noqa: F811
    eng = await _saving(hass, monkeypatch, calls)
    eng.data["overstyret"] = {"switch.console": {"t": time.time(), "person": True}}
    r = _row(eng, "stik:switch.console")
    assert r["status"] == O.ST_PERSON and not r["kan_taendes"] and "i hånden" in r["tekst"]
    eng.verify.failed["switch.printer"] = {"t": time.time(), "navn": "Printer", "tekst": "Slukkede ikke",
                                           "entity": "switch.printer", "w": "off"}
    r = _row(eng, "stik:switch.printer")
    assert r["status"] == O.ST_FAIL and r["tekst"] == "Slukkede ikke"
    assert eng.overview.off_now()[0]["status"] == O.ST_FAIL  # errors first


async def test_release_unknown_row_is_refused(hass, calls, monkeypatch):  # noqa: F811
    await _saving(hass, monkeypatch, calls)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "taend_igen", {"del": "stik:switch.nothing"}, blocking=True)


async def test_dry_run_rows_are_not_listed(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls, dry=True)
    eng.data["saved"]["pynt"] = {"ent": {"light.outdoor_spot": "on"}, "_dry": True}
    eng.data["dry_run"] = False
    assert _row(eng, "pynt") is None


# ---------------------------------------------------------------------------------------------- 5. history
def _local(y, m, d, h=12):
    return datetime(y, m, d, h, tzinfo=dt_util.get_default_time_zone())


def _set_totals(eng, vals):
    eng.est()["acc"] = {r: {"day": "", "d_kwh": 0.0, "d_kr": 0.0, "t_kwh": k, "t_kr": x} for r, (k, x) in vals.items()}


async def test_history_records_days_and_keeps_400(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    h = eng.overview.history
    _set_totals(eng, {"switch.console": (1.0, 5.0), "varme0": (2.0, 10.0)})
    h.tick(_local(2026, 12, 3))
    assert h.data["aaben"]["d"] == "2026-12-03"
    _set_totals(eng, {"switch.console": (1.5, 7.0), "varme0": (3.0, 16.0)})
    h.tick(_local(2026, 12, 3, 20))
    td = h.today()
    assert td["kr"] == pytest.approx(8.0) and td["kwh"] == pytest.approx(1.5)
    h.tick(_local(2026, 12, 4, 0))
    assert h.data["dage"][-1] == {"d": "2026-12-03", "kr": 8.0, "kwh": 1.5,
                                  "e": {"switch.console": [0.5, 2.0], "varme0": [1.0, 6.0]}}
    assert h.data["aaben"]["d"] == "2026-12-04"
    # A day without savings is still a day (0 kr); at most HISTORY_DAYS days are kept.
    h.data["dage"] = [{"d": (datetime(2025, 1, 1) + timedelta(days=i)).date().isoformat(), "kr": 1.0, "kwh": 0.1, "e": {}}
                      for i in range(O.HISTORY_DAYS + 20)]
    h.data["aaben"] = {"d": "2026-12-04", "tot": h.totals()}
    h.tick(_local(2026, 12, 5, 0))
    assert len(h.data["dage"]) == O.HISTORY_DAYS and h.data["dage"][-1]["d"] == "2026-12-04"


async def test_history_view_month_year_and_top(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    h = eng.overview.history
    h.data["dage"] = [
        {"d": "2026-12-01", "kr": 3.0, "kwh": 0.5, "e": {"switch.console": [0.2, 1.0], "varme0": [0.3, 2.0]}},
        {"d": "2026-12-02", "kr": 4.0, "kwh": 0.6, "e": {"varme0": [0.6, 4.0]}},
    ]
    h.data["aaben"] = {"d": "2026-12-03", "tot": {}}
    _set_totals(eng, {"varme0": (0.1, 0.5)})
    # A month report from before the daily history (b23 data).
    eng.month.store["hist"] = [{"maaned": "2026-11", "navn": "november 2026", "kr": 30.0, "kwh": 4.0,
                                "enheder": [{"id": "switch.printer", "navn": "Printer", "kr": 20.0, "kwh": 2}]}]
    v = h.view(_local(2026, 12, 3, 15))
    assert v["dage"][-1] == ["2026-12-03", 0.5, 0.1] and len(v["dage"]) == 3
    assert v["maaned_kr"] == pytest.approx(7.5)
    assert len(v["maaneder"]) == 12 and v["maaneder"][-1]["maaned"] == "2026-12" and v["maaneder"][-1]["kort"] == "dec"
    nov = next(m for m in v["maaneder"] if m["maaned"] == "2026-11")
    assert nov["kr"] == 30.0 and nov["kilde"] == "rapport"
    assert v["aar_kr"] == pytest.approx(37.5)
    assert v["top_maaned"][0]["id"] == "varme0" and v["top_maaned"][0]["kr"] == pytest.approx(6.5)
    assert v["top_aar"][0]["id"] == "switch.printer" and v["top_aar"][0]["kr"] == 20.0
    assert v["fra"] == "2026-12-01"
    st = hass.states.get("sensor.sparetilstand_besparelse_historik")
    assert st is not None and st.attributes.get("unit_of_measurement") == "kr"


async def test_history_store_survives_a_reload(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    entry, eng = await setup(hass, monkeypatch, calls=calls)
    eng.overview.history.data["dage"] = [{"d": "2026-12-01", "kr": 3.0, "kwh": 0.5, "e": {}}]
    await eng.overview.history.store.async_save(eng.overview.history.data)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.overview.history.data["dage"][0]["d"] == "2026-12-01"


# ---------------------------------------------------------------------------------------------- 6. expected per slot
async def test_hour_savings_split_the_forecast_per_slot(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass, price_fn=lambda s: 9.0 if 7 <= s.hour < 21 else 1.0)
    hass.states.async_set("sensor.console_energy", "12.5", {"device_class": "energy", "unit_of_measurement": "kWh",
                                                           "state_class": "total_increasing"})
    _, eng = await setup(hass, monkeypatch, calls=calls)
    await eng.set_option("auto", True)
    eng.row_sources(fresh=True)
    eng.baselines = {"switch.console": {f"h{h}": 0.04 for h in range(24)}}
    eng.compute_plan()
    eng.compute_forecast()
    slots = eng.overview.hour_savings()
    assert slots, "no expected saving per slot"
    assert all(s["kr"] > 0 and dt_util.parse_datetime(s["slut"]) > dt_util.parse_datetime(s["start"]) for s in slots)
    # The slots of the forecast day add up to the forecast.
    day = eng.forecast["dag"]
    tot = sum(s["kr"] for s in slots if dt_util.parse_datetime(s["start"]).date().isoformat() == day)
    assert tot == pytest.approx(eng.forecast["kr"], abs=0.05)
    # Shown on the plan sensor (not written to the history).
    eng.notify_entities()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.sparetilstand_plan").attributes.get("forventet_pr_time")
    # Cached: the same object until something changes.
    assert eng.overview.hour_savings() is slots


async def test_hour_savings_without_baseline_is_empty(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, calls=calls)
    eng.baselines = {}
    assert eng.overview.hour_savings() == []
