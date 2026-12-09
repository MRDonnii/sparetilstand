"""Preset recovery must preserve selection, exact levels, and later user intent."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.homeassistant.scene import DATA_PLATFORM
from homeassistant.core import Context, Event, State

from custom_components.sparetilstand.lightguard import LightGuard, matches


@pytest.fixture
def world(hass):
    tasks = []
    engine = SimpleNamespace(hass=hass, _stopping=False, simulating=False, _own_ctx={},
                             profile_rooms=lambda: ["room"], never_touch=lambda: set(),
                             profiles=lambda: {"room": {"scene": "scene.preset"}},
                             _room_scene=lambda area, profile: profile["scene"],
                             task=lambda coro, name: tasks.append(coro), log=lambda text: None)

    def expand(ids):
        found = set(ids)
        for eid in list(ids):
            st = hass.states.get(eid)
            if st and st.attributes.get("entity_id"):
                found |= expand(st.attributes["entity_id"])
        return found

    engine._expand = expand
    engine.call = AsyncMock(return_value=True)
    guard = LightGuard(engine)
    guard._dismissed.add("room")  # the first-dismiss on startup is tested separately
    guard.wait = AsyncMock()
    desired = {"light.a": State("light.a", "on", {"brightness": 1}),
               "light.b": State("light.b", "on", {"brightness": 103, "color_temp_kelvin": 2202})}
    hass.data[DATA_PLATFORM] = SimpleNamespace(entities={
        "scene.preset": SimpleNamespace(scene_config=SimpleNamespace(states=desired))})
    hass.states.async_set("scene.preset", "now", {"entity_id": list(desired)})
    hass.states.async_set("light.a", "on", {"brightness": 1})
    hass.states.async_set("light.b", "off")
    yield engine, guard, tasks, desired
    for task in tasks:
        task.close()


def activate(guard):
    guard.on_service(Event("call_service", {"domain": "scene", "service": "turn_on",
                                           "service_data": {"entity_id": "scene.preset"}}, context=Context()))


async def test_retry_only_missing_lamp_with_its_scene_values(hass, world):
    engine, guard, tasks, _ = world

    async def call(domain, service, data, **_kw):
        hass.states.async_set(data["entity_id"], "on", {k: v for k, v in data.items() if k != "entity_id"})
        return True

    engine.call.side_effect = call
    activate(guard)
    await tasks.pop()
    engine.call.assert_awaited_once_with("light", "turn_on", {
        "entity_id": "light.b", "brightness": 103, "color_temp_kelvin": 2202, "transition": 0}, check=False)
    assert not guard.requests


async def test_three_failed_retries_then_visible_warning(world):
    engine, guard, tasks, _ = world
    engine.call.return_value = False
    activate(guard)
    await tasks.pop()
    assert engine.call.await_count == 4
    assert [c.args[0] for c in engine.call.await_args_list] == ["light"] * 3 + ["persistent_notification"]


async def test_successful_lamps_receive_no_repeat(hass, world):
    engine, guard, tasks, _ = world
    hass.states.async_set("light.b", "on", {"brightness": 103, "color_temp_kelvin": 2202})
    activate(guard)
    await tasks.pop()
    engine.call.assert_not_awaited()


@pytest.mark.parametrize("domain,service,data", [
    ("light", "turn_off", {"entity_id": "light.b"}),
    ("light", "turn_on", {"entity_id": "light.b", "brightness": 200}),
    ("light", "turn_off", {"entity_id": "light.group"}),
    ("light", "turn_off", {"entity_id": "all"}),
    ("light", "turn_off", {"label_id": "all_indoor_lights"}),
    ("scene", "apply", {"entities": {"light.b": {"state": "off"}}}),
    ("scene", "reload", {}),
])
async def test_new_user_intent_cancels_pending_recovery(hass, world, domain, service, data):
    engine, guard, tasks, _ = world
    hass.states.async_set("light.group", "on", {"entity_id": ["light.b"]})
    activate(guard)
    guard.on_service(Event("call_service", {"domain": domain, "service": service, "service_data": data},
                           context=Context()))
    await tasks.pop()
    engine.call.assert_not_awaited()


async def test_physical_off_cancels_recovery(world):
    engine, guard, tasks, _ = world
    activate(guard)
    guard.on_state(Event("state_changed", {"old_state": State("light.a", "on"), "new_state": State("light.a", "off")}))
    await tasks.pop()
    engine.call.assert_not_awaited()


async def test_unrelated_room_does_not_cancel(world):
    _engine, guard, _tasks, _ = world
    activate(guard)
    guard.on_service(Event("call_service", {"domain": "light", "service": "turn_off",
                                           "service_data": {"entity_id": "light.other"}}, context=Context()))
    assert "room" in guard.requests


async def test_off_lamps_and_protected_members_are_never_recovered(hass, world):
    engine, guard, _, desired = world
    hass.states.async_set("light.group", "on", {"entity_id": ["light.a", "light.b", "light.c"]})
    desired["light.group"] = State("light.group", "on", {"brightness": 25})
    desired["light.c"] = State("light.c", "off")
    engine.never_touch = lambda: {"light.b"}
    assert guard.scene_targets("scene.preset") == {"light.a": {"brightness": 1}}


@pytest.mark.parametrize("inactive", ["dry", "profile", "stopping"])
async def test_dry_run_profile_end_and_unload_stop_retries(world, inactive):
    engine, guard, tasks, _ = world
    activate(guard)
    if inactive == "dry":
        engine.simulating = True
    elif inactive == "profile":
        engine.profile_rooms = list
    else:
        engine._stopping = True
    await tasks.pop()
    engine.call.assert_not_awaited()


async def test_scene_edit_invalidates_old_request(world):
    engine, guard, tasks, desired = world
    activate(guard)
    desired["light.b"] = State("light.b", "on", {"brightness": 200})
    await tasks.pop()
    engine.call.assert_not_awaited()


async def test_new_preset_supersedes_old_without_removing_new_request(world):
    engine, guard, tasks, _ = world
    activate(guard)
    first = tasks.pop()
    activate(guard)
    latest = guard.requests["room"]
    await first
    assert guard.requests["room"] is latest
    engine.call.assert_not_awaited()


def test_colour_and_brightness_comparison():
    assert matches(State("light.x", "on", {"brightness": 102, "color_temp_kelvin": 2200}),
                   {"brightness": 103, "color_temp_kelvin": 2202})
    assert not matches(State("light.x", "on", {"brightness": 200}), {"brightness": 103})
    assert not matches(State("light.x", "unavailable"), {})
    assert not matches(State("light.x", "on", {"xy_color": [0.2, 0.3]}), {"xy_color": [0.5, 0.4]})


async def test_real_loaded_scene_and_event_bus(hass, monkeypatch):
    from homeassistant.setup import async_setup_component
    from pytest_homeassistant_custom_component.common import async_mock_service

    tasks = []
    engine = SimpleNamespace(hass=hass, _stopping=False, simulating=False, _own_ctx={},
                             profile_rooms=lambda: ["room"], never_touch=set,
                             profiles=lambda: {"room": {"scene": "scene.preset"}},
                             _room_scene=lambda area, profile: profile["scene"], _expand=set,
                             task=lambda coro, name: tasks.append(coro), log=lambda text: None,
                             call=AsyncMock(return_value=False))
    guard = LightGuard(engine)
    guard.wait = AsyncMock()
    hass.states.async_set("light.a", "off", {"supported_color_modes": ["brightness"]})
    await async_setup_component(hass, "scene", {"scene": [{"name": "preset", "entities": {
        "light.a": {"state": "on", "brightness": 103}, "light.b": "off"}}]})
    await hass.async_block_till_done()
    async_mock_service(hass, "light", "turn_on")
    async_mock_service(hass, "light", "turn_off")
    unsub = hass.bus.async_listen("call_service", guard.on_service)
    try:
        await hass.services.async_call("scene", "turn_on", {"entity_id": "scene.preset"}, blocking=True)
        await hass.async_block_till_done()
        assert guard.scene_targets("scene.preset") == {"light.a": {"brightness": 103}}
        assert len(tasks) == 1
        await tasks.pop()
        assert [c.args[2]["entity_id"] for c in engine.call.await_args_list if c.args[0] == "light"] == ["light.a"] * 3
    finally:
        unsub()
        for task in tasks:
            task.close()


# ---------------------------------------------------------------------------------------------- 0.1.0b18 review
async def test_b18_no_retry_without_its_own_brightness(hass, world):
    engine, guard, tasks, desired = world
    desired["light.b"] = State("light.b", "on", {"color_temp_kelvin": 2202})  # no level in the scene
    activate(guard)
    await tasks.pop()
    assert not [c for c in engine.call.await_args_list if c.args[0] == "light"]  # never "full first"


async def test_b18_unavailable_lamp_not_retried_one_notice_then_rest(hass, world):
    engine, guard, tasks, _ = world
    hass.states.async_set("light.b", "unavailable")
    activate(guard)
    await tasks.pop()
    assert [c.args[0] for c in engine.call.await_args_list] == ["persistent_notification"]
    engine.call.reset_mock()
    hass.states.async_set("light.b", "off")  # back, but resting after its failure: no retry, no new notice
    activate(guard)
    await tasks.pop()
    engine.call.assert_not_awaited()


async def test_b18_lamp_changed_by_a_person_is_left_alone(hass, world):
    engine, guard, tasks, _ = world
    unsub = hass.bus.async_listen("state_changed", guard.on_state)
    activate(guard)
    hass.states.async_set("light.b", "on", {"brightness": 103, "color_temp_kelvin": 2202})  # the scene arrived
    hass.states.async_set("light.b", "on", {"brightness": 200, "color_temp_kelvin": 2202})  # a dimmer, no service
    await hass.async_block_till_done()
    await tasks.pop()
    unsub()
    assert not [c for c in engine.call.await_args_list if c.args[0] == "light"]


async def test_b18_notice_removed_when_the_room_follows_again(hass, world):
    engine, guard, tasks, _ = world
    engine.call.return_value = False
    activate(guard)
    await tasks.pop()
    guard.failed.clear()
    engine.call.reset_mock()
    hass.states.async_set("light.b", "on", {"brightness": 103, "color_temp_kelvin": 2202})
    activate(guard)
    await tasks.pop()
    assert [(c.args[0], c.args[1]) for c in engine.call.await_args_list] == [("persistent_notification", "dismiss")]
