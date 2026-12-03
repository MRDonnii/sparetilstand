"""0.1.0b10: the per-part level table (parts x levels -> action), on top of the grouped level table.

Rows (stable ids):
  lys                 the light choice of the level (Normalt/Svagt/Slukket; stored in the grouped table, key "l")
  rum:<area id>       light in one room: normalt / svagt / preset (the room's spare-preset) / slukket
  pynt:<entity id>    one decoration/outdoor light (row "pynt" when only automation helpers are set up)
  skaerm, udsugning   the screen and the exhaust (stored in the grouped table, keys "s"/"u")
  varme:<climate id>  one heat pump
  ventilation         ror_ikke / trin_ned / laveste (on/off stored in the grouped table, key "e")
  stik:<entity id>    one standby plug (listed, printer or with the label)
  custom_<id>         one own part: ror_ikke / sluk / taend / vaerdi (the part's own value)

Storage: data["cells"] = {row id: {level id: action}}, only the cells the user set. Precedence: a stored cell wins;
otherwise the cell is worked out exactly as before 0.1.0b10 (grouped table, own part levels + auto_all, light
choice + light profiles). So an install that never sets a cell behaves as before. Cells of parts, plugs, rooms or
levels that are gone are kept (ignored) and used again if they come back.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.helpers import area_registry as ar

from . import lightprofiles as LP
from .const import (
    ACT_BLOCK,
    ACT_DEFAULT,
    ACT_DIM,
    ACT_LEAVE,
    ACT_LOWEST,
    ACT_NORMAL,
    ACT_OFF,
    ACT_ON,
    ACT_PRESET,
    ACT_STEP,
    ACT_VALUE,
    ACTION_NAMES,
    CONF_DECOR_CONTROLLERS,
    CONF_DECOR_ENTITIES,
    CONF_DIM_AREAS,
    CONF_HEAT_PUMPS,
    CONF_VENT_SAVE_MODE,
    HP_CLIMATE,
    HP_NAME,
    LEVEL_AUTO,
    LEVELS,
    LIGHT_DIM,
    LIGHT_NORMAL,
    LIGHT_OFF,
    PART_DECOR,
    PART_EXHAUST,
    PART_HEAT,
    PART_PLUGS,
    PART_SCREEN,
    PART_VENT,
    VENT_LOWEST,
)
from .parts import SWITCH_LIKE

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

LIGHT_ACT = {LIGHT_NORMAL: ACT_NORMAL, LIGHT_DIM: ACT_DIM, LIGHT_OFF: ACT_BLOCK}
ACT_LIGHT = {v: k for k, v in LIGHT_ACT.items()}
OFF_ONLY = [ACT_LEAVE, ACT_OFF]
GROUP_ROWS = {PART_DECOR: "pynt:", PART_HEAT: "varme:", PART_PLUGS: "stik:"}  # one row per entity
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

    def cell_rows(self) -> list[dict[str, Any]]:
        """Every row of the table for the parts set up now: id, name, icon, group, the matching row id in the
        "dele" attribute (dele_id) and the allowed actions."""
        o = self.options
        out: list[dict[str, Any]] = [{"id": "lys", "navn": "Lys (valg for niveauet)", "ikon": "mdi:lightbulb-outline",
                                      "gruppe": "lys", "dele_id": "lys", "handlinger": [ACT_NORMAL, ACT_DIM, ACT_BLOCK]}]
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
                        "gruppe": "rum", "dele_id": "lys", "handlinger": acts})
        if self.parts[PART_DECOR].configured():
            ents = list(o.get(CONF_DECOR_ENTITIES) or [])
            if ents:
                for e in ents:
                    out.append({"id": f"pynt:{e}", "navn": self._st_name(e), "ikon": "mdi:string-lights",
                                "gruppe": "pynt", "dele_id": "pynt", "handlinger": OFF_ONLY})
            elif o.get(CONF_DECOR_CONTROLLERS):
                out.append({"id": "pynt", "navn": o.get("decor_name") or "Pynt og udendørslys",
                            "ikon": "mdi:string-lights", "gruppe": "pynt", "dele_id": "pynt", "handlinger": OFF_ONLY})
        if self.parts[PART_SCREEN].configured():
            out.append({"id": "skaerm", "navn": o.get("screen_name") or "Skærm", "ikon": "mdi:monitor",
                        "gruppe": "skaerm", "dele_id": "skaerm", "handlinger": OFF_ONLY})
        for i, u in enumerate(o.get(CONF_HEAT_PUMPS) or []):
            c = u[HP_CLIMATE]
            out.append({"id": f"varme:{c}", "navn": u.get(HP_NAME) or self._st_name(c), "ikon": "mdi:heat-pump-outline",
                        "gruppe": "varme", "dele_id": f"varme{i}", "handlinger": OFF_ONLY})
        if self.parts[PART_VENT].configured():
            out.append({"id": "ventilation", "navn": "Ventilation", "ikon": "mdi:fan", "gruppe": "ventilation",
                        "dele_id": "ventilation", "handlinger": [ACT_LEAVE, ACT_STEP, ACT_LOWEST]})
        for e in self.plug_candidates():
            st = self.hass.states.get(e)
            out.append({"id": f"stik:{e}", "navn": self._st_name(e),
                        "ikon": (st.attributes.get("icon") if st else None) or "mdi:power-plug-outline",
                        "gruppe": "stik", "dele_id": e, "handlinger": OFF_ONLY})
        if self.parts[PART_EXHAUST].configured():
            out.append({"id": "udsugning", "navn": o.get("exhaust_name") or "Udsugning", "ikon": "mdi:fan-off",
                        "gruppe": "udsugning", "dele_id": "udsugning", "handlinger": OFF_ONLY})
        for cp in self.custom_parts():
            st = self.hass.states.get(cp.entity)
            out.append({"id": cp.key, "navn": cp.cfg.get("name") or (st.name if st else cp.entity),
                        "ikon": cp.cfg.get("icon") or (st.attributes.get("icon") if st else None) or "mdi:tune-variant",
                        "gruppe": "egne", "dele_id": cp.key, "handlinger": custom_actions(cp.domain),
                        "vaerdi": cp.cfg.get("value")})
        return out

    def _row(self, row_id: str) -> dict[str, Any] | None:
        return next((r for r in self.cell_rows() if r["id"] == row_id), None)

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
        if row_id == "pynt" or row_id.startswith("pynt:"):
            return ACT_OFF if row.get("p") else ACT_LEAVE
        if row_id == "skaerm":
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
        if row_id.startswith("rum:") and self._auto():
            level = self.auto_light_level()
        v = (self.cells().get(row_id) or {}).get(level)
        return v if isinstance(v, str) else None

    def cell(self, row_id: str, level: str | None, light: str | None = None) -> str:
        lvl = level if level in LEVELS else self.levels()[0]
        if row_id == "ventilation" and not self.matrix_row(lvl).get("e"):
            return ACT_LEAVE  # on/off of ventilation is the grouped table's "e"; a cell only holds the mode
        own = self.own_cell(row_id, lvl)
        return own if own is not None else self.derived_cell(row_id, lvl, light)

    def has_cells(self, prefix: str) -> bool:
        return any(k.startswith(prefix) and v for k, v in self.cells().items())

    # ------------------------------------------------------------------ what the run uses
    def selection(self, level: str | None) -> dict[str, Any]:
        """Per group the entities to switch off now (None: no own cells in the group -> exactly as before)."""
        out: dict[str, Any] = {}
        for part, prefix in GROUP_ROWS.items():
            if not self.has_cells(prefix.rstrip(":")):
                out[part] = None
                continue
            ids = [r["id"] for r in self.cell_rows() if r["id"].startswith(prefix) or (part == PART_DECOR and r["id"] == "pynt")]
            out[part] = {i.split(":", 1)[1] if ":" in i else i for i in ids if self.cell(i, level) == ACT_OFF}
        return out

    def room_actions(self, level: str | None) -> dict[str, str]:
        """Rooms with a stored cell (for the active level, or the auto light level in Automatisk): area -> action."""
        lvl = self.auto_light_level() if self._auto() else (level if level in LEVELS else self.levels()[0])
        out = {}
        for k, v in self.cells().items():
            if k.startswith("rum:") and isinstance(v, dict) and isinstance(v.get(lvl), str):
                out[k[4:]] = v[lvl]
        return out

    def blocked_rooms(self) -> list[str]:
        """Rooms whose light must not turn on by itself now."""
        if not self.data.get("on"):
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
                m[level]["s" if row_id == "skaerm" else "u"] = 1 if action == ACT_OFF else 0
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
        for r in self.cell_rows():
            rows.append({**r, "handlinger": [{"id": a, "navn": ACTION_NAMES[a]} for a in r["handlinger"]],
                         "celler": {x: self.cell(r["id"], x) for x in lv},
                         "egne": [x for x in lv if self.own_cell(r["id"], x) is not None]})
        return {"niveauer": [{"id": x, "navn": names[x], "farve": colours[x]} for x in lv], "raekker": rows,
                "handling_navne": dict(ACTION_NAMES), "auto_lys_niveau": self.auto_light_level()}


def custom_actions(domain: str) -> list[str]:
    """The actions an own part can have: always "leave" and "its own value"; off/on where the device has them."""
    acts = [ACT_LEAVE]
    if domain in (*SWITCH_LIKE, "light", "fan", "climate"):
        acts.append(ACT_OFF)
    if domain in (*SWITCH_LIKE, "light", "fan"):
        acts.append(ACT_ON)
    acts.append(ACT_VALUE)
    return acts
