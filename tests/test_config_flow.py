"""Config flow and options flow."""

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.sparetilstand.const import DOMAIN


async def test_user_flow_creates_entry(hass):
    hass.states.async_set("sensor.example_price", "2.1", {"prices": []})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    bad = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"price_entity": "sensor.missing", "resolution": "quarter"}
    )
    assert bad["errors"] == {"price_entity": "entity_not_found"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"price_entity": "sensor.example_price", "resolution": "hour"}
    )
    # 0.1.0b15: then where the page goes.
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "place"
    serialise(result)
    bad = await hass.config_entries.flow.async_configure(result["flow_id"], {"page_mode": "tab"})
    assert bad["errors"] == {"page_dashboard": "page_no_dashboard"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"page_mode": "own"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"]["resolution"] == "hour" and result["options"]["page_mode"] == "own"
    await hass.async_block_till_done()
    # Only one instance.
    again = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert again["type"] is FlowResultType.ABORT


PATH = {
    "price": [], "lights": ["lights_menu"], "lightprofiles": ["lights_menu"], "decor": ["devices"], "screen": ["devices"],
    "plugs": ["devices"], "exhaust": ["devices"], "heat": ["climate_menu"], "ventilation": ["climate_menu"],
    "notify": [], "savings": ["savings_menu"], "estimate": ["savings_menu"], "extras": [], "custom": [], "preview": [],
}


async def go(hass, flow, step):
    """From the main menu to a page (through its group menu)."""
    for s in [*PATH.get(step, []), step]:
        flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": s})
    return flow


async def make_entry(hass):
    hass.states.async_set("sensor.example_price", "2.1", {"prices": []})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"price_entity": "sensor.example_price", "resolution": "quarter"})
    await hass.config_entries.flow.async_configure(result["flow_id"], {"page_mode": "none"})
    await hass.async_block_till_done()
    return hass.config_entries.async_entries(DOMAIN)[0]


def serialise(flow):
    import voluptuous_serialize
    from homeassistant.helpers import config_validation as cv

    voluptuous_serialize.convert(flow["data_schema"], custom_serializer=cv.custom_serializer)


async def test_options_flow_pages_and_heat_pumps(hass):
    hass.states.async_set("climate.example_heat_pump", "heat", {"temperature": 21})
    entry = await make_entry(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["type"] is FlowResultType.MENU
    flow = await go(hass, flow, "decor")
    assert flow["step_id"] == "decor"
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"decor_entities": ["light.example_string_lights"], "decor_name": "Julelys"}
    )
    assert flow["type"] is FlowResultType.MENU and flow["step_id"] == "devices"
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "init"})
    flow = await go(hass, flow, "heat")
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "heat_add"})
    bad = await hass.config_entries.options.async_configure(flow["flow_id"], {"climate": "climate.missing"})
    assert bad["errors"] == {"climate": "entity_not_found"}
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"climate": "climate.example_heat_pump", "supply": "switch.example_supply"}
    )
    assert flow["step_id"] == "heat"
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "climate_menu"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "init"})
    flow = await go(hass, flow, "plugs")
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"plugs": ["switch.example_console"]})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "init"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "save"})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    o = entry.options
    assert o["decor_entities"] == ["light.example_string_lights"] and o["decor_name"] == "Julelys"
    assert o["heat_pumps"] == [{"climate": "climate.example_heat_pump", "supply": "switch.example_supply"}]
    assert o["plugs"] == ["switch.example_console"]
    assert o["price_entity"] == "sensor.example_price"


async def test_options_flow_refuses_locks(hass):
    entry = await make_entry(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await go(hass, flow, "lights")
    try:
        flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"light_ambient": ["lock.front_door"]})
    except Exception:  # the selector itself refuses the domain
        return
    assert flow["errors"] == {"base": "forbidden_domain"}


async def test_every_options_page_renders(hass):
    """Each page must serialise for the frontend (a selector with a bad config gives a 400 in the UI)."""
    entry = await make_entry(hass)
    for page in ["price", "lights", "decor", "screen", "plugs", "exhaust", "ventilation", "notify", "savings",
                 "estimate", "extras", "lightprofiles", "preview", "page"]:
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        flow = await go(hass, flow, page)
        assert flow["step_id"] == page
        serialise(flow)
        hass.config_entries.options.async_abort(flow["flow_id"])
    for sub in ["heat_add", "heat_remove", "heat_extra"]:
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        flow = await go(hass, flow, "heat")
        f2 = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": sub})
        serialise(f2)
        hass.config_entries.options.async_abort(flow["flow_id"])


async def test_light_profile_and_estimate_pages(hass):
    hass.states.async_set("switch.example_console", "on")
    entry = await make_entry(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await go(hass, flow, "lightprofiles")
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"area": "example_room"})
    assert flow["step_id"] == "lightprofile_room"
    serialise(flow)
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"lys": ["light.example_spots"], "pct": 20, "mork": True, "altid": False, "niveauer": ["Mellem"]}
    )
    assert flow["type"] is FlowResultType.MENU and flow["step_id"] == "lights_menu"
    prof = entry.runtime_data.profiles()["example_room"]
    assert prof["lys"] == ["light.example_spots"] and prof["pct"] == 20 and prof["niveauer"] == ["Mellem"]
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "init"})
    flow = await go(hass, flow, "estimate")
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"light_energy": "sensor.example_lights_energy", "same_weekday": False}
    )
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "init"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "save"})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["light_energy"] == "sensor.example_lights_energy"


async def test_label_created_in_a_new_home(hass):
    """A new HA has no 'sparetilstand_sluk' label: it is created (else the label picker shows 'unknown')."""
    from homeassistant.helpers import label_registry as lr

    assert lr.async_get(hass).async_get_label("sparetilstand_sluk") is None
    entry = await make_entry(hass)
    label = lr.async_get(hass).async_get_label("sparetilstand_sluk")
    assert label is not None and label.name == "Sparetilstand sluk" and label.icon == "mdi:power-plug-off"
    assert label.color == "green" and label.description
    assert entry.options["plug_label"] == "sparetilstand_sluk"
    # Emptying the field switches the label off (it is not filled in again by itself).
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await go(hass, flow, "plugs")
    serialise(flow)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"plug_label": ""})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "init"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "save"})
    await hass.async_block_till_done()
    assert entry.options["plug_label"] == ""
    assert entry.runtime_data.plug_candidates() == []


async def test_label_recreated_on_setup_and_old_entries(hass):
    """An entry from before (no plug_label stored, so the default is used) gets the label at setup."""
    from homeassistant.helpers import label_registry as lr
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    hass.states.async_set("sensor.example_price", "2.1", {"prices": []})
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={"price_entity": "sensor.example_price"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert lr.async_get(hass).async_get_label("sparetilstand_sluk") is not None


async def test_validation_errors(hass):
    hass.states.async_set("sensor.no_list", "2.1", {"unit_of_measurement": "kr/kWh"})
    hass.states.async_set("sensor.example_price", "2.1", {"prices": []})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    bad = await hass.config_entries.flow.async_configure(result["flow_id"], {"price_entity": "sensor.no_list", "resolution": "quarter"})
    assert bad["errors"] == {"price_entity": "no_price_list"}
    bad = await hass.config_entries.flow.async_configure(result["flow_id"], {"price_entity": "sensor.example_price", "resolution": "entity"})
    assert bad["errors"] == {"resolution_entity": "resolution_entity_missing"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"price_entity": "sensor.example_price", "resolution": "quarter"})
    await hass.config_entries.flow.async_configure(result["flow_id"], {"page_mode": "none"})
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await go(hass, flow, "ventilation")
    bad = await hass.config_entries.options.async_configure(flow["flow_id"], {"vent_normal": "number.vent_normal", "vent_save_mode": "step"})
    assert bad["errors"] == {"base": "vent_need_both"}
    hass.config_entries.options.async_abort(flow["flow_id"])
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await go(hass, flow, "lights")
    bad = await hass.config_entries.options.async_configure(flow["flow_id"], {"dim_exclude_pattern": "(["})
    assert bad["errors"] == {"dim_exclude_pattern": "bad_pattern"}
    hass.config_entries.options.async_abort(flow["flow_id"])
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await go(hass, flow, "notify")
    bad = await hass.config_entries.options.async_configure(flow["flow_id"], {"notify": ["notify.mobile_app_nobody"]})
    assert bad["errors"] == {"notify": "notify_unknown"}


async def test_custom_parts_in_the_flow(hass):
    hass.states.async_set("select.example_power_profile", "Ydelse", {"options": ["Ydelse", "Balanceret", "Strømbesparelse"]})
    hass.states.async_set("number.example_setpoint", "21", {"min": 5, "max": 30, "step": 0.5, "unit_of_measurement": "°C"})
    hass.states.async_set("light.example_lamp", "on", {"brightness": 200})
    hass.states.async_set("climate.example_room", "heat", {"temperature": 22, "hvac_modes": ["off", "heat"], "min_temp": 7, "max_temp": 30})
    hass.states.async_set("sensor.example_printer", "idle")
    entry = await make_entry(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await go(hass, flow, "custom")
    assert flow["type"] is FlowResultType.MENU and flow["menu_options"] == ["custom_add", "init"]
    # A select: value from its own list; on all levels.
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "custom_add"})
    assert flow["step_id"] == "custom_entity"
    serialise(flow)
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"entity": "select.example_power_profile", "name": "PC-profil", "levels": ["Let", "Mellem", "Fuld"]})
    assert flow["step_id"] == "custom_value"
    serialise(flow)
    bad = await hass.config_entries.options.async_configure(flow["flow_id"], {"value": "Strømbesparelse", "busy_entity": "sensor.example_printer"})
    assert bad["errors"] == {"busy_entity": "busy_needs_rule"}
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"value": "Strømbesparelse"})
    assert flow["step_id"] == "custom"
    # A number with a busy guard, only on Fuld.
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "custom_add"})
    bad = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"entity": "select.example_power_profile", "levels": ["Fuld"]})
    assert bad["errors"] == {"entity": "custom_duplicate"}
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"entity": "number.example_setpoint", "levels": ["Fuld"]})
    serialise(flow)
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"value": 18, "busy_entity": "sensor.example_printer", "busy_states": ["printing"]})
    # A light dimmed to 30 % and a thermostat set to 17 °C.
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "custom_add"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"entity": "light.example_lamp", "levels": ["Mellem", "Fuld"]})
    serialise(flow)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"mode": "pct", "pct": 30})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "custom_add"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"entity": "climate.example_room", "levels": ["Fuld"]})
    serialise(flow)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"mode": "temp", "temperature": 17})
    assert flow["menu_options"] == ["custom_add", "custom_edit", "custom_remove", "init"]
    # Edit the first one: new value, same id.
    first_id = next(c["id"] for c in hass.config_entries.options._progress[flow["flow_id"]].o["custom_parts"]  # noqa: SLF001
                    if c["entity"].startswith("select."))
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "custom_edit"})
    serialise(flow)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"part": first_id})
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"entity": "select.example_power_profile", "name": "PC-profil", "levels": ["Mellem", "Fuld"]})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"value": "Balanceret"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "init"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "save"})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    parts = {c["entity"]: c for c in entry.options["custom_parts"]}
    assert parts["select.example_power_profile"] == {
        "id": first_id, "entity": "select.example_power_profile", "name": "PC-profil", "levels": ["Mellem", "Fuld"],
        "value": "Balanceret"}
    assert parts["number.example_setpoint"]["value"] == "18" and parts["number.example_setpoint"]["busy_states"] == ["printing"]
    assert parts["light.example_lamp"]["value"] == "30"
    assert parts["climate.example_room"]["value"] == "17"
    # The preview lists them on their levels.
    prev = entry.runtime_data.level_preview()
    assert any("PC-profil" in x for x in prev["Fuld"]) and not any("PC-profil" in x for x in prev["Let"])
    assert any("dæmpes til 30 %" in x for x in prev["Mellem"])
    # Remove one.
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await go(hass, flow, "custom")
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "custom_remove"})
    serialise(flow)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"remove": [first_id]})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "init"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "save"})
    await hass.async_block_till_done()
    assert "select.example_power_profile" not in {c["entity"] for c in entry.options["custom_parts"]}
