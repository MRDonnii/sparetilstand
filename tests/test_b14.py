"""0.1.0b14: a printer whose plug is off is not printing (its integration is naturally unavailable then), so the
exhaust's printer rule does not keep the exhaust running all period after Sparetilstand switched the plug off."""

from __future__ import annotations

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401


async def test_printer_with_its_plug_off_is_free(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    opts = dict(OPTIONS, printer_power="sensor.printer_power", printer_power_max=30)
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    hass.states.async_set("sensor.printer_status", "unavailable")
    hass.states.async_set("sensor.printer_power", "unavailable")
    hass.states.async_set("switch.printer", "on")
    assert not eng.printer_free()  # plug on + unknown status: may be printing (b12 rule kept)
    hass.states.async_set("switch.printer", "off")
    assert eng.printer_free()  # no power at the plug: cannot print
    hass.states.async_set("sensor.printer_power", "0")
    assert eng.printer_free()
    hass.states.async_set("sensor.printer_power", "120")
    assert not eng.printer_free()  # the meter still says it draws power: busy
    hass.states.async_set("sensor.printer_power", "0")
    hass.states.async_set("switch.printer", "unavailable")
    assert not eng.printer_free()  # the plug cannot be read: the safe side


async def test_exhaust_not_kept_running_by_a_printer_we_switched_off(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    opts = dict(OPTIONS, printer_power="sensor.printer_power", printer_idle_states=["idle", "finish"])
    _, eng = await setup(hass, monkeypatch, options=opts, calls=calls)
    hass.states.async_set("sensor.printer_power", "unavailable")
    hass.states.async_set("sensor.printer_status", "unavailable")
    hass.states.async_set("switch.printer", "off")
    await eng.set_option("level", "Let")
    await eng.set_on(True)
    await eng.async_run()
    assert eng.data["saved"]["udsugning"]["gp"] is True  # paused: the printer is not printing
    hass.states.async_set("switch.printer", "on")
    await eng.async_run()
    assert eng.data["saved"]["udsugning"]["gp"] is False  # plug on again + status unknown: exhaust runs (safety)
