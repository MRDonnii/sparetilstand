"""0.1.0b9: "Automatisk efter pris" keeps one light choice, the hold time only delays a step down, display names,
own parts on every auto level / without power, "manual" automations, room scenes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from homeassistant.core import Context
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.sparetilstand import lightprofiles as LP
from custom_components.sparetilstand import plan as P
from custom_components.sparetilstand.const import level_name

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

AUTO = "Automatisk efter pris"


def test_level_names():
    assert level_name("Fuld") == "Høj" and level_name("Let") == "Let"
    assert level_name("Fuld", auto=True) == "Automatisk høj" and level_name("Mellem", auto=True) == "Automatisk mellem"
    assert level_name(AUTO) == "Automatisk" and level_name(None) == ""


def test_equal_limits_highest_wins():
    assert P.level_for_price(6.18, 5.0, 8.0) == "Mellem"
    assert P.level_for_price(5.0, 5.0, 5.0) == "Fuld"
    assert P.level_for_price(9.0, 10.0, 8.0) == "Fuld"  # limits the wrong way round: still the highest reached


def test_level_times_only_down_waits():
    tz = UTC
    t0 = datetime(2026, 12, 3, 7, 0, tzinfo=tz)
    prices = [6.0, 9.0, 6.0, 6.0, 6.0, 6.0]  # Let 07.00, Mellem 07.15 (up: at once), Let 07.30 (down: held)
    slots = [P.Slot(s=(t0 + timedelta(minutes=15 * i)).timestamp(), e=(t0 + timedelta(minutes=15 * (i + 1))).timestamp(),
                    p=p) for i, p in enumerate(prices)]
    out = P.level_times(t0.isoformat(), (t0 + timedelta(minutes=90)).isoformat(), AUTO, slots, 8.0, 10.0, 1800, tz)
    assert [(x["start"][11:16], x["niveau"]) for x in out] == [("07:00", "Let"), ("07:15", "Mellem"), ("07:45", "Let")]
    assert "Mellem" in P.level_text(out) and "Høj" not in P.level_text(out)


def test_profiles_any_level_in_auto():
    prof = LP.normalise({"a": {"lys": ["light.a"], "niveauer": ["Mellem"]}, "b": {"lys": ["light.b"], "altid": True}})
    assert LP.active_rooms(prof, "Svagt", "Let") == ["b"]
    assert LP.active_rooms(prof, "Svagt", "Let", any_level=True) == ["a", "b"]
    assert LP.active_rooms(prof, "Normalt", "Let", any_level=True) == []
    assert LP.normalise({"a": {"lys": [], "scene": "scene.x"}})["a"]["scene"] == "scene.x"
    assert LP.normalise({"a": {"lys": [], "scene": "light.x"}})["a"]["scene"] is None


async def test_auto_keeps_light_and_steps_up_at_once(hass, calls, monkeypatch):  # noqa: F811
    price = {"v": 6.18}
    set_world(hass, price_fn=lambda s: price["v"])
    opts = dict(OPTIONS, custom_parts=[
        {"id": "al", "entity": "input_boolean.al_stue", "name": "AL", "value": "off", "levels": ["Mellem", "Fuld"],
         "auto_all": True, "no_power": True},
    ])
    hass.states.async_set("input_boolean.al_stue", "on")
    _, eng = await setup(hass, monkeypatch, dry=False, options=opts, calls=calls)
    eng.data["numbers"].update({"auto_mellem": 7.5, "auto_fuld": 10.0, "auto_hold_min": 30})
    await eng.set_option("level", AUTO)
    assert eng.data["light"] == "Svagt"  # the Mellem row's light choice, for every auto level
    await eng.set_on(True)
    await eng.async_run()
    assert eng.data["active_level"] == "Let" and eng.data["light"] == "Svagt"
    assert "custom_al" in eng.data["saved"]  # on every auto level, also Let
    # The user lowers the Mellem limit under the price: applied at once, the hold time does not block a step up.
    await eng.set_number("auto_mellem", 5.0)
    await eng.async_run()
    assert eng.data["active_level"] == "Mellem" and eng.data["light"] == "Svagt"
    # Price up to Fuld: at once, light unchanged (no "Slukket").
    price["v"] = 11.0
    set_world(hass, price_fn=lambda s: price["v"])
    await eng.async_run()
    assert eng.data["active_level"] == "Fuld" and eng.data["light"] == "Svagt"
    assert hass.states.get("binary_sensor.sparetilstand_lys_blokeret").state == "off"
    st = hass.states.get("sensor.sparetilstand_aktivt_niveau")
    assert st.state == "Fuld" and st.attributes["visning"] == "Automatisk høj"
    # Price down: held for the hold time.
    price["v"] = 6.0
    set_world(hass, price_fn=lambda s: price["v"])
    await eng.async_run()
    assert eng.data["active_level"] == "Fuld"
    eng.data["active_since"] -= 31 * 60
    await eng.async_run()
    assert eng.data["active_level"] == "Mellem"
    # A part that uses no power is not reported as "without meter".
    assert not any("uden måler" in x and "1 del" in x for x in eng.problems() if "AL" in x)
    row = next(r for r in eng.custom_rows() if r["id"] == "custom_al")
    assert row["ingen_maaler_noedvendig"] is True and row["auto_alle"] is True
    assert eng.method_text("custom_al", {}) == "Bruger ingen strøm selv – tælles ikke med"
    # A level picked by hand: the part follows its own levels again (not on Let).
    await eng.set_option("level", "Let")
    await eng.async_run()
    assert "custom_al" not in eng.data["saved"] and hass.states.get("input_boolean.al_stue").state == "on"


async def test_manual_automation_is_not_dimmed(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    opts = dict(OPTIONS, manual_automations=["automation.kontakt"])
    _, eng = await setup(hass, monkeypatch, dry=False, options=opts, calls=calls)
    ctx = Context()
    hass.bus.async_fire("automation_triggered", {"entity_id": "automation.kontakt"}, context=ctx)
    other = Context()
    hass.bus.async_fire("automation_triggered", {"entity_id": "automation.andet"}, context=other)
    await hass.async_block_till_done()
    assert eng.manual_context(Context(parent_id=ctx.id)) or eng.manual_context(ctx)
    assert eng.manual_context(ctx)
    assert not eng.manual_context(other)


async def test_room_scene_turn_on_and_save(hass, calls, monkeypatch, tmp_path):  # noqa: F811
    set_world(hass)
    scene_on = async_mock_service(hass, "scene", "turn_on")
    async_mock_service(hass, "scene", "reload")
    _, eng = await setup(hass, monkeypatch, dry=False, calls=calls)
    hass.states.async_set("sun.sun", "below_horizon")
    hass.states.async_set("scene.sparetilstand_k", "2026-12-03", {"entity_id": ["light.a", "light.b"], "id": "sk"})
    hass.states.async_set("light.a", "off")
    hass.states.async_set("light.b", "off")
    await eng.set_profile("k", {"lys": ["light.a", "light.b"], "pct": 10, "niveauer": ["Let", "Mellem", "Fuld"]})
    await eng.set_option("profiles_on", True)
    await eng.set_option("level", AUTO)
    await eng.set_on(True)
    await eng.async_run()
    res = await eng.turn_on_room("k")
    assert res["scene"] == "scene.sparetilstand_k" and scene_on[-1].data == {"entity_id": "scene.sparetilstand_k",
                                                                              "transition": 0}  # b24: no Hue
    # All lamps on: nothing is sent again.
    hass.states.async_set("light.a", "on", {"brightness": 26, "color_mode": "color_temp", "color_temp_kelvin": 2400})
    hass.states.async_set("light.b", "on", {"brightness": 3, "color_mode": "xy", "xy_color": [0.47861, 0.41]})
    n = len(scene_on)
    await eng.turn_on_room("k")
    assert len(scene_on) == n
    # "Gem det lys der er tændt nu" writes the scene in scenes.yaml.
    path = tmp_path / "scenes.yaml"
    path.write_text("- id: other\n  name: Other\n  entities: {}\n- id: sk\n  name: Sparetilstand – K\n  entities: {}\n")
    monkeypatch.setattr(hass.config, "path", lambda *p: str(tmp_path.joinpath(*p)))
    monkeypatch.setattr(eng, "lights_in_areas", lambda areas: {"light.a": "k", "light.b": "k"})
    res = await eng.save_room_preset("k")
    assert res["gemt"] and res["scene"] == "scene.sparetilstand_k"
    from homeassistant.util.yaml import load_yaml

    data = load_yaml(str(path))
    sk = next(x for x in data if x["id"] == "sk")
    assert sk["entities"]["light.a"] == {"state": "on", "brightness": 26, "color_temp_kelvin": 2400}
    assert sk["entities"]["light.b"] == {"state": "on", "brightness": 3, "xy_color": [0.4786, 0.41]}
    assert [x["id"] for x in data] == ["other", "sk"]
    assert eng.profiles()["k"]["scene"] == "scene.sparetilstand_k"


def test_hold_time_step_one_minute():
    """b10: the hold time can be set to the minute."""
    from custom_components.sparetilstand.const import NUMBERS

    assert NUMBERS["auto_hold_min"][1:4] == (0.0, 240.0, 1.0)
