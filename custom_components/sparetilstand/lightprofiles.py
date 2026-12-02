"""Light profiles per room ("spare-lysprofiler"), as plain rules (easy to test).

A profile says which lamps in a room may turn on while Sparetilstand dims the light, how bright, whether only when
it is dark, and on which levels. A room marked "altid" (always dim, e.g. bathroom/toilet) turns on dimly even on
Fuld, so one can find the way at night.

Rules (the light choice follows the level matrix: Let = Normalt, Mellem = Svagt, Fuld = Slukket):
- Normalt: profiles do nothing, rooms run as usual.
- Svagt: rooms with a profile valid for the active level turn on only their chosen lamps, dimmed.
- Slukket: only rooms marked "altid" turn on (dimmed); all others do not turn on by themselves.
"""

from __future__ import annotations

from typing import Any

from .const import CONF_LUX_MAX_DEFAULT, LEVELS, LIGHT_DIM, LIGHT_NORMAL, LIGHT_OFF, PROFILE_LEVELS_DEFAULT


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
        out[area] = {
            "lys": list(dict.fromkeys(lys)),
            "pct": min(max(pct, 1), 100),
            "mork": bool(p.get("mork", True)),
            "lux": lux,
            "lux_max": lux_max,
            "altid": bool(p.get("altid", False)),
            "niveauer": lv or list(PROFILE_LEVELS_DEFAULT),
        }
    return out


def active_rooms(profiles: dict[str, dict[str, Any]], light: str, level: str | None) -> list[str]:
    """Rooms whose lamps Sparetilstand turns on itself right now (instead of the room's own automation)."""
    if light == LIGHT_NORMAL:
        return []
    out = []
    for area, p in profiles.items():
        if not p.get("lys"):
            continue
        if light == LIGHT_OFF:
            if p.get("altid"):
                out.append(area)
        elif light == LIGHT_DIM and (p.get("altid") or level in p.get("niveauer", PROFILE_LEVELS_DEFAULT)):
            out.append(area)
    return sorted(out)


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
