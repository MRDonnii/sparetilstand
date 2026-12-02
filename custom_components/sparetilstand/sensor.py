"""Sensors: status, text, plan, parts, active level, savings."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import LEVELS, PART_ORDER
from .entity import SpareEntity

KEYS = ["status", "tekst", "plan", "dele", "aktivt_niveau", "sparet_effekt", "sparet_i_dag", "sparet_i_alt"]
ICONS = {
    "status": "mdi:leaf", "tekst": "mdi:text", "plan": "mdi:calendar-clock", "dele": "mdi:format-list-checks",
    "aktivt_niveau": "mdi:gauge", "sparet_effekt": "mdi:flash-off", "sparet_i_dag": "mdi:piggy-bank-outline",
    "sparet_i_alt": "mdi:piggy-bank",
}


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    eng = entry.runtime_data
    async_add_entities(SpareSensor(eng, k) for k in KEYS)


class SpareSensor(SpareEntity, SensorEntity):
    def __init__(self, engine, key: str) -> None:
        super().__init__(engine, key, "sensor")
        self._attr_icon = ICONS[key]
        if key == "sparet_effekt":
            self._attr_device_class = SensorDeviceClass.POWER
            self._attr_native_unit_of_measurement = UnitOfPower.WATT
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif key in ("sparet_i_dag", "sparet_i_alt"):
            self._attr_native_unit_of_measurement = "kr"
            self._attr_suggested_display_precision = 2
            if key == "sparet_i_alt":
                self._attr_state_class = SensorStateClass.TOTAL_INCREASING
        elif key == "aktivt_niveau":
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = LEVELS

    @property
    def native_value(self) -> Any:
        e = self.engine
        d = e.data
        k = self._key
        if k == "status":
            return "Til" if d["on"] else "Fra"
        if k == "tekst":
            return e.status_text()
        if k == "plan":
            return sum(1 for p in e.plan["perioder"] if p["kor"])
        if k == "dele":
            return sum(1 for v in d["saved"].values() if not v.get("_dry") or e.dry_run)
        if k == "aktivt_niveau":
            return d.get("active_level")
        if k == "sparet_effekt":
            return e.saved_watts()[0]
        if k == "sparet_i_dag":
            return round(float(d.get("saved_today") or 0), 3)
        if k == "sparet_i_alt":
            return round(float(d.get("saved_total") or 0), 3)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        e = self.engine
        d = e.data
        k = self._key
        if k == "plan":
            return {"perioder": e.plan["perioder"], "dyre": e.plan["dyre"], "blocks": e.blocks()}
        if k == "dele":
            return {
                "niveauer": LEVELS,
                "niveau_dele": d["matrix"],
                "aktivt_niveau": d.get("active_level"),
                "valgt_niveau": d.get("level"),
                "lys_valg": d.get("light"),
                "pris_nu": e.price_now(),
                "dele": e.parts_list(),
                "aktive_dele": [p for p in PART_ORDER if p in d["saved"]],
                "provekorsel": e.dry_run,
                "kilde": d.get("source"),
            }
        if k == "status":
            return {"provekorsel": e.dry_run, "kilde": d.get("source"), "aktivt_niveau": d.get("active_level")}
        if k == "sparet_effekt":
            return {"kr_pr_time": e.kr_per_hour()}
        if k == "sparet_i_dag":
            return {"dato": d.get("saved_today_date")}
        return None
