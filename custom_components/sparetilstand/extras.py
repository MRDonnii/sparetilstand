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

from . import backfill as BF
from . import estimate as E
from . import lightprofiles as LP
from . import offuse as OU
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
    CONF_OUTDOOR_TEMP,
    CONF_LIGHT_ENERGY,
    CONF_MACHINES,
    CONF_NOTIFY,
    CONF_NOTIFY_URL,
    CONF_PREHEAT_CLIMATES,
    CONF_PREHEAT_DEGREES,
    CONF_PREHEAT_HOURS,
    CONF_PREHEAT_MAX,
    CONF_HEAT_REPLACED,
    CONF_MAIN_METER,
    CONF_SAME_WEEKDAY,
    CONF_SAVINGS_KINDS,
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

# 0.1.0b29: the version of the counting rules; data counted with older rules is worked out again once at start.
COUNT_RULES = 33
# Heat pump modes that mean "running" (same as parts.RUNNING_HVAC).
RUNNING_MODES = ("heat", "heat_cool", "cool", "dry", "fan_only", "auto")
FADE_PLATFORMS = ("hue", "mqtt")  # 0.1.0b24+: bulbs that fade up cleanly from off (Hue + Z2M/MQTT)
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
METHOD = "Det enhederne plejer at bruge i de samme timer minus det, deres målere viste"
# 0.1.0b18: the longer text for "Sådan regnes besparelsen" (plain Danish, no formulas).
EXPLAIN = (
    "Vi sammenligner med jeres almindelige hverdag. For hver enhed med en måler ser vi, hvad den plejer at bruge i "
    "de samme timer (det typiske forbrug de sidste 14 dage – dage hvor I var væk og timer hvor sparetilstanden "
    "kørte, tæller ikke med). Sparet er det, den plejer at bruge, minus det måleren faktisk viste, gange elprisen "
    "lige da. Køleskabe og lignende, der indhenter bagefter: det ekstra strøm, de bruger efter perioden, trækkes "
    "fra. Maskiner, der bare venter (opvask, vask, tørretumbler), bruges ikke i de dyre timer alligevel: her tæller "
    "kun det, de bruger på standby. Det samme gælder en enhed, der var slukket i forvejen. Varmepumper tæller fuldt, "
    "fordi varmen ikke bliver erstattet af noget andet. En enhed uden måler tæller med de watt, du har skrevet ved "
    "den – ellers står den som 'mangler måler'."
)
KIND_WORDS = {E.KIND_PLAIN: "sparet", E.KIND_REBOUND: "indhenter bagefter", E.KIND_SHIFTED: "kun standby"}


def _kwh(v: float) -> str:
    return f"{v:.2f}".replace(".", ",")


def _join(items: Any) -> str:
    items = [str(x) for x in items]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " og " + items[-1] if items else ""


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
        self.house_base: dict[str, float] = {}
        # 0.1.0b26: rest use (W) per row from its history, and the last hour of ticks per row (for the W saved now).
        self.standby: dict[str, float] = {}
        self._wwin: dict[str, list[list[float]]] = {}
        # 0.1.0b31: an off heat pump's use by outdoor temperature, and the outdoor temperature per hour
        self.off_prof: dict[str, dict[str, Any]] = {}
        self.temp_hours: dict[float, float] = {}
        self.baselines_ready = False  # 0.1.0b32: until the usual use is read after a start, the W shown is the last one
        self._grid_ids: list[str] = []
        self._away_iv: list[list[float]] = []
        # 0.1.0b21: rows whose meter is calculated (Powercalc) and still has no history are worked out backwards.
        self.backfill = BF.Backfill(self)
        try:
            BF.ensure_service(self.hass)
        except Exception:  # noqa: BLE001 - only the manual "work it out again" service
            _LOGGER.debug("Sparetilstand: could not register the recalculation service", exc_info=True)

    # ------------------------------------------------------------------ 0.1.0b18: kind of saving per row
    def savings_kind(self, row: str, src: dict[str, Any] | None = None) -> str:
        """spar (what is not used is saved), indhent (catches up afterwards) or udskudt (only moved in time)."""
        src = src if src is not None else (self.row_sources().get(row) or {})
        over = {**(self.options.get(CONF_SAVINGS_KINDS) or {}), **(self.data.get("spartype") or {})}
        if over.get(row) in E.KINDS:
            return over[row]
        part = src.get("part")
        if part == PART_VENT:
            return E.KIND_REBOUND
        if part in (PART_CUSTOM, PART_PLUGS):
            cp = self.parts.get(row) if part == PART_CUSTOM else None
            ent = getattr(cp, "entity", None) or row
            st = self.hass.states.get(ent)
            name = (getattr(cp, "cfg", {}) or {}).get("name") or ""
            kind = E.kind_from_text(name, ent, st.name if st else "")
            if kind:
                return kind
            if cp is not None and hasattr(cp, "max_off_s") and cp.max_off_s():
                return E.KIND_REBOUND
        return E.KIND_PLAIN

    def heat_replaced(self, src: dict[str, Any]) -> bool:
        """0.1.0b18: heat pumps count in full (comfort that is not replaced) unless the option says otherwise."""
        return bool(src.get("heat")) and bool(self.options.get(CONF_HEAT_REPLACED))

    def calculated(self, src: dict[str, Any]) -> bool:
        """The row's meter is calculated from the lamps' brightness (Powercalc), not a real meter."""
        reg = er.async_get(self.hass)
        for m in src.get("ids") or []:
            ent = reg.async_get(m)
            if ent is not None and ent.platform == "powercalc":
                return True
            st = self.hass.states.get(m)
            members = st.attributes.get("entity_id") if st is not None else None
            if isinstance(members, (list, tuple)) and members:
                regs = [reg.async_get(x) for x in members if isinstance(x, str)]
                if regs and all(r is not None and r.platform == "powercalc" for r in regs):
                    return True
        return False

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
            fixed = self.fixed_watt(row)
            if not meters and fixed is not None:
                out[row].update(kind="power", how="watt", fixed_w=fixed)  # 0.1.0b26: no meter, the watt given
        self._sources = out
        # 0.1.0b27: while Home Assistant is starting (or a device is not loaded yet) the meters may be missing:
        # look again in 30 s instead of keeping "no meter" for 5 minutes.
        unsure = not self.hass.is_running or any(
            self.hass.states.get(e) is None for _r, _p, ents, _h in self._row_targets() for e in ents)
        self._sources_t = time.time() - (270 if unsure else 0)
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

    def _exclusions(self, row: str, since: float | None = None) -> list[list[float]]:
        """Hours left out of a row's normal use: when Sparetilstand had it (and its window after), and – 0.1.0b18 –
        when the house was empty (the away entity). 0.1.0b21: `since` = the row is saving now without a session (it
        had no baseline yet), so the time since then is left out as well."""
        est = self.est()
        out = list(est["hist"].get(row, [])) + list(self._away_iv)
        acc = est["acc"].get(row) or {}
        for k in ("s", "p"):
            if acc.get(k):
                out.append([float(acc[k].get("start", acc[k]["ts"])), time.time()])
        if since is not None and not acc.get("s"):
            out.append([since, time.time()])
        return out

    def save_since(self, row: str, src: dict[str, Any]) -> float | None:
        """0.1.0b21: since when the row has been saving (None when Sparetilstand is not on): when its part was
        switched off/dimmed, else (lights) when the light choice was set, else when Sparetilstand was switched on."""
        d = self.data
        if not d.get("on") or self.dry_run:
            return None
        part = src.get("part")
        saved = (d.get("saved") or {}).get(row if part == PART_CUSTOM else part) or {}
        if saved.get("_t") and not saved.get("_dry"):
            return float(saved["_t"])  # when the part was switched (kept while it stays switched)
        if part == PART_LIGHT and d.get("light_since"):
            return float(d["light_since"])
        return float(d["session"]) if d.get("session") else None

    async def async_recalc_savings(self) -> None:
        """0.1.0b21 (service genberegn_besparelse): work the usual use and today's worked-out part out again.
        0.1.0b29: also today's rows that save only their standby, from the recorder's 5-minute statistics."""
        self.backfill.cache.clear()
        await self.async_refresh_baselines(force=True, redo=True)
        await self.recalc_today()

    def _recalc_rows(self, day: str, midnight: float) -> list[str]:
        """Rows whose today is worked out again: those that save only their standby (a machine that waits, a part
        that was already off). Rows with a window after a session (fridge, ventilation) or with a worked-out
        Powercalc part are left as they are."""
        est = self.est()
        out = []
        for row, src in self.row_sources().items():
            acc = est["acc"].get(row)
            lp = (acc.get("last_post") or {}) if acc else {}
            # 0.1.0b30: a finished window of a moved machine (udskudt, from the old rules) does not stop it; only an
            # open window or a fridge's catch-up today does.
            if not acc or not src.get("ids") or acc.get("p") or (lp.get("day") == day and lp.get("k") == E.KIND_REBOUND):
                continue
            if (est.get("bf") or {}).get(row, {}).get("day") == day:
                continue
            kind = self.savings_kind(row, src)
            if kind == E.KIND_REBOUND:
                continue
            if kind != E.KIND_SHIFTED and not self.was_off(row, src):
                continue
            sess = acc.get("s")
            if sess and float(sess.get("start", 0)) < midnight:
                continue
            if acc.get("day") != day and not sess:
                continue
            out.append(row)
        return out

    async def recalc_today(self) -> dict[str, list[float]]:
        """0.1.0b29: work today's saving out again for the standby rows with today's rules, from the recorder's
        5-minute statistics. Today's numbers of those rows are replaced (not added to); the total moves by the same
        difference. Returns {row: [kr before, kr after]}."""
        if "recorder" not in self.hass.config.components:
            return {}
        now = time.time()
        day = dt_util.now().date().isoformat()
        midnight = dt_util.start_of_local_day().timestamp()
        rows = self._recalc_rows(day, midnight)
        if not rows:
            self.data["count_rules"] = COUNT_RULES
            return {}
        srcs = self.row_sources()
        ids = {i for r in rows for i in srcs[r]["ids"]}
        try:
            stats = await self._stats(ids, timedelta(seconds=now - midnight + 600), "5minute", {"change", "mean"})
        except Exception:  # noqa: BLE001 - without statistics nothing is changed
            _LOGGER.warning("Sparetilstand: could not read today's statistics", exc_info=True)
            return {}
        est = self.est()
        tz = dt_util.get_default_time_zone()
        cop, dh = self.heat_costs()
        done: dict[str, list[float]] = {}
        for row in rows:
            src = srcs[row]
            acc = est["acc"][row]
            measured = E.five_minute_kwh({i: stats.get(i, []) for i in src["ids"]}, src["kind"])

            def base_at(t: float, row: str = row, src: dict[str, Any] = src) -> float | None:
                return self.count_base(row, src, t, tz)

            def price_at(t: float, src: dict[str, Any] = src) -> float:
                p = P.price_at(self.slots, t)
                return E.effective_price(p if p is not None else self.price_now(), self.heat_replaced(src), cop, dh)

            # Sessions that started today (one from yesterday was counted yesterday; a window is not a session).
            closed = [(float(a), min(float(b), now)) for a, b in est["hist"].get(row, []) if float(a) >= midnight]
            sess = acc.get("s")
            old = E.today(acc, day)
            new_k = new_kr = 0.0
            for a, b in closed:
                if b <= a:
                    continue
                v = E.worked_out(a, b, base_at, measured, price_at)
                new_k += max(v["b"] - v["a"], 0.0)
                new_kr += max(v["bk"] - v["ak"], 0.0)
            if acc.get("day") == day:
                dk, dkr = new_k - float(acc.get("d_kwh", 0.0)), new_kr - float(acc.get("d_kr", 0.0))
                acc["d_kwh"], acc["d_kr"] = round(new_k, 5), round(new_kr, 5)
                acc["t_kwh"] = round(float(acc.get("t_kwh", 0.0)) + dk, 5)
                acc["t_kr"] = round(float(acc.get("t_kr", 0.0)) + dkr, 5)
            if sess:
                v = E.worked_out(float(sess.get("start", now)), float(sess.get("ts", now)), base_at, measured, price_at)
                for k in ("b", "a", "bk", "ak"):
                    sess[k] = v[k]
            new = E.today(acc, day)
            if abs(new[1] - old[1]) >= 0.005 or abs(new[0] - old[0]) >= 0.0005:
                done[row] = [round(old[1], 2), round(new[1], 2)]
        if done:
            est["recalc"] = {"day": day, "t": round(now), "rows": done}
            before, after = sum(v[0] for v in done.values()), sum(v[1] for v in done.values())
            self.log(f"Besparelsen i dag er regnet igen med de nye regler: {P.kr(before)} kr → {P.kr(after)} kr")
            self.count_savings()
        self.data["count_rules"] = COUNT_RULES
        self.save()
        return done

    async def _read_away(self) -> list[list[float]]:
        ent = self.options.get(CONF_AWAY_ENTITY)
        if not ent:
            return []
        from homeassistant.components.recorder import get_instance, history  # noqa: PLC0415

        end = dt_util.utcnow()
        start = end - timedelta(days=BASELINE_DAYS + 1)

        def _read() -> dict[str, list[Any]]:
            return history.state_changes_during_period(self.hass, start, end, ent, include_start_time_state=True)

        res = await get_instance(self.hass).async_add_executor_job(_read)
        changes = [(s.last_changed.timestamp(), s.state) for s in res.get(ent, [])]
        return E.on_intervals(changes, start.timestamp(), end.timestamp())

    async def _read_grid(self) -> list[str]:
        """The grid import meter(s) from the Energy dashboard (entities only)."""
        try:
            from homeassistant.components.energy.data import async_get_manager  # noqa: PLC0415

            mgr = await async_get_manager(self.hass)
            out: list[str] = []
            for src in (mgr.data or {}).get("energy_sources", []):
                if src.get("type") != "grid":
                    continue
                for f in src.get("flow_from") or []:
                    if f.get("stat_energy_from"):
                        out.append(f["stat_energy_from"])
                if src.get("stat_energy_from"):
                    out.append(src["stat_energy_from"])
            return [i for i in dict.fromkeys(out) if self.hass.states.get(i) is not None]
        except Exception:  # noqa: BLE001 - only a cross-check
            _LOGGER.debug("Sparetilstand: no Energy dashboard grid meter", exc_info=True)
            return []

    def house_source(self) -> dict[str, Any] | None:
        """0.1.0b18: the house meter for the cross-check (the option, else the Energy dashboard's grid import)."""
        chosen = self.options.get(CONF_MAIN_METER)
        ids = [chosen] if chosen else list(self._grid_ids)
        if not ids:
            return None
        st = self.hass.states.get(ids[0])
        return {"ids": ids, "kind": "power" if _is_power(st) else "energy", "how": "valgt" if chosen else "energi"}

    async def async_refresh_baselines(self, force: bool = False, redo: bool = False) -> None:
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
            self.baselines_ready = True  # nothing to read: what is shown is worked out as it is
            return
        self._base_busy = True
        try:
            try:
                self._away_iv = await self._read_away()
            except Exception:  # noqa: BLE001 - without it the away days simply count
                _LOGGER.debug("Sparetilstand: could not read the away history", exc_info=True)
            self._grid_ids = await self._read_grid()
            house = self.house_source()
            if house:
                ids |= set(house["ids"])
            temp_ent = self.outdoor_entity()
            if temp_ent:
                ids.add(temp_ent)
            stats = await self._stats(ids, timedelta(days=BASELINE_DAYS), "hour", {"change", "mean"})
            tz = dt_util.get_default_time_zone()
            same = bool(self.options.get(CONF_SAME_WEEKDAY))
            base: dict[str, dict[str, float]] = {}
            info: dict[str, int] = {}
            standby: dict[str, float] = {}
            # 0.1.0b21: calculated meters (Powercalc) without enough statistics: the missing hours from history.
            w_end = dt_util.utcnow().replace(minute=0, second=0, microsecond=0).timestamp()
            w_start = w_end - BASELINE_DAYS * 86400
            try:
                calc = await self.backfill.baseline_rows(srcs, stats, w_start, w_end)
            except Exception:  # noqa: BLE001 - without it such a row simply waits for its own history
                _LOGGER.exception("Sparetilstand: could not work out the history of calculated meters")
                calc = {}
            active = self.active_rows() if calc else set()
            done_calc: dict[str, str] = {}
            for row, v in srcs.items():
                if not v["ids"]:
                    continue
                if row in calc:
                    acc = self.est()["acc"].get(row) or {}
                    since = self.save_since(row, v) if row in active and not acc.get("s") else None
                    hours = [w_start + i * BF.HOUR for i in range(BASELINE_DAYS * 24)]
                    rows, n_calc = BF.combine_hours(calc[row], hours, self._exclusions(row, since))
                    if n_calc:
                        lvs = [lf for lv in self.backfill.leaves.get(row, {}).values() for lf in (lv or [])]
                        done_calc[row] = BF.what_text(v["part"], lvs)
                else:
                    rows = E.hourly_rows({i: stats.get(i, []) for i in v["ids"]}, dict.fromkeys(v["ids"], v["kind"]),
                                         self._exclusions(row))
                # A machine runs on some days only: its typical hour is a trimmed mean (the median would be 0).
                # 0.1.0b26: a part that runs by itself (fridge, ventilation) uses the plain mean; one sample per hour
                # is enough (a new meter uses what it has), and the rest use (standby) is kept per row.
                kind = self.savings_kind(row, v)
                method = "trim" if kind == E.KIND_SHIFTED else ("mean" if kind == E.KIND_REBOUND else "median")
                base[row] = E.profile(rows, tz, same, min_samples=1, method=method)
                sb = E.standby_w(rows, 0.1)
                if sb is not None:
                    standby[row] = sb
                info[row] = len({datetime.fromtimestamp(t, tz).date() for t in rows})
            if house:
                hx = list(self.est().get("house_hist") or []) + list(self._away_iv)
                h = self.est().get("house") or {}
                if h.get("start"):
                    hx.append([float(h["start"]), time.time()])
                rows = E.hourly_rows({i: stats.get(i, []) for i in house["ids"]}, dict.fromkeys(house["ids"],
                                     house["kind"]), hx)
                self.house_base = E.profile(rows, tz, same)
            else:
                self.house_base = {}
            self.baselines, self.base_info, self.standby = base, info, standby
            self.baselines_ready = True  # 0.1.0b32
            try:
                await self._refresh_off_use(srcs, stats, temp_ent, tz)
            except Exception:  # noqa: BLE001 - without it the standby falls back as before
                _LOGGER.warning("Sparetilstand: could not work out the heat pumps' use while off", exc_info=True)
            self.backfill.rows = done_calc
            try:
                await self.backfill.fill_sessions(force=redo)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Sparetilstand: could not work out today's saving from history")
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
        pp = [p for p in self.plan["perioder"] if (p.get("kor") or self.runs(p)) and P.ts(p["slut"]) > now
              and not self.period_skipped(p)]
        if not pp:
            return []
        return [p for p in pp if p["dag"] == pp[0]["dag"]]

    def expect_periods(self, pp: list[dict[str, Any]]) -> tuple[float, float, dict[str, tuple[float, float] | None]]:
        """Expected (kWh, kr, per row) for the given periods (b18 rules; 0.1.0b21: also used per period for tomorrow)."""
        tz = dt_util.get_default_time_zone()
        cop, dh = self.heat_costs()
        rows: dict[str, tuple[float, float] | None] = {}
        tk = tkr = 0.0
        for row, src in self.row_sources().items():
            prof = self.count_profile(row, src)
            got: tuple[float, float] | None = None
            for p in pp:
                r = E.expected(
                    prof, self.slots, P.ts(p["start"]), P.ts(p["slut"]), tz,
                    lambda t, row=row, src=src, p=p: self._factor_at(row, src["part"], p, t),
                    lambda price, src=src: E.effective_price(price, self.heat_replaced(src), cop, dh),
                )
                if r is not None:
                    got = (got[0] + r[0], got[1] + r[1]) if got else r
            rows[row] = got
            if got:
                tk += got[0]
                tkr += got[1]
        return tk, tkr, rows

    def compute_forecast(self) -> None:
        pp = self.planned_periods()
        if not pp:
            self.forecast = {}
            return
        tk, tkr, rows = self.expect_periods(pp)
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

    # ------------------------------------------------------------------ 0.1.0b26: what is really saved per row
    def fixed_watt(self, row: str) -> float | None:
        """The watt given on an own part without a meter (None when not given)."""
        cp = self.parts.get(row) if row.startswith("custom_") else None
        w = (getattr(cp, "cfg", {}) or {}).get("watt") if cp is not None else None
        try:
            return max(float(w), 0.0) if w not in (None, "") else None
        except (TypeError, ValueError):
            return None

    def count_kind(self, row: str, src: dict[str, Any]) -> str:
        """The kind used for counting: a moved machine (udskudt) saves its standby, counted like "spar"."""
        kind = self.savings_kind(row, src)
        return E.KIND_PLAIN if kind == E.KIND_SHIFTED else kind

    def was_off(self, row: str, src: dict[str, Any]) -> bool:
        """The part was already off before Sparetilstand took it: it only saves its standby."""
        saved = self.data.get("saved") or {}
        part = src.get("part")
        if part == PART_HEAT:
            hv = saved.get(PART_HEAT) or {}
            try:
                cid = (self.options.get(CONF_HEAT_PUMPS) or [])[int(row[len("varme"):])][HP_CLIMATE]
            except (ValueError, IndexError, KeyError, TypeError):
                return False
            for u in [*(hv.get("u") or []), *((hv.get("ud") or {}).get("u") or [])]:
                if u.get("id") == cid:
                    return u.get("c") not in RUNNING_MODES
            return False
        if part == PART_CUSTOM:
            prev = ((saved.get(row) or {}).get("prev") or {}).get("s")
            return prev in ("off", "unavailable", "unknown")
        return False

    # ------------------------------------------------------------------ 0.1.0b31: heat pumps that are off
    def outdoor_entity(self) -> str | None:
        """The outdoor temperature: the one chosen, else a sensor named like an outdoor temperature that reads a
        number now (Danish "udetemperatur" first), else None."""
        ent = self.options.get(CONF_OUTDOOR_TEMP)
        if ent:
            return ent
        best: tuple[float, str] | None = None
        for st in self.hass.states.async_all("sensor"):
            e = st.entity_id
            if st.attributes.get("device_class") != "temperature" or st.attributes.get("state_class") != "measurement":
                continue
            if any(w in e for w in ("max", "min", "snit", "avg", "average", "itc", "test", "forecast", "prognose")):
                continue
            score = 2 if ("udetemp" in e or "ude_temp" in e) else (1 if ("outdoor_temp" in e or "outside_temp" in e) else 0)
            if score and any(w in e for w in ("varmepumpe", "heat_pump", "qlima", "_ac_", "aircon")):
                score -= 0.5  # a heat pump's own sensor reads wrong while it is off or its supply is cut
            try:
                float(st.state)
            except (TypeError, ValueError):
                continue
            if score and (best is None or (-score, e) < (-best[0], best[1])):
                best = (score, e)
        return best[1] if best else None

    def temp_at(self, t: float | None = None) -> float | None:
        """Outdoor °C at time t: the sensor now for the last 15 minutes, else the hour's mean from the statistics."""
        now = time.time()
        if t is None or abs(now - t) < 900:
            ent = self.outdoor_entity()
            st = self.hass.states.get(ent) if ent else None
            try:
                return float(st.state)
            except (TypeError, ValueError, AttributeError):
                pass
        if self.temp_hours:
            k = (t or now) - ((t or now) % 3600)
            for d in (0, -3600, 3600, -7200):
                if k + d in self.temp_hours:
                    return self.temp_hours[k + d]
        return None

    async def _refresh_off_use(self, srcs: dict[str, dict[str, Any]], stats: dict[str, list[dict]], temp_ent: str | None,
                               tz: Any) -> None:
        temps: dict[float, float] = {}
        for r in (stats.get(temp_ent) or []) if temp_ent else []:
            st, v = r.get("start"), r.get("mean")
            st = st.timestamp() if isinstance(st, datetime) else st
            try:
                temps[float(st)] = float(v)
            except (TypeError, ValueError):
                continue
        self.temp_hours = temps
        units: dict[str, tuple[str, str | None]] = {}
        for i, u in enumerate(self.options.get(CONF_HEAT_PUMPS) or []):
            if f"varme{i}" in srcs and srcs[f"varme{i}"]["ids"]:
                units[f"varme{i}"] = (u[HP_CLIMATE], u.get(HP_SUPPLY))
        # Only the heat pump rows (varme0, varme1, …); other rows keep their standby as before.
        if not units:
            self.off_prof = {}
            return
        end = dt_util.utcnow()
        start = end - timedelta(days=BASELINE_DAYS)
        ents = {e for c, s in units.values() for e in (c, s) if e}
        changes = await self._read_changes(ents, start, end)
        out: dict[str, dict[str, Any]] = {}
        s0, e0 = start.timestamp(), end.timestamp()
        for row, (clim, sup) in units.items():
            off = E.on_intervals(changes.get(clim, []), s0, e0, on_states=("off",))
            if sup:
                off = OU.intersect(off, E.on_intervals(changes.get(sup, []), s0, e0))
            src = srcs[row]
            rows = E.hourly_rows({i: stats.get(i, []) for i in src["ids"]}, dict.fromkeys(src["ids"], src["kind"]))
            prof = OU.off_profile(rows, temps, off, tz)
            if prof:
                out[row] = prof
        self.off_prof = out

    async def _read_changes(self, ents: set[str], start: datetime, end: datetime) -> dict[str, list[tuple[float, str]]]:
        from homeassistant.components.recorder import get_instance, history  # noqa: PLC0415

        def _read() -> dict[str, list[Any]]:
            return history.get_significant_states(self.hass, start, end, list(ents), include_start_time_state=True,
                                                  significant_changes_only=False, minimal_response=False)

        res = await get_instance(self.hass).async_add_executor_job(_read)
        return {e: [(s.last_changed.timestamp(), s.state) for s in v if hasattr(s, "last_changed")] for e, v in res.items()}

    def row_standby(self, row: str, src: dict[str, Any], t: float | None = None) -> float | None:
        """Rest use in W. 0.1.0b31: a heat pump row (varme0, varme1, …) that is off: its own use in hours it stood off,
        at the same outdoor temperature (see offuse). Else the unit's reading when it was taken, else the low hours of
        its history."""
        prof = self.off_prof.get(row)
        if prof:
            ts = t if t is not None else time.time()
            v = OU.lookup(prof, self.temp_at(t), datetime.fromtimestamp(ts, dt_util.get_default_time_zone()).hour)
            if v is not None:
                return round(v * 1000.0, 2)
        if src.get("part") == PART_HEAT:
            hv = (self.data.get("saved") or {}).get(PART_HEAT) or {}
            try:
                cid = (self.options.get(CONF_HEAT_PUMPS) or [])[int(row[len("varme"):])][HP_CLIMATE]
            except (ValueError, IndexError, KeyError, TypeError):
                cid = None
            for u in hv.get("u") or []:
                if u.get("id") == cid and isinstance(u.get("pw"), (int, float)):
                    return float(u["pw"])
        return self.standby.get(row)

    def count_profile(self, row: str, src: dict[str, Any]) -> dict[str, float] | None:
        """The usual use per hour the row is counted against (also for the forecast)."""
        if not src.get("ids"):
            fixed = src.get("fixed_w")
            return E.flat_profile(fixed) if fixed is not None else None
        prof = self.baselines.get(row)
        if self.savings_kind(row, src) == E.KIND_SHIFTED:
            sb = self.standby.get(row)
            return E.flat_profile(sb) if sb is not None else (E.flat_profile(0.0) if prof else None)
        return prof

    def count_base(self, row: str, src: dict[str, Any], now: float, tz: Any) -> float | None:
        """Baseline kWh for this hour: the usual use (or the watt given), a short history's rest use when the hour
        is still missing, capped at the standby when the part was already off. None: nothing to count against."""
        base = E.kwh_per_hour(self.count_profile(row, src), now, tz)
        if base is None and src.get("ids"):
            # 0.1.0b26/27: a new meter without this hour yet: its rest use, else what it drew when it was switched
            # off, else 0 (it is still listed and counted from when it has history).
            if self.standby.get(row) is not None:
                base = self.standby[row] / 1000.0
            else:
                pw = ((self.data.get("saved") or {}).get(row) or {}).get("pw")
                base = float(pw) / 1000.0 if isinstance(pw, (int, float)) else 0.0
        if base is not None and self.was_off(row, src):
            sb = self.row_standby(row, src, now)
            if row in self.off_prof and sb is not None:
                base = sb / 1000.0  # 0.1.0b31: its own use while off at this outdoor temperature (may be above the median)
            else:
                base = min(base, (sb or 0.0) / 1000.0)
        return base

    def _note_step(self, row: str, acc: dict[str, Any], now: float) -> None:
        """Keep the last hour of steps per row for the W saved now."""
        sess = acc.get("s")
        st = sess.get("st") if sess else None
        if not sess:
            self._wwin.pop(row, None)
            return
        win = self._wwin.setdefault(row, [])
        if st and (not win or win[-1][0] != now):
            win.append([now, float(st[0]), float(st[1]), float(st[2])])
        while win and win[0][0] < now - 3600:
            win.pop(0)

    def _power_now(self, src: dict[str, Any]) -> float | None:
        """W now from the row's meters (power meters directly, energy meters through their power sensor)."""
        if src.get("fixed_w") is not None and not src.get("ids"):
            return 0.0
        if not src.get("ids"):
            return None
        if src.get("kind") == "power":
            return self.meter_reading(src)
        tot = 0.0
        for m in src["ids"]:
            p = self.power_entity(m)
            if not p or self.hass.states.get(p) is None:
                # 0.1.0b32: an energy total named …_energy/_energi has its power as …_power/_effekt (Powercalc groups)
                for a, b in (("_energy", "_power"), ("_energi", "_effekt")):
                    if m.endswith(a) and self.hass.states.get(m[: -len(a)] + b) is not None:
                        p = m[: -len(a)] + b
                        break
            st = self.hass.states.get(p) if p else None
            try:
                v = float(st.state) * POWER_UNITS.get(st.attributes.get("unit_of_measurement"), 1.0)
            except (TypeError, ValueError, AttributeError):
                return None
            tot += max(v, 0.0)
        return tot

    def row_watts(self) -> dict[str, dict[str, float]]:
        """0.1.0b26: per row that saves now: usual W (by the rules now), measured W (the last hour of the counting,
        else the power sensor now) and W saved."""
        out: dict[str, dict[str, float]] = {}
        srcs = self.row_sources()
        now = time.time()
        tz = dt_util.get_default_time_zone()
        for row, acc in self.est()["acc"].items():
            sess = acc.get("s") if isinstance(acc, dict) else None
            if not sess or row not in srcs:
                continue
            src = srcs[row]
            win = self._wwin.get(row) or []
            dt = sum(x[1] for x in win)
            # 0.1.0b27: "plejer" is the usual use this hour by the rules now (standby when it was already off or only
            # waits), the same number the next minute is counted against – not an average of the session so far.
            base = self.count_base(row, src, now, tz)
            # 0.1.0b28: measured = the power sensor now (an energy total may only move every few minutes), else the
            # last hour of the counting, else the session so far.
            aw = self._power_now(src)
            if aw is None and dt >= 300:
                aw = sum(x[3] for x in win) / dt * E.HOUR * 1000.0
            if aw is None:
                sdt = float(sess.get("ts", 0)) - float(sess.get("start", sess.get("ts", 0)))
                aw = float(sess.get("a", 0)) / sdt * E.HOUR * 1000.0 if sdt > 0 else 0.0
            if base is None:
                continue
            bw = base * 1000.0
            out[row] = {"plejer_w": round(bw, 1), "nu_w": round(aw, 1), "sparet_w": round(max(bw - aw, 0.0), 1),
                        "heat": bool(self.heat_replaced(srcs[row]))}
        return out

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
        # 0.1.0b26: a part that was removed while it saved: what its session saved is counted and the session closed
        # (it would otherwise stay open and count again every day).
        for row, acc in est["acc"].items():
            if row not in srcs and isinstance(acc, dict) and E.close_all(acc, now):
                self._wwin.pop(row, None)
                changed = True
        for row, src in srcs.items():
            acc = est["acc"].setdefault(row, E.new_acc())
            fixed = src.get("fixed_w")
            if not src["ids"] and fixed is None and not acc.get("s"):
                continue
            acc["part"] = src["part"]
            base = self.count_base(row, src, now, tz)
            if src["ids"]:
                reading = self.meter_reading(src)
            else:
                reading = 0.0 if fixed is not None else None  # switched off by us: a fixed-watt part uses 0 W
            closed = E.tick(
                acc, now, day, row in active, base, reading,
                src["kind"] == "energy" and bool(src["ids"]),
                E.effective_price(price, self.heat_replaced(src), cop, dh),
                kind=self.count_kind(row, src),
            )
            self._note_step(row, acc, now)
            if acc.get("s") or acc.get("p") or closed:
                changed = True
            if closed:
                hist = est["hist"].setdefault(row, [])
                hist.append([round(float(closed.get("start", closed["ts"]))), round(now)])
                est["hist"][row] = [h for h in hist if h[1] > now - (BASELINE_DAYS + 1) * 86400][-200:]
                if not closed.get("post"):
                    lk = f"{row}:{d['light']}" if src["part"] == PART_LIGHT else row
                    est["learn"][lk] = E.learn(est["learn"].get(lk), closed)
        changed |= self._count_house(now, day, bool(active), price, tz)
        # Totals: the sum of the parts (replaces the old "W x price" count from 0.1.0b2).
        if est["legacy_total"] is None:
            est["legacy_total"] = float(d.get("saved_total") or 0)
        kr_today = sum(E.today(a, day)[1] for a in est["acc"].values())
        kr_total = float(est["legacy_total"]) + sum(E.total(a)[1] for a in est["acc"].values())
        d["saved_today"] = round(kr_today, 3)
        d["saved_today_date"] = day
        # 0.1.0b18: the total may also go down (what a fridge catches up afterwards is subtracted).
        d["saved_total"] = round(kr_total, 3)
        if changed:
            self.save()
        self._maybe_report(day)

    def _count_house(self, now: float, day: str, active: bool, price: float, tz: Any) -> bool:
        """0.1.0b18: the house meter while Sparetilstand saves – usual use vs measured, for the cross-check only."""
        est = self.est()
        src = self.house_source()
        h = est.setdefault("house", {"day": day, "b": 0.0, "a": 0.0})
        if h.get("day") != day:
            h.update(day=day, b=0.0, a=0.0)
        base = E.kwh_per_hour(self.house_base, now, tz) if src else None
        if not active or base is None or not src:
            if h.get("start"):
                hist = est.setdefault("house_hist", [])
                hist.append([round(float(h["start"])), round(now)])
                est["house_hist"] = [x for x in hist if x[1] > now - (BASELINE_DAYS + 1) * 86400][-200:]
                for k in ("start", "ts", "r"):
                    h.pop(k, None)
                return True
            return False
        reading = self.meter_reading(src)
        if not h.get("start"):
            h.update(start=now, ts=now, r=reading)
            return True
        step = E._measure(h, now, base, reading, src["kind"] == "energy", 300.0)  # noqa: SLF001
        if step:
            h["b"] = round(h["b"] + step[0], 5)
            h["a"] = round(h["a"] + step[1], 5)
        return True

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
            "sparetype": self.savings_kind(row, src),
            "venter": bool(acc and acc.get("p") and acc["p"].get("k") == E.KIND_SHIFTED),
            "indhenter": bool(acc and acc.get("p") and acc["p"].get("k") == E.KIND_REBOUND),
            # 0.1.0b21: the meter is calculated (Powercalc); and the text when its numbers were worked out backwards
            "beregnet": bool(src.get("ids")) and self.calculated(src),
            "beregnet_ud_fra": self.calc_text(row),
        }

    def calc_text(self, row: str) -> str | None:
        """0.1.0b21: "beregnet ud fra lampernes historik" etc. when the row's usual use or today's saving was worked
        out from the history of the lamps/screen, else None."""
        if self.backfill.rows.get(row):
            return self.backfill.rows[row]
        bf = (self.est().get("bf") or {}).get(row) or {}
        if bf.get("day") == dt_util.now().date().isoformat():
            return bf.get("tekst")
        return None

    def no_power(self, row: str) -> bool:
        """A custom part marked "uses no power itself" (e.g. an Adaptive Lighting switch) or a helper domain: it needs no meter."""
        cp = self.parts.get(row) if row.startswith("custom_") else None
        if cp is None:
            return False
        if bool(getattr(cp, "cfg", {}).get("no_power")):
            return True
        eid = getattr(cp, "entity", "") or getattr(cp, "cfg", {}).get("entity", "") or ""
        return eid.split(".", 1)[0] in ("input_boolean", "input_select", "input_number", "automation")

    def method_text(self, row: str, src: dict[str, Any]) -> str:
        if self.no_power(row) and not src.get("ids"):
            return "Bruger ingen strøm selv – tælles ikke med"
        if not src.get("ids"):
            if src.get("fixed_w") is not None:
                return f"Ingen måler – regnet med de {src['fixed_w']:g} W, du har skrevet, mens den er slukket".replace(".", ",")
            if row == "lys":
                return "Ingen måler for lyset valgt (Indstillinger → Besparelse)"
            return "Mangler måler – vælg en under Indstillinger → Besparelse, eller skriv hvor mange watt den bruger"
        days = self.base_info.get(row, 0)
        if not self.baselines.get(row):
            return "Ingen historik endnu – kommer, når måleren har samlet en dag"
        kind = self.savings_kind(row, src)
        sb = self.row_standby(row, src)
        sbt = f" ({sb:.1f} W)".replace(".", ",") if sb is not None else ""
        if kind == E.KIND_SHIFTED:
            return f"Bruges ikke i de dyre timer alligevel – kun dens standby{sbt} tæller som sparet"
        if self.data.get("on") and self.was_off(row, src):
            return f"Var slukket i forvejen – kun dens standby{sbt} tæller som sparet"
        what = "lys i alt" if row == "lys" else ("målt effekt" if src["kind"] == "power" else "målt forbrug")
        extra = " – varmen fra den anden varmekilde er trukket fra" if self.heat_replaced(src) else ""
        if kind == E.KIND_REBOUND:
            extra += " – det den bruger ekstra bagefter, trækkes fra"
        worked = self.calc_text(row)
        calc = f" ({worked})" if worked else (" (lyset er beregnet ud fra lampernes styrke)" if self.calculated(src) else "")
        return f"Ud fra {what}, samme timer de sidste {days} dage{extra}{calc}"

    @staticmethod
    def _part_of(row: str, acc: dict[str, Any] | None) -> str:
        if acc and acc.get("part"):
            return str(acc["part"])
        if row.startswith("custom_"):
            return PART_CUSTOM
        if row.startswith("varme"):
            return PART_HEAT
        return PART_PLUGS if "." in row else row

    def counted_rows(self) -> list[str]:
        """0.1.0b26: one list of rows for W, kr, kWh and "dele": every row in the settings plus every row that still
        has something counted today (also one whose part was removed)."""
        day = dt_util.now().date().isoformat()
        rows = list(self.row_sources())
        for row, acc in self.est()["acc"].items():
            if row not in rows and isinstance(acc, dict) and (acc.get("s") or acc.get("p") or E.today(acc, day) != (0.0, 0.0)):
                rows.append(row)
        return rows

    def group_totals(self, today_only: bool = True) -> dict[str, tuple[float, float]]:
        out: dict[str, list[float]] = {}
        day = dt_util.now().date().isoformat()
        srcs = self.row_sources()
        accs = self.est()["acc"]
        rows = self.counted_rows() if today_only else list(dict.fromkeys([*srcs, *accs]))
        for row in rows:
            acc = accs.get(row)
            k, kr = E.today(acc, day) if today_only else E.total(acc)
            g = out.setdefault((srcs.get(row) or {}).get("part") or self._part_of(row, acc), [0.0, 0.0])
            g[0] += k
            g[1] += kr
        return {k: (round(v[0], 3), round(v[1], 2)) for k, v in out.items()}

    def savings_rows(self) -> list[dict[str, Any]]:
        """0.1.0b26: per row that is off now or saved today: usual W, measured W, W saved, kWh and kr today, the meter,
        and "mangler_maaler" when it is off but has nothing to count with (no meter and no watt given)."""
        day = dt_util.now().date().isoformat()
        srcs = self.row_sources()
        accs = self.est()["acc"]
        plist = self.parts_list(estimates=False)
        names = {r["id"]: re.sub(r"\s*\([^)]*\)\s*$", "", str(r.get("navn") or r["id"])).strip() or r["id"] for r in plist}
        active = self.active_rows(plist)
        watts = self.row_watts()
        out = []
        for row in self.counted_rows():
            src = srcs.get(row) or {}
            acc = accs.get(row) or {}
            if names.get(row) and names[row] != row and isinstance(accs.get(row), dict):
                accs[row]["navn"] = names[row]  # kept, so a removed part still has its name
            if names.get(row) == row and acc.get("navn"):
                names[row] = acc["navn"]  # 0.1.0b27: the device is not loaded yet – the name it had
            k, kr = E.today(accs.get(row), day)
            w = watts.get(row) or {}
            off = row in active
            if not off and not k and not kr and not w:
                continue
            missing = off and bool(src) and not src.get("ids") and src.get("fixed_w") is None and not self.no_power(row)
            if not src.get("ids") and not missing and not k and not kr and src.get("fixed_w") is None:
                continue  # a helper that uses no power itself
            out.append({
                "id": row, "navn": names.get(row) or acc.get("navn") or row,
                "del": src.get("part") or self._part_of(row, acc),
                "slukket": off, "plejer_w": w.get("plejer_w"), "nu_w": w.get("nu_w"), "sparet_w": w.get("sparet_w"),
                "kwh": round(k, 3), "kr": round(kr, 2),
                "kilde": ", ".join(src.get("ids") or []) or (f"{src['fixed_w']:g} W (angivet)" if src.get("fixed_w") is not None else None),
                "mangler_maaler": missing, "fjernet": not src,
            })
        return out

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
            "forklaring": EXPLAIN,
            **self.savings_check(day),
        }

    def savings_check(self, day: str) -> dict[str, Any]:
        """0.1.0b18: what is measured, what is not counted, what was subtracted, what waits, and the house meter –
        as numbers and as short plain lines for the card."""
        names = {r["id"]: re.sub(r"\s*\([^)]*\)\s*$", "", str(r.get("navn") or r["id"])).strip() or r["id"]
                 for r in self.parts_list(estimates=False)}
        est = self.est()
        srcs = self.row_sources()
        measured = [r for r, v in srcs.items() if v["ids"]]
        not_measured = [names.get(r, r) for r, v in srcs.items()
                        if not v["ids"] and v.get("fixed_w") is None and not self.no_power(r) and (r in names or r == "lys")]
        calc_kr = sum(E.today(est["acc"].get(r), day)[1] for r in measured if self.calculated(srcs[r]))
        sub_kr = 0.0
        sub_names: list[str] = []
        moved_kr = 0.0
        waiting: list[str] = []
        for r in measured:
            acc = est["acc"].get(r) or {}
            p = acc.get("p")
            lp = acc.get("last_post") or {}
            if p and p.get("day") == day:
                x = E.post_extra(p)[1]
                if p.get("k") == E.KIND_REBOUND and x > 0.005:
                    sub_kr += x
                    sub_names.append(names.get(r, r))
                if p.get("k") == E.KIND_SHIFTED:
                    waiting.append(names.get(r, r))
            if lp.get("day") == day:
                if lp.get("k") == E.KIND_REBOUND and lp.get("extra_kr", 0) > 0.005:
                    sub_kr += min(float(lp["extra_kr"]), float(lp.get("dkr", 0)))
                    sub_names.append(names.get(r, r))
                if lp.get("k") == E.KIND_SHIFTED:
                    moved_kr += float(lp.get("kr") or 0)
        h = est.get("house") or {}
        house = None
        if self.house_source() and h.get("day") == day and float(h.get("b") or 0) >= 0.05:
            house = {"plejer_kwh": round(float(h["b"]), 2), "brugte_kwh": round(float(h["a"]), 2),
                     "forskel_kwh": round(float(h["b"]) - float(h["a"]), 2)}
        kr = float(self.data.get("saved_today") or 0)
        kwh = sum(E.today(a, day)[0] for a in est["acc"].values())
        lines: list[str] = []
        if kr >= 0.005 or kwh >= 0.005:
            lines.append(f"Målt på {len(measured)} enheder i dag: {P.kr(kr)} kr ({_kwh(kwh)} kWh).")
        if calc_kr >= 0.5:
            lines.append(f"Heraf {P.kr(calc_kr)} kr fra lyset, som er regnet ud fra hvor kraftigt lamperne lyser.")
        if sub_kr >= 0.005:
            lines.append(f"Trukket fra: {P.kr(sub_kr)} kr, fordi {_join(dict.fromkeys(sub_names))} brugte ekstra "
                         "strøm bagefter for at indhente.")
        if moved_kr:
            word = "sparet" if moved_kr > 0 else "dyrere"
            lines.append(f"Maskiner, der kørte senere: {P.kr(abs(moved_kr))} kr {word} på prisforskellen.")
        if waiting:
            lines.append(f"Venter på at {_join(waiting)} kører – kun prisforskellen tæller bagefter.")
        if not_measured:
            lines.append(f"Mangler måler, tælles ikke med: {_join(not_measured)}. Vælg en måler eller skriv dens watt "
                         "under Indstillinger.")
        if house:
            diff = house["forskel_kwh"]
            lines.append(f"Hele huset ifølge hovedmåleren, mens der blev sparet: plejer {_kwh(house['plejer_kwh'])} kWh, "
                         f"brugte {_kwh(house['brugte_kwh'])} kWh – {_kwh(abs(diff))} kWh "
                         f"{'mindre' if diff >= 0 else 'mere'}. Enhederne ovenfor: {_kwh(kwh)} kWh.")
        return {"maalt_antal": len(measured), "ikke_maalt": not_measured, "beregnet_kr": round(calc_kr, 2),
                "trukket_fra_kr": round(sub_kr, 2), "flyttet_kr": round(moved_kr, 2), "venter": waiting,
                "hovedmaaler": house, "linjer": lines}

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
            sent |= await self.call("notify", svc, {"title": "Sparetilstand i dag", "message": msg, "data": data}, check=False)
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
        if not d.get("on") or not d.get("profiles_on") or (self.dry_run and not ignore_dry) or d.get("light") == LIGHT_NORMAL:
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

    def fade_s(self) -> float:
        """0.1.0b21: seconds the spare light fades in (setting "Fade ved tænding", default 1)."""
        try:
            v = float(self.number("fade_sek"))
        except (TypeError, ValueError):
            v = 1.0
        v = max(0.0, min(5.0, v))
        return int(v) if v == int(v) else v

    def fade_for(self, lamps: list[str], p: dict[str, Any] | None = None) -> float:
        """Return the room's configured fade (profile) or global 'Fade ved tænding' for all lamps."""
        if isinstance(p, dict) and isinstance(p.get("fade"), (int, float)):
            v = max(0.0, min(5.0, float(p["fade"])))
            return int(v) if v == int(v) else v
        return self.fade_s()

    def _leaf_lights(self, ids: list[str]) -> list[str]:
        """The single lamps behind `ids` (light groups expanded, the groups themselves left out)."""
        out = []
        for e in sorted(self._expand(ids)):
            st = self.hass.states.get(e)
            if e.startswith("light.") and not (st is not None and isinstance(st.attributes.get("entity_id"), (list, tuple))):
                out.append(e)
        return out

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
            conf = list(entry.options.get("lights") or entry.data.get("lights") or [])
            # 0.1.0b24: an AL config may name a light group (e.g. a room group): its members count too
            hit = sorted(self._expand(conf) & want)
            if not hit:
                continue
            for e in er.async_entries_for_config_entry(reg, entry.entry_id):
                if e.domain == "switch" and not any(x in e.entity_id for x in ("adapt_brightness", "adapt_color", "sleep_mode")):
                    out[e.entity_id] = hit
        return out

    async def _al_manual(self, lights: list[str], manual: bool) -> None:
        """Put `lights` under manual control (profiles in use) or hand them back. 0.1.0b24: a lamp that was already
        under manual control before Sparetilstand took it is remembered ("al_manual_before") and left manual when
        it is handed back – exactly as before."""
        held = set(self.data.get("al_manual") or [])
        before = set(self.data.get("al_manual_before") or [])
        for sw, ls in self.al_switches(lights).items():
            if manual:
                st = self.hass.states.get(sw)
                was = st.attributes.get("manual_control") if st is not None else None
                if isinstance(was, (list, tuple)):
                    before |= {x for x in ls if x in was and x not in held}
                send = ls
            else:
                send = [x for x in ls if x not in before]
            if send:
                await self.call("adaptive_lighting", "set_manual_control",
                                {"entity_id": sw, "lights": send, "manual_control": manual}, check=False)
        if manual:
            self.data["al_manual"] = sorted(held | set(lights))
        else:
            self.data["al_manual"] = sorted(held - set(lights))
            before -= self._expand(lights)
        if before:
            self.data["al_manual_before"] = sorted(before)
        else:
            self.data.pop("al_manual_before", None)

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
        if lux is None and p.get("mork", True) and not p.get("altid"):
            # Indoor daylight is independent of the outdoor dusk boundary.
            day_entity = self.options.get("light_day_entity")
            day = self.hass.states.get(day_entity) if day_entity else None
            if day is not None and day.state in ("on", "off"):
                dark = day.state == "off"
            elif sun is not None:
                elevation = sun.attributes.get("elevation")
                if isinstance(elevation, (int, float)):
                    dark = elevation < 3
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
            # Inspect leaves, not a group's any-on state. Explicitly off scene
            # members must not make every presence update replay the preset.
            desired = self.light_guard.scene_targets(scene)
            # 0.1.0b21: no per-lamp targets (a scene with only a light group, a provider scene): its lamps, groups
            # expanded to their leaves – else the group itself – decide whether it must be sent.
            if desired or (desired is not None and not self.light_guard.scene_wants_light(scene)):
                on_members = list(desired)  # (all of its lights meant to be off: nothing to send)
            else:
                on_members = self._leaf_lights(members) or members
            off = [e for e in on_members if (x := self.hass.states.get(e)) is not None and x.state != STATE_ON]
            if off:
                await self._al_manual(members, True)
                await self.call("scene", "turn_on", {"entity_id": scene, "transition": self.fade_for(on_members or members, p)},
                                check=False)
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
            for data in LP.call_groups(p, todo, warm, PROFILE_KELVIN, transition=self.fade_for(todo, p)):
                await self.call("light", "turn_on", data, check=False)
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
        if (values.get("pct") is not None or values.get("lys") is not None) and values.get("lamper") is None:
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

    def _room_candidates(self, area_id: str, area_name: str) -> dict[str, list[dict[str, str]]]:
        """Return Adaptive Lighting switches, presence sensors and light groups relevant to this room for the GUI."""
        tokens = [t for t in re.split(r"[^a-z0-9]+", f"{area_id} {area_name}".lower()) if len(t) >= 3]
        ent_reg = er.async_get(self.hass)
        in_area = {e.entity_id for e in ent_reg.entities.values() if e.area_id == area_id}
        al_out: list[tuple[int, dict[str, str]]] = []
        pr_out: list[tuple[int, dict[str, str]]] = []
        gr_out: list[tuple[int, dict[str, str]]] = []
        for st in self.hass.states.async_all():
            eid = st.entity_id
            low = f"{eid} {st.name or ''}".lower()
            score = 2 if eid in in_area else (1 if any(t in low for t in tokens) else 0)
            if eid.startswith("switch.") and "adaptive_lighting" in eid and not any(
                x in eid for x in ("adapt_brightness", "adapt_color", "sleep_mode", "detect_non_ha")
            ):
                al_out.append((score, {"id": eid, "navn": st.name or eid}))
            elif eid.startswith("binary_sensor.") and (
                st.attributes.get("device_class") in ("occupancy", "motion", "presence")
                or any(k in eid for k in ("presence", "motion", "occupancy"))
            ) and score > 0:
                pr_out.append((score, {"id": eid, "navn": st.name or eid}))
            elif eid.startswith("light.") and isinstance(st.attributes.get("entity_id"), (list, tuple)) and score > 0:
                gr_out.append((score, {"id": eid, "navn": st.name or eid}))
        sort_key = lambda item: (-item[0], item[1]["navn"].lower())
        return {
            "al": [x[1] for x in sorted(al_out, key=sort_key)],
            "presence": [x[1] for x in sorted(pr_out, key=sort_key)],
            "grupper": [x[1] for x in sorted(gr_out, key=sort_key)],
        }

    def al_switch_map(self) -> dict[str, str]:
        """Map every configured Adaptive Lighting switch entity_id -> area_id."""
        out: dict[str, str] = {}
        for area, p in self.profiles().items():
            for sw in p.get("al_switches") or []:
                out[sw] = area
        return out

    def held_rooms(self) -> set[str]:
        """Claude AI 2026-12-08: rooms switched on at the wall (input_boolean.spare_kontakt_<area>)."""
        pre = "input_boolean.spare_kontakt_"
        return {st.entity_id[len(pre):] for st in self.hass.states.async_all("input_boolean")
                if st.entity_id.startswith(pre) and not st.entity_id.startswith(pre + "tilladt_")
                and st.state == STATE_ON}

    def _any_on(self, ids: Any) -> bool:
        return any((st := self.hass.states.get(e)) is not None and st.state == STATE_ON for e in ids)

    async def sync_profile_rooms(self, prev_rooms: set[str], cur_rooms: set[str], startup: bool = False) -> None:
        """Apply presets immediately when rooms enter profile_rooms() (or at HA start), and restore AL when leaving."""
        if self.dry_run:
            return
        prof = self.profiles()
        ent_reg = er.async_get(self.hass)
        enter = cur_rooms if startup else (cur_rooms - prev_rooms)
        leave = set() if startup else (prev_rooms - cur_rooms)

        # Claude AI 2026-12-08: the mode never changes what a room is - an empty or dark room stays as it is (only
        # surplus lamps go off), and a room switched on at the wall is not touched at all.
        held = self.held_rooms()
        for area in sorted(enter):
            p = prof.get(area)
            if not p or area in held:
                continue
            al_sw = [s for s in (p.get("al_switches") or []) if self.hass.states.get(s) is not None]
            for s in al_sw:
                st = self.hass.states.get(s)
                if st and st.state == STATE_ON:
                    await self.call("switch", "turn_off", {"entity_id": s}, check=False)
            pr = [e for e in (p.get("presence") or []) if self.hass.states.get(e) is not None]
            # Room lights from HA area + configured extra groups/lights
            area_l = [e.entity_id for e in ent_reg.entities.values() if e.area_id == area and e.entity_id.startswith("light.")]
            extra_l = self._leaf_lights(list(p.get("all_lights") or [])) + list(p.get("all_lights") or [])
            room_l = list(dict.fromkeys(e for e in area_l + extra_l if self.hass.states.get(e) is not None))
            # Claude AI 2026-12-08: only a presence sensor says a room is in use. A lamp that is on (ambient, or one
            # still being switched off) must never make the start of the mode switch the room's preset on.
            occupied = any(self.hass.states.get(e).state == STATE_ON for e in pr)
            scene = self._room_scene(area, p)
            keep: set[str] = set()
            if scene:
                sc_st = self.hass.states.get(scene)
                raw = [e for e in (sc_st.attributes.get("entity_id") or []) if str(e).startswith("light.")] if sc_st else []
                keep = set(raw) | set(self._leaf_lights(raw))
            else:
                keep = set(p.get("lys") or []) | set(self._leaf_lights(list(p.get("lys") or [])))
            extra_on = []
            lit = self._any_on(keep)
            for e in room_l:
                st = self.hass.states.get(e)
                if st is None or st.state != STATE_ON:
                    continue
                if isinstance(st.attributes.get("entity_id"), (list, tuple)) or st.attributes.get("is_hue_group"):
                    continue
                if re.search(r"(hps_.*_led|_presence_l1|_ap_led|usw_.*_led|kiosk_.*_screen)$", e):
                    continue
                lit = True
                if e not in keep:
                    extra_on.append(e)
            if extra_on:
                await self.call("light", "turn_off", {"entity_id": extra_on, "transition": 1}, check=False)
            if not occupied or not lit:
                continue
            if scene:
                await self.call("scene", "turn_on", {"entity_id": scene, "transition": self.fade_for(list(keep), p)}, check=False)
            else:
                await self.turn_on_room(area)

        if leave and not self.light_blocked():
            for area in sorted(leave):
                p = prof.get(area)
                if not p or area in held:
                    continue
                al_sw = [s for s in (p.get("al_switches") or []) if self.hass.states.get(s) is not None]
                pr = [e for e in (p.get("presence") or []) if self.hass.states.get(e) is not None]
                occupied = any(self.hass.states.get(e).state == STATE_ON for e in pr) if pr else False
                for s in al_sw:
                    st = self.hass.states.get(s)
                    if st and st.state != STATE_ON:
                        await self.call("switch", "turn_on", {"entity_id": s}, check=False)
                # Normal light only where the spare light is showing now; AL itself adapts the other lit lamps.
                scene = self._room_scene(area, p)
                sc_st = self.hass.states.get(scene) if scene else None
                raw = list((sc_st.attributes.get("entity_id") or []) if sc_st else (p.get("lys") or []))
                lit = self._any_on(set(self._leaf_lights(raw)) or raw)
                if occupied and lit and al_sw and self.hass.services.has_service("adaptive_lighting", "apply"):
                    for s in al_sw:
                        await self.call("adaptive_lighting", "apply", {"entity_id": s, "transition": 2, "turn_on_lights": True}, check=False)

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
            aname = area.name if area else a
            lamps = []
            for e, ar_id in sorted(lights.items()):
                if ar_id != a:
                    continue
                st = self.hass.states.get(e)
                lamps.append({"id": e, "navn": st.name if st else e,
                              "gruppe": bool(st and isinstance(st.attributes.get("entity_id"), (list, tuple)))})
            cands = self._room_candidates(a, aname)
            out.append({"rum": a, "navn": aname, "lamper": lamps, "profil": prof.get(a),
                        "aktiv": a in active, "al_kandidater": cands["al"],
                        "presence_kandidater": cands["presence"], "gruppe_kandidater": cands["grupper"]})
        return out

    # ------------------------------------------------------------------ afvigelser (dashboard popup)
    def deviations(self) -> list[dict[str, Any]]:
        """Return active rooms/devices currently deviating from Sparetilstand's schedule, with timestamp."""
        if not self.data.get("on") or self.dry_run:
            return []
        out: list[dict[str, Any]] = []
        reg = ar.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        prof = self.profiles()
        for area in self.profile_rooms():
            p = prof.get(area) or {}
            ar_obj = reg.async_get_area(area)
            aname = ar_obj.name if ar_obj else area
            # 1) Kontakt-override / manuel override / scene-lås
            reasons: list[str] = []
            ts_list: list[str] = []
            sk = self.hass.states.get(f"input_boolean.spare_kontakt_{area}")
            if sk and sk.state == STATE_ON:
                reasons.append("Kontakt-override (fuldt lys)")
                ts_list.append(sk.last_changed.isoformat())
            for alias in {area, "kokken" if area == "kokkenet" else area, "stuen" if area == "stue" else area, "garage" if area == "garagen" else area}:
                ho = self.hass.states.get(f"input_boolean.{alias}_hue_manuel_override")
                if ho and ho.state == STATE_ON:
                    reasons.append("Manuel lys-override")
                    ts_list.append(ho.last_changed.isoformat())
                    break
            sl = self.hass.states.get(f"timer.scene_las_{area}")
            if sl and sl.state in ("active", "paused"):
                reasons.append("Scene-lås aktiv")
                ts_list.append(sl.last_changed.isoformat())
            # 2) Ekstra lamper tændt (som ikke er i sparescenen)
            area_l = [e.entity_id for e in ent_reg.entities.values() if e.area_id == area and e.entity_id.startswith("light.")]
            extra_l = self._leaf_lights(list(p.get("all_lights") or [])) + list(p.get("all_lights") or [])
            room_l = list(dict.fromkeys(e for e in area_l + extra_l if self.hass.states.get(e) is not None))
            scene = self._room_scene(area, p)
            if scene:
                sc_st = self.hass.states.get(scene)
                raw = [e for e in (sc_st.attributes.get("entity_id") or []) if str(e).startswith("light.")] if sc_st else []
                keep = set(raw) | set(self._leaf_lights(raw))
            else:
                keep = set(p.get("lys") or []) | set(self._leaf_lights(list(p.get("lys") or [])))
            extra_names: list[str] = []
            for e in room_l:
                if e in keep:
                    continue
                st = self.hass.states.get(e)
                if st is None or st.state != STATE_ON:
                    continue
                if isinstance(st.attributes.get("entity_id"), (list, tuple)) or st.attributes.get("is_hue_group"):
                    continue
                if re.search(r"(hps_.*_led|_presence_l1|_ap_led|usw_.*_led|kiosk_.*_screen)$", e):
                    continue
                extra_names.append(st.name or e)
                ts_list.append(st.last_changed.isoformat())
            if extra_names and not reasons:
                reasons.append(f"Ekstra lys tændt ({', '.join(extra_names[:3])}{'…' if len(extra_names) > 3 else ''})")
            if reasons:
                out.append({
                    "id": f"rum:{area}",
                    "type": "rum",
                    "navn": aname,
                    "grund": " · ".join(reasons),
                    "siden": max(ts_list) if ts_list else None,
                })
        # 3) Manuelt overstyrede / frigivne enheder
        ov = self.data.get("overstyret") or {}
        rel = self.data.get("released") or {}
        seen_ids: set[str] = set()
        for eid, ts in list(ov.items()):
            seen_ids.add(eid)
            st = self.hass.states.get(eid)
            if st is None or st.state in ("off", "unavailable", "unknown"):
                continue
            raw_t = ts.get("t") if isinstance(ts, dict) else ts
            person = ts.get("person", True) if isinstance(ts, dict) else True
            siden = (
                datetime.fromtimestamp(float(raw_t), dt_util.get_default_time_zone()).isoformat()
                if isinstance(raw_t, (int, float))
                else st.last_changed.isoformat()
            )
            out.append({
                "id": f"del:{eid}",
                "type": "enhed",
                "navn": st.name or eid,
                "grund": "Tændt manuelt af en person" if person else "Tændt udefra",
                "siden": siden,
            })
        for rid, info in list(rel.items()):
            if rid in seen_ids:
                continue
            eid = rid.split(":", 1)[1] if ":" in rid else rid
            st = self.hass.states.get(eid)
            ts = info.get("t") if isinstance(info, dict) else None
            siden = datetime.fromtimestamp(float(ts), dt_util.get_default_time_zone()).isoformat() if isinstance(ts, (int, float)) else (st.last_changed.isoformat() if st else None)
            out.append({
                "id": f"del:{rid}",
                "type": "enhed",
                "navn": st.name if st else eid,
                "grund": "Frigivet manuelt («Tænd igen»)",
                "siden": siden,
            })
        return out

    async def restore_deviation(self, item_id: str) -> None:
        """Restore one or all deviating rooms/devices back to Sparetilstand control."""
        targets = [d["id"] for d in self.deviations()] if item_id == "alle" else [item_id]
        run_engine = False
        for tid in targets:
            if tid.startswith("rum:"):
                area = tid[4:]
                for ent in (f"input_boolean.spare_kontakt_{area}",):
                    if self.hass.states.get(ent) is not None:
                        await self.call("input_boolean", "turn_off", {"entity_id": ent}, check=False)
                for alias in {area, "kokken" if area == "kokkenet" else area, "stuen" if area == "stue" else area, "garage" if area == "garagen" else area}:
                    ho = f"input_boolean.{alias}_hue_manuel_override"
                    if self.hass.states.get(ho) is not None:
                        await self.call("input_boolean", "turn_off", {"entity_id": ho}, check=False)
                for tm in (f"timer.spare_kontakt_{area}", f"timer.scene_las_{area}"):
                    if self.hass.states.get(tm) is not None:
                        await self.call("timer", "cancel", {"entity_id": tm}, check=False)
                await self.sync_profile_rooms(set(), {area}, startup=True)
            elif tid.startswith("del:"):
                rid = tid[4:]
                eid = rid.split(":", 1)[1] if ":" in rid else rid
                ov = dict(self.data.get("overstyret") or {})
                ov.pop(rid, None)
                ov.pop(eid, None)
                self.data["overstyret"] = ov
                rel = dict(self.data.get("released") or {})
                rel.pop(rid, None)
                rel.pop(eid, None)
                self.data["released"] = rel
                self.save()
                run_engine = True
        if run_engine:
            self.request_run("gendan_afvigelse")
        self.notify_entities()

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
        from .prepare import cheap_at  # noqa: PLC0415

        cheap_now = cheap_at(self.slots, self.plan.get("dyre") or [], self.number("pris_graense"), now)
        window = bool(d.get("preheat_on")) and not d["on"] and nxt is not None and nxt - hours * 3600 <= now and cheap_now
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
            if self.simulating:
                self.log(f"(prøvekørsel) ville forvarme: {c} {t} → {new} °C før kl. {datetime.fromtimestamp(nxt, dt_util.get_default_time_zone()).strftime('%H.%M')}")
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

