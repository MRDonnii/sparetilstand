"""0.1.0b22 services: "Start når det er billigst" (start_billigst / annuller_billigst) and "Når ingen er hjemme"
(set_vaek / vaek_forsinkelse). Kept apart from __init__.py so the other releases merge without conflicts."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .away import AWAY_DELAY_MAX
from .const import DOMAIN
from .machines import MAX_MINUTES, MIN_MINUTES

TIME = vol.Match(r"^\d{1,2}[:.]\d{2}(:\d{2})?$")


def async_register_b22(hass: HomeAssistant, engines: Callable[[HomeAssistant], list[Any]]) -> None:
    async def _start(call: ServiceCall) -> ServiceResponse:
        out = None
        for eng in engines(hass):
            try:
                out = await eng.start_cheapest(call.data["del"], call.data.get("varighed_min"),
                                               call.data.get("senest"))
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
        return out or {}

    async def _cancel(call: ServiceCall) -> None:
        for eng in engines(hass):
            try:
                await eng.cancel_cheapest(call.data["del"], bool(call.data.get("start_nu")), by="tjeneste")
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err

    async def _away(call: ServiceCall) -> None:
        for eng in engines(hass):
            try:
                await eng.set_away_cell(call.data["del"], call.data.get("handling") or "standard")
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err

    async def _delay(call: ServiceCall) -> None:
        for eng in engines(hass):
            try:
                await eng.set_away_delay(call.data["minutter"])
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err

    hass.services.async_register(
        DOMAIN, "start_billigst", _start,
        schema=vol.Schema({
            vol.Required("del"): cv.string,
            vol.Optional("varighed_min"): vol.All(vol.Coerce(float), vol.Range(min=MIN_MINUTES, max=MAX_MINUTES)),
            vol.Optional("senest"): vol.All(cv.string, TIME),
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, "annuller_billigst", _cancel,
        schema=vol.Schema({vol.Required("del"): cv.string, vol.Optional("start_nu", default=False): cv.boolean}),
    )
    hass.services.async_register(
        DOMAIN, "set_vaek", _away,
        schema=vol.Schema({vol.Required("del"): cv.string, vol.Optional("handling"): vol.Any(None, cv.string)}),
    )
    hass.services.async_register(
        DOMAIN, "vaek_forsinkelse", _delay,
        schema=vol.Schema({vol.Required("minutter"): vol.All(vol.Coerce(float), vol.Range(min=0, max=AWAY_DELAY_MAX))}),
    )
