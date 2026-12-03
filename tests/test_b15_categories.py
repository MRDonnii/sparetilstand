"""0.1.0b15: categories and order in the device table (only for showing it; the choices stay per device)."""

from __future__ import annotations

import pytest
from homeassistant.exceptions import ServiceValidationError

from custom_components.sparetilstand.categories import fold, suggest
from custom_components.sparetilstand.const import DOMAIN

from .test_engine import setup, set_world


@pytest.mark.parametrize(
    ("group", "name", "entity", "area", "want"),
    [
        ("rum", "Køkken", None, None, "lys"),
        ("varme", "Stue", "climate.stue", None, "varme"),
        ("egne", "Opvaskemaskine", "switch.kokkenet_opvaskemaskine", None, "hvidevarer"),
        ("egne", "Vaskemaskine", "switch.vaskemaskine", None, "hvidevarer"),
        ("egne", "Tørretumbler", "switch.torretumbler", None, "hvidevarer"),
        ("stik", "Køleskab", "switch.garagen_koleskabet_garagen", "Garagen", "hvidevarer"),
        ("stik", "Mads PlayStation", "switch.mads_playstation", None, "underholdning"),
        ("stik", "Garage PC", "switch.garage_pc", "Garagen", "it"),
        ("stik", "3D-printer", "switch.printer", None, "it"),
        ("stik", "Kompressor", "switch.kompressor", None, "garage"),
        ("stik", "Stik", "switch.stik_7", "Garagen", "garage"),
        ("stik", "Stik", "switch.stik_8", None, "andet"),
        ("skaerm", "Kiosk", "light.kiosk_screen", None, "it"),
        ("udsugning", "Udsugning", None, None, "ventilation"),
        ("pynt", "Juletræ", "switch.juletrae", None, "udelys"),
        ("egne", "Lampe i stuen", "light.stuen", None, "lys"),
        ("egne", "TV", "media_player.tv", None, "underholdning"),
    ],
)
def test_suggestion(group, name, entity, area, want):
    assert suggest(group, name, entity, area) == want


def test_fold():
    assert fold("Tørretumbler Æble Å") == "torretumbler aeble a"


async def test_categories_order_and_services(hass, monkeypatch):
    set_world(hass)
    entry, eng = await setup(hass, monkeypatch)
    for e, n in (("switch.opvask", "Opvaskemaskine"), ("switch.vask", "Vaskemaskine"), ("switch.tumbler", "Tørretumbler")):
        hass.states.async_set(e, "on", {"friendly_name": n})
        await entry.runtime_data.add_device(e, n)
        await hass.async_block_till_done()  # the entry reloads with the new options
    eng = entry.runtime_data
    m = eng.cell_matrix()
    cats = [c["id"] for c in m["kategorier"]]
    assert cats[:4] == ["lys", "udelys", "varme", "ventilation"] and "hvidevarer" in cats
    rows = m["raekker"]
    kat = {r["navn"]: r["kategori"] for r in rows}
    assert kat["Opvaskemaskine"] == kat["Vaskemaskine"] == kat["Tørretumbler"] == "hvidevarer"
    # Shown category by category.
    order = [cats.index(r["kategori"]) for r in rows]
    assert order == sorted(order)
    hv = [r["id"] for r in rows if r["kategori"] == "hvidevarer"]
    assert len(hv) == 3

    async def svc(name, **data):
        return await hass.services.async_call(DOMAIN, name, data, blocking=True, return_response=True)

    # Move the last one up: it changes place with the one before, within the category.
    await svc("flyt_enhed", **{"del": hv[2], "retning": "op"})
    hv2 = [r["id"] for r in eng.cell_matrix()["raekker"] if r["kategori"] == "hvidevarer"]
    assert hv2 == [hv[0], hv[2], hv[1]]
    # The first cannot go further up (stays in its category).
    await svc("flyt_enhed", **{"del": hv2[0], "retning": "op"})
    assert [r["id"] for r in eng.cell_matrix()["raekker"] if r["kategori"] == "hvidevarer"] == hv2
    # A new category, a device put in it, the category renamed and moved up.
    res = await svc("opret_kategori", navn="Køkken")
    cid = res["kategori"]
    assert cid == "kokken"
    await svc("set_kategori", **{"del": hv[0], "kategori": cid})
    r0 = next(r for r in eng.cell_matrix()["raekker"] if r["id"] == hv[0])
    assert r0["kategori"] == cid and r0["kategori_egen"] is True and r0["kategori_forslag"] == "hvidevarer"
    await svc("omdoeb_kategori", kategori=cid, navn="Køkkenet")
    await svc("flyt_kategori", kategori=cid, retning="op")
    cats = eng.cell_matrix()["kategorier"]
    assert cats[-2] == {"id": cid, "navn": "Køkkenet"} and cats[-1]["id"] == "andet"
    with pytest.raises(ServiceValidationError):
        await svc("opret_kategori", navn="køkkenet")
    with pytest.raises(ServiceValidationError):
        await svc("set_kategori", **{"del": hv[0], "kategori": "findes_ikke"})
    # Deleting the category puts the device back in its suggestion.
    await svc("slet_kategori", kategori=cid)
    r0 = next(r for r in eng.cell_matrix()["raekker"] if r["id"] == hv[0])
    assert r0["kategori"] == "hvidevarer" and r0["kategori_egen"] is False
    # Deleting "Andet" still shows rows without a category under Andet (at the end).
    await svc("slet_kategori", kategori="andet")
    await svc("slet_kategori", kategori="hvidevarer")
    m = eng.cell_matrix()
    assert m["kategorier"][-1] == {"id": "andet", "navn": "Andet"}
    assert next(r for r in m["raekker"] if r["id"] == hv[0])["kategori"] == "andet"
    # It is in the sensor the card reads, and it survives a reload.
    await eng.async_save_now()
    st = hass.states.get("sensor.sparetilstand_dele")
    assert "kategorier" in st.attributes["del_matrix"]
    entry = eng.entry
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    eng2 = entry.runtime_data
    assert "hvidevarer" not in [c["id"] for c in eng2.cell_matrix()["kategorier"]]
