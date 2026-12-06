"""0.1.0b36 tests: automatic away saving, night saving, and 'Hvad ville jeg have sparet?' simulator."""

from __future__ import annotations

import time

from custom_components.sparetilstand.const import SOURCE_AWAY, SOURCE_NIGHT
from custom_components.sparetilstand.whatif import simulate_what_if

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401


async def test_away_save_starts_stops_and_respects_manual_off(hass, calls, monkeypatch):  # noqa: F811
    # Cheap day (2.0 kr < 5.0 kr limit): normal plan does not run.
    set_world(hass, price_fn=lambda s: 2.0)
    hass.states.async_set("binary_sensor.house_away", "on")
    opts = {**OPTIONS, "away_entity": "binary_sensor.house_away"}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    await eng.set_option("away_save", True)
    eng.data["away_since"] = time.time() - 3600  # away for 1h (> 30 min default delay)
    await eng.async_run(periodic=True)
    assert eng.data["on"] is True
    assert eng.data["source"] == SOURCE_AWAY
    assert eng.data["active_level"] == "Let"

    # Manual off during same away session -> does not restart immediately.
    await eng.set_on(False)
    await eng.async_run(periodic=True)
    assert eng.data["on"] is False

    # Someone comes home and leaves again -> starts again.
    hass.states.async_set("binary_sensor.house_away", "off")
    await eng.async_run(periodic=True)
    hass.states.async_set("binary_sensor.house_away", "on")
    await eng.async_run(periodic=True)
    eng.data["away_since"] = time.time() - 3600
    await eng.async_run(periodic=True)
    assert eng.data["on"] is True
    assert eng.data["source"] == SOURCE_AWAY

    # Price limit gate: if vaek_pris_graense is 3.0 kr and price is 2.0 kr -> turns off.
    await eng.set_number("vaek_pris_graense", 3.0)
    await eng.async_run(periodic=True)
    assert eng.data["on"] is False


async def test_night_save_runs_on_lowest_level_and_stops(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass, price_fn=lambda s: 2.0)
    _, eng = await setup(hass, monkeypatch, options=OPTIONS, calls=calls)
    await eng.set_option("night_save", True)
    # Force current hour inside night window
    monkeypatch.setattr(eng, "night_window_now", lambda: True)
    await eng.async_run(periodic=True)
    assert eng.data["on"] is True
    assert eng.data["source"] == SOURCE_NIGHT
    assert eng.data["active_level"] == "Let"

    # Morning arrives -> stops automatically
    monkeypatch.setattr(eng, "night_window_now", lambda: False)
    await eng.async_run(periodic=True)
    assert eng.data["on"] is False


async def test_what_if_simulator_returns_all_scenarios(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass, price_fn=lambda s: 3.5 if 17 <= s.hour <= 20 else 1.0)
    _, eng = await setup(hass, monkeypatch, options=OPTIONS, calls=calls)
    # Give a realistic baseline profile for plugs so savings > 0
    prof = {f"h{h}": 0.2 for h in range(24)}
    eng.baselines = {row: prof for row in eng.row_sources()}
    res = await simulate_what_if(eng, days=30, limit=3.0, spread=2.0)
    assert res["ok"] is True
    ids = [s["id"] for s in res["scenarier"]]
    assert ids == ["vaek_spar", "nat_spar", "prisspring", "lavere_graense"]
    assert all(s["ekstra_kr_aar"] >= 0 for s in res["scenarier"])
    # Night and away saving must find positive savings with 0.2 kWh/h baseline
    by_id = {s["id"]: s for s in res["scenarier"]}
    assert by_id["nat_spar"]["ekstra_kr_aar"] > 0
    assert by_id["vaek_spar"]["ekstra_kr_aar"] > 0


async def test_remove_labeled_plug_and_room(hass, calls, monkeypatch):  # noqa: F811
    from homeassistant.helpers import entity_registry as er

    set_world(hass, price_fn=lambda s: 2.0)
    hass.states.async_set("switch.labeled_plug", "on")
    reg = er.async_get(hass)
    ent = reg.async_get_or_create("switch", "test", "labeled_plug")
    reg.async_update_entity(ent.entity_id, labels={"sparetilstand_sluk"})
    opts = {**OPTIONS, "dim_areas": ["kitchen"]}
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    rows = {r["id"]: r for r in eng.cell_rows()}
    assert rows[f"stik:{ent.entity_id}"]["kan_fjernes"] is True
    assert rows["rum:kitchen"]["kan_fjernes"] is True

    await eng.remove_device(f"stik:{ent.entity_id}")
    assert "sparetilstand_sluk" not in (reg.async_get(ent.entity_id).labels or set())
    assert f"stik:{ent.entity_id}" not in {r["id"] for r in eng.cell_rows()}

    await eng.remove_device("rum:kitchen")
    await hass.async_block_till_done()
    assert "kitchen" not in (eng.entry.options.get("dim_areas") or [])
