"""0.1.0b9: light profiles turn on straight at the preset; "Gem det lys der er tændt nu"."""

from __future__ import annotations

from custom_components.sparetilstand import lightprofiles as LP

from .test_engine import calls, set_world, setup  # noqa: F401


def test_call_groups_per_lamp_and_warm():
    p = LP.normalise({"r": {"lys": ["light.a", "light.b", "light.c"], "pct": 10,
                            "lamper": {"light.a": {"pct": 12, "k": 2300}, "light.x": {"pct": 50}}}})["r"]
    assert p["lamper"] == {"light.a": {"pct": 12, "k": 2300}}  # lamps outside "lys" are dropped
    calls_ = LP.call_groups(p, ["light.a", "light.b", "light.c"], {"light.a", "light.b"}, 2400)
    assert calls_ == [
        {"entity_id": ["light.c"], "brightness_pct": 10, "transition": 0},
        {"entity_id": ["light.b"], "brightness_pct": 10, "color_temp_kelvin": 2400, "transition": 0},
        {"entity_id": ["light.a"], "brightness_pct": 12, "color_temp_kelvin": 2300, "transition": 0},
    ]


async def test_save_room_preset(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("sun.sun", "below_horizon")
    hass.states.async_set("light.strip", "on", {"brightness": 26, "color_mode": "color_temp", "color_temp_kelvin": 2403})
    hass.states.async_set("light.spot", "on", {"brightness": 51, "color_mode": "brightness"})
    hass.states.async_set("light.zone", "on", {"brightness": 51, "entity_id": ["light.spot"]})
    hass.states.async_set("light.lamp_off", "off")
    _, eng = await setup(hass, monkeypatch, dry=False, calls=calls)
    monkeypatch.setattr(eng, "lights_in_areas", lambda areas: {e: "k" for e in
                                                                ("light.strip", "light.spot", "light.zone", "light.lamp_off")})
    res = await eng.save_room_preset("k")
    assert res["gemt"] and res["lamper"] == {"light.spot": {"pct": 20, "k": None}, "light.strip": {"pct": 11, "k": 2403}}
    p = eng.profiles()["k"]
    assert p["lys"] == ["light.spot", "light.strip"] and p["pct"] == 20 and p["lamper"]["light.strip"]["k"] == 2403
    # Turning the room on uses each lamp's own level.
    await eng.set_option("profiles_on", True)
    await eng.set_option("level", "Mellem")
    await eng.set_on(True)
    await eng.async_run(periodic=True)
    hass.states.async_set("light.strip", "off", {"supported_color_modes": ["color_temp"]})
    hass.states.async_set("light.spot", "off", {"supported_color_modes": ["brightness"]})
    await eng.turn_on_room("k")
    sent = [c.data for c in calls["light.turn_on"]][-2:]
    assert {"entity_id": ["light.strip"], "brightness_pct": 11, "color_temp_kelvin": 2403, "transition": 0} in sent  # 0.1.0b24: not Hue -> no fade
    assert {"entity_id": ["light.spot"], "brightness_pct": 20, "transition": 0} in sent
    # A hand edit of the % puts the room back on one level.
    await eng.set_profile("k", {"pct": 8})
    assert eng.profiles()["k"]["lamper"] == {}
    # Nothing on: nothing saved.
    hass.states.async_set("light.strip", "off")
    res = await eng.save_room_preset("k")
    assert res["gemt"] is False
