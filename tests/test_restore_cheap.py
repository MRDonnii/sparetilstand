"""0.1.0b9: own parts put back in the cheapest hour afterwards (max delay, optional clock limit) and "only put
back if nobody changed it meanwhile" (one-shot parts like a compressor)."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from custom_components.sparetilstand import plan as P
from custom_components.sparetilstand.parts import CustomPart

TZ = ZoneInfo("Europe/Copenhagen")
T0 = datetime(2026, 12, 3, 21, 15, tzinfo=TZ).timestamp()


def _slots(start: float, prices: list[float], step: float = 900.0) -> list[P.Slot]:
    return [P.Slot(start + i * step, start + (i + 1) * step, p) for i, p in enumerate(prices)]


# ----------------------------------------------------------------------------------------------- pure
def test_cheapest_start_picks_cheapest_hour_inside_deadline():
    # 21:15 .. : dear first, cheapest hour from 23:00, then a cheaper one after the deadline (ignored)
    prices = [4.6, 4.0, 3.5, 3.9] + [3.6, 3.5, 3.3, 3.3] + [3.2, 3.1, 3.1, 3.1] + [3.3] * 8 + [1.0] * 8
    sl = _slots(T0, prices)
    at = P.cheapest_start(sl, T0, T0 + 4 * 3600)
    assert at == T0 + 8 * 900  # 23:15: the cheapest hour that starts by 01:15
    # the 1.0 kr block starts 5 h after T0 – outside a 4 h limit, inside a 6 h one
    assert P.cheapest_start(sl, T0, T0 + 6 * 3600) == T0 + 20 * 900


def test_cheapest_start_tolerance_prefers_earlier_hour():
    sl = _slots(T0, [3.0] * 4 + [2.95] * 4)
    assert P.cheapest_start(sl, T0, T0 + 3600) == T0 + 3600
    assert P.cheapest_start(sl, T0, T0 + 3600, tol=0.1) == T0


def test_cheapest_start_without_prices_is_none():
    assert P.cheapest_start([], T0, T0 + 3600) is None
    # only 30 min of prices: no full window
    assert P.cheapest_start(_slots(T0, [1.0, 1.0]), T0, T0 + 3600) is None


# ----------------------------------------------------------------------------------------------- part
class FakeEngine:
    def __init__(self, hass, slots: list[P.Slot]) -> None:
        self.hass = hass
        self.options: dict[str, Any] = {}
        self.slots = slots
        self.calls: list[tuple[str, str, dict]] = []
        self.logs: list[str] = []

    def log(self, text: str) -> None:
        self.logs.append(text)

    async def call(self, domain: str, service: str, data: dict[str, Any], **_kw: Any) -> bool:
        self.calls.append((domain, service, data))
        e = data["entity_id"]
        st = self.hass.states.get(e)
        self.hass.states.async_set(e, "on" if service.endswith("_on") else "off", st.attributes if st else {})
        return True

    async def pre_save(self, key: str, saved: dict[str, Any]) -> None:
        return None


async def test_fridge_waits_for_cheapest_hour_then_turns_on(hass, monkeypatch):
    await hass.config.async_set_time_zone("Europe/Copenhagen")
    now = [T0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    hass.states.async_set("switch.fridge", "on")
    eng = FakeEngine(hass, _slots(T0, [4.6] * 4 + [3.0] * 4 + [3.5] * 16))
    part = CustomPart(eng, {"id": "f", "entity": "switch.fridge", "value": "off", "restore_cheap": True,
                            "restore_max_h": 6})
    saved = await part.apply({})
    assert hass.states.get("switch.fridge").state == "off"
    left = await part.restore({}, saved)
    assert left is not None and left["rt"] == T0 + 3600  # 22:15, the cheap hour
    assert hass.states.get("switch.fridge").state == "off"
    assert "22:15" in part.status(left, False)[0] and eng.logs
    now[0] = T0 + 1800
    assert await part.restore({}, left) is not None
    now[0] = T0 + 3600
    assert await part.restore({}, left) is None
    assert hass.states.get("switch.fridge").state == "on"


async def test_fridge_clock_limit_and_no_prices(hass, monkeypatch):
    await hass.config.async_set_time_zone("Europe/Copenhagen")
    monkeypatch.setattr(time, "time", lambda: T0)
    hass.states.async_set("switch.fridge", "off")
    # cheapest at 03:15, but "senest kl. 02:00" wins -> the cheapest window starting by 02:00
    prices = [4.0] * 16 + [3.0] * 4 + [1.0] * 4 + [2.0] * 4
    eng = FakeEngine(hass, _slots(T0, prices))
    part = CustomPart(eng, {"id": "f", "entity": "switch.fridge", "value": "off", "restore_cheap": True,
                            "restore_max_h": 8, "restore_by": "02:00"})
    deadline = part.restore_deadline(T0)
    assert deadline == datetime(2026, 12, 4, 2, 0, tzinfo=TZ).timestamp()
    left = await part.restore({}, {"cfg": part.cfg, "prev": {"s": "on"}})
    assert left["rt"] == T0 + 19 * 900  # 02:00 is the last allowed start (3.0 + three cheap quarters)
    # no prices: put back at once
    eng.slots = []
    assert await part.restore({}, {"cfg": part.cfg, "prev": {"s": "on"}}) is None
    assert hass.states.get("switch.fridge").state == "on"


async def test_turned_on_by_hand_while_waiting_is_left_alone(hass, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: T0)
    hass.states.async_set("switch.fridge", "on")
    eng = FakeEngine(hass, _slots(T0, [4.0] * 4 + [1.0] * 8))
    part = CustomPart(eng, {"id": "f", "entity": "switch.fridge", "value": "off", "restore_cheap": True})
    # already on again (by hand): nothing to wait for, finished at once without calls
    assert await part.restore({}, {"cfg": part.cfg, "prev": {"s": "on"}}) is None
    assert eng.calls == []
    # was off before saving: stays off, no waiting
    hass.states.async_set("switch.fridge", "off")
    assert await part.restore({}, {"cfg": part.cfg, "prev": {"s": "off"}}) is None
    assert eng.calls == []


async def test_saving_again_while_waiting_drops_the_time(hass, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: T0)
    hass.states.async_set("switch.fridge", "off")
    eng = FakeEngine(hass, _slots(T0, [4.0] * 4 + [1.0] * 8))
    part = CustomPart(eng, {"id": "f", "entity": "switch.fridge", "value": "off", "restore_cheap": True})
    kept = await part.keep({}, {"cfg": part.cfg, "prev": {"s": "on"}, "rt": T0 + 3600})
    assert "rt" not in kept


async def test_removing_the_integration_puts_back_at_once(hass, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: T0)
    hass.states.async_set("switch.fridge", "off")
    eng = FakeEngine(hass, _slots(T0, [4.0] * 4 + [1.0] * 8))
    part = CustomPart(eng, {"id": "f", "entity": "switch.fridge", "value": "off", "restore_cheap": True})
    assert await part.restore({"now": True}, {"cfg": part.cfg, "prev": {"s": "on"}}) is None
    assert hass.states.get("switch.fridge").state == "on"


async def test_compressor_only_if_unchanged(hass, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: T0)
    hass.states.async_set("switch.compressor", "on")
    eng = FakeEngine(hass, [])
    part = CustomPart(eng, {"id": "k", "entity": "switch.compressor", "value": "off", "only_if_unchanged": True})
    saved = await part.apply({})
    assert hass.states.get("switch.compressor").state == "off"
    # not enforced while saving (no busy guard): switched on by hand stays on
    hass.states.async_set("switch.compressor", "on")
    assert await part.keep({}, saved) is saved
    assert hass.states.get("switch.compressor").state == "on"
    # ... and is left alone at the end
    assert await part.restore({}, saved) is None
    assert hass.states.get("switch.compressor").state == "on"
    # still off at the end: put back on
    saved = {"cfg": part.cfg, "prev": {"s": "on"}}
    hass.states.async_set("switch.compressor", "off")
    assert await part.restore({}, saved) is None
    assert hass.states.get("switch.compressor").state == "on"
    # was off before: "prev" is off -> stays off even though someone switched it on meanwhile
    hass.states.async_set("switch.compressor", "on")
    assert await part.restore({}, {"cfg": part.cfg, "prev": {"s": "off"}}) is None
    assert hass.states.get("switch.compressor").state == "on"
