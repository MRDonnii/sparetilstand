"""Selects: level, lights, when."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import LEVEL_OPTIONS, LIGHT_OPTIONS, WHEN_OPTIONS
from .entity import SpareEntity

SELECTS = {
    "niveau": ("level", LEVEL_OPTIONS, "mdi:gauge"),
    "lys_valg": ("light", LIGHT_OPTIONS, "mdi:lightbulb-on-outline"),
    "hvornaar": ("when", WHEN_OPTIONS, "mdi:clock-outline"),
}


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    eng = entry.runtime_data
    async_add_entities(SpareSelect(eng, k) for k in SELECTS)


class SpareSelect(SpareEntity, SelectEntity):
    def __init__(self, engine, key: str) -> None:
        super().__init__(engine, key, "select")
        self._data_key, self._attr_options, self._attr_icon = SELECTS[key]

    @property
    def options(self) -> list[str]:
        # 0.1.0b10: the level select offers the levels in use (1-5) + "Automatisk efter pris".
        if self._data_key == "level":
            return self.engine.level_options()
        return self._attr_options

    @property
    def current_option(self) -> str | None:
        return self.engine.data.get(self._data_key)

    async def async_select_option(self, option: str) -> None:
        await self.engine.set_option(self._data_key, option)
        self.async_write_ha_state()
