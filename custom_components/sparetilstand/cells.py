"""0.1.0b10: the per-part level table (parts x levels -> action), on top of the grouped level table.

Rows (stable ids):
  lys                 the light choice of the level (Normalt/Svagt/Slukket; the grouped table's "l"). Not shown in
                      del_matrix (the room rows are the table); kept as the default behind the room rows.
  rum:<area id>       light in one room: normalt / svagt / preset (the room's spare-preset) / slukket
  pynt:<entity id>    one decoration/outdoor light (row "pynt" when only automation helpers are set up)
  skaerm, udsugning   the screen and the exhaust (stored in the grouped table, keys "s"/"u")
  skaerm:<entity id>  one screen, when more than one screen entity is set up
  varme:<climate id>  one heat pump
  ventilation         ror_ikke / trin_ned / laveste (on/off stored in the grouped table, key "e")
  stik:<entity id>    one standby plug (listed, printer or with the label)
  udelys:<key>        outdoor light (indkorsel/terrasse, when enabled): normalt / bevaegelse (default) / slukket.
                      Not switched here: the user's automations read udelys_tilstand. Follows the active level,
                      also in Automatisk (unlike room light).
  custom_<id>         one own part: ror_ikke / sluk / taend / vaerdi (the part's own value)

Storage: data["cells"] = {row id: {level id: action}}, only the cells the user set. Precedence: a stored cell wins;
otherwise the cell is worked out exactly as before 0.1.0b10 (grouped table, own part levels + auto_all, light
choice + light profiles). So an install that never sets a cell behaves as before. Cells of parts, plugs, rooms or
levels that are gone are kept (ignored) and used again if they come back.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from typing import TYPE_CHECKING, Any

from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er

from . import lightprofiles as LP
from .const import (
    ACT_BLOCK,
    ACT_CONFIRM,
    ACT_DEFAULT,
    ACT_DIM,
    ACT_LEAVE,
    ACT_LOWEST,
    ACT_MOTION,
    ACT_NORMAL,
    ACT_OFF,
    ACT_ON,
    ACT_PRESET,
    ACT_STEP,
    ACT_VALUE,
    ACTION_NAMES,
    CONF_CUSTOM_PARTS,
    CONF_DECOR_CONTROLLERS,
    CONF_DECOR_ENTITIES,
    CONF_DIM_AREAS,
    CONF_EXHAUST_AUTO,
    CONF_EXHAUST_CO2,
    CONF_EXHAUST_KEEP,
    CONF_EXHAUST_SWITCH,
    CONF_HEAT_PUMPS,
    CONF_OUTDOOR_AREAS,
    CONF_PLUG_LABEL,
    CONF_PLUGS,
    CONF_PRINTER_PLUGS,
    CONF_SCREEN_ENTITIES,
    CONF_VENT_BOOST,
    CONF_VENT_CO2,
    CONF_VENT_HUM,
    CONF_VENT_LEVEL,
    CONF_VENT_MAX,
    CONF_VENT_MIN,
    CONF_VENT_MODE,
    CONF_VENT_NORMAL,
    CONF_VENT_POWER,
    CONF_VENT_SAVE_MODE,
    CUSTOM_PREFIX,
    DEFAULT_PLUG_LABEL,
    FORBIDDEN_DOMAINS,
    HP_CLIMATE,
    HP_NAME,
    LEVEL_AUTO,
    LEVEL_COUNT_DEFAULT,
    LEVELS,
    LIGHT_DIM,
    LIGHT_NORMAL,
    LIGHT_OFF,
    OFF_ACTS,
    OUTDOOR_AREAS,
    PART_DECOR,
    PART_EXHAUST,
    PART_HEAT,
    PART_PLUGS,
    PART_SCREEN,
    PART_VENT,
    VENT_LOWEST,
)
from .help import general_help, row_help
from .parts import CUSTOM_DOMAINS, SWITCH_LIKE, TEMP_DOMAINS, TEMP_MARGIN_C, custom_value_error
from .prepare import PREP_HELP

_LOGGER = logging.getLogger(__name__)
NO_POWER_DOMAINS = ("input_boolean", "input_select", "input_number", "automation")

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

LIGHT_ACT = {LIGHT_NORMAL: ACT_NORMAL, LIGHT_DIM: ACT_DIM, LIGHT_OFF: ACT_BLOCK}
ACT_LIGHT = {v: k for k, v in LIGHT_ACT.items()}
OFF_ONLY = [ACT_LEAVE, ACT_OFF]
OFF_CONFIRM = [ACT_LEAVE, ACT_OFF, ACT_CONFIRM]  # 0.1.0b11: rows with one device can ask first
GROUP_ROWS = {PART_DECOR: "pynt:", PART_HEAT: "varme:", PART_PLUGS: "stik:", PART_SCREEN: "skaerm:"}  # per entity
MATRIX_ROWS = {PART_SCREEN: "s", PART_EXHAUST: "u"}  # single rows kept in the grouped table



class CellsMixin:
    """Needs the Engine: hass, options, data, parts, levels(), level_names(), matrix_row(), selected_level(),
    auto_light_level(), plug_candidates(), profiles(), custom_parts(), level_count(), save(), request_run()."""

    hass: HomeAssistant

    # ------------------------------------------------------------------ rows
    def cells(self) -> dict[str, dict[str, str]]:
        c = self.data.get("cells")
        return c if isinstance(c, dict) else {}

    def _st_name(self, e: str) -> str:
        st = self.hass.states.get(e)
        return st.name if st and st.name else e

    def cell_rows(self, hidden: bool = False) -> list[dict[str, Any]]:
        """Every row of the table for the devices set up now: id, name, icon, group, the matching row id in the
        "dele" attribute (dele_id), the allowed actions and whether it can be removed (kan_fjernes). hidden=True
        also gives the "lys" row (the light choice of a level, the default behind the room rows)."""
        o = self.options
        out: list[dict[str, Any]] = []
        if hidden:
            out.append({"id": "lys", "navn": "Lys (valg for niveauet)", "ikon": "mdi:lightbulb-outline",
                        "gruppe": "lys", "dele_id": "lys", "handlinger": [ACT_NORMAL, ACT_DIM, ACT_BLOCK],
                        "kan_fjernes": False})
        prof = self.profiles()
        areas = set(o.get(CONF_DIM_AREAS) or []) | set(prof)
        reg = ar.async_get(self.hass)
        for a in sorted(areas, key=lambda x: (reg.async_get_area(x).name if reg.async_get_area(x) else x)):
            acts = [ACT_NORMAL, ACT_DIM]
            if (prof.get(a) or {}).get("lys"):
                acts.append(ACT_PRESET)
            acts.append(ACT_BLOCK)
            area = reg.async_get_area(a)
            out.append({"id": f"rum:{a}", "navn": area.name if area else a, "ikon": "mdi:home-lightbulb-outline",
                        "gruppe": "rum", "dele_id": "lys", "handlinger": acts, "kan_fjernes": True})
        for key in self.outdoor_areas():
            navn, ikon = OUTDOOR_AREAS[key]
            out.append({"id": f"udelys:{key}", "navn": navn, "ikon": ikon, "gruppe": "udelys", "dele_id": "lys",
                        "handlinger": [ACT_NORMAL, ACT_MOTION, ACT_BLOCK], "navne": {ACT_BLOCK: "Slukket"},
                        "kan_fjernes": True})
        if self.parts[PART_DECOR].configured():
            ents = list(o.get(CONF_DECOR_ENTITIES) or [])
            if ents:
                for e in ents:
                    out.append({"id": f"pynt:{e}", "navn": self._st_name(e), "ikon": "mdi:string-lights",
                                "gruppe": "pynt", "dele_id": "pynt", "handlinger": OFF_CONFIRM, "kan_fjernes": True})
            elif o.get(CONF_DECOR_CONTROLLERS):
                out.append({"id": "pynt", "navn": o.get("decor_name") or "Pynt og udendørslys",
                            "ikon": "mdi:string-lights", "gruppe": "pynt", "dele_id": "pynt", "handlinger": OFF_ONLY,
                            "kan_fjernes": True})
        if self.parts[PART_SCREEN].configured():
            scr = list(o.get(CONF_SCREEN_ENTITIES) or [])
            if len(scr) > 1:
                for e in scr:
                    out.append({"id": f"skaerm:{e}", "navn": self._st_name(e), "ikon": "mdi:monitor",
                                "gruppe": "skaerm", "dele_id": "skaerm", "handlinger": OFF_CONFIRM, "kan_fjernes": True})
            else:
                out.append({"id": "skaerm", "navn": o.get("screen_name") or (self._st_name(scr[0]) if scr else "Skærm"),
                            "ikon": "mdi:monitor", "gruppe": "skaerm", "dele_id": "skaerm", "handlinger": OFF_CONFIRM if scr else OFF_ONLY,
                            "kan_fjernes": True})
        for i, u in enumerate(o.get(CONF_HEAT_PUMPS) or []):
            c = u[HP_CLIMATE]
            out.append({"id": f"varme:{c}", "navn": u.get(HP_NAME) or self._st_name(c), "ikon": "mdi:heat-pump-outline",
                        "gruppe": "varme", "dele_id": f"varme{i}", "handlinger": OFF_CONFIRM, "kan_fjernes": True})
        if self.parts[PART_VENT].configured():
            out.append({"id": "ventilation", "navn": "Ventilation", "ikon": "mdi:fan", "gruppe": "ventilation",
                        "dele_id": "ventilation", "handlinger": [ACT_LEAVE, ACT_STEP, ACT_LOWEST], "kan_fjernes": True})
        for e in self.plug_candidates():
            st = self.hass.states.get(e)
            out.append({"id": f"stik:{e}", "navn": self._st_name(e),
                        "ikon": (st.attributes.get("icon") if st else None) or "mdi:power-plug-outline",
                        "gruppe": "stik", "dele_id": e, "handlinger": OFF_CONFIRM, "kan_fjernes": True})
        if self.parts[PART_EXHAUST].configured():
            out.append({"id": "udsugning", "navn": o.get("exhaust_name") or "Udsugning", "ikon": "mdi:fan-off",
                        "gruppe": "udsugning", "dele_id": "udsugning", "handlinger": OFF_CONFIRM if o.get("exhaust_switch") else OFF_ONLY, "kan_fjernes": True})
        for cp in self.custom_parts():
            st = self.hass.states.get(cp.entity)
            out.append({"id": cp.key, "navn": cp.cfg.get("name") or (st.name if st else cp.entity),
                        "ikon": cp.cfg.get("icon") or (st.attributes.get("icon") if st else None) or "mdi:tune-variant",
                        "gruppe": "egne", "dele_id": cp.key, "handlinger": custom_actions(cp.domain),
                        "vaerdi": cp.cfg.get("value"), "entity_id": cp.entity, "kan_fjernes": True})
        return out

    def _row(self, row_id: str) -> dict[str, Any] | None:
        return next((r for r in self.cell_rows(hidden=True) if r["id"] == row_id), None)

    # ------------------------------------------------------------------ worked-out (old settings) and stored cells
    def _auto(self) -> bool:
        return self.data.get("level") == LEVEL_AUTO

    def derived_cell(self, row_id: str, level: str, light: str | None = None) -> str:
        """The action the settings from before give (exactly the rules of 0.1.0b9). `light` is the light choice
        in force for a room row (default: the current choice in Automatisk / for the chosen level, else the level's
        own light choice)."""
        row = self.matrix_row(level)
        if row_id == "lys":
            return LIGHT_ACT.get(row.get("l"), ACT_NORMAL)
        if row_id.startswith("rum:"):
            if light is None:
                light = self.data["light"] if self._auto() or level == self.data.get("level") else row.get("l")
            return self._room_action(row_id[4:], level, light or LIGHT_NORMAL)
        if row_id.startswith("udelys:"):
            return ACT_MOTION  # as every day before 0.1.0b10
        if row_id == "pynt" or row_id.startswith("pynt:"):
            return ACT_OFF if row.get("p") else ACT_LEAVE
        if row_id == "skaerm" or row_id.startswith("skaerm:"):
            return ACT_OFF if row.get("s") else ACT_LEAVE
        if row_id == "udsugning":
            return ACT_OFF if row.get("u") else ACT_LEAVE
        if row_id.startswith("varme:"):
            return ACT_OFF if row.get("v") else ACT_LEAVE
        if row_id.startswith("stik:"):
            return ACT_OFF if row.get("k") else ACT_LEAVE
        if row_id == "ventilation":
            if not row.get("e"):
                return ACT_LEAVE
            return ACT_LOWEST if self.options.get(CONF_VENT_SAVE_MODE) == VENT_LOWEST else ACT_STEP
        cp = self.parts.get(row_id)
        if cp is not None and hasattr(cp, "levels"):
            return ACT_VALUE if level in cp.levels() or (self._auto() and bool(cp.cfg.get("auto_all"))) else ACT_LEAVE
        return ACT_LEAVE

    def _room_action(self, area: str, level: str, light: str) -> str:
        p = self.profiles().get(area) or {}
        if light == LIGHT_NORMAL:
            return ACT_NORMAL
        if light == LIGHT_OFF:
            return ACT_PRESET if p.get("lys") and p.get("altid") else ACT_BLOCK
        if p.get("lys") and (self._auto() or p.get("altid") or level in LP.profile_levels(p)):
            return ACT_PRESET
        return ACT_DIM if area in (self.options.get(CONF_DIM_AREAS) or []) else ACT_NORMAL

    def own_cell(self, row_id: str, level: str) -> str | None:
        """The stored action of a cell (None: worked out). Room rows in Automatisk use one column for every auto
        level (the auto light level), so the light does not change when the price moves the level."""
        if self._auto() and (row_id.startswith("rum:") or self._auto_all_row(row_id)):
            # 0.1.0b24: an own part marked "alle auto-niveauer" (e.g. an Adaptive Lighting switch) follows the same
            # column as the rooms, so a stored cell on level 1 never puts it back while the rooms keep their preset.
            level = self.auto_light_level()
        v = (self.cells().get(row_id) or {}).get(level)
        return v if isinstance(v, str) else None

    def _auto_all_row(self, row_id: str) -> bool:
        cp = self.parts.get(row_id) if row_id.startswith("custom_") else None
        return cp is not None and bool((getattr(cp, "cfg", None) or {}).get("auto_all"))

    def cell(self, row_id: str, level: str | None, light: str | None = None, base: bool = False) -> str:
        lvl = level if level in LEVELS else self.levels()[0]
        away = None if base else self.away_cell(row_id, lvl)  # 0.1.0b22: "Når ingen er hjemme" (away.py)
        if away is not None:
            return away
        if row_id == "ventilation" and not self.matrix_row(lvl).get("e"):
            return ACT_LEAVE  # on/off of ventilation is the grouped table's "e"; a cell only holds the mode
        own = self.own_cell(row_id, lvl)
        if own == ACT_CONFIRM and row_id in ("skaerm", "udsugning") and not self.matrix_row(lvl).get(
            "s" if row_id == "skaerm" else "u"
        ):
            own = None  # 0.1.0b11: "ask first" only counts while the grouped table switches it off
        return own if own is not None else self.derived_cell(row_id, lvl, light)

    def has_cells(self, prefix: str) -> bool:
        return any(k.startswith(prefix) and v for k, v in self.cells().items()) or self.away_has(prefix)

    # ------------------------------------------------------------------ what the run uses
    def selection(self, level: str | None) -> dict[str, Any]:
        """Per group the entities to switch off now (None: no own cells in the group -> exactly as before)."""
        out: dict[str, Any] = {}
        for part, prefix in GROUP_ROWS.items():
            # (the single "skaerm" row's own cell – only "Sluk med bekræft" – does not make the screens a selection)
            if not self.has_cells(prefix if part == PART_SCREEN else prefix.rstrip(":")):
                out[part] = None
                continue
            ids = [r["id"] for r in self.cell_rows() if r["id"].startswith(prefix) or (part == PART_DECOR and r["id"] == "pynt")]
            out[part] = {i.split(":", 1)[1] if ":" in i else i for i in ids if self.cell(i, level) in OFF_ACTS}
        return out

    def room_actions(self, level: str | None) -> dict[str, str]:
        """Rooms with a stored cell (for the active level when set, else the auto light level): area -> action."""
        active = level if level in LEVELS else self.levels()[0]
        fallback = self.auto_light_level() if self._auto() else active
        out = {}
        for k, v in self.cells().items():
            if k.startswith("rum:") and isinstance(v, dict):
                act = v.get(active) if isinstance(v.get(active), str) else v.get(fallback)
                if isinstance(act, str):
                    out[k[4:]] = act
        if level == self.data.get("active_level"):
            out.update(self.away_rooms())  # 0.1.0b22: "Når ingen er hjemme"
        return out

    def outdoor_areas(self) -> list[str]:
        return [k for k in OUTDOOR_AREAS if k in (self.options.get(CONF_OUTDOOR_AREAS) or [])]

    def outdoor_modes(self) -> dict[str, str]:
        """{key: mode} for the enabled outdoor areas: the cell of the active level (also in Automatisk) while
        Sparetilstand is on for real; "normalt" when it is off or in dry run."""
        live = bool(self.data.get("on")) and not self.dry_run
        lvl = self.data.get("active_level")
        return {k: self.cell(f"udelys:{k}", lvl) if live else ACT_NORMAL for k in self.outdoor_areas()}

    def blocked_rooms(self) -> list[str]:
        """Rooms whose light must not turn on by itself now (0.1.0b13: none in dry run – nothing is really blocked)."""
        if not self.data.get("on") or self.dry_run:
            return []
        lvl = self.data.get("active_level")
        return sorted(r["id"][4:] for r in self.cell_rows()
                      if r["id"].startswith("rum:") and self.cell(r["id"], lvl, self.data["light"]) == ACT_BLOCK)

    # ------------------------------------------------------------------ changing a cell
    async def set_cell(self, row_id: str, level: str, action: str) -> None:
        """One cell. Raises ValueError for an unknown part/level/action. The light choice, the screen, the exhaust
        and ventilation on/off are written into the grouped table (so text.sparetilstand_niveau_dele stays right)."""
        row = self._row(row_id)
        if row is None:
            raise ValueError(f"Ukendt del: {row_id}")
        if level not in self.levels():
            raise ValueError(f"Ukendt niveau: {level}")
        if action != ACT_DEFAULT and action not in row["handlinger"]:
            raise ValueError(f"{ACTION_NAMES.get(action, action)} kan ikke bruges på {row['navn']}")
        d = self.data
        cells = {k: dict(v) for k, v in self.cells().items() if isinstance(v, dict)}
        m = d["matrix"]
        if row_id == "lys":
            if action != ACT_DEFAULT:
                m[level]["l"] = ACT_LIGHT[action]
        elif row_id in ("skaerm", "udsugning"):
            if action != ACT_DEFAULT:
                m[level]["s" if row_id == "skaerm" else "u"] = 1 if action in OFF_ACTS else 0
            # 0.1.0b11: on/off is in the grouped table; only "ask first" is kept as an own cell
            col = cells.setdefault(row_id, {})
            if action == ACT_CONFIRM:
                col[level] = action
            else:
                col.pop(level, None)
            cells = {k: v for k, v in cells.items() if v}
        else:
            if row_id == "ventilation":
                if action != ACT_DEFAULT:
                    m[level]["e"] = 0 if action == ACT_LEAVE else 1
                std = ACT_LOWEST if self.options.get(CONF_VENT_SAVE_MODE) == VENT_LOWEST else ACT_STEP
                if action in (ACT_LEAVE, std):
                    action = ACT_DEFAULT  # on/off is in the grouped table, only another mode is stored
            col = cells.setdefault(row_id, {})
            if action == ACT_DEFAULT:
                col.pop(level, None)
            else:
                col[level] = action
            cells = {k: v for k, v in cells.items() if v}
        d["cells"] = cells
        self._level_now = True
        self.save()
        self.request_run("cell")

    # ------------------------------------------------------------------ for the card
    def cell_matrix(self) -> dict[str, Any]:
        lv = self.levels()
        names = self.level_names()
        colours = self.level_colours()
        rows = []
        arranged, cats = self.arrange_rows(self.cell_rows())  # 0.1.0b15: categories and the user's order
        for r in arranged:
            own_names = r.pop("navne", {})
            row = {**r, "handlinger": [{"id": a, "navn": own_names.get(a, ACTION_NAMES[a])} for a in r["handlinger"]],
                   "celler": {x: self.cell(r["id"], x, base=True) for x in lv},
                   "egne": [x for x in lv if self.own_cell(r["id"], x) is not None]}
            if ACT_CONFIRM in r["handlinger"]:
                row["advarsel"] = self.adv_row_info(r["id"])  # 0.1.0b11
            try:  # 0.1.0b15: what each choice does for this device, and its meter
                h = row_help(self, row)
                row["forklaring"], row["info"] = h["handlinger"], h["info"]
            except Exception:  # noqa: BLE001 - never lose the table for a text
                _LOGGER.debug("Sparetilstand: help text failed for %s", r["id"], exc_info=True)
            if r["id"].startswith("custom_"):
                cp = next((p for p in self.custom_parts() if p.key == r["id"]), None)
                if cp is not None:
                    row["vagt"] = {"maaler": cp.cfg.get("busy_entity") or "", "under_watt": cp.cfg.get("busy_above"),
                                   "hvile_min": round(cp.rest_s() / 60, 1), "max_slukket_min": cp.cfg.get("max_off_min"),
                                   "taendt_min": cp.cfg.get("on_min"), "forslag_maaler": self.power_entity(cp.entity) or ""}
                    if cp.domain in TEMP_DOMAINS:  # 0.1.0b20: fridge/freezer by temperature
                        row["vagt"].update({"temp_maaler": cp.cfg.get("temp_entity") or "",
                                            "temp_graense": cp.cfg.get("temp_max"), "temp_standard": cp.temp_default(),
                                            "temp_nu": cp.temp_now(), "temp_margen": TEMP_MARGIN_C})
            try:  # 0.1.0b27: Forbered før perioden
                prep = self.prep_row_info(r["id"])
                if prep is not None:
                    row["forbered"] = prep
            except Exception:  # noqa: BLE001 - never lose the table for it
                _LOGGER.debug("Sparetilstand: prepare info failed for %s", r["id"], exc_info=True)
            rows.append(row)
        self.b22_matrix(rows)  # 0.1.0b22: "Når ingen er hjemme" and "Start når det er billigst" per row
        return {"niveauer": [{"id": x, "navn": names[x], "farve": colours[x]} for x in lv], "raekker": rows,
                "vaek": self.away_view(),
                "kategorier": cats, "hjaelp": general_help(self) + self.b22_help() + [PREP_HELP],
                "handling_navne": dict(ACTION_NAMES), "auto_lys_niveau": self.auto_light_level(),
                "advarsel_stille": self.adv_quiet(),
                "kan_tilfoejes": {"domains": list(CUSTOM_DOMAINS), "forbudte": sorted(FORBIDDEN_DOMAINS)}}

    # ------------------------------------------------------------------ adding/removing devices (0.1.0b10)
    async def add_device(self, entity_id: str, name: str | None = None, value: Any = None,
                         actions: dict[str, str] | None = None, guard: dict[str, Any] | None = None) -> str:
        """Add an entity as an own part (in the options; the entry reloads, the saved state is kept). Safety
        defaults from the entity: a switch/light/fan with a power sensor waits while in use (power at or over the
        standby limit, like the plugs); helpers, automations and Adaptive Lighting switches use no power.
        Returns the new row id. Raises ValueError."""
        dom = entity_id.split(".", 1)[0]
        if dom in FORBIDDEN_DOMAINS:
            raise ValueError("Låse, alarmer, kameraer og lignende kan aldrig bruges")
        if dom not in CUSTOM_DOMAINS:
            raise ValueError("Denne slags enhed kan ikke bruges her")
        if entity_id in self.never_touch():
            raise ValueError(f"{entity_id} står under Rør aldrig disse")
        st = self.hass.states.get(entity_id)
        if st is None:
            raise ValueError(f"{entity_id} findes ikke")
        if entity_id in self.known_entities():
            raise ValueError(f"{entity_id} er allerede med")
        if value is None or value == "":
            if dom not in (*SWITCH_LIKE, "light", "fan", "climate"):
                raise ValueError("Vælg en værdi")
            value = "off"
        err = custom_value_error(dom, value, st)
        if err:
            raise ValueError(f"Værdien passer ikke til enheden ({err})")
        cfg: dict[str, Any] = {"id": uuid.uuid4().hex[:8], "entity": entity_id, "name": (name or "").strip(),
                               "value": str(value), "levels": list(self.levels())}
        if self.level_count() != LEVEL_COUNT_DEFAULT:
            cfg["levels_n"] = self.level_count()
        reg = er.async_get(self.hass)
        ent = reg.async_get(entity_id)
        if dom in NO_POWER_DOMAINS or (ent is not None and ent.platform == "adaptive_lighting"):
            cfg["no_power"] = True
        if ent is not None and ent.platform == "adaptive_lighting":
            cfg["only_if_unchanged"] = True  # 0.1.0b13: other automations switch AL during the period
        elif dom in (*SWITCH_LIKE, "light", "fan"):
            p = self.power_entity(entity_id)
            if p:
                cfg["busy_entity"] = p
                cfg["busy_above"] = self.number("standby_watt")
        if guard:
            cfg = apply_guard(self.hass, cfg, guard)
        key = f"custom_{cfg['id']}"
        acts = custom_actions(dom)
        col: dict[str, str] = {}
        for lv, act in (actions or {}).items():
            if lv not in LEVELS or act not in acts:
                raise ValueError(f"{ACTION_NAMES.get(act, act)} på {lv} kan ikke bruges på {entity_id}")
            col[lv] = act
        if col:
            self.data["cells"] = {**self.cells(), key: col}
        parts = [*(self.options.get(CONF_CUSTOM_PARTS) or []), cfg]
        await self._update_options({CONF_CUSTOM_PARTS: parts})
        self.log(f"Enhed tilføjet: {entity_id}")
        return key

    async def edit_device(self, row_id: str, guard: dict[str, Any]) -> None:
        """0.1.0b15: the "in use" meter, its limit and rest time, and "off at most" of an own part (from the card)."""
        cid = row_id[len("custom_"):] if row_id.startswith("custom_") else None
        parts = [dict(c) for c in self.options.get(CONF_CUSTOM_PARTS) or []]
        hit = next((c for c in parts if cid is not None and str(c.get("id")) == cid), None)
        if hit is None:
            raise ValueError(f"{row_id} er ikke en egen enhed")
        new = apply_guard(self.hass, hit, guard)
        if new == hit:
            return
        parts = [new if c is hit else c for c in parts]
        await self._update_options({CONF_CUSTOM_PARTS: parts})
        self.log(f"Enhed rettet: {row_id}")

    def known_entities(self) -> set[str]:
        o = self.options
        out = {cp.entity for cp in self.custom_parts()} | set(self.plug_candidates())
        out |= set(o.get(CONF_DECOR_ENTITIES) or []) | set(o.get(CONF_SCREEN_ENTITIES) or [])
        out |= {u[HP_CLIMATE] for u in o.get(CONF_HEAT_PUMPS) or []}
        return out

    async def remove_device(self, row_id: str) -> None:
        """Remove a device from the list. If it is saving now, it is put back first. Own parts leave the options;
        a decoration light, plug, screen or heat pump is taken out of its list. Raises ValueError."""
        row = self._row(row_id)
        if row is None or not row.get("kan_fjernes"):
            raise ValueError(f"{row_id} kan ikke fjernes")
        o = self.options
        d = self.data
        # 0.1.0b13: not "now" – a device that does not answer is put back when it is reachable again (the saved state
        # is kept until then), never forgotten.
        ctx = self._ctx()
        async with self._lock:
            prev_task = self._real_task
            if row["gruppe"] == "egne":
                saved = d["saved"].get(row_id)
                part = self.part(row_id)
                if saved is not None and part is not None:
                    # A real change is put back for real, also in dry run (as in the normal run).
                    self._real_task = None if saved.get("_dry") else asyncio.current_task()
                    try:
                        left = None if saved.get("_dry") and not self.dry_run else await part.restore(
                            {**ctx, "now": bool(saved.get("_dry")) or part.snapshot() is not None}, saved)
                    finally:
                        self._real_task = prev_task
                    if left:
                        # Unreachable now: kept (with its cfg) and put back by the normal run when it answers.
                        d["saved"][row_id] = {**left, "_restoring": True, "_dry": saved.get("_dry", False),
                                              "_t": saved.get("_t")}
                        self.log(f"{part.entity} svarer ikke – sættes tilbage, når den er tilbage")
                    else:
                        d["saved"].pop(row_id, None)
                cid = row_id[len(CUSTOM_PREFIX):]
                change: dict[str, Any] = {CONF_CUSTOM_PARTS: [c for c in o.get(CONF_CUSTOM_PARTS) or []
                                                              if str(c.get("id")) != cid]}
            elif row["gruppe"] == "rum":
                area_id = row_id.split(":", 1)[1]
                profs = dict(d.get("profiles") or {})
                profs.pop(area_id, None)
                d["profiles"] = profs
                change = {CONF_DIM_AREAS: [a for a in o.get(CONF_DIM_AREAS) or [] if a != area_id]}
            elif row["gruppe"] == "udelys":
                key = row_id.split(":", 1)[1]
                change = {CONF_OUTDOOR_AREAS: [k for k in o.get(CONF_OUTDOOR_AREAS) or [] if k != key]}
            elif row["gruppe"] in ("ventilation", "udsugning") or row_id == "pynt":
                group = {"ventilation": PART_VENT, "udsugning": PART_EXHAUST, "pynt": PART_DECOR}[row["gruppe"]]
                saved = d["saved"].get(group)
                if saved is not None:
                    self._real_task = None if saved.get("_dry") else asyncio.current_task()
                    try:
                        left = None if saved.get("_dry") and not self.dry_run else await self.parts[group].restore(
                            {**ctx, "now": True}, saved)
                    finally:
                        self._real_task = prev_task
                    if not left:
                        d["saved"].pop(group, None)
                if group == PART_VENT:
                    change = {CONF_VENT_MODE: "", CONF_VENT_NORMAL: "", CONF_VENT_MAX: "", CONF_VENT_MIN: "",
                              CONF_VENT_LEVEL: "", CONF_VENT_POWER: "", CONF_VENT_CO2: [], CONF_VENT_HUM: [],
                              CONF_VENT_BOOST: []}
                elif group == PART_EXHAUST:
                    change = {CONF_EXHAUST_AUTO: "", CONF_EXHAUST_SWITCH: "", CONF_EXHAUST_CO2: "",
                              CONF_EXHAUST_KEEP: []}
                else:
                    change = {CONF_DECOR_CONTROLLERS: []}
            else:
                group = {"pynt": PART_DECOR, "stik": PART_PLUGS, "varme": PART_HEAT, "skaerm": PART_SCREEN}[row["gruppe"]]
                entity = row_id.split(":", 1)[1] if ":" in row_id else (o.get(CONF_SCREEN_ENTITIES) or [""])[0]
                saved = d["saved"].get(group)
                if saved is not None:
                    self._real_task = None if saved.get("_dry") else asyncio.current_task()
                    try:
                        part = self.parts[group]
                        st = self.hass.states.get(entity)
                        was = part.saved_state(saved, entity) if group != PART_HEAT else None
                        if (was is not None and (st is None or st.state in ("unavailable", "unknown"))
                                and not saved.get("_dry")):
                            # 0.1.0b13: unreachable now – taken out of the group, and kept as a saved own part that is
                            # put back (switched on again if it was on) when the device is back.
                            d["saved"][group] = part.forget(saved, entity)
                            if was == "on":
                                cid = "rm_" + re.sub(r"[^a-z0-9_]", "_", entity.lower())
                                d["saved"][f"{CUSTOM_PREFIX}{cid}"] = {
                                    "cfg": {"id": cid, "entity": entity, "name": row["navn"], "value": "off"},
                                    "prev": {"s": "on"}, "_restoring": True, "_dry": False, "_t": saved.get("_t"),
                                    "rs": {"t0": time.time()}}
                                self.log(f"{entity} svarer ikke – tændes igen, når den er tilbage")
                        else:
                            d["saved"][group] = await part.release(ctx, saved, entity)
                    finally:
                        self._real_task = prev_task
                change = {}
                for key in {PART_DECOR: [CONF_DECOR_ENTITIES], PART_SCREEN: [CONF_SCREEN_ENTITIES],
                            PART_PLUGS: [CONF_PLUGS, CONF_PRINTER_PLUGS], PART_HEAT: []}[group]:
                    if entity in (o.get(key) or []):
                        change[key] = [e for e in o.get(key) or [] if e != entity]
                if group == PART_PLUGS:
                    label = o.get(CONF_PLUG_LABEL, DEFAULT_PLUG_LABEL)
                    if label:
                        reg = er.async_get(self.hass)
                        ent = reg.async_get(entity)
                        if ent is not None and label in (ent.labels or set()):
                            reg.async_update_entity(entity, labels=set(ent.labels) - {label})
                if group == PART_HEAT:
                    change[CONF_HEAT_PUMPS] = [u for u in o.get(CONF_HEAT_PUMPS) or [] if u.get(HP_CLIMATE) != entity]
            d["cells"] = {k: v for k, v in self.cells().items() if k != row_id}
        if change:
            await self._update_options(change)
        else:
            self.save()
            self.notify_entities()
            self.request_run("fjern_enhed")
        self.log(f"Enhed fjernet: {row_id}")

    async def _update_options(self, change: dict[str, Any]) -> None:
        """Save first (the reload that follows reads the saved state back), then write the options."""
        await self.async_save_now()
        entry = self.entry
        self.hass.config_entries.async_update_entry(entry, options={**entry.data, **entry.options, **change})


def custom_actions(domain: str) -> list[str]:
    """The actions an own part can have: always "leave" and "its own value"; off/on where the device has them."""
    acts = [ACT_LEAVE]
    if domain in (*SWITCH_LIKE, "light", "fan", "climate"):
        acts.append(ACT_OFF)
    if domain in ("switch", "light", "fan", "climate"):
        acts.append(ACT_CONFIRM)  # 0.1.0b11: real devices only (helpers are never "in use")
    if domain in (*SWITCH_LIKE, "light", "fan"):
        acts.append(ACT_ON)
    acts.append(ACT_VALUE)
    return acts


GUARD_KEYS = {"maaler": "busy_entity", "under_watt": "busy_above", "hvile_min": "busy_rest_min",
              "max_slukket_min": "max_off_min", "taendt_min": "on_min",
              # 0.1.0b20: temperature sensor and limit (°C, may be negative; empty = the default 8 / -15 °C)
              "temp_maaler": "temp_entity", "temp_graense": "temp_max"}


def apply_guard(hass: Any, cfg: dict[str, Any], guard: dict[str, Any]) -> dict[str, Any]:
    """0.1.0b15: set the in-use guard / "off at most" from the service fields (maaler "" removes the meter).
    Raises ValueError for a meter that does not exist."""
    out = dict(cfg)
    for k, ck in GUARD_KEYS.items():
        if k not in guard:
            continue
        v = guard[k]
        if k == "maaler":
            if not v:
                for x in ("busy_entity", "busy_above", "busy_states", "busy_rest_min"):
                    out.pop(x, None)
                continue
            if hass.states.get(v) is None:
                raise ValueError(f"{v} findes ikke")
            out["busy_entity"] = v
            out.pop("no_power", None)
            continue
        if k == "temp_maaler":
            if not v:
                out.pop("temp_entity", None)
                out.pop("temp_max", None)
                continue
            if hass.states.get(v) is None:
                raise ValueError(f"{v} findes ikke")
            out["temp_entity"] = v
            continue
        if v in (None, ""):
            out.pop(ck, None)
            continue
        try:
            n = float(v)
        except (TypeError, ValueError) as err:
            raise ValueError(f"{v} er ikke et tal") from err
        if k == "temp_graense":
            if not -40 <= n <= 30:
                raise ValueError("Grænsen skal være mellem -40 og 30 °C")
            out[ck] = n
            continue
        if n < 0:
            raise ValueError("Tallet må ikke være negativt")
        if k == "max_slukket_min" and n == 0:
            out.pop(ck, None)
            continue
        out[ck] = n
    if out.get("busy_entity") and out.get("busy_above") is None and not out.get("busy_states"):
        st = hass.states.get(out["busy_entity"])
        try:
            float(st.state) if st else None
            numeric = st is not None
        except (TypeError, ValueError):
            numeric = False
        if numeric:
            out["busy_above"] = 5.0
        else:
            out["busy_states"] = ["on"]
    return out
