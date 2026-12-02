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
