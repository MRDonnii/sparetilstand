"""0.1.0b24: lights and Adaptive Lighting – manual control from before kept, AL configs with light groups, an own part
"alle auto-niveauer" following the rooms' column, the dimming cap at the scene's own level, ambient lamps left alone,
the AL guard not fighting what others switched on, and the YAML helpers counted as our own. Example data only."""

from __future__ import annotations

from homeassistant.core import Context
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from .test_engine import OPTIONS, set_world, setup

AL = "switch.adaptive_lighting_kitchen"
K1, K2, KG, KX = "light.kitchen_1", "light.kitchen_2", "light.kitchen_group", "light.kitchen_extra"


def _al(hass, lights):
    entry = MockConfigEntry(domain="adaptive_lighting", data={}, options={"lights": lights}, entry_id="al_k")
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create("switch", "adaptive_lighting", "al-k",
                                           suggested_object_id="adaptive_lighting_kitchen", config_entry=entry)


async def test_al_group_config_and_manual_control_from_before(hass, monkeypatch):
    set_world(hass)
    _al(hass, [KG])
    hass.states.async_set(KG, "on", {"entity_id": [K1, K2]})
    hass.states.async_set(AL, "on", {"manual_control": [K2]})  # K2 was under manual control before
    mc = async_mock_service(hass, "adaptive_lighting", "set_manual_control")
    _, eng = await setup(hass, monkeypatch)
    # L7: the AL config names the group; its members are found
    assert eng.al_switches([K1, K2]) == {AL: [K1, K2]}
    await eng._al_manual([K1, K2], True)  # noqa: SLF001
    assert mc[-1].data["lights"] == [K1, K2] and mc[-1].data["manual_control"] is True
    assert eng.data["al_manual_before"] == [K2]
    # R6: handed back – only K1 (K2 stays manual, exactly as before)
    await eng._al_manual([K1, K2], False)  # noqa: SLF001
    assert mc[-1].data["lights"] == [K1] and mc[-1].data["manual_control"] is False
    assert "al_manual_before" not in eng.data and not eng.data["al_manual"]


async def test_auto_all_part_follows_the_rooms_column(hass, monkeypatch):
    set_world(hass)
    hass.states.async_set(AL, "on")
    part = {"id": "al", "entity": AL, "value": "off", "levels": ["Mellem", "Fuld"], "auto_all": True}
    _, eng = await setup(hass, monkeypatch, options={**OPTIONS, "custom_parts": [part]})
    await eng.set_option("level", "Automatisk efter pris")
    await eng.set_cell("custom_al", "Let", "ror_ikke")  # stored cell on level 1
    await eng.set_cell("custom_al", "Mellem", "vaerdi")
    # L1: in Automatisk the auto light column (Mellem) decides on every auto level – as for the rooms
    assert eng.cell("custom_al", "Let") == eng.cell("custom_al", "Mellem") == "vaerdi"
    await eng.set_option("level", "Let")  # a fixed level uses its own cell
    assert eng.cell("custom_al", "Let") == "ror_ikke"


async def test_dim_uses_scene_targets_and_leaves_ambient_lamps(hass, monkeypatch):
    set_world(hass)
    reg = er.async_get(hass)
    from homeassistant.helpers import area_registry as ar

    ar.async_get(hass).async_create("Kitchen")  # id "kitchen"
    for e in (K1, KX):
        reg.async_get_or_create("light", "demo", e, suggested_object_id=e.split(".")[1])
        reg.async_update_entity(e, area_id="kitchen")
    _, eng = await setup(hass, monkeypatch)
    calls = async_mock_service(hass, "light", "turn_on")
    offs = async_mock_service(hass, "light", "turn_off")
    await eng.set_profile("kitchen", {"lys": [K1], "pct": 41, "niveauer": ["Let", "Mellem", "Fuld"]})
    await eng.set_option("profiles_on", True)
    await eng.set_option("level", "Automatisk efter pris")
    await eng.set_on(True)
    assert eng.profile_rooms() == ["kitchen"]
    eng.data["light_since"] = 0
    monkeypatch.setattr(eng, "_scene_targets_for", lambda area, p: {K1: {"brightness": 51}})
    auto = Context(parent_id="automation-room")
    hass.states.async_set(K1, "on", {"brightness": 255}, context=auto)
    amb = Context(parent_id="x")
    eng._ambient_ctx[amb.id] = 1e18  # noqa: SLF001 - as if automation.ambientlys_central_styring ran
    hass.states.async_set(KX, "on", {"brightness": 80}, context=amb)
    await eng._dim()  # noqa: SLF001
    # L6: capped at the scene's own brightness for that lamp (51), not the room's 41 %
    assert [c.data for c in calls] == [{"entity_id": [K1], "brightness": 51, "transition": 0}]
    # L4: the ambient lamp the ambient automation switched on is not switched off
    assert not offs
    # ... but a lamp outside the profile switched on by another automation is
    hass.states.async_set(KX, "on", {"brightness": 90}, context=auto)
    await eng._dim()  # noqa: SLF001
    assert offs and offs[-1].data["entity_id"] == [KX]


async def test_yaml_helper_context_is_our_own(hass, monkeypatch):
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    ctx = Context()
    hass.bus.async_fire("automation_triggered", {"entity_id": "automation.sparetilstand_al_slukket_vagt"}, context=ctx)
    other = Context()
    hass.bus.async_fire("automation_triggered", {"entity_id": "automation.lysstyring_global"}, context=other)
    await hass.async_block_till_done()
    assert eng.own_context(ctx) and not eng.own_context(other)


async def test_is_al_uses_the_registry(hass, monkeypatch):
    set_world(hass)
    reg = er.async_get(hass)
    reg.async_get_or_create("switch", "adaptive_lighting", "renamed", suggested_object_id="bath_mirror_al")
    reg.async_get_or_create("switch", "template", "fake", suggested_object_id="adaptive_lighting_fake")
    _, eng = await setup(hass, monkeypatch)
    assert eng.is_al("switch.bath_mirror_al")  # R5: renamed, found by its platform
    assert not eng.is_al("switch.adaptive_lighting_fake")  # a look-alike name from another integration
    assert eng.is_al("switch.adaptive_lighting_unregistered")  # not in the registry: the name decides
