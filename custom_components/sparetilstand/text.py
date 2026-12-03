"""Text: the per-level matrix (JSON, same format as the YAML input_text.sparetilstand_niveau_dele)."""

from __future__ import annotations

import json

from homeassistant.components.text import TextEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import MATRIX_TEXT_ROWS
from .entity import SpareEntity


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([SpareMatrix(entry.runtime_data)])


class SpareMatrix(SpareEntity, TextEntity):
    _attr_native_max = 255
    _attr_icon = "mdi:table-check"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, engine) -> None:
        super().__init__(engine, "niveau_dele", "text")

    @property
    def native_value(self) -> str:
        # Levels 1-3 only (a state is at most 255 characters); 0.1.0b10 rows 4/5: service set_niveauer.
        m = self.engine.data["matrix"]
        return json.dumps({k: m[k] for k in MATRIX_TEXT_ROWS}, separators=(",", ":"), ensure_ascii=False)

    async def async_set_value(self, value: str) -> None:
        await self.engine.set_matrix(value)
        self.async_write_ha_state()
