"""Light profiles per room ("spare-lysprofiler"), as plain rules (easy to test).

A profile says which lamps in a room may turn on while Sparetilstand dims the light, how bright, whether only when
it is dark, and on which levels. A room marked "altid" (always dim, e.g. bathroom/toilet) turns on dimly even on
Fuld, so one can find the way at night.

Rules (the light choice follows the level matrix: Let = Normalt, Mellem = Svagt, Fuld/Høj = Slukket;
in "Automatisk efter pris" one choice for all auto levels):
- Normalt: profiles do nothing, rooms run as usual.
- Svagt: rooms with a profile valid for the active level turn on only their chosen lamps, dimmed.
- Slukket: only rooms marked "altid" turn on (dimmed); all others do not turn on by themselves.
"""

from __future__ import annotations

from typing import Any

from .const import (
    CONF_LUX_MAX_DEFAULT,
    LEVEL_COUNT_MAX,
    LEVELS,
    LIGHT_DIM,
    LIGHT_NORMAL,
    LIGHT_OFF,
    PROFILE_LEVELS_DEFAULT,
    inherit_levels,
)


def normalise(raw: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return out
    for area, p in raw.items():
        if not isinstance(p, dict) or not isinstance(area, str) or not area:
            continue
        lys = [e for e in (p.get("lys") or []) if isinstance(e, str) and e.startswith("light.")]
        try:
            pct = int(round(float(p.get("pct", 25))))
        except (TypeError, ValueError):
            pct = 25
        lux = p.get("lux") if isinstance(p.get("lux"), str) and p.get("lux") else None
        try:
            lux_max = float(p.get("lux_max", CONF_LUX_MAX_DEFAULT))
        except (TypeError, ValueError):
            lux_max = CONF_LUX_MAX_DEFAULT
        lv = [x for x in (p.get("niveauer") or PROFILE_LEVELS_DEFAULT) if x in LEVELS]
        lamper = _lamps(p.get("lamper"), lys)
        # 0.1.0b10: how many levels there were when "niveauer" was chosen (missing: 3, see const.inherit_levels).
        try:
            seen = int(p["niveau_n"]) if "niveau_n" in p else None
        except (TypeError, ValueError):
            seen = None
        out[area] = {
            "lys": list(dict.fromkeys(lys)),
            "pct": min(max(pct, 1), 100),
            "mork": bool(p.get("mork", True)),
            "lux": lux,
            "lux_max": lux_max,
            "altid": bool(p.get("altid", False)),
            "niveauer": lv or list(PROFILE_LEVELS_DEFAULT),
            "lamper": lamper,
            # 0.1.0b9: a Home Assistant scene with the room's preset (edited in HA's own scene editor).
            "scene": p.get("scene") if isinstance(p.get("scene"), str) and p.get("scene", "").startswith("scene.") else None,
            "al_switches": list(dict.fromkeys(e for e in (p.get("al_switches") or []) if isinstance(e, str) and e.startswith("switch."))),
            "presence": list(dict.fromkeys(e for e in (p.get("presence") or []) if isinstance(e, str) and e.startswith("binary_sensor."))),
            "all_lights": list(dict.fromkeys(e for e in (p.get("all_lights") or []) if isinstance(e, str) and e.startswith("light."))),
        }
        if seen is not None:
            out[area]["niveau_n"] = min(max(seen, 1), LEVEL_COUNT_MAX)
    return out


def _lamps(raw: Any, lys: list[str]) -> dict[str, dict[str, int | None]]:
    """Per-lamp level saved with "Gem det lys der er tændt nu": {entity: {"pct": 1-100, "k": Kelvin or None}}."""
    out: dict[str, dict[str, int | None]] = {}
    if not isinstance(raw, dict):
        return out
    for e, v in raw.items():
        if e not in lys or not isinstance(v, dict):
            continue
        try:
            pct = min(max(int(round(float(v.get("pct")))), 1), 100)
        except (TypeError, ValueError):
            continue
        try:
            k = int(round(float(v["k"]))) if v.get("k") else None
        except (TypeError, ValueError):
            k = None
        out[e] = {"pct": pct, "k": k}
    return out


def call_groups(profile: dict[str, Any], lamps: list[str], warm: set[str], kelvin: int,
                transition: float = 0) -> list[dict[str, Any]]:
    """light.turn_on calls that put `lamps` straight at the profile (no fade): one per brightness/colour."""
    saved = profile.get("lamper") or {}
    groups: dict[tuple[int, int | None], list[str]] = {}
    for e in lamps:
        s = saved.get(e)
        pct = int(s["pct"]) if s else int(profile.get("pct", 25))
        k = (s.get("k") if s else None) or (kelvin if e in warm else None)
        groups.setdefault((pct, k if e in warm else None), []).append(e)
    out = []
    for (pct, k), ids in sorted(groups.items(), key=lambda x: (x[0][0], x[0][1] or 0)):
        data: dict[str, Any] = {"entity_id": ids, "brightness_pct": pct}
        if k:
            data["color_temp_kelvin"] = k
        data["transition"] = transition  # 0.1.0b21: "Fade ved tænding" (a fade from off up to the preset)
        out.append(data)
    return out


def active_rooms(profiles: dict[str, dict[str, Any]], light: str, level: str | None, any_level: bool = False) -> list[str]:
    """Rooms whose lamps Sparetilstand turns on itself right now (instead of the room's own automation).
    any_level (0.1.0b9, "Automatisk efter pris"): the room's level list is not used, so the rooms stay the same when
    the price moves the auto level."""
    if light == LIGHT_NORMAL:
        return []
    out = []
    for area, p in profiles.items():
        if not p.get("lys"):
            continue
        if light == LIGHT_OFF:
            if p.get("altid"):
                out.append(area)
        elif light == LIGHT_DIM and (any_level or p.get("altid") or level in profile_levels(p)):
            out.append(area)
    return sorted(out)


def profile_levels(p: dict[str, Any]) -> list[str]:
    """The levels a profile is used on (0.1.0b10: levels added later follow the highest level it could choose)."""
    return inherit_levels(p.get("niveauer", PROFILE_LEVELS_DEFAULT), p.get("niveau_n"))


def is_dark(profile: dict[str, Any], sun_state: str | None, lux: float | None) -> bool:
    """"Kun når det er mørkt": the room's lux sensor under its limit when there is one, else the sun."""
    if profile.get("altid") or not profile.get("mork", True):
        return True
    if lux is not None:
        return lux < float(profile.get("lux_max", CONF_LUX_MAX_DEFAULT))
    return sun_state != "above_horizon"


SUGGEST_PCT = {"badevaerelse": 10, "lille_wc": 10, "toilet": 10, "wc": 10, "gang": 15, "mellemgang": 15}


def suggest(area_id: str, area_name: str, lights: list[tuple[str, str]]) -> dict[str, Any] | None:
    """A first profile for a room from its lamps [(entity_id, name)]: spots/under-cabinet lamps first."""
    if not lights:
        return None
    key = f"{area_id} {area_name}".lower()
    bath = any(w in key for w in ("bad", "wc", "toilet"))
    hall = "gang" in key
    prefer = ("spot", "skab", "under", "loft")
    picked = [e for e, n in lights if any(w in f"{e} {n}".lower() for w in prefer)] or [lights[0][0]]
    pct = 10 if bath else 15 if hall else 25
    if "kokken" in key or "køkken" in key:
        pct = 30
    return {"lys": picked, "pct": pct, "mork": not bath, "lux": None, "lux_max": CONF_LUX_MAX_DEFAULT,
            "altid": bath, "niveauer": list(PROFILE_LEVELS_DEFAULT)}
