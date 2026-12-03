"""0.1.0b27 (plan Udvidelse 2, b24 point 1): "Forbered før perioden".

A whole afternoon against fake devices that really change state: the heat pump a degree warmer, the ventilation on a
higher step, a freezer setpoint colder and a plug fridge kept on in the cheap half hour before the period; the period
takes them over (the "before" is the value from BEFORE the preparation), and at the end everything is exactly as
before the preparation. Off by default, never "Rør aldrig", only rows that are really switched, a person wins, dry run
touches nothing, a restart in the middle and a skipped period put it back, and "Prøv i morgen" says the same minute.
Example data only."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from custom_components.sparetilstand import plan as P
from custom_components.sparetilstand.const import DOMAIN, LEVEL_AUTO

from .test_b21_restore import Devices, assert_as_before, before
from .test_engine import OPTIONS, set_world, setup

SETP, FRIDGE, KITCHEN = "number.freezer_setpoint", "switch.garage_fridge", "switch.kitchen_fridge"
HP = "climate.heat_pump_living"
PARTS = [
    {"id": "frz", "name": "Fryser i garagen", "entity": SETP, "value": "-12"},
    {"id": "frg", "name": "Køleskab i garagen", "entity": FRIDGE, "value": "off"},
    {"id": "kit", "name": "Køkkenets køleskab", "entity": KITCHEN, "value": "off"},
]
OPTS = {**OPTIONS, "custom_parts": PARTS, "never_touch": [KITCHEN]}
IDS = [SETP, FRIDGE, KITCHEN, HP, "number.vent_normal", "number.vent_max", "number.vent_min"]


def _price(s):
    h = s.hour + s.minute / 60
    return 9.0 if 17 <= h < 19 else 2.0


def _world(hass):
    set_world(hass, price_fn=_price)
    hass.states.async_set(SETP, "-18.0", {"min": -24, "max": -10})
    hass.states.async_set(FRIDGE, "off")  # the garage fridge is off now (kept on before the period)
    hass.states.async_set(KITCHEN, "on")
    hass.states.async_set(HP, "heat", {"temperature": 22, "min_temp": 16, "max_temp": 30})
    hass.states.async_set("sensor.heat_pump_living_power", "0")
    for e, v in (("number.vent_normal", "3.0"), ("number.vent_max", "4.0"), ("number.vent_min", "2.0")):
        hass.states.async_set(e, v)


async def _fast(eng):
    async def _now(_s):
        return None

    eng.verify.wait = _now
    eng._started = True  # noqa: SLF001


async def _ready(hass, monkeypatch, freezer, hh=16, mm=0, dry=False):
    freezer.move_to(dt_util.now().replace(hour=hh, minute=mm, second=0, microsecond=0))
    _world(hass)
    entry, eng = await setup(hass, monkeypatch, dry=dry, options=OPTS)
    dev = Devices(hass)
    dev.install()
    await _fast(eng)
    await eng.set_option("level", LEVEL_AUTO)
    eng.data["auto"] = True
    eng.compute_plan()
    return entry, eng, dev


async def _at(hass, eng, dev, freezer, hh, mm, n=2):
    freezer.move_to(dt_util.now().replace(hour=hh, minute=mm, second=0, microsecond=0))
    for _ in range(n):
        await eng.async_run(periodic=True)
        dev.flush()
        await hass.async_block_till_done()


def _dev_calls(dev):
    return [c for c in dev.calls if c[0] not in ("notify", "persistent_notification")]


async def _choose(eng):
    await eng.set_prepare("varme:" + HP, 30, "varmere", 1)
    await eng.set_prepare("ventilation", 30, "trin", 5)
    await eng.set_prepare("custom_frz", 30, "koldere", 2)
    await eng.set_prepare("custom_frg", 30, "taendt")


async def test_off_by_default_and_never_kitchen(hass, monkeypatch, freezer):
    _, eng, dev = await _ready(hass, monkeypatch, freezer)
    assert eng.prep_cfg() == {}
    rows = {r["id"]: r for r in eng.cell_matrix()["raekker"]}
    assert rows["custom_frz"]["forbered"]["min"] == 0 and rows["custom_frz"]["forbered"]["enhed"] == "°C"
    assert [v["id"] for v in rows["custom_frg"]["forbered"]["valg"]] == ["taendt"]
    assert rows["ventilation"]["forbered"]["valg"][0]["id"] == "trin"
    assert "forbered" in rows["varme:" + HP]
    assert "forbered" not in rows.get("custom_kit", {})  # "Rør aldrig"
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_forbered", {"del": "custom_kit", "minutter": 30}, blocking=True)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_forbered", {"del": "custom_frz", "minutter": 30,
                                                                "maal": "trin", "vaerdi": 3}, blocking=True)
    was = before(hass, IDS)
    await _at(hass, eng, dev, freezer, 16, 45)
    assert not _dev_calls(dev) and not eng.data["prep"]
    assert_as_before(hass, was)
    assert any(h["titel"] == "Forbered før perioden" for h in eng.cell_matrix()["hjaelp"])


async def test_full_afternoon_with_preparation(hass, monkeypatch, freezer):
    entry, eng, dev = await _ready(hass, monkeypatch, freezer, 15, 0)
    was = before(hass, IDS)
    await hass.services.async_call(DOMAIN, "set_forbered", {"del": "varme:" + HP, "minutter": 30, "maal": "varmere",
                                                            "vaerdi": 1}, blocking=True)
    await eng.set_prepare("ventilation", 30, "trin", 5)
    await eng.set_prepare("custom_frz", 30, "koldere", 2)
    await eng.set_prepare("custom_frg", 30, "taendt")
    p = eng.prep_next()
    assert p is not None and P.hhmm(p["start"]) == "17.00"

    # "Prøv i morgen" (today here): the preparation at 16.30 for the four rows, before the start.
    res = eng.tryday.simulate(dt_util.now().date())
    prep = {x["del"]: x["fra"] for x in res["forbered"]}
    assert prep == {"varme:" + HP: "16.30", "ventilation": "16.30", "custom_frz": "16.30", "custom_frg": "16.30"}
    kinds = [x["slags"] for x in res["tidslinje"]]
    assert kinds.index("forbered") < kinds.index("start")

    # 16.29 – not yet.
    await _at(hass, eng, dev, freezer, 16, 29)
    assert not eng.data["prep"]
    assert_as_before(hass, was)
    # 16.30 – the same minute as the trial: prepared.
    await _at(hass, eng, dev, freezer, 16, 30)
    assert hass.states.get(HP).attributes["temperature"] == 23
    assert hass.states.get("number.vent_max").state == "5.0" and hass.states.get("number.vent_normal").state == "5.0"
    assert hass.states.get(SETP).state == "-20.0"
    assert hass.states.get(FRIDGE).state == "on"
    assert hass.states.get(KITCHEN).state == "on"
    assert set(eng.data["prep"]) == {HP, "number.vent_max", "number.vent_normal", SETP, FRIDGE}
    n_calls = len(_dev_calls(dev))

    # 16.45 – Home Assistant restarts while it is prepared: nothing is done twice, nothing is lost.
    freezer.move_to(dt_util.now().replace(minute=45))
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    eng = entry.runtime_data
    dev.install()
    await _fast(eng)

    async def _no_sleep(_s):
        return None

    monkeypatch.setattr(eng, "sleep", _no_sleep)
    await _at(hass, eng, dev, freezer, 16, 46)
    assert set(eng.data["prep"]) == {HP, "number.vent_max", "number.vent_normal", SETP, FRIDGE}
    assert len(_dev_calls(dev)) == n_calls

    # 17.00 – the period: every part takes its row over; the "before" is the value from before the preparation.
    await _at(hass, eng, dev, freezer, 17, 0, 3)
    assert eng.data["on"]
    assert not eng.data["prep"], eng.data["prep"]
    assert hass.states.get(HP).state == "off"
    assert hass.states.get(SETP).state == "-12.0" and hass.states.get(FRIDGE).state == "off"
    assert hass.states.get(KITCHEN).state == "on"
    from custom_components.sparetilstand.parts import orig_entries

    o = orig_entries(eng)
    assert o[HP]["f"]["temperature"] == 22 and o[SETP]["f"]["s"] == "-18.0" and o[FRIDGE]["f"]["s"] == "off"
    assert o["number.vent_normal"]["f"]["s"] == "3.0" and o["number.vent_max"]["f"]["s"] == "4.0"

    # 19.00 – the period ends: back to the values from BEFORE the preparation.
    hass.states.async_set("sensor.heat_pump_living_power", "0")
    for mm in (0, 1, 2, 3, 5, 8):
        await _at(hass, eng, dev, freezer, 19, mm)
    assert not eng.data["on"] and not eng.data["saved"], eng.data["saved"]
    assert_as_before(hass, was)
    assert not eng.data["prep"]
    # Kitchen fridge never touched.
    assert not [c for c in dev.calls if KITCHEN in str(c[2].get("entity_id"))]


async def test_person_wins_and_skipped_period_puts_back(hass, monkeypatch, freezer):
    _, eng, dev = await _ready(hass, monkeypatch, freezer)
    was = before(hass, IDS)
    await _choose(eng)
    await _at(hass, eng, dev, freezer, 16, 40)
    assert hass.states.get(SETP).state == "-20.0"
    # A person sets the freezer to -22 in the app: theirs from now on (not put back to -18 by the preparation).
    dev.put(SETP, "-22.0", Context(user_id="person-1"))
    await hass.async_block_till_done()
    await _at(hass, eng, dev, freezer, 16, 43)
    assert SETP not in eng.data["prep"]
    await _at(hass, eng, dev, freezer, 16, 44)
    assert hass.states.get(SETP).state == "-22.0"  # not prepared a second time
    # The period is skipped: the rest is put back at once.
    p = eng.prep_next()
    await eng.skip_period(p["start"])
    await _at(hass, eng, dev, freezer, 16, 45, 3)
    assert hass.states.get(SETP).state == "-22.0"
    assert_as_before(hass, was, skip=(SETP,))
    await _at(hass, eng, dev, freezer, 16, 59)
    await _at(hass, eng, dev, freezer, 17, 10)
    assert not eng.data["on"]
    assert_as_before(hass, was, skip=(SETP,))


async def test_only_rows_switched_in_the_period(hass, monkeypatch, freezer):
    _, eng, dev = await _ready(hass, monkeypatch, freezer)
    for lv in ("Let", "Mellem", "Fuld"):
        await eng.set_cell("custom_frz", lv, "ror_ikke")
    await _choose(eng)
    await _at(hass, eng, dev, freezer, 16, 40)
    assert SETP not in eng.data["prep"] and FRIDGE in eng.data["prep"]
    res = eng.tryday.simulate(dt_util.now().date())
    assert "custom_frz" not in {x["del"] for x in res["forbered"]}


async def test_dry_run_touches_nothing(hass, monkeypatch, freezer):
    _, eng, dev = await _ready(hass, monkeypatch, freezer, dry=True)
    was = before(hass, IDS)
    await _choose(eng)
    await _at(hass, eng, dev, freezer, 16, 40)
    assert not eng.data["prep"] and not _dev_calls(dev)
    assert_as_before(hass, was)
    assert any("ville forberede" in str(x) for x in eng.dry_log)


def test_cheap_window_rule():
    """The first cheap minute in the window (price under the start limit and not in an expensive stretch)."""
    from custom_components.sparetilstand.prepare import cheap_at, first_cheap

    t0 = 1_800_000_000.0
    slots = [P.Slot(t0 + i * 900, t0 + (i + 1) * 900, p) for i, p in enumerate([6.0, 6.0, 3.0, 3.0, 9.0])]
    dyre = []
    assert first_cheap(slots, dyre, 5.0, t0, t0 + 3600) == t0 + 1800
    assert first_cheap(slots, dyre, 5.0, t0, t0 + 1800) is None
    assert not cheap_at(slots, [{"start": dt_util.utc_from_timestamp(t0 + 1800).isoformat(),
                                 "slut": dt_util.utc_from_timestamp(t0 + 2700).isoformat()}], 5.0, t0 + 1800)
    assert timedelta(minutes=1).total_seconds() == 60


async def test_export_carries_the_choices(hass, monkeypatch, freezer):
    _, eng, dev = await _ready(hass, monkeypatch, freezer)
    await _choose(eng)
    out = eng.setup_io.export()
    assert "varme:" + HP in str(out) and "custom_frz" in str(out)
    chk = eng.setup_io.check(out, {})
    assert chk["gyldig"] and not chk["mangler"]
