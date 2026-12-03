"""0.1.0b21: back-calculation for rows whose meter is calculated (Powercalc) and still has little or no history.

A Powercalc sensor made today has no statistics, so the row has no "usual use" and today's saving is 0. But the
sensor only turns the lamp's (or screen's) on/off and brightness into watts with a fixed rule, and that rule is in
its config entry. So the same numbers can be worked out backwards from the recorder's state history of the lamp:

  * the 14-day baseline: kWh per hour from the history, for the hours before the meter's own statistics begin
    (the meter's statistics win from its first full hour; in a group each member is handled on its own, so an old
    member with years of statistics keeps them and only the new lamps are back-calculated);
  * today's open session: the part of the period before the session started (it could not start without a
    baseline), measured from the history before the meter's first reading and from the meter after it.

Only Powercalc's "fixed" and "linear" modes are worked out (with standby power, standby when on, multiply factor,
calibrate list, gamma and power curve). Anything else (a library profile/LUT, a template, a playbook, a composite,
a YAML sensor) is left alone: such a row keeps waiting for its own history, exactly as before.

The pure math is first (easy to test); the Home Assistant part (config entries, registry, recorder) is at the end.
"""

from __future__ import annotations

import json
import logging
import time
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping
from datetime import timedelta
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import estimate as E
from .const import BASELINE_DAYS

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

HOUR = E.HOUR
DOMAIN_PC = "powercalc"
MODES = ("fixed", "linear")
OFF_STATES = {"off", "standby", "unavailable", "unknown"}
OFF_BY_DOMAIN = {"device_tracker": {"not_home"}}
LINEAR_ATTR = {"light": "brightness", "fan": "percentage", "media_player": "volume_level"}
DUMMY = "sensor.dummy"
ENERGY_UNITS = {"kWh": 1.0, "Wh": 0.001, "MWh": 1000.0}
POWER_UNITS = {"W": 1.0, "kW": 1000.0}
# Config keys that change the watts in a way this module does not model: leave the row alone.
UNSUPPORTED_KEYS = ("power_template", "playbook", "composite", "multi_switch", "wled", "lut", "value_entity")
NOT_METER = ("daily", "weekly", "monthly", "yearly", "hourly", "standby", "cost", "_dag", "maaned")


# ---------------------------------------------------------------------------------------------- model
def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _points(raw: Any) -> list[list[float]] | None:
    """Powercalc calibrate / power curve: ["0 -> 0.5", ...], {0: 0.5}, or [{"value": 0, "power": 0.5}]."""
    out: list[list[float]] = []
    if isinstance(raw, Mapping):
        raw = [f"{k} -> {v}" for k, v in raw.items()]
    for item in raw or []:
        if isinstance(item, Mapping):
            a, b = _num(item.get("value")), _num(item.get("power"))
        else:
            parts = str(item).split("->")
            a, b = (_num(parts[0]), _num(parts[1])) if len(parts) == 2 else (None, None)
        if a is None or b is None:
            return None
        out.append([a, b])
    return sorted(out) if out else None


def leaf_model(data: Mapping[str, Any]) -> dict[str, Any] | None:
    """The watts rule of one Powercalc virtual power sensor (its config entry data), or None when it is a mode this
    module does not work out. The result is plain JSON (it is used as a cache key)."""
    src = data.get("entity_id")
    mode = data.get("mode")
    if not isinstance(src, str) or "." not in src or mode not in MODES:
        return None
    if any(data.get(k) for k in UNSUPPORTED_KEYS):
        return None
    m: dict[str, Any] = {"src": src, "dom": src.split(".", 1)[0], "mode": mode}
    for key, name in (("standby_power", "sb"), ("standby_power_on", "sbon")):
        raw = data.get(key)
        v = _num(raw) if raw is not None else 0.0
        if v is None:
            return None  # a template
        m[name] = v
    mul = data.get("multiply_factor")
    if mul is not None and _num(mul) is None:
        return None
    m["mul"] = _num(mul)
    m["mulsb"] = bool(data.get("multiply_factor_standby"))
    unav = data.get("unavailable_power")
    m["unav"] = _num(unav) if unav is not None else None
    if mode == "fixed":
        cfg = data.get("fixed") or {}
        p = cfg.get("power")
        if p is not None and _num(p) is None:
            return None
        sp = cfg.get("states_power") or {}
        if not isinstance(sp, Mapping) or any(_num(v) is None for v in sp.values()):
            return None
        if p is None and not sp:
            return None
        m["w"] = _num(p)
        m["sp"] = {str(k): float(v) for k, v in sp.items()}
        return m
    cfg = data.get("linear") or {}
    attr = cfg.get("attribute") or LINEAR_ATTR.get(m["dom"])
    if not attr:
        return None
    cal = _points(cfg.get("calibrate"))
    if cal is None:
        hi = _num(cfg.get("max_power"))
        if hi is None:
            return None
        lo = _num(cfg.get("min_power")) or m["sb"] or 0.0
        cal = [[0.0, lo], [255.0 if m["dom"] == "light" else 100.0, hi]]
    m["attr"] = attr
    m["cal"] = cal
    gamma = cfg.get("gamma_curve")
    m["gamma"] = _num(gamma) if gamma else None
    m["curve"] = _points(cfg.get("power_curve")) if cfg.get("power_curve") else None
    return m


def _curve(m: dict[str, Any], rel: float) -> float:
    if m.get("gamma"):
        return rel if rel < 0 else rel ** float(m["gamma"])
    pts = m.get("curve")
    if pts:
        if rel <= pts[0][0]:
            return pts[0][1]
        if rel >= pts[-1][0]:
            return pts[-1][1]
        i = bisect_left([p[0] for p in pts], rel)
        (x0, y0), (x1, y1) = pts[i - 1], pts[i]
        return y0 + (y1 - y0) * (rel - x0) / (x1 - x0)
    return rel


def _linear(m: dict[str, Any], attrs: Mapping[str, Any]) -> float:
    cal = m["cal"]
    raw = attrs.get(m["attr"])
    if raw is None:
        value = cal[-1][0]  # on without a value (e.g. just switched on): full, as the lamp's top point
    elif m["attr"] == "volume_level":
        value = 0.0 if attrs.get("is_volume_muted") is True else float(int(float(raw) * 100))
    else:
        value = float(int(float(raw)))
        if m["attr"] == "brightness":
            value = min(value, 255.0)
    if value < cal[0][0] or value > cal[-1][0]:
        lo, hi = cal[0], cal[-1]
    else:
        i = min(max(bisect_right([p[0] for p in cal], value), 1), len(cal) - 1)
        lo, hi = cal[i - 1], cal[i]
    if hi[0] == lo[0]:
        return hi[1]
    return (hi[1] - lo[1]) * _curve(m, (value - lo[0]) / (hi[0] - lo[0])) + lo[1]


def power_w(m: dict[str, Any], state: str | None, attrs: Mapping[str, Any] | None = None) -> float:
    """Watts of the Powercalc sensor for one state of its source entity (Powercalc's own rules)."""
    attrs = attrs or {}
    if state == "unavailable" and m.get("unav") is not None:
        return float(m["unav"])
    off = state is None or state in OFF_STATES or state in OFF_BY_DOMAIN.get(m["dom"], set())
    if m["dom"] == "media_player" and m["mode"] == "linear" and state != "playing":
        off = True
    sp = m.get("sp") or {}
    if off:
        v = sp[state] if m["mode"] == "fixed" and "off" in sp and state in sp else float(m.get("sb") or 0.0)
        return v * m["mul"] if m.get("mulsb") and m.get("mul") is not None else v
    if m["mode"] == "fixed":
        v = sp.get(str(state))
        if v is None:
            for key, w in sp.items():
                if "|" in key:
                    a, val = key.split("|", 1)
                    if str(attrs.get(a)) == val:
                        v = w
                        break
        if v is None:
            v = m.get("w")
        if v is None:
            return float(m.get("sb") or 0.0)
    else:
        v = _linear(m, attrs)
    if m.get("mul") is not None:
        v *= float(m["mul"])
    return v + float(m.get("sbon") or 0.0)


Change = tuple[float, str | None, Mapping[str, Any]]


def segments(m: dict[str, Any], changes: Iterable[Change], start: float, end: float) -> list[tuple[float, float, float]]:
    """[(a, b, W)] inside [start, end] from the source entity's state history (sorted or not). Time before the
    first known state is left out (unknown, not 0)."""
    ch = sorted(((float(t), s, a or {}) for t, s, a in changes), key=lambda x: x[0])
    out: list[tuple[float, float, float]] = []
    for i, (t, s, a) in enumerate(ch):
        nxt = ch[i + 1][0] if i + 1 < len(ch) else end
        lo, hi = max(t, start), min(nxt, end)
        if hi > lo:
            out.append((lo, hi, power_w(m, s, a)))
    return out


def known_from(changes: Iterable[Change], start: float) -> float | None:
    ts = [float(t) for t, _s, _a in changes]
    return max(min(ts), start) if ts else None


def calc_between(m: dict[str, Any], changes: list[Change], a: float, b: float) -> float | None:
    """kWh from a to b by the watts rule, None when the history does not reach back to a."""
    if b <= a:
        return 0.0
    k = known_from(changes, a)
    if k is None or k > a + 1:
        return None
    return sum((y - x) * w for x, y, w in segments(m, changes, a, b)) / HOUR / 1000.0


def calc_hourly(m: dict[str, Any], changes: list[Change], start: float, end: float) -> dict[float, float]:
    """{hour start: kWh} for the whole hours in [start, end] that the history covers."""
    out: dict[float, float] = {}
    k = known_from(changes, start)
    if k is None:
        return out
    for x, y, w in segments(m, changes, start, end):
        h = x - x % HOUR
        while h < y:
            a, b = max(x, h), min(y, h + HOUR)
            if b > a:
                out[h] = out.get(h, 0.0) + (b - a) * w / HOUR / 1000.0
            h += HOUR
    first = k if k % HOUR == 0 else k - k % HOUR + HOUR
    return {h: round(v, 6) for h, v in out.items() if h >= first and h + HOUR <= end}


# ---------------------------------------------------------------------------------------------- meters
def readings(changes: Iterable[Change], energy: bool) -> list[tuple[float, float]]:
    """Numeric meter readings [(ts, kWh or W)] from a sensor's state history (units converted)."""
    out: list[tuple[float, float]] = []
    for t, s, a in sorted(changes, key=lambda x: float(x[0])):
        v = _num(s)
        if v is None:
            continue
        unit = (a or {}).get("unit_of_measurement")
        out.append((float(t), v * ((ENERGY_UNITS if energy else POWER_UNITS).get(unit, 1.0))))
    return out


def meter_between(read: list[tuple[float, float]], energy: bool, a: float, b: float) -> float | None:
    """kWh the meter shows from a to b (an energy meter's rise, a reset counted from 0; a power meter integrated).
    None when it has no reading at or before a."""
    if b <= a:
        return 0.0
    if not read or read[0][0] > a:
        return None
    i = max(bisect_right([t for t, _ in read], a) - 1, 0)
    if energy:
        prev = read[i][1]
        tot = 0.0
        for t, v in read[i + 1:]:
            if t > b:
                break
            tot += v - prev if v >= prev else v
            prev = v
        return tot
    tot = 0.0
    for j in range(i, len(read)):
        t, w = read[j]
        nxt = read[j + 1][0] if j + 1 < len(read) else b
        lo, hi = max(t, a), min(nxt, b)
        if hi > lo:
            tot += max(w, 0.0) * (hi - lo) / HOUR / 1000.0
        if nxt >= b:
            break
    return tot


# ---------------------------------------------------------------------------------------------- combining
def meter_hour(meter: dict[str, Any], h: float) -> tuple[float | None, bool]:
    """kWh of one row meter in the hour starting at h: its own statistics from its first full hour, before that the
    sum of its parts (each part's own statistics, else worked out from history). (kWh or None, worked out?)"""
    real, first = meter.get("real") or {}, meter.get("first")
    if h in real and (meter.get("old") or (first is not None and h > first)):
        return real[h], False
    if first is not None and h > first:
        return None, False  # a gap in the meter's own statistics (HA was down): not guessed
    leaves = meter.get("leaves") or []
    if not leaves:
        return None, False
    tot, calc = 0.0, False
    for lf in leaves:
        lr, lfirst = lf.get("real") or {}, lf.get("first")
        if h in lr and (lf.get("old") or (lfirst is not None and h > lfirst)):
            tot += lr[h]
        elif (lfirst is None or h <= lfirst) and h in (lf.get("calc") or {}):
            tot += lf["calc"][h]
            calc = True
        else:
            return None, False
    return tot, calc


def combine_hours(meters: list[dict[str, Any]], hours: Iterable[float],
                  exclude: Iterable[Iterable[float]] = ()) -> tuple[dict[float, float], int]:
    """{hour: kWh} for a row (all its meters must have the hour) and how many hours were worked out from history."""
    exclude = [tuple(x) for x in exclude]
    out: dict[float, float] = {}
    n_calc = 0
    for h in hours:
        if exclude and E.interval_overlaps(h, h + HOUR, exclude):
            continue
        tot, calc = 0.0, False
        for m in meters:
            v, c = meter_hour(m, h)
            if v is None:
                break
            tot += v
            calc |= c
        else:
            out[h] = round(tot, 6)
            n_calc += calc
    return out, n_calc


def _leaf_between(lf: dict[str, Any], a: float, b: float) -> tuple[float | None, bool]:
    read = lf.get("read") or []
    t1 = read[0][0] if read else float("inf")
    if t1 <= a:
        return meter_between(read, lf.get("energy", True), a, b), False
    if not lf.get("model"):
        return None, False
    v = calc_between(lf["model"], lf.get("changes") or [], a, min(b, t1))
    if v is None:
        return None, False
    if t1 < b:
        rest = meter_between(read, lf.get("energy", True), t1, b)
        if rest is None:
            return None, False
        v += rest
    return v, True


def measured_between(meters: list[dict[str, Any]], a: float, b: float) -> tuple[float | None, bool]:
    """kWh the row used from a to b: each meter's own readings, and before its first reading the sum of its parts
    (their own readings, else worked out from the lamps' history). (kWh or None, worked out?)"""
    tot, calc = 0.0, False
    for m in meters:
        read = m.get("read") or []
        t1 = read[0][0] if read else float("inf")
        if t1 <= a:
            v = meter_between(read, m.get("energy", True), a, b)
            if v is None:
                return None, False
            tot += v
            continue
        cut = min(b, t1)
        for lf in m.get("leaves") or [None]:
            if lf is None:
                return None, False
            v, c = _leaf_between(lf, a, cut)
            if v is None:
                return None, False
            tot += v
            calc |= c
        if t1 < b:
            v = meter_between(read, m.get("energy", True), t1, b)
            if v is None:
                return None, False
            tot += v
    return tot, calc


def gap_values(meters: list[dict[str, Any]], prof: dict[str, float] | None, slots: Iterable[Any], start: float,
               end: float, tz: Any, price_of: Any, fallback_price: float) -> dict[str, float] | None:
    """Baseline and measured (kWh, kr) from start to end, per price slot, as tick() would have counted them.
    None when the use in some part of the time cannot be known."""
    if not prof or end <= start:
        return None
    cuts = {start, end}
    for s in slots:
        for x in (float(s.s), float(s.e)):
            if start < x < end:
                cuts.add(x)
    t = start - start % HOUR + HOUR
    while t < end:
        cuts.add(t)  # the baseline changes by the hour
        t += HOUR
    pts = sorted(cuts)
    b = a = bk = ak = 0.0
    calc = False
    for x, y in pairwise(pts):
        base = E.kwh_per_hour(prof, x, tz)
        if base is None:
            continue
        act, c = measured_between(meters, x, y)
        if act is None:
            return None
        price = next((float(s.p) for s in slots if float(s.s) <= x < float(s.e)), None)
        p = price_of(fallback_price if price is None else price)
        k = base * (y - x) / HOUR
        b += k
        a += act
        bk += k * p
        ak += act * p
        calc |= c
    return {"b": b, "a": a, "bk": bk, "ak": ak, "calc": calc}


# ---------------------------------------------------------------------------------------------- Home Assistant
def _entry_meter(hass: HomeAssistant, entry: Any) -> str | None:
    """The energy sensor of a Powercalc config entry (kWh, not a daily/standby meter)."""
    hint = (entry.data or {}).get("_energy_entity")
    if isinstance(hint, str) and hass.states.get(hint) is not None:
        return hint
    reg = er.async_get(hass)
    best = None
    for ent in er.async_entries_for_config_entry(reg, entry.entry_id):
        if ent.domain != "sensor" or any(w in ent.entity_id for w in NOT_METER):
            continue
        st = hass.states.get(ent.entity_id)
        unit = st.attributes.get("unit_of_measurement") if st else None
        energy = unit in ENERGY_UNITS or (ent.original_device_class or ent.device_class) == "energy"
        if energy and (best is None or len(ent.entity_id) < len(best)):
            best = ent.entity_id
    return best


def entry_leaves(hass: HomeAssistant, entry: Any, depth: int = 0) -> list[dict[str, Any]] | None:
    """The parts of a Powercalc config entry: [{"model": watts rule or None, "meter": its energy sensor or None}].
    A group gives its members (sub groups too). None for something this module cannot follow."""
    if entry is None or depth > 4:
        return None
    data = {**(entry.data or {}), **(entry.options or {})}
    kind = data.get("sensor_type", "virtual_power")
    if kind == "virtual_power":
        model = leaf_model(data)
        meter = _entry_meter(hass, entry)
        if model is None and meter is None:
            return None
        return [{"model": model, "meter": meter}]
    if kind != "group" or data.get("group_type", "custom") != "custom":
        return None
    if data.get("group_member_devices") or data.get("area") or data.get("include"):
        return None  # members found at run time: not followed
    out: list[dict[str, Any]] = []
    for eid in list(data.get("group_member_sensors") or []) + list(data.get("sub_groups") or []):
        sub = entry_leaves(hass, hass.config_entries.async_get_entry(eid), depth + 1)
        if sub is None:
            return None
        out += sub
    for ent_id in data.get("group_energy_entities") or []:
        sub = meter_leaves(hass, ent_id, depth + 1)
        out += sub if sub is not None else [{"model": None, "meter": ent_id}]  # a real meter in the group
    if data.get("group_power_entities") and not data.get("group_energy_entities") and not out:
        return None
    seen: set[str] = set()
    uniq = []
    for lf in out:
        key = json.dumps(lf, sort_keys=True)
        if key not in seen:
            seen.add(key)
            uniq.append(lf)
    return uniq or None


def meter_leaves(hass: HomeAssistant, meter_id: str, depth: int = 0) -> list[dict[str, Any]] | None:
    """Parts of a row's meter when it is calculated by Powercalc (also a plain group of Powercalc sensors)."""
    if depth > 4:
        return None
    reg = er.async_get(hass)
    ent = reg.async_get(meter_id)
    if ent is not None and ent.platform == DOMAIN_PC:
        if not ent.config_entry_id:
            return None  # made in YAML: no rule to read
        return entry_leaves(hass, hass.config_entries.async_get_entry(ent.config_entry_id), depth)
    st = hass.states.get(meter_id)
    members = None
    if st is not None:
        members = st.attributes.get("entity_id") or st.attributes.get("entities")
    if isinstance(members, (list, tuple)) and members:
        out: list[dict[str, Any]] = []
        for x in members:
            sub = meter_leaves(hass, x, depth + 1) if isinstance(x, str) else None
            if sub is None:
                return None
            out += sub
        return out or None
    return None


def what_text(part: str, leaves: list[dict[str, Any]]) -> str:
    """Plain Danish: what the numbers were worked out from."""
    calc = [lf for lf in leaves if lf.get("model")]
    if part == "skaerm":
        return "beregnet ud fra skærmens historik" if len(calc) <= 1 else "beregnet ud fra skærmenes historik"
    if calc and all(lf["model"]["dom"] == "light" for lf in calc):
        return "beregnet ud fra lampens historik" if len(calc) == 1 and part != "lys" else \
            "beregnet ud fra lampernes historik"
    return "beregnet ud fra enhedens historik"


async def read_history(hass: HomeAssistant, ids: Iterable[str], start: float, end: float) -> dict[str, list[Change]]:
    """State history (every change, also of attributes such as brightness) with the state at start."""
    ids = sorted(set(ids))
    if not ids:
        return {}
    from homeassistant.components.recorder import get_instance, history  # noqa: PLC0415

    s, e = dt_util.utc_from_timestamp(start), dt_util.utc_from_timestamp(end)

    def _read() -> dict[str, list[Any]]:
        return history.get_significant_states(hass, s, e, ids, None, True, False, False, False)

    res = await get_instance(hass).async_add_executor_job(_read)
    keep = {"brightness", "percentage", "volume_level", "is_volume_muted", "unit_of_measurement"}
    out: dict[str, list[Change]] = {}
    for eid in ids:
        rows = []
        for st in res.get(eid, []) or []:
            if isinstance(st, dict):
                ts = st.get("last_updated") or st.get("last_changed")
                ts = dt_util.parse_datetime(ts).timestamp() if isinstance(ts, str) else float(ts or start)
                rows.append((ts, st.get("state"), {k: v for k, v in (st.get("attributes") or {}).items() if k in keep}))
            else:
                rows.append((st.last_updated.timestamp(), st.state,
                             {k: v for k, v in st.attributes.items() if k in keep}))
        out[eid] = rows
    return out


class Backfill:
    """Per engine: which rows are calculated, the hours already worked out (cache) and what to show on the rows."""

    def __init__(self, eng: Any) -> None:
        self.eng = eng
        self.cache: dict[str, dict[str, Any]] = {}  # model key -> {"to": ts, "h": {hour: kWh}}
        self.rows: dict[str, str] = {}  # row -> plain text, for rows where history was worked out in the baseline
        self.leaves: dict[str, dict[str, list[dict[str, Any]] | None]] = {}

    def row_leaves(self, src: dict[str, Any]) -> dict[str, list[dict[str, Any]] | None]:
        hass = self.eng.hass
        return {m: meter_leaves(hass, m) for m in src.get("ids") or []}

    def calculated_rows(self, srcs: dict[str, dict[str, Any]]) -> dict[str, dict[str, list[dict[str, Any]] | None]]:
        """Rows with at least one meter that has a watts rule to work out."""
        out = {}
        for row, src in srcs.items():
            lv = self.row_leaves(src)
            if any(any(lf.get("model") for lf in (v or [])) for v in lv.values()):
                out[row] = lv
        self.leaves = out
        return out

    # ---------------------------------------------------------------- baseline
    async def baseline_rows(self, srcs: dict[str, dict[str, Any]], stats: dict[str, list[dict]], start: float,
                            end: float) -> dict[str, list[dict[str, Any]]]:
        """Per calculated row whose meters miss history in the window: the meter descriptions for combine_hours()."""
        eng = self.eng
        rows = self.calculated_rows(srcs)
        if not rows:
            self.rows = {}
            return {}
        leaf_meters = {lf["meter"] for lv in rows.values() for v in lv.values() for lf in (v or []) if lf.get("meter")}
        extra = leaf_meters - set(stats)
        if extra:
            try:
                stats = {**stats, **await eng._stats(extra, timedelta(days=BASELINE_DAYS), "hour", {"change"})}  # noqa: SLF001
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Sparetilstand: could not read the parts' statistics", exc_info=True)
        out: dict[str, list[dict[str, Any]]] = {}
        want: dict[str, dict[str, Any]] = {}
        for row, lv in rows.items():
            src = srcs[row]
            meters = []
            need = False
            for m in src["ids"]:
                real = E.hourly_rows({m: stats.get(m, [])}, {m: src["kind"]})
                first = min(real) if real else None
                old = first is not None and first <= start + HOUR
                desc = {"real": real, "first": first, "old": old, "leaves": []}
                if not old:
                    for lf in lv.get(m) or []:
                        lreal = E.hourly_rows({lf["meter"]: stats.get(lf["meter"], [])}, {lf["meter"]: "energy"}) \
                            if lf.get("meter") else {}
                        lfirst = min(lreal) if lreal else None
                        lold = lfirst is not None and lfirst <= start + HOUR
                        d = {"real": lreal, "first": lfirst, "old": lold, "model": lf.get("model")}
                        if lf.get("model") and not lold:
                            want[json.dumps(lf["model"], sort_keys=True)] = lf["model"]
                            need = True
                        desc["leaves"].append(d)
                meters.append(desc)
            if need:
                out[row] = meters
        if not out:
            self.rows = {}
            return {}
        await self._fill_cache(want, start, end)
        for meters in out.values():
            for m in meters:
                for d in m["leaves"]:
                    if d.get("model"):
                        d["calc"] = self.cache.get(json.dumps(d["model"], sort_keys=True), {}).get("h", {})
        return out

    async def _fill_cache(self, want: dict[str, dict[str, Any]], start: float, end: float) -> None:
        """Work out the hours of each lamp from its history; hours already worked out are kept (they do not change)."""
        frm: dict[str, float] = {}
        for key in want:
            c = self.cache.get(key)
            if c:
                c["h"] = {h: v for h, v in c["h"].items() if h >= start - HOUR}
            frm[key] = max(start, float(c["to"])) if c else start
        lo = min(frm.values())
        if lo >= end - 1:
            return
        hist = await read_history(self.eng.hass, {m["src"] for m in want.values() if m["src"] != DUMMY}, lo, end)
        for key, m in want.items():
            changes = [(frm[key], "on", {})] if m["src"] == DUMMY else hist.get(m["src"]) or []
            got = calc_hourly(m, changes, frm[key], end)
            c = self.cache.setdefault(key, {"to": start, "h": {}})
            c["h"].update(got)
            if got:
                c["to"] = max(got) + HOUR

    # ---------------------------------------------------------------- today's open session
    async def fill_sessions(self, force: bool = False) -> list[str]:
        """Count the time today in which a calculated row was already saving but could not be counted (it had no
        baseline then). The part right before the open session is put in front of it (or opens it); earlier parts
        (before a session that was counted today) are counted as finished sessions. force: work it out again.
        Returns the rows that were filled."""
        eng = self.eng
        if eng.dry_run or not eng.data.get("on"):
            return []
        day = dt_util.now().date().isoformat()
        midnight = dt_util.start_of_local_day().timestamp()
        srcs = eng.row_sources()
        active = eng.active_rows()
        est = eng.est()
        bfs = est.setdefault("bf", {})
        for row in [r for r, v in bfs.items() if v.get("day") != day]:
            bfs.pop(row)
        todo: dict[str, tuple[float, dict[str, list[dict[str, Any]] | None]]] = {}
        for row, src in srcs.items():
            if row not in active or not src.get("ids") or not eng.baselines.get(row):
                continue
            lv = self.leaves.get(row) or self.row_leaves(src)
            if not any(any(lf.get("model") for lf in (v or [])) for v in lv.values()):
                continue
            acc = est["acc"].get(row) or {}
            if acc.get("p") or (acc.get("s") and acc.get("day") not in (day, "", None)):
                continue  # a window after a session, or yesterday's session that tick() has not rolled yet
            if force:
                self._undo(row, acc, est)
            since = eng.save_since(row, src)
            if since is None:
                continue
            todo[row] = (max(since, midnight), lv)
        if not todo:
            return []
        ids: set[str] = set()
        for row, (_since, lv) in todo.items():
            ids |= set(srcs[row]["ids"])
            for v in lv.values():
                for lf in v or []:
                    if lf.get("meter"):
                        ids.add(lf["meter"])
                    if lf.get("model") and lf["model"]["src"] != DUMMY:
                        ids.add(lf["model"]["src"])
        hist = await read_history(eng.hass, ids, min(s for s, _ in todo.values()), time.time())
        now = time.time()
        tz = dt_util.get_default_time_zone()
        cop, dh = eng.heat_costs()
        done = []
        for row, (since, lv) in todo.items():
            src = srcs[row]
            acc = est["acc"].setdefault(row, E.new_acc())
            sess = acc.get("s")
            end = float(sess.get("start", sess["ts"])) if sess else now  # a tick may have opened it meanwhile
            pieces = [p for p in uncovered(since, end, est["hist"].get(row, [])) if p[1] - p[0] >= 60]
            if not pieces:
                continue
            kind = eng.savings_kind(row, src)
            energy = src["kind"] == "energy"
            meters = []
            for m in src["ids"]:
                leaves = []
                for lf in lv.get(m) or []:
                    mdl = lf.get("model")
                    if mdl and mdl["src"] == DUMMY:
                        changes: list[Change] = [(since, "on", {})]
                    else:
                        changes = hist.get(mdl["src"], []) if mdl else []
                    leaves.append({"model": mdl, "changes": changes, "energy": True,
                                   "read": readings(hist.get(lf["meter"], []), True) if lf.get("meter") else []})
                meters.append({"read": readings(hist.get(m, []), energy), "energy": energy, "leaves": leaves})

            def price_of(p: float, src: dict[str, Any] = src) -> float:
                return E.effective_price(p, eng.heat_replaced(src), cop, dh)

            info = bfs.get(row) or {"day": day, "closed": []}
            calc = False
            for a, b in pieces:
                vals = gap_values(meters, eng.baselines.get(row), eng.slots, a, b, tz, price_of, eng.price_now())
                if not vals:
                    continue
                if b >= end - 1:
                    E.prepend_session(acc, day, a, b, vals, eng.meter_reading(src), now, kind)
                elif kind == E.KIND_PLAIN:
                    kwh, kr = E.add_closed(acc, day, vals)
                    est["hist"].setdefault(row, []).append([round(a), round(b)])
                    info["closed"].append({"a": round(a), "b": round(b), "kwh": round(kwh, 5), "kr": round(kr, 5)})
                else:
                    continue
                calc |= bool(vals["calc"])
                if row not in done:
                    done.append(row)
            if calc or info.get("tekst"):
                lvs = [lf for v in lv.values() for lf in (v or [])]
                info["tekst"] = what_text(src["part"], lvs)
            if row in done:
                info["fra"] = round(min(p[0] for p in pieces))
                bfs[row] = info
        if done:
            eng.save()
        return done

    def _undo(self, row: str, acc: dict[str, Any], est: dict[str, Any]) -> None:
        """Take what was worked out for the row today out again (before working it out once more)."""
        info = (est.get("bf") or {}).pop(row, None) or {}
        hist = est["hist"].get(row, [])
        for c in info.get("closed") or []:
            E.remove_closed(acc, float(c["kwh"]), float(c["kr"]))
            if [c["a"], c["b"]] in hist:
                hist.remove([c["a"], c["b"]])
        if acc.get("s"):
            E.undo_backfill(acc["s"])


def uncovered(start: float, end: float, taken: Iterable[Iterable[float]]) -> list[tuple[float, float]]:
    """The parts of [start, end) not inside any of the `taken` spans."""
    out = [(start, end)] if end > start else []
    for x in taken:
        a, b = (float(v) for v in x)
        nxt = []
        for lo, hi in out:
            if b <= lo or a >= hi:
                nxt.append((lo, hi))
                continue
            if a > lo:
                nxt.append((lo, a))
            if b < hi:
                nxt.append((b, hi))
        out = nxt
    return out

SERVICE = "genberegn_besparelse"


def ensure_service(hass: HomeAssistant) -> None:
    """The service that works the calculated rows out again (registered once, for every Sparetilstand entry)."""
    import voluptuous as vol  # noqa: PLC0415
    from homeassistant.config_entries import ConfigEntryState  # noqa: PLC0415

    from .const import DOMAIN  # noqa: PLC0415

    if hass.services.has_service(DOMAIN, SERVICE):
        return

    async def _run(_call: Any) -> None:
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is not ConfigEntryState.LOADED:
                continue
            eng = getattr(entry, "runtime_data", None)
            if eng is not None and hasattr(eng, "async_recalc_savings"):
                await eng.async_recalc_savings()

    hass.services.async_register(DOMAIN, SERVICE, _run, schema=vol.Schema({}))
