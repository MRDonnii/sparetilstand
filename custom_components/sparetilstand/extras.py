"""Engine add-ons (0.1.0b3): savings per part from history, light profiles per room, day report, empty house,
machine start suggestions and pre-heating. Mixed into Engine; the math lives in estimate.py/lightprofiles.py."""

from __future__ import annotations

import json
import logging
import math
import re
import time
from datetime import datetime, timedelta
from itertools import pairwise
from statistics import median
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_ON
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import estimate as E
from . import lightprofiles as LP
from . import plan as P
from .const import (
    ACT_LEAVE,
    OFF_ACTS,
    ACT_PRESET,
    BASELINE_DAYS,
    CONF_AWAY_ENTITY,
    CONF_COP,
    CONF_COP_VALUE,
    CONF_DECOR_ENTITIES,
    CONF_DH_PRICE,
    CONF_DH_PRICE_VALUE,
    CONF_DIM_EXCLUDE,
    CONF_DIM_EXCLUDE_PATTERN,
    CONF_EXHAUST_SWITCH,
    CONF_HEAT_PUMPS,
    CONF_LIGHT_ENERGY,
    CONF_MACHINES,
    CONF_NOTIFY,
    CONF_NOTIFY_URL,
    CONF_PREHEAT_CLIMATES,
    CONF_PREHEAT_DEGREES,
    CONF_PREHEAT_HOURS,
    CONF_PREHEAT_MAX,
    CONF_SAME_WEEKDAY,
    CONF_SCREEN_ENTITIES,
    CONF_SOURCES,
    CONF_VENT_POWER,
    CONF_VENT_SAVE_MODE,
    CUSTOM_PREFIX,
    HP_CLIMATE,
    HP_POWER,
    HP_SUPPLY,
    LEVEL_AUTO,
    LEVEL_COUNT_DEFAULT,
    LIGHT_DIM,
    LIGHT_NORMAL,
    NOTIFY_COLOR,
    PART_CUSTOM,
    PART_DECOR,
    PART_EXHAUST,
    PART_HEAT,
    PART_LIGHT,
    PART_PLUGS,
    PART_SCREEN,
    PART_TO_KEY,
    PART_VENT,
    PROFILE_KELVIN,
    REPORT_ICON,
    VENT_LOWEST,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

ENERGY_UNITS = {"kWh": 1.0, "Wh": 0.001, "MWh": 1000.0}
POWER_UNITS = {"W": 1.0, "kW": 1000.0}
NOT_TOTAL = ("returned", "daily", "daglig", "monthly", "maned", "hourly", "i_dag", "today", "weekly", "yearly", "_dag", "this_month", "this_week", "this_year")
# A relay's own consumption (e.g. Powercalc "Device Energy" on a Shelly), not the load it switches.
SELF_USE = ("device_energy", "device_power", "self_consumption", "self_usage", "selfconsumption")
SELF_WORDS = {"self", "internal"}
CHANNEL_ENERGY = {"energy", "energi"}

GROUP_NAMES = {
    PART_LIGHT: "lyset", PART_DECOR: "pynten", PART_SCREEN: "skærmen", PART_HEAT: "varmepumperne",
    PART_VENT: "ventilationen", PART_EXHAUST: "udsugningen", PART_PLUGS: "standby-stikkene",
    PART_CUSTOM: "egne dele",
}
METHOD = "Skøn ud fra hvad hver enhed plejer at bruge i de samme timer (de sidste 14 dage)"


def default_est() -> dict[str, Any]:
    return {"acc": {}, "hist": {}, "learn": {}, "legacy_total": None, "report_due": False, "report_day": ""}


def _is_energy(st: Any) -> bool:
    return bool(
        st is not None
        and st.attributes.get("device_class") == "energy"
        and st.attributes.get("unit_of_measurement") in ENERGY_UNITS
        and st.attributes.get("state_class") in ("total", "total_increasing")
    )


def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")


def is_self_use(entity_id: str, entry: Any = None) -> bool:
    """True for a sensor that measures a device's own consumption (the relay itself), not the switched load."""
    texts = [entity_id]
    if entry is not None:
        texts += [entry.unique_id, entry.translation_key, entry.original_name, entry.name]
    for t in texts:
        n = _norm(t)
        if n and (any(x in n for x in SELF_USE) or SELF_WORDS & set(n.split("_"))):
            return True
    return False


def _channel(uid: Any) -> str:
    """The channel part of a unique id: "MAC-switch:0-power" -> "MAC-switch:0" (Shelly style)."""
    uid = str(uid or "")
    head, sep, tail = uid.rpartition("-")
    return head if sep and head and re.search(r"power|effekt|energy|energi", tail) else uid


def _is_power(st: Any) -> bool:
    return bool(
        st is not None
        and st.attributes.get("device_class") == "power"
        and st.attributes.get("unit_of_measurement") in POWER_UNITS
    )


class ExtrasMixin:
    """Needs: hass, options, data, slots, plan, parts, dry_run, number(), call(), log(), runs(), price_now(),
    matrix_row(), power_entity(), plug_candidates(), expensive_now(), _value()."""

    hass: HomeAssistant

    def _extras_init(self) -> None:
        self.baselines: dict[str, dict[str, float]] = {}
        self.base_info: dict[str, int] = {}
        self._base_key = ""
        self._base_t = 0.0
        self._base_busy = False
        self.forecast: dict[str, Any] = {}
        self.machine_info: dict[str, dict[str, float]] = {}
        self._mach_t = 0.0
        self._mach_busy = False
        self._sources: dict[str, dict[str, Any]] = {}
        self._sources_t = 0.0
        self._meter_use: dict[str, float] = {}
        self._use_wanted: set[str] = set()
        self._use_t = 0.0

    # ------------------------------------------------------------------ names
    def place_name(self, entity_id: str) -> str:
        """Short place name for a sensor: its area (lower case), else its name."""
        reg = er.async_get(self.hass)
        ent = reg.async_get(entity_id)
        area = ent.area_id if ent else None
        if not area and ent and ent.device_id:
            dev = dr.async_get(self.hass).async_get(ent.device_id)
            area = dev.area_id if dev else None
        if area:
            a = ar.async_get(self.hass).async_get_area(area)
            if a:
                return a.name.lower()
        st = self.hass.states.get(entity_id)
        return st.name if st else entity_id

    # ------------------------------------------------------------------ meters
    def find_meter(self, entity_id: str, depth: int = 0) -> list[tuple[str, str]]:
        """[(meter id, "energy"|"power")] for an entity: an energy total (kWh) is preferred, else a power sensor.
        Light groups (and Hue zones) are expanded to their members."""
        st = self.hass.states.get(entity_id)
        if entity_id.startswith("sensor."):
            own = self._self_use(entity_id)
            if _is_energy(st) and not own:
                return [(entity_id, "energy")]
            if _is_power(st) or (own and _is_energy(st)):
                obj = entity_id.split(".", 1)[1]
                for suf in ("_power", "_effekt", "_current_power"):
                    if obj.endswith(suf) and not own:
                        guess = self._energy_guess(obj[: -len(suf)])
                        if guess:
                            return [(guess, "energy")]
                dev = self._device_energy(entity_id)
                if dev:
                    return [(dev, "energy")]
                if own:  # the relay's own use is no measure of the load: a real power sensor on the device or none
                    p = self.power_entity(entity_id)
                    return [(p, "power")] if p and not self._self_use(p) else []
                return [(entity_id, "power")]
            return []
        members = st.attributes.get("entity_id") if st is not None else None
        if isinstance(members, (list, tuple)) and members and depth < 3:
            out: list[tuple[str, str]] = []
            for m in members:
                found = self.find_meter(m, depth + 1)
                if not found:
                    return []  # one lamp without a meter: the group sum would be wrong
                out += found
            return list(dict.fromkeys(out))
        guess = self._energy_guess(entity_id.split(".", 1)[1])
        if guess:
            return [(guess, "energy")]
        dev = self._device_energy(entity_id)
        if dev:
            return [(dev, "energy")]
        p = self.power_entity(entity_id)
        return [(p, "power")] if p else []

    def _self_use(self, entity_id: str) -> bool:
        return is_self_use(entity_id, er.async_get(self.hass).async_get(entity_id))

    def _energy_guess(self, obj: str) -> str | None:
        """sensor.<obj>_energy (or the Danish _energi) when it is a real energy total of the load."""
        for suf in ("_energy", "_energi"):
            guess = f"sensor.{obj}{suf}"
            if _is_energy(self.hass.states.get(guess)) and not self._self_use(guess):
                return guess
        return None

    def _device_energy(self, entity_id: str) -> str | None:
        """The energy total on the same device that measures the switched load.

        Skips period meters (daily/monthly…), returned energy and the device's own consumption
        (e.g. Powercalc "Device Energy" on a Shelly relay). Ranks the rest: same channel as entity_id
        (unique id prefix), then the channel's plain "Energy" sensor. Several equally good ones: the one that used
        the most in the last 14 days (recorder statistics, read with the baselines). No sensor that looks like the
        channel energy: the old rule (exactly one *_energy), else none."""
        reg = er.async_get(self.hass)
        ent = reg.async_get(entity_id)
        if not ent or not ent.device_id:
            return None
        chan = _channel(ent.unique_id)
        ranked: list[tuple[tuple[int, int], str]] = []
        for e in er.async_entries_for_device(reg, ent.device_id):
            if e.domain != "sensor" or e.disabled_by or any(x in e.entity_id for x in NOT_TOTAL):
                continue
            if any(x in _norm(e.translation_key) for x in NOT_TOTAL) or is_self_use(e.entity_id, e):
                continue
            if not _is_energy(self.hass.states.get(e.entity_id)):
                continue
            uid = str(e.unique_id or "")
            same = int(bool(chan) and uid != chan and uid.startswith(chan) and _channel(uid) == chan)
            plain = e.translation_key in (None, "energy") and (
                ("-" in uid and _norm(uid.rpartition("-")[2]) in CHANNEL_ENERGY)
                or _norm(e.original_name) in CHANNEL_ENERGY
            )
            ranked.append(((same, int(plain)), e.entity_id))
        if not ranked:
            return None
        if len(ranked) == 1:
            return ranked[0][1]
        best = max(r for r, _ in ranked)
        top = sorted(i for r, i in ranked if r == best)
        if best == (0, 0):  # nothing looks like the channel's energy: keep the old, careful rule
            named = [i for _, i in ranked if i.endswith("_energy")]
            return named[0] if len(named) == 1 else None
        if len(top) == 1:
            return top[0]
        self._use_wanted.update(top)
        known = [i for i in top if i in self._meter_use]
        if known:
            return max(known, key=lambda i: (self._meter_use[i], i.endswith(("_energy", "_energi")), -len(i)))
        return min(top, key=lambda i: (not i.endswith(("_energy", "_energi")), len(i), i))

    async def async_refresh_meter_use(self) -> bool:
        """kWh used in the last 14 days by candidate meters that tied (used to pick between them).
        Returns True when something new was read."""
        want = self._use_wanted - set(self._meter_use) if time.time() - self._use_t < 86400 else set(self._use_wanted)
        if not want or "recorder" not in self.hass.config.components:
            return False
        try:
            stats = await self._stats(want, timedelta(days=BASELINE_DAYS), "day", {"change"})
        except Exception:  # noqa: BLE001 - only a tie-break
            _LOGGER.debug("Sparetilstand: could not read meter use", exc_info=True)
            return False
        for i in want:
            self._meter_use[i] = sum(max(float(r.get("change") or 0), 0.0) for r in stats.get(i, []))
        self._use_t = time.time()
        return True

    def _row_targets(self) -> list[tuple[str, str, list[str], bool]]:
        """(row id, part key, entities to find meters for, heat pump?) – same ids as parts_list()."""
        o = self.options
        out: list[tuple[str, str, list[str], bool]] = []
        if o.get(CONF_LIGHT_ENERGY):
            out.append(("lys", PART_LIGHT, [o[CONF_LIGHT_ENERGY]], False))
        else:
            out.append(("lys", PART_LIGHT, [], False))
        if self.parts[PART_DECOR].configured():
            out.append(("pynt", PART_DECOR, list(o.get(CONF_DECOR_ENTITIES, [])), False))
        if self.parts[PART_SCREEN].configured():
            out.append(("skaerm", PART_SCREEN, list(o.get(CONF_SCREEN_ENTITIES, [])), False))
        for i, u in enumerate(o.get(CONF_HEAT_PUMPS, [])):
            out.append((f"varme{i}", PART_HEAT, [u.get(HP_POWER) or u.get(HP_SUPPLY) or u[HP_CLIMATE]], True))
        if self.parts[PART_VENT].configured():
            out.append(("ventilation", PART_VENT, [o[CONF_VENT_POWER]] if o.get(CONF_VENT_POWER) else [], False))
        if self.parts[PART_EXHAUST].configured():
            out.append(("udsugning", PART_EXHAUST, [o[CONF_EXHAUST_SWITCH]] if o.get(CONF_EXHAUST_SWITCH) else [], False))
        for e in self.plug_candidates():
            out.append((e, PART_PLUGS, [e], False))
        for key, part in self.parts.items():
            if key.startswith(CUSTOM_PREFIX):
                out.append((key, PART_CUSTOM, [part.entity], part.domain == "climate"))
        return out

    def row_sources(self, fresh: bool = False) -> dict[str, dict[str, Any]]:
        if not fresh and self._sources and time.time() - self._sources_t < 300:
            return self._sources
        over = self.options.get(CONF_SOURCES) or {}
        out: dict[str, dict[str, Any]] = {}
        for row, part, ents, heat in self._row_targets():
            meters: list[tuple[str, str]] = []
            how = "auto"
            if over.get(row):
                st = self.hass.states.get(over[row])
                meters = [(over[row], "power" if _is_power(st) else "energy")]
                how = "valgt"
            else:
                for e in ents:
                    found = self.find_meter(e)
                    if not found:
                        meters = []
                        break
                    meters += found
                # One kind per row: power for all when any member only has power.
                if any(k == "power" for _, k in meters):
                    alt = []
                    for m, k in meters:
                        if k == "power":
                            alt.append((m, k))
                        else:
                            p = self.power_entity(m) or None
                            if not p:
                                alt = []
                                break
                            alt.append((p, "power"))
                    meters = alt
            meters = list(dict.fromkeys(meters))
            out[row] = {
                "part": part, "heat": heat, "ids": [m for m, _ in meters],
                "kind": "power" if meters and meters[0][1] == "power" else "energy", "how": how,
            }
        self._sources = out
        self._sources_t = time.time()
        return out

    def meter_reading(self, src: dict[str, Any]) -> float | None:
        """kWh total (energy) or W now (power), summed over the row's meters. None if one is missing."""
        tot = 0.0
        for m in src["ids"]:
            st = self.hass.states.get(m)
            try:
                v = float(st.state)
            except (TypeError, ValueError, AttributeError):
                return None
            unit = st.attributes.get("unit_of_measurement")
            tot += v * (ENERGY_UNITS.get(unit, 1.0) if src["kind"] == "energy" else POWER_UNITS.get(unit, 1.0))
        return tot if src["ids"] else None

    # ------------------------------------------------------------------ baseline from the recorder
    def est(self) -> dict[str, Any]:
        e = self.data.setdefault("est", default_est())
        for k, v in default_est().items():
            e.setdefault(k, v)
        return e

    def _exclusions(self, row: str) -> list[list[float]]:
        est = self.est()
        out = list(est["hist"].get(row, []))
        s = (est["acc"].get(row) or {}).get("s")
        if s:
            out.append([float(s.get("start", s["ts"])), time.time()])
        return out

    async def async_refresh_baselines(self, force: bool = False) -> None:
        if self._base_busy:
            return
        srcs = self.row_sources(fresh=True)
        if self._use_wanted:
            self._base_busy = True
            try:
                if await self.async_refresh_meter_use():
                    srcs = self.row_sources(fresh=True)  # a tie between meters may now be settled by their use
            finally:
                self._base_busy = False
        key = json.dumps({r: v["ids"] for r, v in srcs.items()}, sort_keys=True)
        if not force and key == self._base_key and time.time() - self._base_t < 3600:
            return
        ids = {i for v in srcs.values() for i in v["ids"]}
        self._base_key, self._base_t = key, time.time()
        if not ids or "recorder" not in self.hass.config.components:
            return
        self._base_busy = True
        try:
            stats = await self._stats(ids, timedelta(days=BASELINE_DAYS), "hour", {"change", "mean"})
            tz = dt_util.get_default_time_zone()
            same = bool(self.options.get(CONF_SAME_WEEKDAY))
            base: dict[str, dict[str, float]] = {}
            info: dict[str, int] = {}
            for row, v in srcs.items():
                if not v["ids"]:
                    continue
                rows = E.hourly_rows({i: stats.get(i, []) for i in v["ids"]}, dict.fromkeys(v["ids"], v["kind"]),
                                     self._exclusions(row))
                base[row] = E.profile(rows, tz, same)
                info[row] = len({datetime.fromtimestamp(t, tz).date() for t in rows})
            self.baselines, self.base_info = base, info
            self.compute_forecast()
            self.notify_entities()
        except Exception:  # noqa: BLE001 - savings are a nice-to-have; never break the engine
            _LOGGER.exception("Sparetilstand: could not read history for the savings estimate")
        finally:
            self._base_busy = False

    async def _stats(self, ids: set[str], back: timedelta, period: str, types: set[str]) -> dict[str, list[dict]]:
        from homeassistant.components.recorder import get_instance  # noqa: PLC0415
        from homeassistant.components.recorder.statistics import statistics_during_period  # noqa: PLC0415

        end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        if period == "5minute":
            end = dt_util.utcnow()
        start = end - back
        return await get_instance(self.hass).async_add_executor_job(
            statistics_during_period, self.hass, start, end, ids, period, {"energy": "kWh", "power": "W"}, types
        )

    # ------------------------------------------------------------------ expected ("forventet")
    def heat_costs(self) -> tuple[float, float]:
        return self._value(CONF_COP, CONF_COP_VALUE, 3.0), self._value(CONF_DH_PRICE, CONF_DH_PRICE_VALUE, 0.6)

    def default_factor(self, row: str, part: str, light: str) -> float:
        learned = self.est()["learn"].get(f"{row}:{light}" if part == PART_LIGHT else row)
        if learned is not None:
            return float(learned)
        if part == PART_LIGHT:
            return 0.5 * (1 - self.number("svagt_procent") / 100) if light == LIGHT_DIM else 0.5
        if part == PART_VENT:
            return 0.5 if self.options.get(CONF_VENT_SAVE_MODE) == VENT_LOWEST else 0.25
        if part in (PART_SCREEN, PART_EXHAUST):
            return 0.8
        if part == PART_CUSTOM:
            cp = self.parts.get(row)
            return 1.0 if cp is not None and str(cp.cfg.get("value")) == "off" else 0.3
        return 1.0

    def _level_at(self, p: dict[str, Any], ts: float) -> str:
        for n in p.get("niveauer") or []:
            if P.ts(n["start"]) <= ts < P.ts(n["slut"]):
                return n["niveau"]
        return self.data.get("active_level") or self.data["level"]

    def _light_for(self, level: str) -> str:
        # 0.1.0b9: the light choice no longer changes with the auto level (one choice for the whole period).
        return self.data["light"]

    def _factor_at(self, row: str, part: str, p: dict[str, Any], ts: float) -> float:
        level = self._level_at(p, ts)
        if part == PART_LIGHT:
            light = self._light_for(level)
            return 0.0 if light == LIGHT_NORMAL else self.default_factor(row, part, light)
        if self.cells() and part in (PART_CUSTOM, PART_HEAT, PART_PLUGS, PART_DECOR, PART_VENT):
            # 0.1.0b10: own cells in the per-part level table.
            if not self._cell_saves(row, part, level):
                return 0.0
        elif part == PART_CUSTOM:
            cp = self.parts.get(row)
            auto_all = cp is not None and self.data["level"] == LEVEL_AUTO and bool(cp.cfg.get("auto_all"))
            if cp is None or (level not in cp.levels() and not auto_all):
                return 0.0
        elif not self.matrix_row(level).get(PART_TO_KEY[part]):
            return 0.0
        if part == PART_VENT and not any(P.ts(d["start"]) <= ts < P.ts(d["slut"]) for d in self.plan["dyre"]):
            return 0.0
        return self.default_factor(row, part, "")

    def _cell_saves(self, row: str, part: str, level: str) -> bool:
        """Does this estimate row save at this level, by the per-part level table?"""
        if part == PART_CUSTOM:
            return row in self.parts and self.cell(row, level) != ACT_LEAVE
        if part == PART_VENT:
            return self.cell("ventilation", level) != ACT_LEAVE
        if part == PART_PLUGS:
            return self.cell(f"stik:{row}", level) in OFF_ACTS
        if part == PART_HEAT:
            units = self.options.get(CONF_HEAT_PUMPS) or []
            i = int(row[5:]) if row.startswith("varme") and row[5:].isdigit() else -1
            if 0 <= i < len(units):
                return self.cell(f"varme:{units[i][HP_CLIMATE]}", level) in OFF_ACTS
            return bool(self.matrix_row(level).get("v"))
        return any(self.cell(r["id"], level) in OFF_ACTS for r in self.cell_rows() if r["gruppe"] == "pynt")

    def planned_periods(self) -> list[dict[str, Any]]:
        """The next day with a planned period (running now or later): all its periods."""
        now = time.time()
        pp = [p for p in self.plan["perioder"] if (p.get("kor") or self.runs(p)) and P.ts(p["slut"]) > now]
        if not pp:
            return []
        return [p for p in pp if p["dag"] == pp[0]["dag"]]

    def compute_forecast(self) -> None:
        pp = self.planned_periods()
        if not pp:
            self.forecast = {}
            return
        tz = dt_util.get_default_time_zone()
        cop, dh = self.heat_costs()
        rows: dict[str, tuple[float, float] | None] = {}
        tk = tkr = 0.0
        for row, src in self.row_sources().items():
            prof = self.baselines.get(row)
            got: tuple[float, float] | None = None
            for p in pp:
                r = E.expected(
                    prof, self.slots, P.ts(p["start"]), P.ts(p["slut"]), tz,
                    lambda t, row=row, src=src, p=p: self._factor_at(row, src["part"], p, t),
                    lambda price, src=src: E.effective_price(price, src["heat"], cop, dh),
                )
                if r is not None:
                    got = (got[0] + r[0], got[1] + r[1]) if got else r
            rows[row] = got
            if got:
                tk += got[0]
                tkr += got[1]
        self.forecast = {
            "dag": pp[0]["dag"],
            "periode": " og ".join(f"{P.hhmm(p['start'])}–{P.hhmm(p['slut'])}" for p in pp),
            "rows": rows, "kwh": round(tk, 3), "kr": round(tkr, 2),
        }

    # ------------------------------------------------------------------ measured ("sparet")
    def active_rows(self, plist: list[dict[str, Any]] | None = None) -> set[str]:
        if self.dry_run:
            return set()
        return {r["id"] for r in (plist if plist is not None else self.parts_list(estimates=False)) if r.get("tone") == "ok"}

    def count_savings(self) -> None:
        d = self.data
        est = self.est()
        now = time.time()
        tz = dt_util.get_default_time_zone()
        day = dt_util.now().date().isoformat()
        srcs = self.row_sources()
        active = self.active_rows()
        price = self.price_now()
        cop, dh = self.heat_costs()
        changed = False
        for row, src in srcs.items():
            acc = est["acc"].setdefault(row, E.new_acc())
            if not src["ids"] and not acc.get("s"):
                continue
            base = E.kwh_per_hour(self.baselines.get(row), now, tz)
            closed = E.tick(
                acc, now, day, row in active, base, self.meter_reading(src) if src["ids"] else None,
                src["kind"] == "energy", E.effective_price(price, src["heat"], cop, dh),
            )
            if acc.get("s") or closed:
                changed = True
            if closed:
                hist = est["hist"].setdefault(row, [])
                hist.append([round(float(closed.get("start", closed["ts"]))), round(now)])
                est["hist"][row] = [h for h in hist if h[1] > now - (BASELINE_DAYS + 1) * 86400][-200:]
                lk = f"{row}:{d['light']}" if src["part"] == PART_LIGHT else row
                est["learn"][lk] = E.learn(est["learn"].get(lk), closed)
        # Totals: the sum of the parts (replaces the old "W x price" count from 0.1.0b2).
        if est["legacy_total"] is None:
            est["legacy_total"] = float(d.get("saved_total") or 0)
        kr_today = sum(E.today(a, day)[1] for a in est["acc"].values())
        kr_total = float(est["legacy_total"]) + sum(E.total(a)[1] for a in est["acc"].values())
        d["saved_today"] = round(kr_today, 3)
        d["saved_today_date"] = day
        d["saved_total"] = round(max(kr_total, float(d.get("saved_total") or 0)), 3)
        if changed:
            self.save()
        self._maybe_report(day)

    def row_numbers(self, row: str) -> dict[str, Any]:
        day = dt_util.now().date().isoformat()
        acc = self.est()["acc"].get(row)
        tk, tkr = E.today(acc, day)
        ak, akr = E.total(acc)
        f = (self.forecast.get("rows") or {}).get(row)
        src = self.row_sources().get(row) or {}
        return {
            "forventet_kwh": round(f[0], 3) if f else None, "forventet_kr": round(f[1], 2) if f else None,
            "sparet_kwh": round(tk, 3), "sparet_kr": round(tkr, 2),
            "sparet_i_alt_kwh": round(ak, 3), "sparet_i_alt_kr": round(akr, 2),
            "aktiv": bool(acc and acc.get("s")),
            "kilde": ", ".join(src.get("ids") or []) or None,
            "metode": self.method_text(row, src),
        }

    def no_power(self, row: str) -> bool:
        """A custom part marked "uses no power itself" (e.g. an Adaptive Lighting switch): it needs no meter."""
        cp = self.parts.get(row) if row.startswith("custom_") else None
        return cp is not None and bool(getattr(cp, "cfg", {}).get("no_power"))

    def method_text(self, row: str, src: dict[str, Any]) -> str:
        if self.no_power(row) and not src.get("ids"):
            return "Bruger ingen strøm selv – tælles ikke med"
        if not src.get("ids"):
            if row == "lys":
                return "Ingen måler for lyset valgt (Indstillinger → Besparelse)"
            return "Ingen måler fundet – vælg en under Indstillinger → Besparelse"
        days = self.base_info.get(row, 0)
        if not self.baselines.get(row):
            return "Ingen historik endnu – kommer, når måleren har samlet et par dage"
        what = "lys i alt" if row == "lys" else ("målt effekt" if src["kind"] == "power" else "målt forbrug")
        extra = " – varmen fra den anden varmekilde er trukket fra" if src.get("heat") else ""
        skon = " (skøn)" if row == "lys" else ""
        return f"Ud fra {what}, samme timer de sidste {days} dage{extra}{skon}"

    def group_totals(self, today_only: bool = True) -> dict[str, tuple[float, float]]:
        day = dt_util.now().date().isoformat()
        out: dict[str, list[float]] = {}
        for row, src in self.row_sources().items():
            acc = self.est()["acc"].get(row)
            k, kr = E.today(acc, day) if today_only else E.total(acc)
            g = out.setdefault(src["part"], [0.0, 0.0])
            g[0] += k
            g[1] += kr
        return {k: (round(v[0], 3), round(v[1], 2)) for k, v in out.items()}

    def summary(self) -> dict[str, Any]:
        day = dt_util.now().date().isoformat()
        tk = sum(E.today(a, day)[0] for a in self.est()["acc"].values())
        f = self.forecast
        on = bool(self.data["on"]) and not self.dry_run
        return {
            "fase": "sparet" if on or float(self.data.get("saved_today") or 0) > 0 else "forventet",
            "dag": f.get("dag"), "periode": f.get("periode"),
            "forventet_kwh": f.get("kwh"), "forventet_kr": f.get("kr"),
            "sparet_kwh": round(tk, 3), "sparet_kr": round(float(self.data.get("saved_today") or 0), 2),
            "sparet_i_alt_kr": round(float(self.data.get("saved_total") or 0), 2),
            "metode": METHOD,
        }

    # ------------------------------------------------------------------ day report
    def _maybe_report(self, day: str) -> None:
        est = self.est()
        if not est.get("report_due") or self.data["on"]:
            return
        if any((a.get("s") for a in est["acc"].values())):
            return
        now = time.time()
        today = dt_util.now().date()
        tz = dt_util.get_default_time_zone()
        later = [p for p in self.plan["perioder"] if self.runs(p) and P.ts(p["start"]) > now
                 and datetime.fromisoformat(p["start"]).astimezone(tz).date() == today]
        if later:
            return
        est["report_due"] = False
        kr = float(self.data.get("saved_today") or 0)
        if not self.data.get("report", True) or est.get("report_day") == day or kr < 0.5:
            return
        self.save()
        self.task(self.send_report(day), "sparetilstand_report")

    def report_text(self) -> str:
        groups = self.group_totals()
        kr = float(self.data.get("saved_today") or 0)
        kwh = sum(v[0] for v in groups.values())
        text = f"Sparetilstand sparede ca. {P.kr(kr)} kr i dag ({P.kr(kwh).replace(',00', '')} kWh)"
        best = max(groups.items(), key=lambda x: x[1][1], default=None)
        if best and best[1][1] >= 0.5:
            text += f" – mest på {GROUP_NAMES.get(best[0], best[0])} ({P.kr(best[1][1])} kr)"
        return text + "."

    async def send_report(self, day: str | None = None) -> None:
        """0.1.0b13: report_day is only set when the report was really sent (not in dry run, not on failure)."""
        targets = self.options.get(CONF_NOTIFY) or []
        msg = self.report_text()
        data = {"tag": "sparetilstand_rapport", "group": "sparetilstand", "notification_icon": REPORT_ICON,
                "notification_icon_color": "white", "color": NOTIFY_COLOR}
        if self.options.get(CONF_NOTIFY_URL):
            data["url"] = data["clickAction"] = self.options[CONF_NOTIFY_URL]
        sent = False
        for target in targets:
            svc = target.split(".", 1)[1] if target.startswith("notify.") else target
            sent |= await self.call("notify", svc, {"title": "Sparetilstand i dag", "message": msg, "data": data})
        if sent and day and not self.simulating:
            self.est()["report_day"] = day
            self.save()
        self.log(("(prøvekørsel) " if self.simulating else "") + f"Dagsrapport: {msg}")

    def forecast_text(self) -> str:
        kr = self.forecast.get("kr") or 0
        if kr < 0.5:
            return ""
        return f" Forventet besparelse ca. {P.kr(kr).replace(',00', '')} kr."

    # ------------------------------------------------------------------ problems (shown in the card)
    def extra_entities(self) -> list[str]:
        o = self.options
        out = [o.get(CONF_LIGHT_ENERGY), o.get(CONF_AWAY_ENTITY), *(o.get(CONF_SOURCES) or {}).values()]
        out += list(o.get(CONF_MACHINES) or []) + list(o.get(CONF_PREHEAT_CLIMATES) or [])
        for p in self.profiles().values():
            out += p["lys"] + ([p["lux"]] if p.get("lux") else [])
        return [e for e in out if e]

    def problems(self) -> list[str]:
        out = []
        missing = [e for e in self.configured_entities() if self.hass.states.get(e) is None]
        if missing:
            out.append("Findes ikke: " + ", ".join(missing[:5]) + (f" og {len(missing) - 5} mere" if len(missing) > 5 else ""))
        if not self.slots:
            out.append("Ingen elpriser fundet – tjek prissensoren")
        no_meter = [r for r, v in self.row_sources().items() if not v["ids"] and r != "lys" and not self.no_power(r)]
        if no_meter:
            out.append(f"{len(no_meter)} del(e) uden måler – ingen besparelse vises for dem")
        if self.data.get("level") == LEVEL_AUTO:
            # 0.1.0b10: every pair of levels in use (level 1's limit is the plan's start limit).
            names = self.level_names()
            lv = self.levels()
            for a, b in pairwise(lv):
                x, y = self.level_limit(a), self.level_limit(b)
                if x > y:
                    tail = (f"{names[b]} bruges så fra starten af perioden" if a == lv[0]
                            else f"{names[b]} bruges så allerede fra {P.kr(y)} kr")
                    out.append(f"Grænserne for automatisk skal stige: {names[a]} fra {P.kr(x)} kr er over "
                               f"{names[b]} fra {P.kr(y)} kr – {tail}")
        if self.dry_run:
            out.append("Prøvekørsel er slået til – intet bliver slukket")
        return out

    # ------------------------------------------------------------------ empty house
    def is_away(self) -> bool:
        ent = self.options.get(CONF_AWAY_ENTITY)
        if ent:
            return self.hass.states.get(ent) is not None and self.hass.states.get(ent).state == STATE_ON
        st = self.hass.states.get("zone.home")
        try:
            return st is not None and float(st.state) == 0
        except (TypeError, ValueError):
            return False

    def away_full(self) -> bool:
        return bool(self.data.get("away_full")) and bool(self.data["on"]) and self.is_away()

    # ------------------------------------------------------------------ machines
    async def async_refresh_machines(self) -> None:
        ids = list(self.options.get(CONF_MACHINES) or [])
        if self._mach_busy or not ids or time.time() - self._mach_t < 6 * 3600:
            return
        if "recorder" not in self.hass.config.components:
            return
        self._mach_busy = True
        self._mach_t = time.time()
        try:
            stats = await self._stats(set(ids), timedelta(days=10), "5minute", {"mean"})
            tz = dt_util.get_default_time_zone()
            info: dict[str, dict[str, float]] = {}
            for i in ids:
                rows = []
                for r in stats.get(i, []):
                    s = r.get("start")
                    s = s.timestamp() if isinstance(s, datetime) else float(s)
                    rows.append((s, r.get("mean")))
                runs = E.runs_from_5min(rows)
                if len(runs) >= 2:
                    starts = [datetime.fromtimestamp(r[0], tz) for r in runs]
                    info[i] = {
                        "dur": median(r[1] - r[0] for r in runs), "kwh": median(r[2] for r in runs),
                        "usual": median(s.hour + s.minute / 60 for s in starts), "n": len(runs),
                    }
            self.machine_info = info
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Sparetilstand: could not read machine history")
        finally:
            self._mach_busy = False

    def machine_suggestions(self) -> list[dict[str, Any]]:
        if not self.data.get("machines_on") or not self.machine_info or not self.planned_periods():
            return []
        key = (int(time.time() // 300), len(self.slots), id(self.machine_info))
        cached = getattr(self, "_tips", None)
        if cached and cached[0] == key:
            return cached[1]
        tips = self._machine_suggestions()
        self._tips = (key, tips)
        return tips

    def _machine_suggestions(self) -> list[dict[str, Any]]:
        now = time.time()
        latest = max((s.e for s in self.slots), default=0)
        tz = dt_util.get_default_time_zone()
        out = []
        for ent, m in self.machine_info.items():
            dur = float(m["dur"])
            best = E.best_start(self.slots, now, latest, dur)
            if not best:
                continue
            usual_txt = ""
            base = None
            usual = float(m.get("usual", 0)) % 24
            u = dt_util.now().replace(hour=int(usual), minute=int(round((usual % 1) * 4)) * 15 % 60,
                                      second=0, microsecond=0)
            for add in (0, 1):
                t = (u + timedelta(days=add)).timestamp()
                if t >= now:
                    base = E.average_price(self.slots, t, t + dur)
                    if base is not None:
                        usual_txt = f" end kl. {datetime.fromtimestamp(t, tz).strftime('%H.%M')}"
                        break
            if base is None:
                base = E.average_price(self.slots, now, latest)
            if base is None:
                continue
            save = float(m["kwh"]) * (base - best[1])
            if save < 1:
                continue
            st = self.hass.states.get(ent)
            name = _machine_name(ent, st.name if st else ent)
            when = "nu" if best[0] <= now + 900 else f"kl. {datetime.fromtimestamp(best[0], tz).strftime('%H.%M')}"
            out.append({
                "id": ent, "navn": name, "ikon": _machine_icon(ent),
                "start": datetime.fromtimestamp(best[0], tz).isoformat(),
                "besparelse_kr": round(save, 2),
                "tekst": f"Start {'nu' if when == 'nu' else 'efter ' + when} – ca. {P.kr(save).replace(',00', '')} kr billigere{usual_txt}",
            })
        return sorted(out, key=lambda x: -x["besparelse_kr"])

    # ------------------------------------------------------------------ light profiles
    def profiles(self) -> dict[str, dict[str, Any]]:
        return LP.normalise(self.data.get("profiles"))

    def profile_rooms(self, ignore_dry: bool = False) -> list[str]:
        d = self.data
        if not d.get("on") or not d.get("profiles_on") or (self.dry_run and not ignore_dry):
            return []
        # 0.1.0b9: in "Automatisk efter pris" the rooms do not depend on the auto level (no change when it moves).
        rooms = LP.active_rooms(self.profiles(), d["light"], d.get("active_level"), any_level=d["level"] == LEVEL_AUTO)
        ra = self.room_actions(d.get("active_level"))
        if ra:
            # 0.1.0b10: a room's own cell in the level table decides for that room.
            prof = self.profiles()
            rooms = sorted((set(rooms) - set(ra)) | {a for a, act in ra.items()
                                                      if act == ACT_PRESET and (prof.get(a) or {}).get("lys")})
        return rooms

    def _expand(self, ids: list[str]) -> set[str]:
        out: set[str] = set()
        todo = list(ids)
        while todo:
            e = todo.pop()
            if e in out:
                continue
            out.add(e)
            st = self.hass.states.get(e)
            mem = st.attributes.get("entity_id") if st is not None else None
            if isinstance(mem, (list, tuple)):
                todo += [m for m in mem if isinstance(m, str)]
        return out

    def al_switches(self, lights: list[str]) -> dict[str, list[str]]:
        """Adaptive Lighting main switch -> those of `lights` (incl. group members) it controls."""
        want = self._expand(lights)
        reg = er.async_get(self.hass)
        out: dict[str, list[str]] = {}
        for entry in self.hass.config_entries.async_entries("adaptive_lighting"):
            conf = set(entry.options.get("lights") or entry.data.get("lights") or [])
            hit = sorted(conf & want)
            if not hit:
                continue
            for e in er.async_entries_for_config_entry(reg, entry.entry_id):
                if e.domain == "switch" and not any(x in e.entity_id for x in ("adapt_brightness", "adapt_color", "sleep_mode")):
                    out[e.entity_id] = hit
        return out

    async def _al_manual(self, lights: list[str], manual: bool) -> None:
        for sw, ls in self.al_switches(lights).items():
            await self.call("adaptive_lighting", "set_manual_control", {"entity_id": sw, "lights": ls, "manual_control": manual})
        held = set(self.data.get("al_manual") or [])
        self.data["al_manual"] = sorted(held | set(lights)) if manual else sorted(held - set(lights))

    async def turn_on_room(self, area: str, test: bool = False) -> dict[str, Any]:
        """sparetilstand.taend_rum: what the room's own automation calls instead of its normal "on" while a light
        profile is in use. test=True only reports (and logs) what would happen."""
        p = self.profiles().get(area)
        rooms = self.profile_rooms(ignore_dry=test)
        if not p:
            return {"rum": area, "handled": False, "grund": "ingen lysprofil for rummet"}
        if area not in rooms and not test:
            return {"rum": area, "handled": False, "grund": "lysprofilen bruges ikke lige nu"}
        lights = [e for e in p["lys"] if self.hass.states.get(e) is not None]
        lux = None
        if p.get("lux"):
            st = self.hass.states.get(p["lux"])
            try:
                lux = float(st.state)
            except (TypeError, ValueError, AttributeError):
                lux = None
        sun = self.hass.states.get("sun.sun")
        dark = LP.is_dark(p, sun.state if sun else None, lux)
        pct = int(p["pct"])
        res = {"rum": area, "handled": True, "lys": lights if dark else [], "procent": pct,
               "grund": "" if dark else "lyst nok – tænder ikke", "test": test}
        if test:
            self.log(f"(test) taend_rum {area}: {json.dumps(res, ensure_ascii=False)}")
            return res
        scene = self._room_scene(area, p)
        if scene and dark:
            # 0.1.0b9: the room's preset is a Home Assistant scene: one call, no fade, only when one of its lamps is
            # off (a flapping presence sensor must not re-send it).
            st = self.hass.states.get(scene)
            members = [e for e in (st.attributes.get("entity_id") or []) if str(e).startswith("light.")] if st else []
            off = [e for e in members if (x := self.hass.states.get(e)) is not None and x.state != STATE_ON]
            if off:
                await self._al_manual(members, True)
                await self.call("scene", "turn_on", {"entity_id": scene, "transition": 0})
            res.update({"scene": scene, "lys": members, "sendt": off})
            return res
        # Only lamps that are off or clearly brighter: a flapping presence sensor must not re-send commands
        # (some LED strips flicker when they get the same command again).
        saved = p.get("lamper") or {}
        todo = []
        for e in lights if dark else []:
            st = self.hass.states.get(e)
            b = st.attributes.get("brightness") if st else None
            want = int(saved[e]["pct"]) if e in saved else pct
            if st is None or st.state != STATE_ON or not isinstance(b, (int, float)) or abs(b - want * 2.55) > 8:
                todo.append(e)
        if todo:
            # Adaptive Lighting forgets "manual control" when a lamp turns off, so it is set again every time;
            # otherwise its turn_on intercept rewrites the call to its own (full) brightness.
            await self._al_manual(todo, True)
            # Straight to the preset in as few calls as possible: warm white where the lamp can, no fade.
            warm = {e for e in todo if "color_temp" in self._modes(e)}
            for data in LP.call_groups(p, todo, warm, PROFILE_KELVIN):
                await self.call("light", "turn_on", data)
        res["sendt"] = todo
        return res

    async def save_room_preset(self, area: str) -> dict[str, Any]:
        """sparetilstand.gem_rum_preset: the lamps that are on in the room now (single lamps, not groups), with their
        brightness and colour temperature, become the room's light profile."""
        exclude = set(self.options.get(CONF_DIM_EXCLUDE, []))
        pat = self.options.get(CONF_DIM_EXCLUDE_PATTERN) or ""
        try:
            rx = re.compile(pat) if pat else None
        except re.error:
            rx = None
        lamps: dict[str, dict[str, int | None]] = {}
        for e, a in sorted(self.lights_in_areas({area}).items()):
            st = self.hass.states.get(e)
            if st is None or st.state != STATE_ON or e in exclude or (rx and rx.search(e)):
                continue
            if isinstance(st.attributes.get("entity_id"), (list, tuple, set)):
                continue  # groups/zones: their lamps are saved one by one
            b = st.attributes.get("brightness")
            if not isinstance(b, (int, float)) or b <= 0:
                continue
            k = st.attributes.get("color_temp_kelvin") if st.attributes.get("color_mode") == "color_temp" else None
            lamps[e] = {"pct": max(1, math.ceil(b / 2.55)), "k": int(k) if isinstance(k, (int, float)) else None}
        if not lamps:
            return {"rum": area, "gemt": False, "grund": "ingen lamper tændt i rummet"}
        values = {"lys": list(lamps), "pct": max(v["pct"] for v in lamps.values()), "lamper": lamps}
        # 0.1.0b9: the preset is also saved as a normal Home Assistant scene (scenes.yaml), so it survives restarts
        # and can be edited in HA's scene editor.
        try:
            scene = await self._save_scene(area, self.profiles().get(area) or {}, list(lamps))
        except Exception:  # the profile is still saved
            _LOGGER.exception("Sparetilstand: could not save the scene for %s", area)
            scene = None
        if scene:
            values["scene"] = scene
        await self.set_profile(area, values)
        self.log(f"Lysprofil gemt fra rummet: {area} {json.dumps(lamps, ensure_ascii=False)}")
        return {"rum": area, "gemt": True, "lamper": lamps, "scene": scene}

    def _room_scene(self, area: str, p: dict[str, Any]) -> str | None:
        """The room's preset scene: the profile's own, else scene.sparetilstand_<area> when it exists."""
        for sc in (p.get("scene"), f"scene.sparetilstand_{area}"):
            if sc and self.hass.states.get(sc) is not None:
                return sc
        return None

    async def _save_scene(self, area: str, p: dict[str, Any], lamps: list[str]) -> str | None:
        """Write the lamps' current states into the room's scene in scenes.yaml (as HA's scene editor does) and
        reload scenes. A missing scene is created ("Sparetilstand – <room>")."""
        states: dict[str, dict[str, Any]] = {}
        for e in lamps:
            st = self.hass.states.get(e)
            if st is None:
                continue
            a = st.attributes
            v: dict[str, Any] = {"state": "on", "brightness": max(1, int(a.get("brightness") or 1))}
            if a.get("color_mode") == "color_temp" and a.get("color_temp_kelvin"):
                v["color_temp_kelvin"] = int(a["color_temp_kelvin"])
            elif a.get("color_mode") in ("xy", "hs") and a.get("xy_color"):
                v["xy_color"] = [round(float(x), 4) for x in a["xy_color"]]
            states[e] = v
        if not states:
            return None
        sc = self._room_scene(area, p)
        scene_id = None
        if sc:
            scene_id = (self.hass.states.get(sc).attributes or {}).get("id")
            if not scene_id:
                return None  # a scene not made in the editor (YAML/integration): leave it alone
        area_entry = ar.async_get(self.hass).async_get_area(area)
        name = f"Sparetilstand – {area_entry.name if area_entry else area}"
        scene_id = scene_id or f"sparetilstand_{area}"
        path = self.hass.config.path("scenes.yaml")

        def _write() -> None:
            from homeassistant.util.file import write_utf8_file_atomic
            from homeassistant.util.yaml import dump, load_yaml

            try:
                data = load_yaml(path) or []
            except FileNotFoundError:
                data = []
            if not isinstance(data, list):
                raise TypeError("scenes.yaml is not a list")
            for item in data:
                if isinstance(item, dict) and str(item.get("id")) == str(scene_id):
                    item["entities"] = states
                    break
            else:
                data.append({"id": scene_id, "name": name, "icon": "mdi:leaf", "entities": states})
            write_utf8_file_atomic(path, dump(data))

        await self.hass.async_add_executor_job(_write)
        await self.hass.services.async_call("scene", "reload", blocking=True)
        if sc:
            return sc
        return er.async_get(self.hass).async_get_entity_id("scene", "homeassistant", scene_id)

    def _modes(self, entity_id: str) -> list[str]:
        st = self.hass.states.get(entity_id)
        modes = st.attributes.get("supported_color_modes") if st is not None else None
        return [str(m) for m in modes] if isinstance(modes, (list, tuple, set)) else []

    async def release_profiles(self) -> None:
        """Profiles no longer in use: hand the lamps back to Adaptive Lighting."""
        held = list(self.data.get("al_manual") or [])
        if held:
            await self._al_manual(held, False)

    def lights_in_areas(self, areas: set[str]) -> dict[str, str]:
        ereg = er.async_get(self.hass)
        dreg = dr.async_get(self.hass)
        out = {}
        for ent in ereg.entities.values():
            if ent.domain != "light":
                continue
            area = ent.area_id
            if not area and ent.device_id:
                dev = dreg.async_get(ent.device_id)
                area = dev.area_id if dev else None
            if area in areas:
                out[ent.entity_id] = area
        return out

    async def set_profile(self, area: str, values: dict[str, Any]) -> None:
        prof = dict(self.data.get("profiles") or {})
        cur = dict(prof.get(area, {}))
        if ("pct" in values or "lys" in values) and "lamper" not in values:
            cur.pop("lamper", None)  # edited by hand: one level for the room again
        prof[area] = {**cur, **{k: v for k, v in values.items() if v is not None}}
        if values.get("niveauer") is not None:
            # 0.1.0b10: how many levels there were to choose from (missing = 3: stored as before with 3 levels).
            seen = values.get("niveau_n") or self.level_count()
            prof[area].pop("niveau_n", None)
            if seen != LEVEL_COUNT_DEFAULT:
                prof[area]["niveau_n"] = seen
        self.data["profiles"] = LP.normalise(prof)
        self.save()
        self.notify_entities()

    async def delete_profile(self, area: str) -> None:
        prof = dict(self.data.get("profiles") or {})
        prof.pop(area, None)
        self.data["profiles"] = prof
        self.save()
        self.notify_entities()

    def suggest_profiles(self) -> dict[str, dict[str, Any]]:
        areas = set(self.options.get("dim_areas") or [])
        reg = ar.async_get(self.hass)
        by_area: dict[str, list[tuple[str, str]]] = {}
        for e, a in self.lights_in_areas(areas).items():
            st = self.hass.states.get(e)
            by_area.setdefault(a, []).append((e, st.name if st else e))
        out = {}
        for a, ls in by_area.items():
            area = reg.async_get_area(a)
            s = LP.suggest(a, area.name if area else a, sorted(ls))
            if s:
                out[a] = s
        return out

    def profiles_view(self) -> list[dict[str, Any]]:
        """For the card: every room that can have a profile, with its lamps."""
        areas = set(self.options.get("dim_areas") or []) | set(self.profiles())
        reg = ar.async_get(self.hass)
        lights = self.lights_in_areas(areas)
        prof = self.profiles()
        active = set(self.profile_rooms())
        out = []
        for a in sorted(areas, key=lambda x: (reg.async_get_area(x).name if reg.async_get_area(x) else x)):
            area = reg.async_get_area(a)
            lamps = []
            for e, ar_id in sorted(lights.items()):
                if ar_id != a:
                    continue
                st = self.hass.states.get(e)
                lamps.append({"id": e, "navn": st.name if st else e,
                              "gruppe": bool(st and isinstance(st.attributes.get("entity_id"), (list, tuple)))})
            out.append({"rum": a, "navn": area.name if area else a, "lamper": lamps, "profil": prof.get(a),
                        "aktiv": a in active})
        return out

    # ------------------------------------------------------------------ pre-heating
    def preheat_original(self, climate: str, current: Any) -> Any:
        info = (self.data.get("preheat") or {}).get(climate)
        return info["o"] if info else current

    async def handle_preheat(self) -> None:
        d = self.data
        ph = d.setdefault("preheat", {})
        climates = list(self.options.get(CONF_PREHEAT_CLIMATES) or [])
        now = time.time()
        nxt = None
        for p in self.plan["perioder"]:
            if self.runs(p) and P.ts(p["start"]) > now:
                nxt = P.ts(p["start"])
                break
        hours = float(self.options.get(CONF_PREHEAT_HOURS, 2))
        window = bool(d.get("preheat_on")) and not d["on"] and nxt is not None and nxt - hours * 3600 <= now
        heat_saved = d["saved"].get(PART_HEAT)
        heat_climates = {u[HP_CLIMATE] for u in self.options.get(CONF_HEAT_PUMPS, [])} if heat_saved else set()
        # Put back what is no longer wanted (the house is "charged" when the period starts).
        for c, info in list(ph.items()):
            if window and c in climates:
                continue
            st = self.hass.states.get(c)
            if (st is None or st.state in ("unavailable", "unknown")) and now - float(info.get("end") or now) < 6 * 3600:
                continue  # 0.1.0b13: not reachable – put back when it answers again (at most 6 h after the start)
            cur = st.attributes.get("temperature") if st else None
            if c not in heat_climates and cur == info.get("s"):
                await self.call("climate", "set_temperature", {"entity_id": c, "temperature": info["o"]})
            ph.pop(c, None)
            self.log(f"Forvarmning slut: {c}")
        if not window or not climates:
            return
        deg = float(self.options.get(CONF_PREHEAT_DEGREES, 0.5))
        top = float(self.options.get(CONF_PREHEAT_MAX, 23))
        for c in climates:
            if c in ph:
                continue
            st = self.hass.states.get(c)
            if st is None or st.state not in ("heat", "heat_cool", "auto"):
                continue
            t = st.attributes.get("temperature")
            if not isinstance(t, (int, float)):
                continue
            new = round(min(t + deg, top) * 2) / 2
            if new <= t:
                continue
            await self.call("climate", "set_temperature", {"entity_id": c, "temperature": new})
            ph[c] = {"o": t, "s": new, "end": nxt}
            self.log(f"Forvarmning: {c} {t} → {new} °C før kl. {datetime.fromtimestamp(nxt, dt_util.get_default_time_zone()).strftime('%H.%M')}")


def _machine_name(ent: str, name: str) -> str:
    low = f"{ent} {name}".lower()
    if "opvask" in low or "dish" in low:
        return "Opvaskeren"
    if "tørre" in low or "torre" in low or "tumbler" in low or "dryer" in low:
        return "Tørretumbleren"
    if "vask" in low or "wash" in low:
        return "Vaskemaskinen"
    for suf in (" power", " effekt", " current power"):
        if name.lower().endswith(suf):
            return name[: -len(suf)]
    return name


def _machine_icon(ent: str) -> str:
    low = ent.lower()
    if "opvask" in low or "dish" in low:
        return "mdi:dishwasher"
    if "torre" in low or "tumbler" in low or "dryer" in low:
        return "mdi:tumble-dryer"
    return "mdi:washing-machine"

