"""0.1.0b10: "Automatisk efter pris" with 1-5 levels: names, price limits, a level-table column per level, the hold
time only delays a step down, backward compatibility with data saved by b9 (3 levels), the options flow page."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.exceptions import ServiceValidationError

from custom_components.sparetilstand import lightprofiles as LP
from custom_components.sparetilstand import plan as P
from custom_components.sparetilstand.const import DOMAIN, LEVELS, inherit_levels, level_name
from custom_components.sparetilstand.parts import CustomPart

from .test_config_flow import go, make_entry, serialise
from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

AUTO = "Automatisk efter pris"
FIVE = ["Let", "Mellem", "Fuld", "Niveau4", "Niveau5"]


def _slots(t0, prices):
    return [P.Slot(s=(t0 + timedelta(minutes=15 * i)).timestamp(), e=(t0 + timedelta(minutes=15 * (i + 1))).timestamp(),
                   p=p) for i, p in enumerate(prices)]


# ------------------------------------------------------------------ pure rules
def test_level_for_price_n_levels():
    assert LEVELS == FIVE
    lim5 = (6.0, 7.0, 9.0, 11.0)  # limits of level 2..5
    assert [P.level_for_price(p, *lim5) for p in (5.0, 6.0, 8.9, 9.0, 10.0, 11.0, 30.0)] == [
        "Let", "Mellem", "Fuld", "Niveau4", "Niveau4", "Niveau5", "Niveau5"]
    assert P.level_for_price(50.0) == "Let"  # 1 level: always level 1
    assert P.level_for_price(9.0, 9.0, 9.0, 9.0) == "Niveau4"  # equal limits: the higher level wins
    assert P.level_up("Fuld", "Niveau4") and not P.level_up("Niveau5", "Niveau4")


def test_level_times_five_levels_up_at_once_down_held():
    t0 = datetime(2026, 12, 3, 7, 0, tzinfo=UTC)
    # 07.00 Let, 07.15 Niveau5 (up two steps: at once), 07.30 Niveau4 (down: held 30 min -> 07.45), 08.00 Let (down,
    # held since 07.45 -> 08.15)
    slots = _slots(t0, [5.0, 12.0, 10.0, 10.0, 5.0, 5.0, 5.0, 5.0])
    out = P.level_times(t0.isoformat(), (t0 + timedelta(hours=2)).isoformat(), AUTO, slots, 0, 0, 1800, UTC,
                        limits=(6.0, 7.0, 9.0, 11.0))
    assert [(x["start"][11:16], x["niveau"]) for x in out] == [
        ("07:00", "Let"), ("07:15", "Niveau5"), ("07:45", "Niveau4"), ("08:15", "Let")]
    names = {"Niveau5": "Maks", "Niveau4": "Spids"}
    assert "Spids" in P.level_text(out, names) and "Maks" in P.level_text(out, names)


def test_three_levels_same_as_before():
    """limits=None (and PlanSettings without limits) is exactly the b9 rule with (auto_mellem, auto_fuld)."""
    t0 = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    prices = [2.0] * 28 + [5.5, 6.6, 7.0, 8.1, 9.0, 6.0, 5.2, 8.5, 6.5, 5.0, 2.0] + [2.0] * 20
    slots = _slots(t0, prices)
    a = P.build_plan(slots, P.PlanSettings(level=AUTO, min_hours=0.5), UTC)
    b = P.build_plan(slots, P.PlanSettings(level=AUTO, min_hours=0.5, limits=(6.5, 8.0)), UTC)
    assert a == b and a["perioder"]
    assert {x["niveau"] for p in a["perioder"] for x in p["niveauer"]} <= {"Let", "Mellem", "Fuld"}


def test_names_and_inherited_levels():
    assert level_name("Niveau4") == "Meget høj" and level_name("Niveau5", auto=True) == "Automatisk maks"
    assert level_name("Fuld", True, {"Fuld": "Dyr"}) == "Automatisk dyr"
    # Saved before b10 (3 levels): a part on Høj also saves on the new levels above it; one not on Høj does not.
    assert inherit_levels(["Mellem", "Fuld"]) == ["Mellem", "Fuld", "Niveau4", "Niveau5"]
    assert inherit_levels(["Let"]) == ["Let"]
    assert inherit_levels(["Fuld", "Niveau4"], 5) == ["Fuld", "Niveau4"]  # chosen with 5 levels: as chosen
    assert inherit_levels(["Niveau4"], 4) == ["Niveau4", "Niveau5"]
    assert CustomPart.levels(type("X", (), {"cfg": {}})()) == FIVE  # none chosen: every level
    prof = LP.normalise({"a": {"lys": ["light.a"], "niveauer": ["Mellem", "Fuld"]},
                         "b": {"lys": ["light.b"], "niveauer": ["Mellem", "Fuld"], "niveau_n": 5}})
    assert "niveau_n" not in prof["a"] and prof["a"]["niveauer"] == ["Mellem", "Fuld"]  # stored as before
    assert LP.active_rooms(prof, "Svagt", "Niveau4") == ["a"]


# ------------------------------------------------------------------ backward compatibility (b9 data, 3 levels)
B9_DATA = {
    "on": False, "auto": True, "dry_run": False, "level": "Fuld", "light": "Slukket", "when": "Over prisgrænsen",
    "numbers": {"pris_graense": 5.0, "auto_mellem": 6.0, "auto_fuld": 7.5, "auto_hold_min": 30.0},
    "matrix": {"Let": {"l": "Normalt", "p": 1, "s": 0, "k": 1, "u": 1, "v": 0, "e": 0},
               "Mellem": {"l": "Svagt", "p": 1, "s": 1, "k": 1, "u": 1, "v": 1, "e": 1},
               "Fuld": {"l": "Slukket", "p": 1, "s": 1, "k": 1, "u": 1, "v": 1, "e": 1}},
    "active_level": "Fuld", "profiles": {"k": {"lys": ["light.a"], "niveauer": ["Mellem", "Fuld"]}},
}


async def test_b9_data_behaves_as_before(hass, hass_storage, calls, monkeypatch):  # noqa: F811
    hass_storage[f"{DOMAIN}.test"] = {"version": 1, "minor_version": 1, "key": f"{DOMAIN}.test", "data": B9_DATA}
    set_world(hass, price_fn=lambda s: 6.2)
    opts = dict(OPTIONS, custom_parts=[{"id": "pc", "entity": "input_boolean.pc", "value": "off",
                                        "levels": ["Mellem", "Fuld"]}])
    hass.states.async_set("input_boolean.pc", "on")
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    eng.data["dry_run"] = False
    assert eng.level_count() == 3 and eng.levels() == ["Let", "Mellem", "Fuld"]
    assert eng.data["level"] == "Fuld" and eng.number("auto_mellem") == 6.0
    assert eng.auto_limits() == [6.0, 7.5] and eng.settings().limits == (6.0, 7.5)
    sel = hass.states.get("select.sparetilstand_niveau")
    assert sel.state == "Fuld" and sel.attributes["options"] == ["Let", "Mellem", "Fuld", AUTO]
    # The text entity shows exactly the 3 rows it showed before.
    txt = hass.states.get("text.sparetilstand_niveau_dele").state
    assert json.loads(txt) == B9_DATA["matrix"] and len(txt) <= 255
    dele = hass.states.get("sensor.sparetilstand_dele").attributes
    assert dele["niveauer"] == ["Let", "Mellem", "Fuld"] and list(dele["niveau_dele"]) == ["Let", "Mellem", "Fuld"]
    assert dele["niveau_navne"] == {"Let": "Let", "Mellem": "Mellem", "Fuld": "Høj", AUTO: "Automatisk"}
    assert list(dele["niveau_indhold"]) == ["Let", "Mellem", "Fuld"]
    assert dele["niveau_antal"] == 3
    assert [(x["id"], x["navn"], x["fra_kr"]) for x in dele["niveau_liste"]] == [
        ("Let", "Let", 5.0), ("Mellem", "Mellem", 6.0), ("Fuld", "Høj", 7.5)]
    assert dele["niveau_liste"][2]["graense_entity"] == "number.sparetilstand_auto_fuld"
    row = next(r for r in eng.custom_rows() if r["id"] == "custom_pc")
    assert row["med"] == {"Let": False, "Mellem": True, "Fuld": True}
    # Automatisk: Mellem's light choice, levels by the two old limits.
    await eng.set_option("level", AUTO)
    assert eng.data["light"] == "Svagt"
    await eng.set_on(True)
    await eng.async_run()
    assert eng.data["active_level"] == "Mellem" and "custom_pc" in eng.data["saved"]
    assert hass.states.get("sensor.sparetilstand_aktivt_niveau").attributes["visning"] == "Automatisk mellem"
    # The stored numbers/matrix keep their old keys; the new ones are only added.
    assert eng.data["matrix"]["Fuld"] == B9_DATA["matrix"]["Fuld"] and eng.data["level_count"] == 3


# ------------------------------------------------------------------ 5 levels
async def test_five_levels(hass, calls, monkeypatch):  # noqa: F811
    price = {"v": 5.5}
    set_world(hass, price_fn=lambda s: price["v"])
    opts = dict(OPTIONS, custom_parts=[
        {"id": "top", "entity": "input_boolean.top", "value": "off", "levels": ["Niveau4", "Niveau5"], "levels_n": 5},
        {"id": "old", "entity": "input_boolean.old", "value": "off", "levels": ["Fuld"]},
    ])
    hass.states.async_set("input_boolean.top", "on")
    hass.states.async_set("input_boolean.old", "on")
    _, eng = await setup(hass, monkeypatch, dry=False, options=opts, calls=calls)
    eng.data["numbers"]["auto_hold_min"] = 30
    await eng.set_levels(count=5, names=["Let", "Mellem", "Høj", "Spids", "Maks"], limits=[5, 6, 7, 9, 11],
                         parts={"Niveau5": {"k": 0}})
    assert eng.levels() == FIVE and eng.number("auto_niveau4") == 9.0 and eng.number("pris_graense") == 5.0
    assert eng.data["level_names"] == {"Niveau4": "Spids"}  # only names that differ from the default are stored
    assert hass.states.get("number.sparetilstand_auto_niveau5") is not None
    await hass.async_block_till_done()
    sel = hass.states.get("select.sparetilstand_niveau")
    assert sel.attributes["options"] == [*FIVE, AUTO]
    await eng.set_option("level", AUTO)
    assert eng.data["light"] == "Svagt"  # level 2's light choice, on every auto level
    await eng.set_on(True)
    await eng.async_run()
    assert eng.data["active_level"] == "Let"
    # Up two steps at once.
    price["v"] = 9.5
    set_world(hass, price_fn=lambda s: price["v"])
    await eng.async_run()
    assert eng.data["active_level"] == "Niveau4" and eng.data["light"] == "Svagt"
    assert {"custom_top", "custom_old", "stik"} <= set(eng.data["saved"])
    price["v"] = 12.0
    set_world(hass, price_fn=lambda s: price["v"])
    await eng.async_run()
    assert eng.data["active_level"] == "Niveau5" and eng.data["light"] == "Svagt"
    assert "custom_top" in eng.data["saved"] and "stik" not in eng.data["saved"]  # Niveau5's own column: k = 0
    st = hass.states.get("sensor.sparetilstand_aktivt_niveau")
    assert st.state == "Niveau5" and st.attributes["visning"] == "Automatisk maks"
    assert "Automatisk maks" in hass.states.get("sensor.sparetilstand_tekst").state
    dele = hass.states.get("sensor.sparetilstand_dele").attributes
    assert dele["niveau_antal"] == 5 and dele["niveauer"] == FIVE
    assert [(x["id"], x["nummer"], x["navn"], x["fra_kr"]) for x in dele["niveau_liste"]] == [
        ("Let", 1, "Let", 5.0), ("Mellem", 2, "Mellem", 6.0), ("Fuld", 3, "Høj", 7.0), ("Niveau4", 4, "Spids", 9.0),
        ("Niveau5", 5, "Maks", 11.0)]
    assert dele["niveau_liste"][4]["dele"]["k"] == 0 and dele["niveau_dele"]["Niveau5"]["k"] == 0
    assert dele["niveau_navne"]["Niveau4"] == "Spids" and dele["auto_lys_niveau"] == "Mellem"
    assert set(dele["niveau_indhold"]) == set(FIVE)
    assert next(r for r in eng.custom_rows() if r["id"] == "custom_old")["med"]["Niveau5"] is True  # inherited
    # Down: held for the hold time.
    price["v"] = 7.2
    set_world(hass, price_fn=lambda s: price["v"])
    await eng.async_run()
    assert eng.data["active_level"] == "Niveau5"
    eng.data["active_since"] -= 31 * 60
    await eng.async_run()
    assert eng.data["active_level"] == "Fuld" and "custom_top" not in eng.data["saved"]
    assert "custom_old" in eng.data["saved"]
    # The text entity still fits (rows 1-3); writing it keeps the rows of levels 4/5.
    txt = hass.states.get("text.sparetilstand_niveau_dele").state
    assert set(json.loads(txt)) == {"Let", "Mellem", "Fuld"} and len(txt) <= 255
    await eng.set_matrix(txt)
    assert eng.data["matrix"]["Niveau5"]["k"] == 0
    # The plan's level times use the five limits.
    assert eng.settings().limits == (6.0, 7.0, 9.0, 11.0)
    # Everybody away: the highest level in use.
    monkeypatch.setattr(eng, "away_full", lambda: True)
    assert eng.target_level() == "Niveau5"


async def test_one_level(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass, price_fn=lambda s: 20.0)
    _, eng = await setup(hass, monkeypatch, dry=False, calls=calls)
    await eng.set_levels(count=1)
    await hass.async_block_till_done()
    assert hass.states.get("select.sparetilstand_niveau").attributes["options"] == ["Let", AUTO]
    assert eng.data["level"] == "Let"  # Mellem (the default) no longer exists: the highest level in use
    await eng.set_option("level", AUTO)
    assert eng.data["light"] == "Normalt"  # level 1's light choice (there is no level 2)
    await eng.set_on(True)
    await eng.async_run()
    assert eng.data["active_level"] == "Let" and eng.auto_limits() == []
    assert hass.states.get("sensor.sparetilstand_aktivt_niveau").attributes["visning"] == "Automatisk let"
    dele = hass.states.get("sensor.sparetilstand_dele").attributes
    assert dele["niveau_antal"] == 1 and [x["id"] for x in dele["niveau_liste"]] == ["Let"]
    assert not any("skal stige" in x for x in eng.problems())


async def test_lowering_levels_with_a_manual_level_above(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, dry=False, calls=calls)
    await eng.set_levels(count=5)
    await eng.set_option("level", "Niveau5")
    await eng.set_on(True)
    await eng.async_run()
    assert eng.data["active_level"] == "Niveau5"
    await eng.set_levels(count=3)
    await eng.async_run()
    await hass.async_block_till_done()
    assert eng.data["level"] == "Fuld" and eng.data["active_level"] == "Fuld" and eng.data["light"] == "Slukket"
    assert hass.states.get("select.sparetilstand_niveau").state == "Fuld"
    # A level that does not exist (service/automation): the highest one.
    await eng.set_option("level", "Niveau4")
    assert eng.data["level"] == "Fuld"
    # The number of levels and the names survive a restart (stored).
    await eng.set_levels(count=4, names={"Niveau4": "Top"})
    await eng.async_save_now()
    eng.data = {}
    await eng.async_load()
    assert eng.levels() == FIVE[:4] and eng.level_names()["Niveau4"] == "Top"


async def test_limits_must_rise(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    _, eng = await setup(hass, monkeypatch, dry=False, calls=calls)
    await eng.set_levels(count=5)
    with pytest.raises(ValueError):
        await eng.set_levels(limits={"Niveau4": 13.0, "Niveau5": 12.0})
    assert eng.number("auto_niveau4") == 10.0  # nothing changed
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_niveauer", {"fra_kr": {"Niveau5": 1.0}}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_niveauer", {"antal": 4, "navne": {"Niveau4": "Top"},
                                                            "dele": {"Niveau4": {"l": "Svagt"}}}, blocking=True)
    assert eng.levels() == FIVE[:4] and eng.level_name("Niveau4") == "Top"
    assert eng.matrix_row("Niveau4")["l"] == "Svagt" and eng.matrix_row("Niveau4")["v"] == 1
    # Equal limits are fine (the higher level wins); falling ones (set on the number entities) give a warning.
    await eng.set_levels(limits={"Fuld": 10.0, "Niveau4": 10.0})
    await eng.set_option("level", AUTO)
    assert not any("skal stige" in x for x in eng.problems())
    await eng.set_number("auto_niveau4", 9.0)
    assert ("Grænserne for automatisk skal stige: Høj fra 10,00 kr er over Top fra 9,00 kr – Top bruges så allerede "
            "fra 9,00 kr") in eng.problems()


# ------------------------------------------------------------------ options flow
async def test_levels_page_in_the_options_flow(hass):
    hass.states.async_set("input_boolean.example", "on")
    entry = await make_entry(hass)
    eng = entry.runtime_data
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert "levels" in flow["menu_options"]
    flow = await go(hass, flow, "levels")
    assert flow["step_id"] == "levels"
    serialise(flow)
    form = {"count": 4, "name_1": "Let", "name_2": "Mellem", "name_3": "Høj", "name_4": "Top", "name_5": "",
            "limit_1": 5.0, "limit_2": 6.5, "limit_3": 8.0, "limit_4": 7.0, "limit_5": 12.0}
    bad = await hass.config_entries.options.async_configure(flow["flow_id"], form)
    assert bad["errors"] == {"base": "limits_not_rising"} and eng.level_count() == 3
    ok = await hass.config_entries.options.async_configure(flow["flow_id"], dict(form, limit_4=9.5))
    assert ok["step_id"] == "init"
    assert eng.levels() == FIVE[:4] and eng.level_name("Niveau4") == "Top" and eng.number("auto_niveau4") == 9.5
    assert eng.level_name("Niveau5") == "Maks"  # empty name: the default
    # Own parts list the levels in use, with their names.
    flow = await hass.config_entries.options.async_configure(ok["flow_id"], {"next_step_id": "custom"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "custom_add"})
    opts = flow["data_schema"].schema["levels"].config["options"]
    assert [(o["value"], o["label"]) for o in opts] == [("Let", "Let"), ("Mellem", "Mellem"), ("Fuld", "Høj"),
                                                        ("Niveau4", "Top")]
    serialise(flow)
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"entity": "input_boolean.example", "levels": ["Niveau4"]})
    assert flow["step_id"] == "custom_value"
    hass.config_entries.options.async_abort(flow["flow_id"])
