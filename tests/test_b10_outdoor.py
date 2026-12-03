"""0.1.0b10: outdoor light rows (indkørsel/terrasse): the mode is only held and shown (udelys_tilstand)."""

from __future__ import annotations

from custom_components.sparetilstand.const import DOMAIN

from .test_config_flow import go, make_entry
from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

AUTO = "Automatisk efter pris"


def modes(hass):
    return hass.states.get("sensor.sparetilstand_dele").attributes["udelys_tilstand"]


async def test_outdoor_rows(hass, calls, monkeypatch):  # noqa: F811
    price = {"v": 6.0}
    set_world(hass, price_fn=lambda s: price["v"])
    opts = dict(OPTIONS, outdoor_light_areas=["terrasse", "indkorsel"])
    _, eng = await setup(hass, monkeypatch, dry=False, options=opts, calls=calls)
    m = hass.states.get("sensor.sparetilstand_dele").attributes["del_matrix"]
    rows = {r["id"]: r for r in m["raekker"] if r["gruppe"] == "udelys"}
    assert list(rows) == ["udelys:indkorsel", "udelys:terrasse"]
    r = rows["udelys:indkorsel"]
    assert r["navn"] == "Udelys – indkørsel" and r["ikon"] == "mdi:outdoor-lamp" and not r["kan_fjernes"]
    assert r["handlinger"] == [{"id": "normalt", "navn": "Normalt"}, {"id": "bevaegelse", "navn": "Kun ved bevægelse"},
                               {"id": "slukket", "navn": "Slukket"}]
    assert set(r["celler"].values()) == {"bevaegelse"}  # as every day
    assert modes(hass) == {"indkorsel": "normalt", "terrasse": "normalt"}  # off
    await hass.services.async_call(DOMAIN, "set_del_niveau", {"del": "udelys:terrasse", "niveau": "Mellem",
                                                              "handling": "slukket"}, blocking=True)
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert modes(hass) == {"indkorsel": "bevaegelse", "terrasse": "bevaegelse"}
    await eng.set_option("level", "Mellem")
    await eng.async_run()
    assert modes(hass) == {"indkorsel": "bevaegelse", "terrasse": "slukket"}
    # Automatisk: the active auto level's column (outdoor light follows the level).
    eng.data["numbers"].update({"auto_mellem": 6.5, "auto_fuld": 8.0})
    await eng.set_option("level", AUTO)
    await eng.async_run()
    assert eng.data["active_level"] == "Let" and modes(hass)["terrasse"] == "bevaegelse"
    price["v"] = 7.0
    set_world(hass, price_fn=lambda s: price["v"])
    await eng.async_run()
    assert eng.data["active_level"] == "Mellem" and modes(hass)["terrasse"] == "slukket"
    # Dry run: normalt.
    await eng.set_dry_run(True)
    await eng.async_run()
    assert modes(hass) == {"indkorsel": "normalt", "terrasse": "normalt"}


async def test_no_outdoor_rows_without_the_option(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    await setup(hass, monkeypatch, dry=False, calls=calls)
    a = hass.states.get("sensor.sparetilstand_dele").attributes
    assert a["udelys_tilstand"] == {} and not any(r["gruppe"] == "udelys" for r in a["del_matrix"]["raekker"])


async def test_outdoor_areas_in_the_options_flow(hass):
    entry = await make_entry(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await go(hass, flow, "lights")
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"outdoor_light_areas": ["indkorsel"]})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "init"})
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "save"})
    await hass.async_block_till_done()
    assert entry.options["outdoor_light_areas"] == ["indkorsel"]
    assert list(entry.runtime_data.outdoor_modes()) == ["indkorsel"]
