"""Base entity."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, SIGNAL_UPDATE
from .engine import Engine


class SpareEntity(Entity):
    """All entities share one device and update when the engine signals."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, engine: Engine, key: str, platform: str) -> None:
        self.engine = engine
        self._key = key
        self._attr_unique_id = f"{engine.entry.entry_id}_{key}"
        self._attr_translation_key = key
        # Stable, predictable entity ids (same names as the YAML version where possible).
        self.entity_id = f"{platform}.sparetilstand" if key == "main" else f"{platform}.sparetilstand_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, engine.entry.entry_id)},
            name="Sparetilstand",
            manufacturer="MRDonnii",
            model="Sparetilstand",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, f"{SIGNAL_UPDATE}_{self.engine.entry.entry_id}", self._update)
        )

    @callback
    def _update(self) -> None:
        self.async_write_ha_state()
