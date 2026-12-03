"""0.1.0b26 point 8: Prøv i morgen – the trial of tomorrow's plan touches nothing and gives the same answer as the
real one-minute run (same levels at the same minutes, same parts switched on and put back at the same minutes)."""

from __future__ import annotations

import json

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.sparetilstand.const import DOMAIN, LEVEL_AUTO

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401


def _price(s):
    h = s.hour + s.minute / 60
    if 17 <= h < 19:
        return 9.0  # Fuld
    if 15 <= h < 17 or 19 <= h < 20.5:
        return 6.8  # Mellem
    if 12 <= h < 15 or 20.5 <= h < 21:
        return 5.5  # Let (over the start limit)
    return 2.0


def _price_dip(s):
    """A short high spell inside Mellem: the level goes up at once and is held 30 min before it steps down."""
    h = s.hour + s.minute / 60
    if 17 <= h < 17.25 or 18.5 <= h < 18.75:
        return 9.0
    if 15 <= h < 20:
        return 6.8
    if 12 <= h < 15:
        return 5.5
    return 2.0


CELL_OPTS = {**OPTIONS, "custom_parts": [{"id": "dish", "entity": "switch.dishwasher", "name": "Opvask", "value": "off"}]}


async def _ready(hass, monkeypatch, freezer, hour=21, minute=7, fn=_price, options=None):
    freezer.move_to(dt_util.now().replace(hour=hour, minute=minute, second=0, microsecond=0))
    set_world(hass, price_fn=fn)
    hass.states.async_set("switch.dishwasher", "on")
    _, eng = await setup(hass, monkeypatch, dry=True, options=options)
    await eng.set_option("level", LEVEL_AUTO)
    eng.data["auto"] = True
    eng.compute_plan()
    return eng


async def test_trial_changes_nothing(hass: HomeAssistant, calls, monkeypatch, freezer):  # noqa: F811
    eng = await _ready(hass, monkeypatch, freezer)
    before = json.dumps(eng.data, sort_keys=True, default=str)
    states = {s.entity_id: (s.state, dict(s.attributes)) for s in hass.states.async_all()}
    res = await hass.services.async_call(DOMAIN, "proev_i_morgen", {}, blocking=True, return_response=True)
    await hass.async_block_till_done()
    assert json.dumps(eng.data, sort_keys=True, default=str) == before
    assert {s.entity_id: (s.state, dict(s.attributes)) for s in hass.states.async_all()} == states
    assert not any(c for k, c in calls.items())  # no service call at all
    assert eng._assume_home is False  # noqa: SLF001
    assert res["priser"] and res["koerer"]
    assert [x["navn"] for x in res["perioder"][0]["niveauer"]][:3] == ["Let", "Mellem", "Høj"]
    kinds = [x["slags"] for x in res["tidslinje"]]
    assert kinds[0] == "start" and kinds[-1] == "slut" and "tilbage" in kinds
    assert res["dele"] and all(g["til"] for d in res["dele"] for g in d["gange"])


async def test_no_prices_yet(hass: HomeAssistant, calls, monkeypatch, freezer):  # noqa: F811
    eng = await _ready(hass, monkeypatch, freezer)
    eng.real_end = dt_util.start_of_local_day().timestamp() + 86400  # tomorrow's prices are only guesses
    res = eng.tryday.simulate()
    assert not res["priser"] and "kl. 13" in res["noter"][0]


@pytest.mark.parametrize("case", ["plain", "dip", "cells"])
async def test_trial_equals_the_real_run(hass: HomeAssistant, calls, monkeypatch, freezer, case):  # noqa: F811
    """Replay the real engine minute by minute through tomorrow's period and compare."""
    fn = _price_dip if case == "dip" else _price
    eng = await _ready(hass, monkeypatch, freezer, fn=fn, options=CELL_OPTS if case == "cells" else None)
    if case == "cells":
        for lv in ("Let", "Mellem"):
            await eng.set_cell("custom_dish", lv, "ror_ikke")
        await eng.set_cell("custom_dish", "Fuld", "sluk")
        await eng.set_cell("stik:switch.console", "Let", "ror_ikke")
        await eng.set_cell("stik:switch.console", "Fuld", "sluk")
    eng.data["numbers"]["auto_hold_min"] = 30
    res = eng.tryday.simulate()
    period = res["perioder"][0]
    tz = dt_util.get_default_time_zone()
    from custom_components.sparetilstand import plan as P

    ps, pe = P.ts(period["start"]), P.ts(period["slut"])
    seen: list[tuple[str, str, frozenset]] = []
    orig = eng._decide  # noqa: SLF001

    async def spy(periodic, was_on):
        on, level, wanted = await orig(periodic, was_on)
        keys = frozenset(k for k, v in wanted.items() if v and eng.part(k) and eng.part(k).configured())
        seen.append((dt_util.now().strftime("%H.%M"), level if on else "", keys))
        return on, level, wanted

    monkeypatch.setattr(eng, "_decide", spy)
    t = dt_util.now().timestamp()
    while t < pe + 120:
        t = t + (60 if t >= ps - 3600 else 900)
        t = t - t % 60
        freezer.move_to(dt_util.utc_from_timestamp(t))
        await eng.async_run(periodic=True)
    # Levels: every change inside the period, at the same minute.
    real_levels = []
    for hhmm, lv, _k in seen:
        if lv and (not real_levels or real_levels[-1][1] != lv):
            real_levels.append((hhmm, lv))
    assert [(x["fra"], x["niveau"]) for x in period["niveauer"]] == real_levels
    # Parts: switched on / put back at the same minutes.
    real: dict[str, list[list[str | None]]] = {}
    prev: frozenset = frozenset()
    for hhmm, lv, keys in seen:
        cur = keys if lv else frozenset()
        for k in cur - prev:
            real.setdefault(k, []).append([hhmm, None])
        for k in prev - cur:
            real[k][-1][1] = hhmm
        prev = cur
    sim = {d["id"]: [[g["fra"], g["til"]] for g in d["gange"]] for d in res["dele"]}
    assert sim == real
    assert any(len(v) for v in sim.values())
    if case == "cells":
        assert sim["custom_dish"] == [["17.00", "19.00"]]
    if fn is _price_dip:
        assert ("17.30", "Mellem") in [(x["fra"], x["niveau"]) for x in period["niveauer"]]  # held 30 min
    del tz
