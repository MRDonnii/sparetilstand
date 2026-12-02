"""Numbers: the thresholds."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import NUMBERS
from .entity import SpareEntity


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    eng = entry.runtime_data
    async_add_entities(SpareNumber(eng, k) for k in NUMBERS)


class SpareNumber(SpareEntity, NumberEntity):
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, engine, key: str) -> None:
        super().__init__(engine, key, "number")
        _default, self._attr_native_min_value, self._attr_native_max_value, self._attr_native_step, unit, icon = NUMBERS[key]
        self._attr_native_unit_of_measurement = unit
        self._attr_icon = icon

    @property
    def native_value(self) -> float:
        return self.engine.number(self._key)

    async def async_set_native_value(self, value: float) -> None:
        await self.engine.set_number(self._key, value)
        self.async_write_ha_state()
