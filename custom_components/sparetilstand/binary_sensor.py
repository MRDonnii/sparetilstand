"""Binary sensors: expensive now, plan active now, light gate, screen gate."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import SpareEntity

ICONS = {
    "dyr_periode_nu": "mdi:cash-alert",
    "plan_aktiv_nu": "mdi:calendar-check",
    "lys_blokeret": "mdi:lightbulb-off-outline",
    "skaerm_blokeret": "mdi:monitor-off",
    "lysprofil": "mdi:lightbulb-auto-outline",
}


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    eng = entry.runtime_data
    async_add_entities(SpareBinary(eng, k) for k in ICONS)


class SpareBinary(SpareEntity, BinarySensorEntity):
    def __init__(self, engine, key: str) -> None:
        super().__init__(engine, key, "binary_sensor")
        self._attr_icon = ICONS[key]

    @property
    def is_on(self) -> bool:
        e = self.engine
        k = self._key
        if k == "dyr_periode_nu":
            return e.expensive_now()
        if k == "plan_aktiv_nu":
            return e.plan_active()
        if k == "lys_blokeret":
            return e.light_blocked()
        if k == "lysprofil":
            return bool(e.profile_rooms())
        return e.screen_blocked()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self._key == "plan_aktiv_nu":
            return {"slut": self.engine.period_end_now()}
        if self._key == "lysprofil":
            # The room automations read "rum": rooms listed here call sparetilstand.taend_rum instead of turning on.
            return {"rum": self.engine.profile_rooms()}
        return None
