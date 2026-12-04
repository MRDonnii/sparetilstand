"""Diagnostics. Notify targets, links and anything that names a phone or a person are redacted."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_AWAY_ENTITY, CONF_NOTIFY, CONF_NOTIFY_URL

TO_REDACT = {CONF_NOTIFY, CONF_NOTIFY_URL, CONF_AWAY_ENTITY, "url", "clickAction", "message", "title"}
# notify.mobile_app_<phone>, person.<name>, device_tracker.<phone>
PRIVATE = re.compile(r"\b(notify\.mobile_app_\w+|mobile_app_\w+|person\.\w+|device_tracker\.\w+)")


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return PRIVATE.sub("**REDACTED**", value)
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    if isinstance(value, dict):
        return {_scrub(k) if isinstance(k, str) else k: _scrub(v) for k, v in value.items()}
    return value


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry) -> dict[str, Any]:
    eng = entry.runtime_data
    out = {
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        "data": async_redact_data(dict(eng.data), TO_REDACT),
        "plan": eng.plan,
        "price_slots": len(eng.slots),
        "prices_live": eng.prices_live(),
        "price_now": eng.price_now(),
        "log": list(eng.dry_log),
        "sources": eng.row_sources(),
        "baselines": eng.baselines,
        "baseline_days": eng.base_info,
        "standby_w": eng.standby,
        "off_use": eng.off_prof,
        "outdoor_temp": {"entity": eng.outdoor_entity(), "now": eng.temp_at()},
        "row_watts": eng.row_watts(),
        "forecast": eng.forecast,
        "machines": eng.machine_info,
        "light_profile_rooms": eng.profile_rooms(),
        "missing_entities": eng.missing_entities(),
        "level_preview": eng.level_preview(),
    }
    return _scrub(out)
