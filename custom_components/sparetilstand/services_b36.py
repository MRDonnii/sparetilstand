"""0.1.0b36: service for 'Hvad ville jeg have sparet?' (whatif.py)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .whatif import simulate_what_if


def async_register_b36(hass: HomeAssistant, engines: Callable[[HomeAssistant], list[Any]]) -> None:
    async def _what_if(call: ServiceCall) -> ServiceResponse:
        out: dict[str, Any] = {}
        for eng in engines(hass):
            out = await simulate_what_if(
                eng,
                days=int(call.data.get("dage") or 30),
                limit=call.data.get("pris_graense"),
                spread=call.data.get("prisspring"),
            )
        return out

    hass.services.async_register(
        DOMAIN,
        "hvad_hvis",
        _what_if,
        schema=vol.Schema(
            {
                vol.Optional("dage", default=30): vol.All(vol.Coerce(int), vol.Range(min=1, max=90)),
                vol.Optional("pris_graense"): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=30.0)),
                vol.Optional("prisspring"): vol.All(vol.Coerce(float), vol.Range(min=0.25, max=20.0)),
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )
    _ = cv  # keep import symmetry with sibling service modules
