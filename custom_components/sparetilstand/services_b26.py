"""0.1.0b26 services: sundhedstjek (health check now), proev_i_morgen (Prøv i morgen – read only),
eksporter_opsaetning / importer_opsaetning (Kopiér opsætning). Kept apart from __init__.py so other releases merge
without conflicts."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .const import DOMAIN


def async_register_b26(hass: HomeAssistant, engines: Callable[[HomeAssistant], list[Any]]) -> None:
    async def _health(call: ServiceCall) -> ServiceResponse:
        out: dict[str, Any] = {}
        for eng in engines(hass):
            out = eng.health.run_check("tjeneste")
        return out

    async def _try(call: ServiceCall) -> ServiceResponse:
        today = dt_util.now().date()
        day = call.data.get("dato") or today + timedelta(days=1)
        if day not in (today, today + timedelta(days=1)):
            raise ServiceValidationError("Kun i dag eller i morgen kan prøves (der er ikke priser længere frem)")
        out: dict[str, Any] = {}
        for eng in engines(hass):
            out = eng.tryday.simulate(day)
        return out

    async def _export(call: ServiceCall) -> ServiceResponse:
        out: dict[str, Any] = {}
        for eng in engines(hass):
            if call.data.get("fra_backup"):
                b = await eng.setup_io.export_backup()
                if b is None:
                    raise ServiceValidationError("Der er ingen kopi fra før en indlæsning")
                out = {"opsaetning": b}
            else:
                out = {"opsaetning": eng.setup_io.export()}
        return out

    async def _import(call: ServiceCall) -> ServiceResponse:
        raw = call.data["opsaetning"]
        mapping = call.data.get("kort") or {}
        out: dict[str, Any] = {}
        for eng in engines(hass):
            try:
                if call.data.get("anvend"):
                    out = await eng.setup_io.apply(raw, mapping, bool(call.data.get("med_telefoner")))
                else:
                    out = eng.setup_io.check(raw, mapping)
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
        return out

    hass.services.async_register(DOMAIN, "sundhedstjek", _health, schema=vol.Schema({}),
                                 supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "proev_i_morgen", _try,
                                 schema=vol.Schema({vol.Optional("dato"): cv.date}),
                                 supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, "eksporter_opsaetning", _export,
                                 schema=vol.Schema({vol.Optional("fra_backup", default=False): cv.boolean}),
                                 supports_response=SupportsResponse.ONLY)
    hass.services.async_register(
        DOMAIN, "importer_opsaetning", _import,
        schema=vol.Schema({
            vol.Required("opsaetning"): vol.Any(dict, cv.string),
            vol.Optional("kort", default=dict): vol.Schema({cv.string: vol.Any(None, cv.string)}),
            vol.Optional("anvend", default=False): cv.boolean,
            vol.Optional("med_telefoner", default=False): cv.boolean,
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )
