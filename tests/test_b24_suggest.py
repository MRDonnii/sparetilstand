"""0.1.0b24 point 2 and 3: suggested new devices (weekly analysis of the meters against the prices, safety rules,
"Tilføj"/"Afvis", own section for high standby) and suggested level limits ("Brug forslaget")."""

from __future__ import annotations

import time

from homeassistant.core import HomeAssistant

from custom_components.sparetilstand import suggest as S
from custom_components.sparetilstand.const import DOMAIN

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

H = 3600
DAY0 = (int(time.time()) // H - 21 * 24) * H  # 21 days back, on the hour


def _prices(days: int = 21, high: float = 8.0, low: float = 2.0, start: int = DAY0) -> dict[int, float]:
    """Expensive 17-20 every day, cheap otherwise (hours counted from start)."""
    return {start + i * H: (high if 17 <= (i % 24) < 20 else low) for i in range(days * 24)}


def _use(fn, days: int = 21, start: int = DAY0) -> dict[int, float]:
    return {start + i * H: fn(i % 24) for i in range(days * 24)}


# ---------------------------------------------------------------- pure: kinds, actions, what is never suggested
def test_kinds():
    assert S.kind_of("Køleskab i garagen", "switch.garage_plug") == S.KIND_FRIDGE
    assert S.kind_of("Fryser") == S.KIND_FRIDGE
    assert S.kind_of("switch.router_plug") == S.KIND_NET
    assert S.kind_of("Access point", "switch.ap") == S.KIND_NET
    assert S.kind_of("Alarm hub") == S.KIND_ALARM
    assert S.kind_of("PlayStation") == S.KIND_PC
    assert S.kind_of("switch.office_pc") == S.KIND_PC
    assert S.kind_of("Opvaskemaskine") == S.KIND_MACHINE
    assert S.kind_of("Tørretumbler") == S.KIND_MACHINE
    assert S.kind_of("Lampe", "switch.lampe") == S.KIND_OTHER  # "ap"/"pc" only as whole words


def test_careful_kinds_are_never_plain_off():
    for kind in (S.KIND_FRIDGE, S.KIND_NET, S.KIND_ALARM, S.KIND_PC):
        act, txt, _ = S.action_for(kind)
        assert act == "sluk_bekraeft" and txt
    assert S.action_for(S.KIND_FRIDGE)[2] == {"max_slukket_min": 60.0}
    assert S.action_for(S.KIND_MACHINE)[0] == S.ACT_START_CHEAP
    assert S.action_for(S.KIND_OTHER)[0] == "sluk"


def test_never_suggested():
    assert not S.allowed("sensor.car_charger_power", "switch.car_charger", "Lader")
    assert not S.allowed("sensor.plug_energy_returned", "switch.plug", "Stik")
    assert not S.allowed("sensor.vent_energy", "switch.ventilation", "Ventilation")
    assert not S.allowed("sensor.pump_energy", "switch.pool", "Pool")
    assert not S.allowed("sensor.lamp_energy", "light.bedroom_ceiling", "Loft")  # a room lamp
    assert S.allowed("sensor.xmas_energy", "light.julelys_skur", "Julelys skur")  # decoration
    assert S.allowed("sensor.heater_energy", "switch.heater", "Varmeblæser")


# ---------------------------------------------------------------- pure: numbers
def test_hourly_use_energy_and_power():
    rows = [{"start": DAY0 + i * H, "sum": s} for i, s in enumerate([1.0, 1.5, 2.5, 0.2, 0.4])]
    rows.insert(4, {"start": DAY0 + 10 * H, "sum": 9.0})  # a gap: no hour from it
    use = S.hourly_use(rows, "energy")
    assert use[DAY0 + H] == 0.5 and use[DAY0 + 2 * H] == 1.0
    assert DAY0 + 3 * H not in use  # reset
    p = S.hourly_use([{"start": DAY0 * 1000, "mean": 250.0}], "power")  # milliseconds also read
    assert p == {DAY0: 0.25}
    assert S.hourly_prices([{"start": DAY0, "state": 3.5}, {"start": DAY0 + H, "mean": 4.0, "state": 9}]) == {
        DAY0: 3.5, DAY0 + H: 4.0}


def test_analyse_standby_and_machine():
    prices = _prices()
    res = S.analyse(_use(lambda h: 0.02), prices, 5.0, S.KIND_OTHER, 15.0)
    assert res["standby_w"] == 20.0
    # 20 W in the 3 expensive hours a day at 8 kr: 0.06 kWh * 8 kr * 365
    assert abs(res["kr_aar"] - round(0.06 * 8 * 365)) <= 1
    assert res["standby_kr_aar"] > res["kr_aar"]
    # A machine running 1 kWh at 18 every day: moved to a cheap hour saves (8 - 2) kr per kWh
    m = S.analyse(_use(lambda h: 1.0 if h == 18 else 0.0), prices, 5.0, S.KIND_MACHINE, 15.0)
    assert m["standby_w"] == 0.0 and m["kr_aar"] == (6 * 365)
    # In use (over its in-use limit) in the expensive hours: switching off only when idle saves nothing then
    busy = S.analyse(_use(lambda h: 0.2 if 17 <= h < 20 else 0.001), prices, 5.0, S.KIND_PC, 15.0)
    assert busy["kr_aar"] == 0
    assert S.analyse(_use(lambda h: 0.02, days=5), prices, 5.0, S.KIND_OTHER) is None  # too few days


def test_expensive_limit_falls_back_to_top_ten_percent():
    prices = _prices()
    assert S.expensive_limit(prices, 5.0) == 5.0
    assert S.expensive_limit(prices, 50.0) == S.percentile(list(prices.values()), 90)


def test_find_candidates():
    ctrls = {
        "switch.heater": {"device_id": "d1", "unique_id": "AA-switch:0", "name": "Heater"},
        "switch.two_a": {"device_id": "d2", "unique_id": "BB-switch:0", "name": "A"},
        "switch.two_b": {"device_id": "d2", "unique_id": "BB-switch:1", "name": "B"},
        "light.julelys": {"device_id": None, "unique_id": None, "name": "Julelys"},
        "switch.guess": {"device_id": None, "unique_id": None, "name": "Guess"},
        "switch.fridge": {"device_id": "d3", "unique_id": "CC", "name": "Fridge"},
    }
    meters = [
        {"entity_id": "sensor.heater_power", "kind": "power", "device_id": "d1", "unique_id": "AA-switch:0-power"},
        {"entity_id": "sensor.heater_energy", "kind": "energy", "device_id": "d1", "unique_id": "AA-switch:0-energy"},
        {"entity_id": "sensor.two_b_energy_x", "kind": "energy", "device_id": "d2", "unique_id": "BB-switch:1-energy"},
        {"entity_id": "sensor.julelys_power", "kind": "power", "source": "light.julelys"},
        {"entity_id": "sensor.guess_energy", "kind": "energy"},
        {"entity_id": "sensor.fridge_energy", "kind": "energy", "device_id": "d3", "used": True},
        {"entity_id": "sensor.fridge_power", "kind": "power", "device_id": "d3"},
    ]
    out = S.find_candidates(meters, ctrls, skip=set())
    assert out["switch.heater"] == {"meter": "sensor.heater_energy", "kind": "energy"}  # energy wins
    assert out["switch.two_b"]["meter"] == "sensor.two_b_energy_x"  # by channel
    assert "switch.two_a" not in out
    assert out["light.julelys"]["meter"] == "sensor.julelys_power"
    assert out["switch.guess"]["meter"] == "sensor.guess_energy"
    assert "switch.fridge" not in out  # measured by a row already
    assert "switch.heater" not in S.find_candidates(meters, ctrls, skip={"switch.heater"})


def test_build_rules():
    prices = _prices()
    cands = {
        "switch.example_fridge": {"meter": "m1", "kind": "energy", "name": "Køleskab"},
        "switch.example_router": {"meter": "m2", "kind": "energy", "name": "Router"},
        "switch.example_dishwasher": {"meter": "m3", "kind": "energy", "name": "Opvaskemaskine",
                                      "machine_meter": "sensor.example_dishwasher_power"},
        "switch.example_washer": {"meter": "m4", "kind": "energy", "name": "Vaskemaskine"},  # no power meter
        "switch.example_tiny": {"meter": "m5", "kind": "energy", "name": "Lille ting"},
    }
    series = {
        "m1": _use(lambda h: 0.05), "m2": _use(lambda h: 0.012), "m3": _use(lambda h: 1.0 if h == 18 else 0.0),
        "m4": _use(lambda h: 1.0 if h == 18 else 0.0), "m5": _use(lambda h: 0.001),
    }
    out = {x["entity_id"]: x for x in S.build(cands, series, prices, 5.0, 15.0)}
    assert out["switch.example_fridge"]["handling"] == "sluk_bekraeft"
    assert out["switch.example_fridge"]["vagt"] == {"max_slukket_min": 60.0}
    assert out["switch.example_router"]["handling"] == "sluk_bekraeft" and out["switch.example_router"]["hoej_standby"]
    assert out["switch.example_router"]["forsigtig"]
    assert out["switch.example_dishwasher"]["handling"] == S.ACT_START_CHEAP
    assert out["switch.example_dishwasher"]["kategori"] == "hvidevarer"
    assert "switch.example_washer" not in out  # start-time tips need a power meter
    assert "switch.example_tiny" not in out  # saves too little
    assert all(x["handling"] != "sluk" for x in out.values() if x["type"] != S.KIND_OTHER)
    assert all("kr om året" in x["tekst"] for x in out.values())
    order = [x["kr_aar"] for x in S.build(cands, series, prices, 5.0, 15.0)]
    assert order == sorted(order, reverse=True)


def test_limit_suggestion():
    vals = {DAY0 + i * H: float(i % 100) / 10 for i in range(30 * 24)}  # 0.0 .. 9.9 evenly
    res = S.limit_suggestion(vals, 3)
    assert res["top_pct"] == [10, 5, 2]
    a, b, c = res["graenser"]
    assert a < b < c
    assert abs(a - 8.9) < 0.11 and abs(c - 9.7) < 0.11
    assert res["timer_om_ugen"][0] > res["timer_om_ugen"][1] > res["timer_om_ugen"][2]
    flat = S.limit_suggestion({DAY0 + i * H: 3.0 for i in range(20 * 24)}, 5)
    assert flat["graenser"] == [3.0, 3.05, 3.1, 3.15, 3.2]  # always rising
    assert S.limit_suggestion({DAY0: 1.0}, 3) is None


def test_entity_ids_from_settings():
    assert sorted(S._entity_ids({"a": "switch.x", "b": [{"c": "sensor.y_power"}, 3, "not an id"], "d": True})) == [
        "sensor.y_power", "switch.x"]


# ---------------------------------------------------------------- with Home Assistant
def _world(hass: HomeAssistant) -> None:
    set_world(hass)
    energy = {"device_class": "energy", "unit_of_measurement": "kWh", "state_class": "total_increasing"}
    power = {"device_class": "power", "unit_of_measurement": "W", "state_class": "measurement"}
    for e, n in (("switch.example_heater", "Varmeblæser"), ("switch.example_router", "Router"),
                 ("switch.example_dishwasher", "Opvaskemaskine"), ("switch.example_fridge", "Køleskab"),
                 ("switch.example_protected", "Beskyttet stik")):
        hass.states.async_set(e, "on", {"friendly_name": n})
        hass.states.async_set(f"sensor.{e.split('.')[1]}_energy", "10", energy)
    hass.states.async_set("sensor.example_dishwasher_power", "0", power)
    hass.states.async_set("sensor.example_router_power", "12", power)
    hass.states.async_set("sensor.console_energy", "10", energy)  # a plug on the list already


def _fake_stats(prices: dict[int, float]):
    series = {
        "sensor.example_heater_energy": lambda h: 0.01 if 17 <= h < 20 else 0.0,  # 10 W in the evening (under 15 W)
        "sensor.example_router_energy": lambda h: 0.012,
        "sensor.example_dishwasher_energy": lambda h: 1.0 if h == 18 else 0.0,
        "sensor.example_fridge_energy": lambda h: 0.05,
        "sensor.example_protected_energy": lambda h: 0.05,
        "sensor.console_energy": lambda h: 0.05,
    }

    async def fake(ids, days, types):
        if "sum" in types:
            out = {}
            for i in ids:
                fn = series.get(i)
                if fn is None:
                    continue
                total, rows = 0.0, []
                for k in range(days * 24):
                    total += fn(k % 24)
                    rows.append({"start": DAY0 + k * H, "sum": total})
                out[i] = rows
            return out
        return {i: [{"start": t, "state": p} for t, p in prices.items()] for i in ids}

    return fake


async def _engine(hass, monkeypatch, calls, options=None):  # noqa: F811
    _world(hass)
    opts = {**OPTIONS, "never_touch": ["switch.example_protected"], **(options or {})}
    entry, eng = await setup(hass, monkeypatch, calls=calls, options=opts)
    monkeypatch.setattr(eng, "_suggest_stats", _fake_stats(_prices(days=21)))
    eng.data["numbers"]["pris_graense"] = 5.0
    return entry, eng


async def test_analysis_suggests_only_new_controllable_devices(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await _engine(hass, monkeypatch, calls)
    assert eng.suggest_due()
    res = await eng.async_suggest()
    assert res["status"] == "ok"
    assert not eng.suggest_due()
    view = eng.suggestions_view()
    ids = {x["entity_id"] for x in view["enheder"] + view["standby"]}
    assert {"switch.example_heater", "switch.example_dishwasher", "switch.example_fridge", "switch.example_router"} <= ids
    assert "switch.example_protected" not in ids  # Rør aldrig
    assert "switch.console" not in ids  # on the list
    assert [x["entity_id"] for x in view["standby"]] == ["switch.example_router"]  # own section
    attrs = hass.states.get("sensor.sparetilstand_dele").attributes
    assert attrs["forslag_nye"]["status"] == "ok"
    g = view["graenser"]
    assert g is not None and len(g["niveauer"]) == eng.level_count()
    assert [r["forslag"] for r in g["niveauer"]] == g["graenser"]


async def test_add_dismiss_and_use_limits(hass, calls, monkeypatch):  # noqa: F811
    entry, eng = await _engine(hass, monkeypatch, calls)
    await eng.async_suggest()
    # Afvis: gone from the view and not suggested again
    await hass.services.async_call(DOMAIN, "afvis_forslag", {"entity_id": "switch.example_heater"}, blocking=True)
    assert "switch.example_heater" not in {x["entity_id"] for x in eng.suggestions_view()["enheder"]}
    await eng.async_suggest()
    assert "switch.example_heater" not in {x["entity_id"] for x in eng.data["forslag_b24"]["liste"]}
    await hass.services.async_call(DOMAIN, "afvis_forslag", {"entity_id": "*", "fortryd": True}, blocking=True)
    assert eng.data["forslag_b24"]["afvist"] == []
    # Tilføj the fridge: "Sluk med bekræft" on every level, at most one hour off
    res = await hass.services.async_call(DOMAIN, "tilfoej_forslag", {"entity_id": "switch.example_fridge"},
                                         blocking=True, return_response=True)
    await hass.async_block_till_done()
    eng = entry.runtime_data
    cp = next(c for c in entry.options["custom_parts"] if c["entity"] == "switch.example_fridge")
    assert cp["max_off_min"] == 60.0
    assert set(eng.cells()[res["resultat"]].values()) == {"sluk_bekraeft"}
    assert len(eng.cells()[res["resultat"]]) == eng.level_count()
    assert "switch.example_fridge" not in {x["entity_id"] for x in eng.suggestions_view()["enheder"]}
    # Tilføj the dishwasher: into the start-time tips, not a part
    await hass.services.async_call(DOMAIN, "tilfoej_forslag", {"entity_id": "switch.example_dishwasher"},
                                   blocking=True, return_response=True)
    await hass.async_block_till_done()
    assert "sensor.example_dishwasher_power" in entry.options["machines"]
    assert all(c["entity"] != "switch.example_dishwasher" for c in entry.options["custom_parts"])
    # Brug forslaget
    eng = entry.runtime_data
    sugg = list(eng.data["forslag_b24"]["graenser"]["graenser"])
    await hass.services.async_call(DOMAIN, "brug_graenseforslag", {}, blocking=True, return_response=True)
    assert [eng.level_limit(lv) for lv in eng.levels()] == sugg


async def test_router_added_with_in_use_limit_over_its_standby(hass, calls, monkeypatch):  # noqa: F811
    entry, eng = await _engine(hass, monkeypatch, calls)
    await eng.async_suggest()
    sug = next(x for x in eng.data["forslag_b24"]["liste"] if x["entity_id"] == "switch.example_router")
    assert sug["i_brug_over_w"] > sug["standby_w"]
    await hass.services.async_call(DOMAIN, "tilfoej_forslag", {"entity_id": "switch.example_router"},
                                   blocking=True, return_response=True)
    await hass.async_block_till_done()
    cp = next(c for c in entry.options["custom_parts"] if c["entity"] == "switch.example_router")
    assert cp["busy_entity"] == "sensor.example_router_power" and cp["busy_above"] == sug["i_brug_over_w"]


async def test_failing_analysis_never_breaks(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await _engine(hass, monkeypatch, calls)

    async def boom(ids, days, types):
        raise RuntimeError("no recorder")

    monkeypatch.setattr(eng, "_suggest_stats", boom)
    res = await eng.async_suggest()
    assert res["status"] == "fejl"
    assert not eng.suggest_due()  # tried again tomorrow, not every six hours
    assert eng.suggestions_view()["enheder"] == []


async def test_limits_need_suggestion_for_the_level_count(hass, calls, monkeypatch):  # noqa: F811
    import pytest
    from homeassistant.exceptions import ServiceValidationError

    _, _eng = await _engine(hass, monkeypatch, calls)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "brug_graenseforslag", {}, blocking=True, return_response=True)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "tilfoej_forslag", {"entity_id": "switch.example_heater"},
                                       blocking=True, return_response=True)
