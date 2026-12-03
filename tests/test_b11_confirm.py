"""0.1.0b11: "Sluk med bekræft" – a device in use is never switched off by itself: it asks (phone + speaker) and is
switched off when it goes to standby, at once on "Sluk nu" (never a printing printer), and not today on "Lad den køre
i dag". Nothing real is ever sent: notify, speaker and TTS services are mocks."""

from __future__ import annotations

import pytest
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.sparetilstand.const import DOMAIN

from .test_engine import calls, set_world, setup  # noqa: F401

CONSOLE = "stik:switch.console"


def offs(calls):  # noqa: F811
    out = []
    for c in calls["homeassistant.turn_off"]:
        e = c.data["entity_id"]
        out += e if isinstance(e, list) else [e]
    return out


def ons(calls):  # noqa: F811
    out = []
    for c in calls["homeassistant.turn_on"]:
        e = c.data["entity_id"]
        out += e if isinstance(e, list) else [e]
    return out


async def start(hass, monkeypatch, calls, row=CONSOLE, quiet=False, speaker=True, states=None):  # noqa: F811
    set_world(hass)
    for e, v in (states or {}).items():
        hass.states.async_set(e, v)
    hass.states.async_set("media_player.room", "idle")
    for dom, srv in [("media_player", "play_media"), ("music_assistant", "play_announcement"), ("tts", "speak")]:
        calls[f"{dom}.{srv}"] = async_mock_service(hass, dom, srv)
    entry, eng = await setup(hass, monkeypatch, calls=calls)

    async def _url(_text, make=True):
        return "http://ha.local:8123/local/tale/x.mp3"

    monkeypatch.setattr(eng, "adv_audio_url", _url)
    h = dt_util.now().hour
    eng.data["adv_quiet"] = {"fra": h, "til": (h + 1) % 24} if quiet else {"fra": 0, "til": 0}
    await eng.set_option("level", "Let")
    await eng.set_cell(row, "Let", "sluk_bekraeft")
    if speaker:
        await eng.set_advarsel(row, {"hoejttaler": "media_player.room"})
    await eng.set_on(True)
    return entry, eng


async def run(hass, eng):
    await eng.async_run(periodic=True)
    await hass.async_block_till_done()


async def test_in_use_asks_once_and_waits_then_standby_cuts(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, states={"sensor.console_power": "120"})
    await run(hass, eng)
    assert "switch.console" not in offs(calls)
    n = calls["notify.mobile_app_example"]
    assert len(n) == 1 and n[0].data["title"].endswith("er i gang")
    assert [a["title"] for a in n[0].data["data"]["actions"]] == ["Sluk nu", "Sluk når den er færdig", "Lad den køre i dag"]
    assert "højttaleren" in n[0].data["message"]
    play = calls["media_player.play_media"]
    assert len(play) == 1 and play[0].data["announce"] is True and play[0].data["entity_id"] == "media_player.room"
    assert eng.data["adv_run"][CONSOLE].get("asked")
    stik = eng.data["saved"]["stik"]
    assert "switch.console" not in stik["off"] and all(not w.startswith("switch.console") for w in stik["wait"])
    # Asked once only.
    await run(hass, eng)
    assert len(calls["notify.mobile_app_example"]) == 1 and len(calls["media_player.play_media"]) == 1
    # Done playing: standby -> switched off as a plug (after the usual standby check).
    hass.states.async_set("sensor.console_power", "3")
    await run(hass, eng)
    eng.data["saved"]["stik"]["wait_t"] -= 120
    await run(hass, eng)
    assert "switch.console" in offs(calls)
    # Off now: noted as switched off; the end of the period switches it back on.
    hass.states.async_set("switch.console", "off")
    await run(hass, eng)
    assert eng.data["adv_run"][CONSOLE].get("cut")
    await eng.set_on(False)
    await run(hass, eng)
    assert "switch.console" in ons(calls)
    assert CONSOLE not in eng.data["adv_run"]


async def test_sluk_nu_then_not_today(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, speaker=False, states={"sensor.console_power": "120"})
    await run(hass, eng)
    assert "switch.console" not in offs(calls) and not calls["media_player.play_media"]
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"SPAREADV_SLUKNU:{CONSOLE}"})
    await hass.async_block_till_done()
    await run(hass, eng)
    assert "switch.console" in offs(calls)  # at once, although in use
    hass.states.async_set("switch.console", "off")
    hass.states.async_set("sensor.console_power", "0")
    await run(hass, eng)
    assert eng.data["adv_run"][CONSOLE].get("cut")
    # "Lad den køre i dag": switched on again and left alone the rest of the day.
    await eng.adv_answer(CONSOLE, "IKKEIDAG")
    await run(hass, eng)
    assert "switch.console" in ons(calls)
    hass.states.async_set("switch.console", "on")
    hass.states.async_set("sensor.console_power", "120")
    n_off = len(offs(calls))
    await run(hass, eng)
    hass.states.async_set("sensor.console_power", "2")
    await run(hass, eng)
    eng.data["saved"]["stik"]["wait_t"] -= 120
    await run(hass, eng)
    assert len(offs(calls)) == n_off and len(calls["notify.mobile_app_example"]) == 1
    assert eng.data["adv_run"][CONSOLE].get("skip") == dt_util.now().date().isoformat()
    # The skip outlives the end of the period (a later period the same day).
    await eng.set_on(False)
    await run(hass, eng)
    assert CONSOLE in eng.data["adv_run"]


async def test_quiet_hours_phone_only(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, quiet=True, states={"sensor.console_power": "120"})
    await run(hass, eng)
    n = calls["notify.mobile_app_example"]
    assert len(n) == 1 and "højttaleren" not in n[0].data["message"]
    assert not calls["media_player.play_media"] and not calls["music_assistant.play_announcement"]
    assert "switch.console" not in offs(calls)


async def test_restart_keeps_the_state(hass, calls, monkeypatch):  # noqa: F811
    entry, eng = await start(hass, monkeypatch, calls, states={"sensor.console_power": "120"})
    await run(hass, eng)
    assert len(calls["notify.mobile_app_example"]) == 1
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    eng2 = entry.runtime_data
    eng2._started = True  # noqa: SLF001
    assert eng2.data["adv_run"][CONSOLE].get("asked") and eng2.data["on"] is True
    await run(hass, eng2)
    assert len(calls["notify.mobile_app_example"]) == 1  # not asked again
    assert "switch.console" not in offs(calls)


async def test_standby_cut_directly_and_manual_on_respected(hass, calls, monkeypatch):  # noqa: F811
    row = "pynt:light.outdoor_spot"
    _, eng = await start(hass, monkeypatch, calls, row=row, speaker=False, states={"sensor.outdoor_spot_power": "2"})
    await run(hass, eng)
    assert "light.outdoor_spot" in offs(calls)  # standby: no question, off at once
    assert not calls["notify.mobile_app_example"]
    hass.states.async_set("light.outdoor_spot", "off")
    await run(hass, eng)
    assert eng.data["adv_run"][row].get("cut")
    # Switched on by hand: not switched off again in standby ...
    hass.states.async_set("light.outdoor_spot", "on")
    n_off = len(offs(calls))
    await run(hass, eng)
    await run(hass, eng)
    assert len(offs(calls)) == n_off and eng.data["adv_run"][row].get("manual")
    # ... but used again -> the question comes again.
    hass.states.async_set("sensor.outdoor_spot_power", "40")
    await run(hass, eng)
    assert len(calls["notify.mobile_app_example"]) == 1 and len(offs(calls)) == n_off


async def test_printer_never_switched_off_while_printing(hass, calls, monkeypatch):  # noqa: F811
    row = "stik:switch.printer"
    _, eng = await start(hass, monkeypatch, calls, row=row, speaker=False, states={"sensor.printer_status": "printing"})
    await run(hass, eng)
    n = calls["notify.mobile_app_example"]
    assert len(n) == 1 and [a["title"] for a in n[0].data["data"]["actions"]] == ["Sluk når den er færdig", "Lad den køre i dag"]
    await eng.adv_answer(row, "SLUKNU")
    await run(hass, eng)
    assert "switch.printer" not in offs(calls)
    hass.states.async_set("sensor.printer_status", "idle")
    await run(hass, eng)
    assert "switch.printer" in offs(calls)


async def test_printer_guard_b12(hass, monkeypatch):
    """0.1.0b12: unsure status while the plug is on, a print that just ended, or no/too short low power = busy."""
    set_world(hass)
    _, eng = await setup(hass, monkeypatch)
    eng.options["printer_power"] = "sensor.printer_power"
    hass.states.async_set("switch.printer", "on")
    hass.states.async_set("sensor.printer_power", "4")
    hass.states.async_set("sensor.printer_status", "unavailable")
    assert eng.printer_free() is False  # the printer integration is down while the plug is on
    hass.states.async_set("sensor.printer_status", "finish")
    eng._printer_low_since = 0.0  # noqa: SLF001 - low for a long time
    assert eng.printer_free() is False  # cooling down after the print
    eng.options["printer_status"] = []
    hass.states.async_set("sensor.printer_power", "unavailable")
    assert eng.printer_free() is False  # no power reading
    hass.states.async_set("sensor.printer_power", "4")
    assert eng.printer_free() is False  # low only just now
    eng._printer_low_since = eng._printer_low_since - 400  # noqa: SLF001
    assert eng.printer_free() is True
    hass.states.async_set("sensor.printer_power", "120")
    assert eng.printer_free() is False
    # Plug off: the printer is off, "unavailable" is expected.
    eng.options["printer_status"] = ["sensor.printer_status"]
    hass.states.async_set("switch.printer", "off")
    hass.states.async_set("sensor.printer_status", "unavailable")
    hass.states.async_set("sensor.printer_power", "0")
    eng._printer_low_since = 1.0  # noqa: SLF001
    assert eng.printer_free() is True


async def test_matrix_settings_and_try(hass, calls, monkeypatch):  # noqa: F811
    _, eng = await start(hass, monkeypatch, calls, states={"sensor.console_power": "120"})
    await hass.async_block_till_done()
    calls["notify.mobile_app_example"].clear()
    calls["media_player.play_media"].clear()
    m = eng.cell_matrix()
    row = next(r for r in m["raekker"] if r["id"] == CONSOLE)
    assert "sluk_bekraeft" in [a["id"] for a in row["handlinger"]] and row["celler"]["Let"] == "sluk_bekraeft"
    assert row["advarsel"]["hoejttaler"] == "media_player.room" and m["advarsel_stille"] == {"fra": 0, "til": 0}
    assert all("advarsel" not in r for r in m["raekker"] if r["id"].startswith("rum:") or r["id"] == "ventilation")
    res = await hass.services.async_call(DOMAIN, "proev_advarsel", {"del": CONSOLE, "kun_vis": True},
                                         blocking=True, return_response=True)
    assert res["titel"].endswith("er i gang") and res["lydfil"].endswith(".mp3")
    assert not calls["notify.mobile_app_example"] and not calls["media_player.play_media"]
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_advarsel", {"del": "ventilation", "hoejttaler": "media_player.room"},
                                       blocking=True)
    await hass.services.async_call(DOMAIN, "set_advarsel", {"stille_fra": 22, "stille_til": 6}, blocking=True)
    assert eng.adv_quiet() == {"fra": 22, "til": 6}
    # The test button sends for real (no answer buttons) and speaks.
    await hass.services.async_call(DOMAIN, "proev_advarsel", {"del": CONSOLE}, blocking=True, return_response=True)
    await hass.async_block_till_done()
    n = calls["notify.mobile_app_example"]
    assert len(n) == 1 and n[0].data["title"].startswith("Prøve:") and "actions" not in n[0].data["data"]
    assert len(calls["media_player.play_media"]) == 1
