"""The integration's own page: 0.1.0b11 made a dashboard once; 0.1.0b15 ships its own cards, keeps the page up to date
at every start and lets the user put it on its own dashboard, as a tab on an existing dashboard, or nowhere."""

from __future__ import annotations

from pathlib import Path

import pytest
from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.exceptions import ServiceValidationError
from homeassistant.setup import async_setup_component

from custom_components.sparetilstand import page as PG
from custom_components.sparetilstand.const import DOMAIN

from .test_engine import set_world, setup


async def _cfg(hass, url="sparetilstand"):
    return await hass.data[LOVELACE_DATA].dashboards[url].async_load(False)


def _set_opts(eng, **kw):
    eng.options.update(kw)  # what the engine reads (a saved options flow reloads the entry with them)


async def test_own_page_made_and_kept_up_to_date(hass, monkeypatch):
    assert await async_setup_component(hass, "lovelace", {})
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    assert eng.fresh_install is True
    await eng._sync_page()  # noqa: SLF001 - what the start does by itself
    cfg = await _cfg(hass)
    view = cfg["views"][0]
    card = view["cards"][0]
    assert view["path"] == "sparetilstand"
    assert card["type"] == "custom:sparetilstand-card" and card["entity"] == "switch.sparetilstand"
    assert card["parts"] == "sensor.sparetilstand_dele" and card["plan"] == "sensor.sparetilstand_plan"
    assert card["price_card"]["type"] == "custom:sparetilstand-price-card"
    assert card["price_card"]["planned"][0]["entity"] == "sensor.sparetilstand_plan"
    assert any(s["entity"] == "number.sparetilstand_standby_watt" for s in card["settings"])
    assert "sparetilstand" in hass.data["frontend_panels"]  # in the sidebar like a page made by hand
    assert eng.data["page"]["dashboard_created"] is True
    # The user adds a view and changes the card: next start keeps both, writes the entity keys again.
    card["view_layout"] = {"grid-column": "1 / -1"}
    card["parts"] = "sensor.wrong"
    cfg["views"].append({"title": "Mine", "path": "mine", "cards": [{"type": "markdown", "content": "x"}]})
    await hass.data[LOVELACE_DATA].dashboards["sparetilstand"].async_save(cfg)
    await eng._sync_page()  # noqa: SLF001
    cfg = await _cfg(hass)
    card = cfg["views"][0]["cards"][0]
    assert card["parts"] == "sensor.sparetilstand_dele" and card["view_layout"] == {"grid-column": "1 / -1"}
    assert cfg["views"][1] == {"title": "Mine", "path": "mine", "cards": [{"type": "markdown", "content": "x"}]}
    # The service does the same (no error now that the page is ours).
    res = await hass.services.async_call(DOMAIN, "opret_side", {}, blocking=True, return_response=True)
    assert res["url"] == "/sparetilstand/sparetilstand" and res["oprettet"] is False


async def test_upgrade_with_a_hand_made_page_makes_none(hass, hass_storage, monkeypatch):
    assert await async_setup_component(hass, "lovelace", {})
    hass_storage[f"{DOMAIN}.test"] = {"version": 1, "minor_version": 1, "key": f"{DOMAIN}.test", "data": {"on": False}}
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    assert eng.fresh_install is False
    default = PG._dashboard(hass, "lovelace")  # noqa: SLF001
    await default.async_save({"views": [{"title": "Spar", "path": "spar",
                                         "cards": [{"type": "custom:ha-power-save-card", "entity": "switch.sparetilstand"}]}]})
    await eng._sync_page()  # noqa: SLF001
    assert "sparetilstand" not in hass.data[LOVELACE_DATA].dashboards
    assert eng.data["page"]["skipped"] is True
    await eng._sync_page()  # noqa: SLF001 - also not at the next start
    assert "sparetilstand" not in hass.data[LOVELACE_DATA].dashboards


async def test_upgrade_without_a_page_makes_one(hass, hass_storage, monkeypatch):
    assert await async_setup_component(hass, "lovelace", {})
    hass_storage[f"{DOMAIN}.test"] = {"version": 1, "minor_version": 1, "key": f"{DOMAIN}.test", "data": {"on": False}}
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    await eng._sync_page()  # noqa: SLF001
    assert (await _cfg(hass))["views"][0]["cards"][0]["type"] == "custom:sparetilstand-card"


async def test_tab_on_a_dashboard_take_over_and_move(hass, monkeypatch):
    assert await async_setup_component(hass, "lovelace", {})
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    default = PG._dashboard(hass, "lovelace")  # noqa: SLF001
    home = {"title": "Hjem", "path": "hjem", "cards": [{"type": "markdown", "content": "hej"}]}
    await default.async_save({"views": [home]})
    # A new tab is added; the other tab is not touched.
    out = await PG.async_sync_page(hass, eng, mode="tab", dashboard="lovelace", explicit=True)
    assert out["oprettet"] is True and out["url"] == "/lovelace/sparetilstand"
    cfg = await default.async_load(False)
    assert cfg["views"][0] == home and cfg["views"][1]["path"] == "sparetilstand"
    assert "sparetilstand" not in hass.data[LOVELACE_DATA].dashboards
    # Moving it to its own page removes the tab it made itself.
    out = await PG.async_sync_page(hass, eng, mode="own", explicit=True)
    assert out["oprettet"] is True
    assert (await default.async_load(False))["views"] == [home]
    # Back to a tab on a dashboard that already has a tab "sparetilstand" made by hand: not ours.
    hand = {"title": "Sparetilstand", "path": "sparetilstand", "type": "custom:grid-layout", "cards": [
        {"type": "custom:gap-card"},
        {"type": "custom:ha-power-save-card", "entity": "switch.sparetilstand", "view_layout": {"grid-column": "1 / -1"},
         "price_card": {"type": "custom:th-electricity-price-card", "levels": {"cheap": "input_number.cheap"},
                        "classic": {"type": "custom:ha-electricity-price-card"}}},
        {"type": "custom:ha-navbar-card"},
    ]}
    await default.async_save({"views": [home, hand]})
    with pytest.raises(PG.PageExists):
        await PG.async_sync_page(hass, eng, mode="tab", dashboard="lovelace", explicit=True)
    with pytest.raises(ServiceValidationError):
        _set_opts(eng, page_mode="tab", page_dashboard="lovelace")
        await hass.services.async_call(DOMAIN, "opret_side", {}, blocking=True, return_response=True)
    # Taken over: only the power save card is swapped (navbar, gap card, layout and the user's keys stay).
    res = await hass.services.async_call(DOMAIN, "opret_side", {"genskab": True}, blocking=True, return_response=True)
    assert res["overtaget"] is True
    cfg = await default.async_load(False)
    v = cfg["views"][1]
    assert cfg["views"][0] == home and v["type"] == "custom:grid-layout"
    assert [c["type"] for c in v["cards"]] == ["custom:gap-card", "custom:sparetilstand-card", "custom:ha-navbar-card"]
    c = v["cards"][1]
    assert c["view_layout"] == {"grid-column": "1 / -1"} and c["parts"] == "sensor.sparetilstand_dele"
    assert c["price_card"]["type"] == "custom:sparetilstand-price-card"
    assert c["price_card"]["levels"]["cheap"] == "input_number.cheap" and c["price_card"]["classic"]
    assert eng.data["page_backup"]["views"][1] == hand
    # The own page it made before is cleared up; a tab taken over is never removed when moving away.
    assert "sparetilstand" not in hass.data[LOVELACE_DATA].dashboards
    await PG.async_sync_page(hass, eng, mode="own", explicit=True)
    assert len((await default.async_load(False))["views"]) == 2


async def test_foreign_own_dashboard_is_left_alone(hass, monkeypatch):
    assert await async_setup_component(hass, "lovelace", {})
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    await PG._make_own_dashboard(hass)  # noqa: SLF001 - as if the user had made /sparetilstand
    await hass.data[LOVELACE_DATA].dashboards["sparetilstand"].async_save({"views": [{"title": "Mit"}]})
    await eng._sync_page()  # noqa: SLF001
    assert (await _cfg(hass)) == {"views": [{"title": "Mit"}]}
    out = await PG.async_sync_page(hass, eng, adopt=True, explicit=True)
    assert out["oprettet"] is True and eng.data["page_backup"] == {"views": [{"title": "Mit"}]}


async def test_none_makes_no_page(hass, monkeypatch):
    assert await async_setup_component(hass, "lovelace", {})
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    _set_opts(eng, page_mode="none")
    await eng._sync_page()  # noqa: SLF001
    assert "sparetilstand" not in hass.data[LOVELACE_DATA].dashboards


def test_card_file_has_its_own_tags():
    js = (Path(PG.__file__).parent / "frontend" / "sparetilstand-card.js").read_text()
    assert 'customElements.define("sparetilstand-card"' in js and 'customElements.define("sparetilstand-price-card"' in js
    assert '"ha-power-save-card"' not in js and '"th-electricity-price-card"' not in js
