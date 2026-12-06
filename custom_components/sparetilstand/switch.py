"""Switches: Sparetilstand on/off, follow the plan, notification the day before, dry run."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import SpareEntity

ICONS = {
    "main": "mdi:leaf", "auto": "mdi:calendar-clock", "varsel": "mdi:bell-ring-outline", "provekorsel": "mdi:test-tube",
    "lysprofiler": "mdi:lightbulb-group-outline", "dagsrapport": "mdi:message-text-clock-outline",
    "tomt_hus_fuld": "mdi:home-export-outline", "maskineforslag": "mdi:dishwasher", "forvarmning": "mdi:radiator",
    "tjek": "mdi:check-decagram-outline", "slutrapport": "mdi:clipboard-check-outline",
    "startbesked": "mdi:message-badge-outline", "maanedsrapport": "mdi:calendar-month-outline",
    "vaek_spar": "mdi:home-export-outline", "nat_spar": "mdi:weather-night",
}
KEYS = {
    "main": "on", "auto": "auto", "varsel": "varsel", "provekorsel": "dry_run",
    # 0.1.0b3 – all new functions start off (except the day report, which only sends a message).
    "lysprofiler": "profiles_on", "dagsrapport": "report", "tomt_hus_fuld": "away_full",
    "maskineforslag": "machines_on", "forvarmning": "preheat_on",
    # 0.1.0b20 – safety, both on: read back after every action, message when something did not come back
    "tjek": "check_on", "slutrapport": "end_report",
    # 0.1.0b21 – a message when the plan starts, with pause buttons (on)
    "startbesked": "start_msg",
    # 0.1.0b23 – the month report as a phone message on the 1st (on)
    "maanedsrapport": "month_report",
    # 0.1.0b36 – save when nobody is home / at night (both start off)
    "vaek_spar": "away_save", "nat_spar": "night_save",
}


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    eng = entry.runtime_data
    async_add_entities(SpareSwitch(eng, k) for k in KEYS)


class SpareSwitch(SpareEntity, SwitchEntity):
    def __init__(self, engine, key: str) -> None:
        super().__init__(engine, key, "switch")
        self._attr_icon = ICONS[key]
        if key not in ("main", "auto"):
            self._attr_entity_category = EntityCategory.CONFIG
        if key == "main":
            self._attr_name = None

    @property
    def is_on(self) -> bool:
        return bool(self.engine.data.get(KEYS[self._key]))

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self._key == "main":
            d = self.engine.data
            pv = self.engine.pause_view() or {}
            return {"kilde": d.get("source"), "aktivt_niveau": d.get("active_level"), "provekorsel": d.get("dry_run"),
                    "pause_til": pv.get("til"), "pause_fra": pv.get("fra"), "til_billig": bool(d.get("until_cheap"))}
        if self._key == "provekorsel":
            return {"log": list(self.engine.dry_log)[:30]}
        return None

    async def _set(self, on: bool) -> None:
        if self._key == "main":
            self.engine.logbook.set_actor(self._context)  # 0.1.0b23: name the person in the log book
            await self.engine.set_on(on)
        else:
            await self.engine.set_option(KEYS[self._key], on)
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)
