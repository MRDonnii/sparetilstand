"""0.1.0b26 (forslag 9): Kopiér opsætning – export and import of the settings.

What travels: the settings from the setup (devices, rows, own parts, the never-touch list, ...), the levels and their
limits, the level table and its cells, categories and order, light profiles, the "Sluk med bekræft" settings and the
function switches. What never travels: what is switched off right now and must be put back, the savings, the log,
the prices, the dry run switch – and the phones: the phones and the link in the messages belong to each house and
are only taken over when asked for, and only phones this Home Assistant has.

Import is two steps: first a check (anvend=False, changes nothing) that lists the devices and rooms the file names
which this Home Assistant does not have, with suggestions. Then the user maps each to a device here or skips it,
and the import is applied (anvend=True). Before anything is changed, the current setup is saved as a backup (export
it again with fra_backup=True). Safety: import only while Sparetilstand is off with nothing left to put back, the
dry run switch stays as it is, and the never-touch list is never made shorter (this house's list is kept, the
imported one added)."""

from __future__ import annotations

import copy
import difflib
import json
import re
from typing import TYPE_CHECKING, Any

from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_NEVER_TOUCH,
    CONF_NOTIFY,
    CONF_NOTIFY_URL,
    CONF_PRICE_ENTITY,
    DOMAIN,
    LEVEL_AUTO,
    LEVELS,
    LIGHT_OPTIONS,
    NUMBERS,
)

if TYPE_CHECKING:
    from .engine import Engine

FORMAT_KEY = "sparetilstand_opsaetning"
FORMAT_VERSION = 1
BACKUP_VERSION = 1

# Settings kept in the engine's store (data) that travel. Everything else in data is running state.
DATA_KEYS = [
    "auto", "varsel", "level", "light", "when", "numbers", "matrix", "level_count", "level_names", "cells",
    "profiles", "profiles_on", "report", "away_full", "away_save", "night_save", "machines_on", "preheat_on", "advarsel", "adv_quiet",
    "check_on", "end_report", "start_msg", "month_report", "kategorier", "kat_valg", "orden", "away_cells",
    "away_delay_min", "machine_cfg", "forbered",
]
DATA_TYPES: dict[str, type | tuple[type, ...]] = {
    "auto": bool, "varsel": bool, "level": str, "light": str, "when": str, "numbers": dict, "matrix": dict,
    "level_count": int, "level_names": dict, "cells": dict, "profiles": dict, "profiles_on": bool, "report": bool,
    "away_full": bool, "away_save": bool, "night_save": bool, "machines_on": bool, "preheat_on": bool, "advarsel": dict, "adv_quiet": dict,
    "check_on": bool, "end_report": bool, "start_msg": bool, "month_report": bool, "kategorier": list,
    "kat_valg": dict, "orden": list, "away_cells": dict, "away_delay_min": (int, float), "machine_cfg": dict,
    "forbered": dict,
}
MESSAGE_KEYS = (CONF_NOTIFY, CONF_NOTIFY_URL)  # per house: never taken over blindly
SECRET_RE = re.compile(r"(token|password|passwd|secret|api_?key|webhook)", re.IGNORECASE)
ENTITY_DOMAINS = {
    "automation", "binary_sensor", "button", "climate", "cover", "device_tracker", "event", "fan", "humidifier",
    "input_boolean", "input_button", "input_datetime", "input_number", "input_select", "input_text", "lawn_mower",
    "light", "lock", "media_player", "number", "person", "remote", "scene", "script", "select", "sensor", "switch",
    "text", "vacuum", "valve", "water_heater", "weather", "zone",
}
ENT_RE = re.compile(r"^(?:([a-z_]+):)?([a-z_]+)\.([a-z0-9_]+)$")
AREA_PREFIX = "rum:"
AREA_OPTION_KEYS = ("dim_areas", "light_ambient_rooms")


def _is_secret(key: str) -> bool:
    return bool(SECRET_RE.search(str(key)))


def _entity_in(value: str) -> str | None:
    """The entity id in a value ("switch.x", or a row id like "stik:switch.x")."""
    m = ENT_RE.match(value)
    if not m or m.group(2) not in ENTITY_DOMAINS:
        return None
    return f"{m.group(2)}.{m.group(3)}"


def entities_in(value: Any, out: set[str] | None = None) -> set[str]:
    """Every entity id named anywhere in value (strings, list items, dict keys and values)."""
    out = set() if out is None else out
    if isinstance(value, str):
        e = _entity_in(value)
        if e:
            out.add(e)
    elif isinstance(value, list):
        for v in value:
            entities_in(v, out)
    elif isinstance(value, dict):
        for k, v in value.items():
            entities_in(str(k), out)
            entities_in(v, out)
    return out


def areas_in(opts: dict[str, Any], data: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for k in AREA_OPTION_KEYS:
        out |= {str(a) for a in opts.get(k) or [] if isinstance(a, str)}
    out |= {str(a) for a in (data.get("profiles") or {}) if isinstance(a, str)}
    out |= {k[len(AREA_PREFIX):] for k in (data.get("cells") or {}) if isinstance(k, str) and k.startswith(AREA_PREFIX)}
    return out


def _swap(s: str, mapping: dict[str, str]) -> str | None:
    """s with a mapped entity/room replaced; None when it names something that is skipped."""
    m = ENT_RE.match(s)
    if m and f"{m.group(2)}.{m.group(3)}" in mapping:
        new = mapping[f"{m.group(2)}.{m.group(3)}"]
        if not new:
            return None
        return f"{m.group(1)}:{new}" if m.group(1) else new
    if s.startswith(AREA_PREFIX) and s[len(AREA_PREFIX):] in mapping:
        new = mapping[s[len(AREA_PREFIX):]]
        return f"{AREA_PREFIX}{new}" if new else None
    return s


def remap(value: Any, mapping: dict[str, str], areas: bool = False) -> Any:
    """A copy of value with the mapped entities (and rooms, when `areas`) replaced and the skipped ones left out:
    a list loses the item, a dict loses the key, and a list item that is a device entry (own part, heat pump) whose
    own device is skipped is left out whole."""
    if isinstance(value, str):
        if areas and value in mapping:
            return mapping[value] or None
        return _swap(value, mapping)
    if isinstance(value, list):
        out = []
        for v in value:
            if isinstance(v, dict):
                main = v.get("entity") or v.get("climate")
                if isinstance(main, str) and main in mapping and not mapping[main]:
                    continue  # the part's own device is skipped: the whole part goes
            nv = remap(v, mapping, areas)
            if nv is not None:
                out.append(nv)
        return out
    if isinstance(value, dict):
        out_d: dict[Any, Any] = {}
        for k, v in value.items():
            nk = remap(k, mapping, areas) if isinstance(k, str) else k
            if nk is None:
                continue
            nv = remap(v, mapping, areas)
            if nv is None and v is not None:
                continue
            out_d[nk] = nv
        return out_d
    return value


class SetupIO:
    """engine.setup_io: export(), check(), apply()."""

    def __init__(self, engine: Engine) -> None:
        self.eng = engine
        self.backup = Store(engine.hass, BACKUP_VERSION, f"{DOMAIN}.{engine.entry.entry_id}.foer_import")

    # ------------------------------------------------------------------ export
    def export(self) -> dict[str, Any]:
        eng = self.eng
        opts = {k: copy.deepcopy(v) for k, v in eng.options.items() if k not in MESSAGE_KEYS and not _is_secret(k)}
        data = {k: copy.deepcopy(eng.data[k]) for k in DATA_KEYS if k in eng.data}
        return {
            FORMAT_KEY: FORMAT_VERSION,
            "version": self._version(),
            "lavet": dt_util.now().isoformat(timespec="seconds"),
            "indstillinger": opts,
            "tilstand": data,
            "beskeder": {"telefoner": list(eng.options.get(CONF_NOTIFY) or []),
                         "link": eng.options.get(CONF_NOTIFY_URL) or ""},
        }

    def _version(self) -> str:
        try:
            from homeassistant.loader import async_get_loaded_integration  # noqa: PLC0415

            return str(async_get_loaded_integration(self.eng.hass, DOMAIN).version or "")
        except Exception:  # noqa: BLE001
            return ""

    async def export_backup(self) -> dict[str, Any] | None:
        b = await self.backup.async_load()
        return b if isinstance(b, dict) and b.get(FORMAT_KEY) else None

    # ------------------------------------------------------------------ check
    @staticmethod
    def parse(raw: Any) -> dict[str, Any]:
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError as err:
                raise ValueError("Teksten kan ikke læses – kopiér hele opsætningen igen") from err
        if not isinstance(raw, dict) or raw.get(FORMAT_KEY) != FORMAT_VERSION:
            raise ValueError("Det er ikke en opsætning fra Sparetilstand")
        if not isinstance(raw.get("indstillinger"), dict) or not isinstance(raw.get("tilstand", {}), dict):
            raise ValueError("Opsætningen er ikke hel – kopiér den igen")
        return raw

    def _exists(self, e: str) -> bool:
        return self.eng.hass.states.get(e) is not None or er.async_get(self.eng.hass).async_get(e) is not None

    def _suggest(self, e: str) -> list[str]:
        dom, obj = e.split(".", 1)
        here = [s.entity_id for s in self.eng.hass.states.async_all(dom)]
        objs = {x.split(".", 1)[1]: x for x in here}
        return [objs[o] for o in difflib.get_close_matches(obj, list(objs), n=3, cutoff=0.6)]

    def _name(self, e: str) -> str:
        st = self.eng.hass.states.get(e)
        return str(st.name) if st is not None and st.name else e

    def _clean(self, raw: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        """Only known settings with the right types; numbers inside their limits. Returns opts, data, notes."""
        notes: list[str] = []
        opts_in = raw["indstillinger"]
        known = set(self.eng.options) | self._known_option_keys()
        opts: dict[str, Any] = {}
        for k, v in opts_in.items():
            if k in MESSAGE_KEYS or _is_secret(k):
                continue
            if k not in known:
                notes.append(f"Ukendt indstilling sprunget over: {k}")
                continue
            opts[k] = copy.deepcopy(v)
        data: dict[str, Any] = {}
        for k, v in (raw.get("tilstand") or {}).items():
            if k not in DATA_KEYS:
                continue
            want = DATA_TYPES.get(k)
            if want is not None and (not isinstance(v, want) or (want is int and isinstance(v, bool))):
                notes.append(f"Forkert værdi sprunget over: {k}")
                continue
            data[k] = copy.deepcopy(v)
        if "numbers" in data:
            nums = {}
            for k, v in data["numbers"].items():
                if k not in NUMBERS:
                    continue
                try:
                    f = float(v)
                except (TypeError, ValueError):
                    continue
                lo, hi = NUMBERS[k][1], NUMBERS[k][2]
                nums[k] = min(hi, max(lo, f))
            data["numbers"] = nums
        if "level_count" in data:
            data["level_count"] = min(len(LEVELS), max(1, int(data["level_count"])))
        if "level" in data and data["level"] not in [*LEVELS, LEVEL_AUTO]:
            data.pop("level")
        if "light" in data and data["light"] not in LIGHT_OPTIONS:
            data.pop("light")
        return opts, data, notes

    @staticmethod
    def _known_option_keys() -> set[str]:
        from . import const  # noqa: PLC0415

        out = {v for k, v in vars(const).items() if k.startswith("CONF_") and isinstance(v, str)}
        return out | {"light_name", "decor_name", "screen_name", "exhaust_name", "page", "page_path", "machines"}

    def check(self, raw: Any, mapping: dict[str, str] | None = None) -> dict[str, Any]:
        """What an import would do – changes nothing."""
        doc = self.parse(raw)
        opts, data, notes = self._clean(doc)
        mapping = {str(k): (str(v) if v else "") for k, v in (mapping or {}).items()}
        ents = sorted(entities_in(opts) | entities_in(data))
        missing = [e for e in ents if not self._exists(e)]
        reg = ar.async_get(self.eng.hass)
        areas = sorted(areas_in(opts, data))
        missing_areas = [a for a in areas if reg.async_get_area(a) is None]
        bad_map = [f"{k} → {v}" for k, v in mapping.items() if v and not (self._exists(v) or reg.async_get_area(v))]
        # Only on the never-touch list: harmless to keep as it is (safer than leaving it out), so not required.
        never_only = entities_in(opts.get(CONF_NEVER_TOUCH) or []) - entities_in(
            {k: v for k, v in opts.items() if k != CONF_NEVER_TOUCH}) - entities_in(data)
        open_ = [e for e in [*missing, *missing_areas] if e not in mapping and e not in never_only]
        phones = [str(x) for x in (doc.get("beskeder") or {}).get("telefoner") or []]
        return {
            "gyldig": True,
            "fra_version": doc.get("version") or "",
            "lavet": doc.get("lavet") or "",
            "enheder_i_alt": len(ents),
            "mangler": [{"entity_id": e, "navn": e, "forslag": self._suggest(e), "valgt": mapping.get(e),
                         "kun_roer_aldrig": e in never_only} for e in missing],
            "rum_mangler": [{"id": a, "forslag": [x.id for x in reg.async_list_areas()
                                                  if difflib.SequenceMatcher(None, a, x.id).ratio() >= 0.6][:3],
                             "valgt": mapping.get(a)} for a in missing_areas],
            "uafklarede": open_,
            "forkerte_valg": bad_map,
            "telefoner_i_filen": phones,
            "noter": notes,
            "kan_anvendes": not open_ and not bad_map and self._blocked() is None,
            "spaerret": self._blocked(),
        }

    def _blocked(self) -> str | None:
        d = self.eng.data
        if d.get("on") or any(not (v or {}).get("_dry") for v in (d.get("saved") or {}).values()):
            return "Slå Sparetilstand fra først, og vent til alt er sat tilbage"
        return None

    # ------------------------------------------------------------------ apply
    async def apply(self, raw: Any, mapping: dict[str, str] | None = None, phones: bool = False) -> dict[str, Any]:
        eng = self.eng
        report = self.check(raw, mapping)
        if report["spaerret"]:
            raise ValueError(report["spaerret"])
        if report["forkerte_valg"]:
            raise ValueError("Disse valg findes ikke her: " + ", ".join(report["forkerte_valg"]))
        if report["uafklarede"]:
            raise ValueError("Vælg en enhed eller 'Spring over' for: " + ", ".join(report["uafklarede"]))
        doc = self.parse(raw)
        opts, data, _notes = self._clean(doc)
        mapping = {str(k): (str(v) if v else "") for k, v in (mapping or {}).items()}
        ent_map = {k: v for k, v in mapping.items() if "." in k}
        area_map = {k: v for k, v in mapping.items() if "." not in k}
        opts = remap(opts, ent_map)
        data = remap(data, ent_map)
        for k in AREA_OPTION_KEYS:
            if k in opts:
                opts[k] = remap(opts[k], area_map, areas=True)
        if "profiles" in data:
            data["profiles"] = remap(data["profiles"], area_map, areas=True)
        if "cells" in data:
            data["cells"] = remap(data["cells"], area_map)
        new_opts = {**eng.entry.options, **opts}
        if not new_opts.get(CONF_PRICE_ENTITY) or not self._exists(str(new_opts[CONF_PRICE_ENTITY])):
            new_opts[CONF_PRICE_ENTITY] = eng.options.get(CONF_PRICE_ENTITY)
        # Never shorter: this house's never-touch list stays, the imported one is added.
        never = list(dict.fromkeys([*(eng.options.get(CONF_NEVER_TOUCH) or []), *(opts.get(CONF_NEVER_TOUCH) or [])]))
        new_opts[CONF_NEVER_TOUCH] = never
        # Phones: this house's, unless asked – and then only phones this Home Assistant has.
        took: list[str] = []
        if phones:
            for t in (doc.get("beskeder") or {}).get("telefoner") or []:
                svc = str(t).split(".", 1)[1] if str(t).startswith("notify.") else str(t)
                if eng.hass.services.has_service("notify", svc):
                    took.append(f"notify.{svc}")
        for k in MESSAGE_KEYS:
            if k in eng.entry.options:
                new_opts[k] = eng.entry.options[k]
            else:
                new_opts.pop(k, None)
        if took:
            new_opts[CONF_NOTIFY] = list(dict.fromkeys([*(new_opts.get(CONF_NOTIFY) or []), *took]))

        # Backup of the setup as it is now (undo: export it with fra_backup and import it again).
        await self.backup.async_save(self.export())
        from .engine import normalise_matrix  # noqa: PLC0415

        if "matrix" in data:
            data["matrix"] = normalise_matrix(data["matrix"], keep=eng.data.get("matrix"))
        if "numbers" in data:
            data["numbers"] = {**eng.data.get("numbers", {}), **data["numbers"]}
        for k, v in data.items():
            eng.data[k] = v
        eng._fix_levels()  # noqa: SLF001
        eng.log("Opsætning indlæst (kopi af den gamle gemt)")
        await eng.async_save_now()
        changed = new_opts != dict(eng.entry.options)
        if changed:
            eng.hass.config_entries.async_update_entry(eng.entry, options=new_opts)  # reloads with the new settings
        else:
            eng.notify_entities()
            eng.request_run("import")
        return {"anvendt": True, "genstartet": changed, "telefoner": took,
                "sprunget_over": sorted(k for k, v in mapping.items() if not v), "backup": True}
