"""0.1.0b27 service: set_forbered (Forbered før perioden per row, prepare.py)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN


def async_register_b27(hass: HomeAssistant, engines: Callable[[HomeAssistant], list[Any]]) -> None:
    async def _set(call: ServiceCall) -> None:
        for eng in engines(hass):
            try:
                await eng.set_prepare(call.data["del"], call.data["minutter"], call.data.get("maal"),
                                      call.data.get("vaerdi"))
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err

    hass.services.async_register(
        DOMAIN, "set_forbered", _set,
        schema=vol.Schema({
            vol.Required("del"): cv.string,
            vol.Required("minutter"): vol.All(vol.Coerce(int), vol.Range(min=0, max=240)),
            vol.Optional("maal"): vol.In(["koldere", "varmere", "taendt", "trin"]),
            vol.Optional("vaerdi"): vol.Coerce(float),
        }),
    )
