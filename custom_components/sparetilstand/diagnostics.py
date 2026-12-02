"""Diagnostics (notify targets and links redacted)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_NOTIFY, CONF_NOTIFY_URL

TO_REDACT = {CONF_NOTIFY, CONF_NOTIFY_URL}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry) -> dict[str, Any]:
    eng = entry.runtime_data
    return {
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        "data": eng.data,
        "plan": eng.plan,
        "price_slots": len(eng.slots),
        "price_now": eng.price_now(),
        "log": list(eng.dry_log),
        "sources": eng.row_sources(),
        "baselines": eng.baselines,
        "baseline_days": eng.base_info,
        "forecast": eng.forecast,
        "machines": eng.machine_info,
        "light_profile_rooms": eng.profile_rooms(),
    }
