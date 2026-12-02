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
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"]["resolution"] == "hour"
    await hass.async_block_till_done()
    # Only one instance.
    again = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert again["type"] is FlowResultType.ABORT


async def test_options_flow_pages_and_heat_pumps(hass):
    hass.states.async_set("sensor.example_price", "2.1", {"prices": []})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"price_entity": "sensor.example_price", "resolution": "quarter"}
    )
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["type"] is FlowResultType.MENU
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "decor"})
    assert flow["step_id"] == "decor"
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"decor_entities": ["light.example_string_lights"], "decor_name": "Julelys"}
    )
    assert flow["type"] is FlowResultType.MENU
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "heat"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "heat_add"})
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"climate": "climate.example_heat_pump", "supply": "switch.example_supply"}
    )
    assert flow["step_id"] == "heat"
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "init"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "plugs"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"plugs": ["switch.example_console"]})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "save"})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    o = entry.options
    assert o["decor_entities"] == ["light.example_string_lights"] and o["decor_name"] == "Julelys"
    assert o["heat_pumps"] == [{"climate": "climate.example_heat_pump", "supply": "switch.example_supply"}]
    assert o["plugs"] == ["switch.example_console"]
    assert o["price_entity"] == "sensor.example_price"


async def test_options_flow_refuses_locks(hass):
    hass.states.async_set("sensor.example_price", "2.1", {"prices": []})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    await hass.config_entries.flow.async_configure(result["flow_id"], {"price_entity": "sensor.example_price", "resolution": "quarter"})
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "lights"})
    try:
        flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"light_ambient": ["lock.front_door"]})
    except Exception:  # the selector itself refuses the domain
        return
    assert flow["errors"] == {"base": "forbidden_domain"}


async def test_every_options_page_renders(hass):
    """Each page must serialise for the frontend (a selector with a bad config gives a 400 in the UI)."""
    import voluptuous_serialize

    from homeassistant.helpers import config_validation as cv

    hass.states.async_set("sensor.example_price", "2.1", {"prices": []})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    await hass.config_entries.flow.async_configure(result["flow_id"], {"price_entity": "sensor.example_price", "resolution": "quarter"})
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    pages = ["price", "lights", "decor", "screen", "plugs", "exhaust", "ventilation", "notify", "savings", "estimate",
             "extras", "lightprofiles"]
    for page in pages:
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": page})
        assert flow["step_id"] == page
        voluptuous_serialize.convert(flow["data_schema"], custom_serializer=cv.custom_serializer)
        hass.config_entries.options.async_abort(flow["flow_id"])
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "heat"})
    for sub in ["heat_add", "heat_remove", "heat_extra"]:
        f2 = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": sub})
        voluptuous_serialize.convert(f2["data_schema"], custom_serializer=cv.custom_serializer)
        hass.config_entries.options.async_abort(flow["flow_id"])
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "heat"})


async def test_light_profile_and_estimate_pages(hass):
    import voluptuous_serialize

    from homeassistant.helpers import config_validation as cv

    hass.states.async_set("sensor.example_price", "2.1", {"prices": []})
    hass.states.async_set("switch.example_console", "on")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    await hass.config_entries.flow.async_configure(result["flow_id"], {"price_entity": "sensor.example_price", "resolution": "quarter"})
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "lightprofiles"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"area": "example_room"})
    assert flow["step_id"] == "lightprofile_room"
    voluptuous_serialize.convert(flow["data_schema"], custom_serializer=cv.custom_serializer)
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"lys": ["light.example_spots"], "pct": 20, "mork": True, "altid": False, "niveauer": ["Mellem"]}
    )
    assert flow["type"] is FlowResultType.MENU
    prof = entry.runtime_data.profiles()["example_room"]
    assert prof["lys"] == ["light.example_spots"] and prof["pct"] == 20 and prof["niveauer"] == ["Mellem"]
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "estimate"})
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"light_energy": "sensor.example_lights_energy", "same_weekday": False}
    )
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "save"})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["light_energy"] == "sensor.example_lights_energy"
