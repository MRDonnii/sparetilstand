"""Sensors: status, text, plan, parts, active level, savings."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import estimate as E
from .const import LEVEL_AUTO, LEVEL_LIMIT_KEYS, LEVELS, PART_CUSTOM, PART_LIGHT, PART_ORDER
from .entity import SpareEntity
from .extras import GROUP_NAMES

KEYS = ["status", "tekst", "plan", "dele", "aktivt_niveau", "sparet_effekt", "sparet_i_dag", "sparet_i_alt",
        "forventet", "sparet_kwh_i_alt", "logbog", "maanedsrapport", "slukket_nu", "besparelse_historik",
        "sundhed"]
ICONS = {
    "status": "mdi:leaf", "tekst": "mdi:text", "plan": "mdi:calendar-clock", "dele": "mdi:format-list-checks",
    "aktivt_niveau": "mdi:gauge", "sparet_effekt": "mdi:flash-off", "sparet_i_dag": "mdi:piggy-bank-outline",
    "sparet_i_alt": "mdi:piggy-bank",
    "forventet": "mdi:piggy-bank-outline", "sparet_kwh_i_alt": "mdi:lightning-bolt-outline",
    "logbog": "mdi:book-clock-outline", "maanedsrapport": "mdi:calendar-month-outline",
    "slukket_nu": "mdi:power-plug-off-outline", "besparelse_historik": "mdi:chart-bar",  # 0.1.0b25
    "sundhed": "mdi:clipboard-check-outline",  # 0.1.0b26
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
        "niveau_liste", "del_matrix", "tjek", "forslag_nye",
        "poster", "enheder", "slags", "denne_maaned", "tidligere", "forklaring",  # 0.1.0b23
        "forventet_pr_time", "liste", "pr_status", "dage", "maaneder", "top_maaned", "top_aar",  # 0.1.0b25
        "problemer", "sundhed",  # 0.1.0b26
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
                # 0.1.0b13: TOTAL (not TOTAL_INCREASING) – a total can go down (a part removed, a correction), and a
                # drop must not be read as a meter reset by the statistics.
                self._attr_state_class = SensorStateClass.TOTAL
        elif key in ("maanedsrapport", "besparelse_historik"):
            self._attr_native_unit_of_measurement = "kr"
            self._attr_suggested_display_precision = 2
        elif key == "forventet":
            self._attr_native_unit_of_measurement = "kr"
            self._attr_suggested_display_precision = 2
        elif key == "sparet_kwh_i_alt":
            self._attr_device_class = SensorDeviceClass.ENERGY
            self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
            self._attr_state_class = SensorStateClass.TOTAL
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
            # 0.1.0b32: right after a start (the usual use not read yet) the last value, never a false 0
            if not e.baselines_ready:
                return d.get("last_effekt")
            w = e.saved_watts()[0]
            d["last_effekt"] = w
            return w
        if k == "sparet_i_dag":
            return round(float(d.get("saved_today") or 0), 3)
        if k == "sparet_i_alt":
            return round(float(d.get("saved_total") or 0), 3)
        if k == "forventet":
            return e.forecast.get("kr") if e.forecast else None
        if k == "sparet_kwh_i_alt":
            return round(sum(E.total(a)[0] for a in e.est()["acc"].values()), 3)
        if k == "logbog":
            return e.logbook.state()
        if k == "maanedsrapport":
            return e.month.state()
        if k == "slukket_nu":
            return e.overview.summary()["slukket"]
        if k == "besparelse_historik":
            return e.overview.history.state()
        if k == "sundhed":
            return e.health.state()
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
                    "forventet_periode": f.get("periode"),
                    "i_morgen": e.tomorrow, "laast_niveau": d.get("lock_level") or None,
                    "hvidevare_start": e.machine_jobs_view(),  # 0.1.0b22: shown in the price graph
                    "forventet_pr_time": e.overview.hour_savings()}  # 0.1.0b25: expected saving per price slot
        if k == "dele":
            lv = e.levels()
            names = e.level_names()
            return {
                "niveauer": lv,
                "niveau_dele": {x: d["matrix"][x] for x in lv},
                "aktivt_niveau": d.get("active_level"),
                "valgt_niveau": d.get("level"),
                "niveau_navne": {x: names[x] for x in [*lv, LEVEL_AUTO]},
                "niveau_visning": e.level_name(d.get("active_level") or d.get("level"), d.get("level") == LEVEL_AUTO),
                # 0.1.0b10: the levels in use, lowest first, with name, price limit and parts (for the card)
                "niveau_antal": len(lv),
                "niveau_liste": level_list(e),
                "niveau_valg": e.level_options(),
                "auto_lys_niveau": e.auto_light_level(),
                "niveau_farver": e.level_colours(),
                # 0.1.0b10: the per-part level table (parts x levels -> action) and rooms whose light is blocked now
                "del_matrix": e.cell_matrix(),
                "lys_blokeret_rum": e.blocked_rooms(),
                "udelys_tilstand": e.outdoor_modes(),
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
                "afvigelser": e.deviations(),
                "funktioner": {
                    "lysprofiler": bool(d.get("profiles_on")), "dagsrapport": bool(d.get("report", True)),
                    "tomt_hus_fuld": bool(d.get("away_full")), "maskineforslag": bool(d.get("machines_on")),
                    "forvarmning": bool(d.get("preheat_on")),
                    "tjek": bool(d.get("check_on", True)), "slutrapport": bool(d.get("end_report", True)),
                    "maanedsrapport": bool(d.get("month_report", True)),
                    "vaek_spar": bool(d.get("away_save")), "nat_spar": bool(d.get("night_save")),
                },
                # 0.1.0b20: what did not follow after the read-back, and the last end report
                "tjek": e.verify.view(),
                # 0.1.0b21: the pause and the open questions (the card answers them on a kiosk/wall tablet)
                "pause": e.pause_view(),
                "spoergsmaal": e.adv_questions(),
                "startbesked": bool(d.get("start_msg", True)),
                "til_billig": bool(d.get("until_cheap")),
                # 0.1.0b22: "Start når det er billigst" and "Når ingen er hjemme"
                "hvidevare_start": e.machine_jobs_view(),
                "vaek": e.away_view(),
                # 0.1.0b24: suggested new devices (own section for high standby) and level limits
                "forslag_nye": e.suggestions_view(),
                # 0.1.0b26: the health check ("Alt klar" or the list)
                "sundhed": e.health.view(),
            }
        if k == "status":
            return {"provekorsel": e.dry_run, "kilde": d.get("source"), "aktivt_niveau": d.get("active_level"),
                    "niveau_visning": e.level_name(d.get("active_level") or d.get("level"), d.get("level") == LEVEL_AUTO),
                    "niveau_antal": e.level_count(),
                    "niveau_navn": e.level_names().get(d.get("active_level") or "", ""),
                    "pause_til": (e.pause_view() or {}).get("til"), "pause_fra": (e.pause_view() or {}).get("fra"),
                    "til_billig": bool(d.get("until_cheap"))}
        if k == "aktivt_niveau":
            return {"visning": e.level_name(d.get("active_level"), d.get("level") == LEVEL_AUTO),
                    "navn": e.level_names().get(d.get("active_level") or "", "")}
        if k == "sparet_effekt":
            # 0.1.0b26: per row, from the same counting as the kr (usual W, measured W, W saved now)
            if not e.baselines_ready:
                return {"beregner": True, "kr_pr_time": d.get("last_kr_pr_time"), "raekker": d.get("last_raekker") or [],
                        "mangler_maaler": []}
            rows = e.savings_rows()
            d["last_kr_pr_time"] = e.kr_per_hour()
            d["last_raekker"] = [{x: r[x] for x in ("id", "navn", "plejer_w", "nu_w", "sparet_w", "mangler_maaler")}
                                 for r in rows if r.get("sparet_w") is not None or r.get("mangler_maaler")]
            return {"beregner": False, "kr_pr_time": d["last_kr_pr_time"], "raekker": d["last_raekker"],
                    "mangler_maaler": [r["navn"] for r in rows if r.get("mangler_maaler")]}
        if k == "sparet_i_dag":
            g = e.group_totals()
            rows = e.savings_rows()
            return {"dato": d.get("saved_today_date"), "kwh": round(sum(v[0] for v in g.values()), 3),
                    "dele": {GROUP_LABEL.get(p, p): {"kr": v[1], "kwh": v[0]} for p, v in g.items()},
                    "raekker": [{**r, "del": GROUP_LABEL.get(r["del"], r["del"])} for r in rows],
                    "mangler_maaler": [r["navn"] for r in rows if r.get("mangler_maaler")],
                    "metode": "Det enhederne plejer at bruge i de samme timer minus det, der blev målt. Var en enhed "
                              "slukket i forvejen, og for maskiner der bare venter, tæller kun deres standby"}
        if k == "logbog":
            return e.logbook.view()
        if k == "maanedsrapport":
            return e.month.view()
        if k == "slukket_nu":
            rows = e.overview.off_now()
            return {"liste": rows, **e.overview.summary(rows), "aktiv": bool(d.get("on")), "provekorsel": e.dry_run}
        if k == "besparelse_historik":
            return e.overview.history.view()
        if k == "sundhed":
            return e.health.view()
        if k == "forventet":
            f = e.forecast
            return {"kwh": f.get("kwh"), "dag": f.get("dag"), "periode": f.get("periode"),
                    "dele": {r: {"kr": v[1], "kwh": v[0]} for r, v in (f.get("rows") or {}).items() if v}}
        return None


def level_list(e) -> list[dict[str, Any]]:
    """0.1.0b10: one entry per level in use, lowest first. "fra_kr": the level is used when the price is at least this
    (level 1: the plan's start limit); "graense_entity": the number entity holding it; "dele": its matrix row."""
    names = e.level_names()
    colours = e.level_colours()
    return [
        {"id": lv, "nummer": i + 1, "nr": i + 1, "navn": names[lv], "farve": colours[lv], "fra_kr": e.level_limit(lv),
         "graense_entity": f"number.sparetilstand_{LEVEL_LIMIT_KEYS[lv]}", "dele": dict(e.data["matrix"][lv])}
        for i, lv in enumerate(e.levels())
    ]


class PartTotal(SpareEntity, SensorEntity):
    """kr or kWh saved in total by one part (for HA's statistics graphs)."""

    _attr_state_class = SensorStateClass.TOTAL  # 0.1.0b13: may go down (see SpareSensor)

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
