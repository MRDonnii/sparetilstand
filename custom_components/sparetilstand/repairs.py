"""Repairs: entities that no longer exist can be removed from the settings with one click."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult

from .const import CONF_CUSTOM_PARTS, CONF_HEAT_PUMPS, CONF_SOURCES, HP_CLIMATE


def remove_entities(options: dict[str, Any], gone: set[str]) -> dict[str, Any]:
    """A copy of the options without the given entities. A heat pump or a custom part whose main entity is gone
    is removed as a whole; its optional entities are only dropped."""
    out: dict[str, Any] = {}
    for key, val in options.items():
        if key == CONF_HEAT_PUMPS:
            units = []
            for u in val or []:
                if u.get(HP_CLIMATE) in gone:
                    continue
                units.append({k: ([x for x in v if x not in gone] if isinstance(v, list) else v)
                              for k, v in u.items() if not (isinstance(v, str) and v in gone)})
            out[key] = units
        elif key == CONF_CUSTOM_PARTS:
            out[key] = [{k: v for k, v in c.items() if not (k == "busy_entity" and v in gone)}
                        for c in val or [] if c.get("entity") not in gone]
        elif key == CONF_SOURCES:
            out[key] = {r: e for r, e in (val or {}).items() if e not in gone}
        elif isinstance(val, list):
            out[key] = [x for x in val if x not in gone]
        elif isinstance(val, str) and val in gone:
            continue
        else:
            out[key] = val
    return out


class RemoveMissingFlow(RepairsFlow):
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        missing = list(self._data.get("entities") or [])
        if user_input is not None:
            entry = self.hass.config_entries.async_get_entry(self._data.get("entry_id", ""))
            if entry is not None:
                # Only what is still missing now (one may have come back meanwhile).
                gone = {e for e in missing if self.hass.states.get(e) is None}
                opts = remove_entities(dict(entry.options), gone)
                self.hass.config_entries.async_update_entry(entry, options=opts)
            return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="confirm", data_schema=vol.Schema({}),
            description_placeholders={"entities": ", ".join(missing) or "-"},
        )


async def async_create_fix_flow(hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None) -> RepairsFlow:
    return RemoveMissingFlow(data or {})
