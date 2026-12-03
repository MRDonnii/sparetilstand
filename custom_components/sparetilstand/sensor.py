"""Sensors: status, text, plan, parts, active level, savings."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import estimate as E
from .const import LEVEL_AUTO, LEVEL_NAMES, LEVELS, PART_CUSTOM, PART_LIGHT, PART_ORDER, level_name
from .entity import SpareEntity
from .extras import GROUP_NAMES

KEYS = ["status", "tekst", "plan", "dele", "aktivt_niveau", "sparet_effekt", "sparet_i_dag", "sparet_i_alt",
        "forventet", "sparet_kwh_i_alt"]
ICONS = {
    "status": "mdi:leaf", "tekst": "mdi:text", "plan": "mdi:calendar-clock", "dele": "mdi:format-list-checks",
    "aktivt_niveau": "mdi:gauge", "sparet_effekt": "mdi:flash-off", "sparet_i_dag": "mdi:piggy-bank-outline",
    "sparet_i_alt": "mdi:piggy-bank",
    "forventet": "mdi:piggy-bank-outline", "sparet_kwh_i_alt": "mdi:lightning-bolt-outline",
}
GROUP_LABEL = {
    "lys": "Lys", "pynt": "Pynt", "skaerm": "Skærm", "varme": "Varmepumper", "ventilation": "Ventilation",
    "udsugning": "Udsugning", "stik": "Standby-stik", "egne": "Egne dele",
}
GROUPS = [*PART_ORDER, PART_CUSTOM]


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    eng = entry.runtime_data
    ents: list[SensorEntity] = [SpareSensor(eng, k) for k in KEYS]
    # Long-term statistics per part (kr and kWh saved in total), for the parts this setup has.
    groups = []
    for _row, part, targets, _heat in eng._row_targets():  # noqa: SLF001 - from the configuration, not the meters
        if part not in groups and (targets or part != PART_LIGHT):
            groups.append(part)
    for g in [p for p in GROUPS if p in groups]:
        ents += [PartTotal(eng, g, "kr"), PartTotal(eng, g, "kwh")]
    async_add_entities(ents)


class SpareSensor(SpareEntity, SensorEntity):
    # Big lists for the card are not written to the recorder's history.
    _unrecorded_attributes = frozenset({
        "dele", "niveau_dele", "lysprofiler", "lysprofil_rum", "forslag", "fejl", "besparelse", "funktioner",
        "perioder", "dyre", "blocks", "log", "niveau_indhold", "aktive_dele", "saetter_tilbage",
    })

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
        elif key == "forventet":
            self._attr_native_unit_of_measurement = "kr"
            self._attr_suggested_display_precision = 2
        elif key == "sparet_kwh_i_alt":
            self._attr_device_class = SensorDeviceClass.ENERGY
            self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
            self._attr_state_class = SensorStateClass.TOTAL_INCREASING
            self._attr_suggested_display_precision = 2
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
        if k == "forventet":
            return e.forecast.get("kr") if e.forecast else None
        if k == "sparet_kwh_i_alt":
            return round(sum(E.total(a)[0] for a in e.est()["acc"].values()), 3)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        e = self.engine
        d = e.data
        k = self._key
        if k == "plan":
            f = e.forecast
            return {"perioder": e.plan["perioder"], "dyre": e.plan["dyre"], "blocks": e.blocks(),
                    "forventet_kr": f.get("kr"), "forventet_kwh": f.get("kwh"), "forventet_dag": f.get("dag"),
                    "forventet_periode": f.get("periode")}
        if k == "dele":
            return {
                "niveauer": LEVELS,
                "niveau_dele": d["matrix"],
                "aktivt_niveau": d.get("active_level"),
                "valgt_niveau": d.get("level"),
                "niveau_navne": LEVEL_NAMES,
                "niveau_visning": level_name(d.get("active_level") or d.get("level"), d.get("level") == LEVEL_AUTO),
                "lys_valg": d.get("light"),
                "pris_nu": e.price_now(),
                "dele": e.parts_list(),
                "aktive_dele": [p for p in e.part_order() if p in d["saved"] and not d["saved"][p].get("_restoring")],
                "saetter_tilbage": [p for p, v in d["saved"].items() if v.get("_restoring")],
                "priser_live": e.prices_live(),
                "niveau_indhold": e.level_preview(),
                "provekorsel": e.dry_run,
                "kilde": d.get("source"),
                "besparelse": e.summary(),
                "forslag": e.machine_suggestions(),
                "fejl": e.problems(),
                "lysprofiler_til": bool(d.get("profiles_on")),
                "lysprofil_rum": e.profile_rooms(),
                "lysprofiler": e.profiles_view(),
                "funktioner": {
                    "lysprofiler": bool(d.get("profiles_on")), "dagsrapport": bool(d.get("report", True)),
                    "tomt_hus_fuld": bool(d.get("away_full")), "maskineforslag": bool(d.get("machines_on")),
                    "forvarmning": bool(d.get("preheat_on")),
                },
            }
        if k == "status":
            return {"provekorsel": e.dry_run, "kilde": d.get("source"), "aktivt_niveau": d.get("active_level"),
                    "niveau_visning": level_name(d.get("active_level") or d.get("level"), d.get("level") == LEVEL_AUTO)}
        if k == "aktivt_niveau":
            return {"visning": level_name(d.get("active_level"), d.get("level") == LEVEL_AUTO)}
        if k == "sparet_effekt":
            return {"kr_pr_time": e.kr_per_hour()}
        if k == "sparet_i_dag":
            g = e.group_totals()
            return {"dato": d.get("saved_today_date"), "kwh": round(sum(v[0] for v in g.values()), 3),
                    "dele": {GROUP_LABEL.get(p, p): {"kr": v[1], "kwh": v[0]} for p, v in g.items()},
                    "metode": "Summen af delene: det de plejer at bruge i de samme timer minus det, der blev målt"}
        if k == "forventet":
            f = e.forecast
            return {"kwh": f.get("kwh"), "dag": f.get("dag"), "periode": f.get("periode"),
                    "dele": {r: {"kr": v[1], "kwh": v[0]} for r, v in (f.get("rows") or {}).items() if v}}
        return None


class PartTotal(SpareEntity, SensorEntity):
    """kr or kWh saved in total by one part (for HA's statistics graphs)."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, engine, group: str, unit: str) -> None:
        super().__init__(engine, f"sparet_{group}_{unit}", "sensor")
        self._group = group
        self._unit = unit
        # One name per part and unit, translated (Danish names in a Danish HA, English in an English one).
        self._attr_translation_key = f"sparet_{group}_{unit}"
        self._attr_icon = "mdi:piggy-bank" if unit == "kr" else "mdi:lightning-bolt-outline"
        if unit == "kr":
            self._attr_native_unit_of_measurement = "kr"
            self._attr_suggested_display_precision = 2
        else:
            self._attr_device_class = SensorDeviceClass.ENERGY
            self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
            self._attr_suggested_display_precision = 2

    @property
    def native_value(self) -> float:
        v = self.engine.group_totals(today_only=False).get(self._group, (0.0, 0.0))
        return round(v[1] if self._unit == "kr" else v[0], 3)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = self.engine.group_totals().get(self._group, (0.0, 0.0))
        return {"i_dag": round(v[1] if self._unit == "kr" else v[0], 3), "navn": GROUP_NAMES.get(self._group)}
