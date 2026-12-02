"""Sparetilstand: saves power on expensive days and puts everything back exactly afterwards."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN, LEVEL_OPTIONS
from .engine import Engine

PLATFORMS = [Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SELECT, Platform.SENSOR, Platform.SWITCH, Platform.TEXT]

type SparetilstandConfigEntry = ConfigEntry[Engine]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def _engines(hass: HomeAssistant) -> list[Engine]:
    return [e.runtime_data for e in hass.config_entries.async_loaded_entries(DOMAIN)] if hasattr(
        hass.config_entries, "async_loaded_entries"
    ) else [
        e.runtime_data for e in hass.config_entries.async_entries(DOMAIN) if getattr(e, "runtime_data", None)
    ]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    async def _start(call: ServiceCall) -> None:
        for eng in _engines(hass):
            if call.data.get("level"):
                await eng.set_option("level", call.data["level"])
            await eng.set_on(True)

    async def _stop(call: ServiceCall) -> None:
        for eng in _engines(hass):
            await eng.set_on(False)

    async def _recompute(call: ServiceCall) -> None:
        for eng in _engines(hass):
            await eng.async_run(reason="service")

    async def _answer(call: ServiceCall) -> None:
        for eng in _engines(hass):
            day = call.data.get("date")
            await eng.answer(call.data["answer"], str(day) if day else None)

    async def _notify(call: ServiceCall) -> None:
        for eng in _engines(hass):
            await eng._maybe_notify(force=True)  # noqa: SLF001

    hass.services.async_register(
        DOMAIN, "start", _start, schema=vol.Schema({vol.Optional("level"): vol.In(LEVEL_OPTIONS)})
    )
    hass.services.async_register(DOMAIN, "stop", _stop)
    hass.services.async_register(DOMAIN, "recompute_plan", _recompute)
    hass.services.async_register(
        DOMAIN,
        "answer",
        _answer,
        schema=vol.Schema(
            {
                vol.Required("answer"): vol.In(["JA", "NEJ", "SPRING", "TVING", "OK"]),
                vol.Optional("date"): cv.date,
            }
        ),
    )
    hass.services.async_register(DOMAIN, "send_notification", _notify)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SparetilstandConfigEntry) -> bool:
    engine = Engine(hass, entry)
    await engine.async_load()
    entry.runtime_data = engine
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await engine.async_start()
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def _reload(hass: HomeAssistant, entry: SparetilstandConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SparetilstandConfigEntry) -> bool:
    await entry.runtime_data.async_stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: SparetilstandConfigEntry) -> None:
    """Removing the integration puts back everything it had switched (never leaves devices off)."""
    engine = Engine(hass, entry)
    await engine.async_load()
    if any(not v.get("_dry") for v in engine.data["saved"].values()):
        engine.data.update(on=False, dry_run=False, auto=False, varsel=False, force_day="2000-01-01")
        await engine.async_run(reason="remove")
    await engine.store.async_remove()
