"""0.1.0b10: the per-part level table (parts x levels -> action) on top of the grouped table, level colours."""

from __future__ import annotations

import json

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError

from custom_components.sparetilstand.const import DOMAIN, level_colours

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

AUTO = "Automatisk efter pris"
CUSTOM = [
    {"id": "pc", "entity": "input_boolean.pc", "name": "PC", "value": "off", "levels": ["Mellem", "Fuld"]},
    {"id": "al", "entity": "input_boolean.al", "value": "off", "levels": ["Fuld"], "auto_all": True},
    {"id": "temp", "entity": "number.gulv", "value": "19", "levels": ["Let"]},
]


def opts(**kw):
    return dict(OPTIONS, custom_parts=CUSTOM, **kw)


def test_level_colours():
    g, y, o, r, p = "#16a34a", "#eab308", "#f97316", "#dc2626", "#9333ea"
    assert level_colours(1) == [r] and level_colours(2) == [y, r] and level_colours(3) == [g, y, r]
    assert level_colours(4) == [g, y, o, r] and level_colours(5) == [g, y, o, r, p]


async def test_without_own_cells_everything_as_before(hass, calls, monkeypatch):  # noqa: F811
    """Migration: no stored cells -> every cell is worked out from the grouped table, own parts' levels/auto_all and
    the light settings, and the run selects exactly what it did before (no per-entity selection)."""
    set_world(hass)
    for e in ("input_boolean.pc", "input_boolean.al"):
        hass.states.async_set(e, "on")
    hass.states.async_set("number.gulv", "21")
    _, eng = await setup(hass, monkeypatch, dry=False, options=opts(), calls=calls)
    assert eng.data["cells"] == {}
    for n in (1, 3, 5):
        await eng.set_levels(count=n)
        for mode in ("manual", AUTO):
            await eng.set_option("level", AUTO if mode == AUTO else eng.levels()[0])
            for lv in eng.levels():
                row = eng.matrix_row(lv)
                assert eng.cell("skaerm", lv) == ("sluk" if row["s"] else "ror_ikke")
                assert eng.cell("stik:switch.console", lv) == ("sluk" if row["k"] else "ror_ikke")
                assert eng.cell("varme:climate.heat_pump_living", lv) == ("sluk" if row["v"] else "ror_ikke")
                assert eng.cell("pynt:light.outdoor_spot", lv) == ("sluk" if row["p"] else "ror_ikke")
                assert eng.cell("ventilation", lv) == ("trin_ned" if row["e"] else "ror_ikke")
                for cp in eng.custom_parts():
                    legacy = lv in cp.levels() or (mode == AUTO and bool(cp.cfg.get("auto_all")))
                    assert (eng.cell(cp.key, lv) == "vaerdi") is legacy
                assert eng.selection(lv) == {"pynt": None, "varme": None, "stik": None, "skaerm": None}
    m = hass.states.get("sensor.sparetilstand_dele").attributes["del_matrix"]
    assert [x["id"] for x in m["niveauer"]] == ["Let", "Mellem", "Fuld", "Niveau4", "Niveau5"]
    ids = [r["id"] for r in m["raekker"]]
    assert "lys" not in ids and "custom_pc" in ids and "stik:switch.printer" in ids and "ventilation" in ids
    pc = next(r for r in m["raekker"] if r["id"] == "custom_pc")
    assert [a["id"] for a in pc["handlinger"]] == ["ror_ikke", "sluk", "taend", "vaerdi"] and pc["egne"] == []
    gulv = next(r for r in m["raekker"] if r["id"] == "custom_temp")
    assert [a["id"] for a in gulv["handlinger"]] == ["ror_ikke", "vaerdi"]


async def test_custom_part_on_and_off_per_level_restores(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("input_boolean.pc", "off")
    _, eng = await setup(hass, monkeypatch, dry=False, options=opts(), calls=calls)
    await eng.set_cell("custom_pc", "Let", "taend")
    await eng.set_cell("custom_pc", "Mellem", "sluk")
    assert eng.data["cells"]["custom_pc"] == {"Let": "taend", "Mellem": "sluk"}
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert "custom_pc" in eng.data["saved"]
    assert calls["homeassistant.turn_on"][-1].data["entity_id"] == "input_boolean.pc"
    # The mocked service does not change the state; the real one would, under Sparetilstand's own context.
    hass.states.async_set("input_boolean.pc", "on", context=Context(id=list(eng._own_ctx)[-1]))  # noqa: SLF001
    # Another level, another action: off now, still put back as it was before saving (off).
    await eng.set_option("level", "Mellem")
    await eng.async_run()
    assert calls["homeassistant.turn_off"][-1].data["entity_id"] == "input_boolean.pc"
    assert eng.data["saved"]["custom_pc"]["v"] == "off"
    hass.states.async_set("input_boolean.pc", "on")
    await eng.set_on(False)
    await eng.async_run()
    assert "custom_pc" not in eng.data["saved"]
    assert calls["homeassistant.turn_off"][-1].data["entity_id"] == "input_boolean.pc"  # back to off
    # The default again: Mellem from its own levels.
    await eng.set_cell("custom_pc", "Mellem", "standard")
    assert eng.cell("custom_pc", "Mellem") == "vaerdi" and eng.cell("custom_pc", "Let") == "taend"


async def test_busy_part_still_waits(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("input_boolean.pc", "on")
    hass.states.async_set("sensor.pc_power", "120")
    parts = [dict(CUSTOM[0], busy_entity="sensor.pc_power", busy_above=40)]
    _, eng = await setup(hass, monkeypatch, dry=False, options=dict(OPTIONS, custom_parts=parts), calls=calls)
    await eng.set_cell("custom_pc", "Let", "sluk")
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert "custom_pc" not in eng.data["saved"] and eng.parts["custom_pc"].waiting  # never touched while in use
    hass.states.async_set("sensor.pc_power", "5")
    await eng.async_run()
    assert "custom_pc" not in eng.data["saved"]  # 0.1.0b15: quiet for a minute first (a program may only pause)
    eng.parts["custom_pc"]._busy_t -= 61  # noqa: SLF001
    await eng.async_run()
    assert "custom_pc" in eng.data["saved"]


async def test_plugs_and_heat_pumps_one_by_one(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("climate.second", "heat", {"temperature": 21})
    pumps = [*OPTIONS["heat_pumps"], {"climate": "climate.second"}]
    _, eng = await setup(hass, monkeypatch, dry=False, options=dict(OPTIONS, heat_pumps=pumps), calls=calls)
    await eng.set_cell("varme:climate.second", "Fuld", "ror_ikke")
    await eng.set_cell("stik:switch.printer", "Fuld", "ror_ikke")
    sel = eng.selection("Fuld")
    assert sel["varme"] == {"climate.heat_pump_living"} and "switch.printer" not in sel["stik"]
    assert "switch.console" in sel["stik"] and sel["pynt"] is None
    await eng.set_option("level", "Fuld")
    await eng.set_on(True)
    await eng.async_run()
    saved = eng.data["saved"]
    assert [r["id"] for r in saved["varme"]["u"]] == ["climate.heat_pump_living"]
    assert "switch.printer" not in saved["stik"]["off"] + [x.rstrip("*") for x in saved["stik"]["wait"]]
    # The second pump joins this level while saving: switched off and remembered.
    await eng.set_cell("varme:climate.second", "Fuld", "sluk")
    await eng.async_run()
    assert [r["id"] for r in eng.data["saved"]["varme"]["u"]] == ["climate.heat_pump_living", "climate.second"]
    assert any(c.data["entity_id"] == ["climate.second"] for c in calls["climate.set_hvac_mode"])
    hass.states.async_set("climate.second", "off")
    # ... and leaves it again: put back (heat) while the first stays off.
    await eng.set_cell("varme:climate.second", "Fuld", "ror_ikke")
    await eng.async_run()
    sv = eng.data["saved"]["varme"]
    assert [r["id"] for r in sv["u"]] == ["climate.heat_pump_living"] and "ud" not in sv
    assert calls["climate.set_hvac_mode"][-1].data == {"entity_id": "climate.second", "hvac_mode": "heat"}


async def test_ventilation_mode_per_level(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass, price_fn=lambda s: 9.0)  # expensive all day
    _, eng = await setup(hass, monkeypatch, dry=False, calls=calls)
    await eng.set_cell("ventilation", "Fuld", "laveste")
    await eng.set_cell("ventilation", "Let", "ror_ikke")
    assert eng.matrix_row("Let")["e"] == 0 and eng.data["cells"] == {"ventilation": {"Fuld": "laveste"}}
    await eng.set_option("level", "Fuld")
    await eng.set_on(True)
    await eng.async_run()
    v = eng.data["saved"]["ventilation"]
    assert v["lm"] is True and v["nx"] == 1
    await eng.set_option("level", "Mellem")  # Mellem: one step down (the setting)
    await eng.async_run()
    v = eng.data["saved"]["ventilation"]
    assert v["lm"] is False and v["nx"] == 3
    await eng.set_option("level", "Let")  # Let: leave it -> put back
    await eng.async_run()
    assert "ventilation" not in eng.data["saved"]


async def test_light_per_room(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, dry=False, options=dict(OPTIONS, dim_areas=["stue"]), calls=calls)
    await eng.set_profile("k", {"lys": ["light.k"], "pct": 10})  # default levels Mellem/Fuld
    await eng.set_option("profiles_on", True)
    await eng.set_option("level", "Mellem")  # light Svagt
    await eng.set_on(True)
    await eng.async_run()
    assert eng.profile_rooms() == ["k"] and eng.cell("rum:stue", "Mellem") == "svagt"
    await eng.set_cell("rum:k", "Mellem", "normalt")
    assert eng.profile_rooms() == []
    await eng.set_cell("rum:k", "Mellem", "slukket")
    assert eng.blocked_rooms() == ["k"]
    await eng.async_run()
    assert hass.states.get("sensor.sparetilstand_dele").attributes["lys_blokeret_rum"] == ["k"]
    # Let has normal light; the room can still use its preset there.
    await eng.set_cell("rum:k", "Let", "preset")
    await eng.set_option("level", "Let")
    await eng.async_run()
    assert eng.data["light"] == "Normalt" and eng.profile_rooms() == []  # normal light = no presets (AL runs)
    # Automatisk: the auto light level's column (Mellem) holds for every auto level.
    await eng.set_option("level", AUTO)
    await eng.async_run()
    eng.data["active_level"] = "Fuld"
    assert eng.blocked_rooms() == ["k"] and eng.profile_rooms() == []
    with pytest.raises(ValueError):
        await eng.set_cell("rum:stue", "Mellem", "preset")  # no profile in that room


async def test_grouped_rows_write_the_grouped_table_and_service(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, dry=False, calls=calls)
    await hass.services.async_call(DOMAIN, "set_del_niveau", {"del": "udsugning", "niveau": "Let", "handling": "ror_ikke"},
                                   blocking=True)
    await hass.services.async_call(DOMAIN, "set_del_niveau", {"del": "lys", "niveau": "Fuld", "handling": "svagt"},
                                   blocking=True)
    await hass.async_block_till_done()
    m = json.loads(hass.states.get("text.sparetilstand_niveau_dele").state)
    assert m["Let"]["u"] == 0 and m["Fuld"]["l"] == "Svagt" and eng.data["cells"] == {}
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_del_niveau",
                                       {"del": "varme:climate.heat_pump_living", "niveau": "Let", "handling": "taend"},
                                       blocking=True)
    with pytest.raises(ServiceValidationError):  # level 4 does not exist with 3 levels
        await hass.services.async_call(DOMAIN, "set_del_niveau", {"del": "udsugning", "niveau": "Niveau4",
                                                                  "handling": "sluk"}, blocking=True)


async def test_five_levels_colours_and_cells(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, dry=False, options=opts(), calls=calls)
    await eng.set_levels(count=5)
    await eng.set_cell("custom_pc", "Niveau5", "ror_ikke")
    assert eng.cell("custom_pc", "Niveau4") == "vaerdi" and eng.cell("custom_pc", "Niveau5") == "ror_ikke"
    await eng.async_run()
    a = hass.states.get("sensor.sparetilstand_dele").attributes
    assert a["niveau_farver"] == dict(zip(a["niveauer"], level_colours(5), strict=True))
    assert [(x["nr"], x["nummer"], x["farve"]) for x in a["niveau_liste"]][4] == (5, 5, "#9333ea")
    pc = next(r for r in a["del_matrix"]["raekker"] if r["id"] == "custom_pc")
    assert pc["celler"]["Niveau5"] == "ror_ikke" and pc["egne"] == ["Niveau5"]
    assert [x["farve"] for x in a["del_matrix"]["niveauer"]] == level_colours(5)
    # The notification colour: the chosen level's colour.
    await eng.set_option("level", "Niveau4")
    assert eng.message_colour("2026-12-04") == "#dc2626"
    await eng.set_levels(count=3)
    assert eng.message_colour("2026-12-04") == "#dc2626"  # Høj is red with 3 levels too
    await eng.set_option("level", "Let")
    assert eng.message_colour("2026-12-04") == "#16a34a"
