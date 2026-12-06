"""Price parsing and the plan rule. Pure functions (no Home Assistant objects) so they are easy to test.

The rule is the same as the YAML version (custom_templates/sparetilstand.jinja):

* periods(slots, limit, gap)   connected periods where the price is >= limit; gaps <= gap seconds are merged.
* days(...)                    adds day fields; a day "runs" (kor) when the time over the limit that day is
                               >= min_day seconds, or the price somewhere that day is >= always.
* build_plan(...)              "Over prisgrænsen" = expensive periods; "Kun de dyreste timer" = periods over the
                               "always" price (they always run); "Hele dagen" = 00-24 on days that run.
* level_times(...)             which level each part of a period gets ("Automatisk efter pris" = by the price,
                               only a step down waits for the hold time; 0.1.0b10: 1-5 levels).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Any

from .const import LEVEL_AUTO, LEVEL_LET, LEVEL_MELLEM, LEVEL_NAMES, LEVELS, WHEN_DAY, WHEN_TOP


@dataclass(frozen=True)
class Slot:
    """One price slot: start/end as unix timestamps, price in kr/kWh."""

    s: float
    e: float
    p: float


# ----------------------------------------------------------------------------------------------- prices
def _to_ts(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _price_of(item: dict) -> float | None:
    for key in ("price", "value", "total", "price_vat"):
        val = item.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
        if isinstance(val, str):
            try:
                return float(val)
            except ValueError:
                continue
    return None


def parse_price_list(items: Any) -> list[Slot]:
    """Parse a price list from Strømligning ('prices': start/end/price), Energi Data Service ('raw_today':
    hour/price) or Nord Pool ('raw_today': start/end/value). A missing end is taken from the next start
    (or the slot length seen in the list, else one hour)."""
    if not isinstance(items, (list, tuple)):
        return []
    raw: list[tuple[float, float | None, float]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        start = _to_ts(item.get("start", item.get("hour", item.get("time"))))
        price = _price_of(item)
        if start is None or price is None:
            continue
        raw.append((start, _to_ts(item.get("end")), price))
    raw.sort(key=lambda x: x[0])
    steps = [b[0] - a[0] for a, b in zip(raw, raw[1:]) if b[0] > a[0]]
    step = min(steps) if steps else 3600.0
    out: list[Slot] = []
    for i, (s, e, p) in enumerate(raw):
        if e is None or e <= s:
            nxt = raw[i + 1][0] if i + 1 < len(raw) else None
            e = nxt if nxt is not None and nxt - s <= step else s + step
        out.append(Slot(s, e, p))
    return clean_slots(out)


def clean_slots(slots: list[Slot]) -> list[Slot]:
    """0.1.0b29: one checked list of price intervals for the plan, the savings and the charts: sorted, a start time
    only once (the first wins), no price that is not a number, an end never past the next start (no overlap), no
    empty interval. Times are UTC timestamps, so a DST change is just a longer or shorter local day."""
    out: list[Slot] = []
    seen: set[float] = set()
    for x in sorted(slots, key=lambda x: x.s):
        if x.s in seen or not math.isfinite(x.p) or not math.isfinite(x.s) or not math.isfinite(x.e):
            continue
        seen.add(x.s)
        out.append(x)
    res: list[Slot] = []
    for i, x in enumerate(out):
        e = min(x.e, out[i + 1].s) if i + 1 < len(out) else x.e
        if e > x.s:
            res.append(Slot(x.s, e, x.p) if e != x.e else x)
    return res


def merge_slots(*lists: list[Slot]) -> list[Slot]:
    """Join lists; the first slot for a start time wins (today before tomorrow, like the YAML)."""
    seen: set[float] = set()
    out: list[Slot] = []
    for lst in lists:
        for x in lst:
            if x.s in seen:
                continue
            seen.add(x.s)
            out.append(x)
    return clean_slots(out)


def to_hours(slots: list[Slot]) -> list[Slot]:
    """Average quarter prices per clock hour (UTC hour boundary, same as the YAML: s - s % 3600).
    0.1.0b29: weighted by how long each price lasts inside the hour (a missing quarter does not count)."""
    out: list[Slot] = []
    acc: dict[float, list[float]] = {}
    for x in slots:
        t = x.s
        while t < x.e:
            k = t - (t % 3600)
            b = min(x.e, k + 3600)
            w = acc.setdefault(k, [0.0, 0.0])
            w[0] += x.p * (b - t)
            w[1] += b - t
            t = b
    for k in sorted(acc):
        if acc[k][1] > 0:
            out.append(Slot(k, k + 3600, acc[k][0] / acc[k][1]))
    return out


def cheapest_start(slots: list[Slot], start: float, deadline: float, window: float = 3600.0, tol: float = 0.0,
                   min_cover: float = 0.9) -> float | None:
    """When to put something back cheaply (0.1.0b9): the earliest start in [start, deadline] whose average price over
    `window` seconds is at most `tol` above the cheapest such window. Candidates are `start` itself and every slot
    start inside the range. None when no candidate window is (almost) covered by prices."""
    cands = [start, *sorted({x.s for x in slots if start < x.s <= deadline})]
    scored: list[tuple[float, float]] = []
    for c in cands:
        cover = total = 0.0
        for x in slots:
            o = min(x.e, c + window) - max(x.s, c)
            if o > 0:
                cover += o
                total += o * x.p
        if cover >= window * min_cover:
            scored.append((c, total / cover))
    if not scored:
        return None
    best = min(p for _, p in scored)
    return next(c for c, p in scored if p <= best + max(tol, 0.0) + 1e-9)


def price_at(slots: list[Slot], ts: float) -> float | None:
    for x in slots:
        if x.s <= ts < x.e:
            return x.p
    return None


# ----------------------------------------------------------------------------------------------- periods
@dataclass
class Period:
    s: float
    e: float
    m: float  # max price
    d: float  # seconds over the limit


def day_limits(slots: list[Slot], limit: float, spread: float, tz: tzinfo) -> dict[str, float]:
    """Effective price limit per local day when `spread > 0`: on a day where max - min >= spread,
    the day's start limit drops to min(limit, min + spread) so big intraday swings still save."""
    if spread <= 0:
        return {}
    bounds: dict[str, list[float]] = {}
    for x in slots:
        dag = _day(x.s, tz)
        b = bounds.get(dag)
        if b is None:
            bounds[dag] = [x.p, x.p]
        else:
            b[0] = min(b[0], x.p)
            b[1] = max(b[1], x.p)
    out: dict[str, float] = {}
    for dag, (lo, hi) in bounds.items():
        if hi - lo >= spread:
            out[dag] = min(limit, round(lo + spread, 4))
    return out


def periods(
    slots: list[Slot],
    limit: float,
    gap_s: float,
    day_limits_map: dict[str, float] | None = None,
    tz: tzinfo | None = None,
) -> list[Period]:
    out: list[Period] = []
    cur: Period | None = None
    for x in slots:
        lim = day_limits_map.get(_day(x.s, tz), limit) if (day_limits_map and tz) else limit
        if x.p < lim:
            continue
        if cur is not None and x.s - cur.e <= gap_s:
            cur = Period(cur.s, x.e, max(cur.m, x.p), cur.d + (x.e - x.s))
        else:
            if cur is not None:
                out.append(cur)
            cur = Period(x.s, x.e, x.p, x.e - x.s)
    if cur is not None:
        out.append(cur)
    return out


def _iso(ts: float, tz: tzinfo) -> str:
    return datetime.fromtimestamp(ts, tz).isoformat()


def _day(ts: float, tz: tzinfo) -> str:
    return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d")


def days(
    lst: list[Period], kor_fixed: bool | None, min_day_s: float, always: float, tz: tzinfo
) -> list[dict[str, Any]]:
    out = []
    for a in lst:
        dag = _day(a.s, tz)
        same = [b for b in lst if _day(b.s, tz) == dag]
        tot_d = sum(b.d for b in same)
        tot_m = max([0.0] + [b.m for b in same])
        out.append(
            {
                "start": _iso(a.s, tz),
                "slut": _iso(a.e, tz),
                "maks": round(a.m, 2),
                "over_min": int(round(a.d / 60)),
                "dag": dag,
                "dag_min": int(round(tot_d / 60)),
                "dag_maks": round(tot_m, 2),
                "kor": (tot_d >= min_day_s or tot_m >= always) if kor_fixed is None else kor_fixed,
            }
        )
    return out


def level_up(cur: str | None, new: str) -> bool:
    """True when `new` saves more than `cur` (Let < Mellem < Fuld < Niveau4 < Niveau5)."""
    return cur in LEVELS and new in LEVELS and LEVELS.index(new) > LEVELS.index(cur)


def level_for_price(price: float, *limits: float) -> str:
    """The highest level whose limit the price has reached (equal limits: the higher level wins).
    `limits` are the limits of level 2, 3, ... (level 1 has no limit here: inside a period it is the floor), so
    level_for_price(p, mellem, fuld) works as before, and with no limits (1 level) it is always level 1."""
    for i in range(min(len(limits), len(LEVELS) - 1) - 1, -1, -1):
        if price >= limits[i]:
            return LEVELS[i + 1]
    return LEVEL_LET


def level_times(
    start_iso: str,
    end_iso: str,
    choice: str,
    slots: list[Slot],
    mellem: float,
    fuld: float,
    hold_s: float,
    tz: tzinfo,
    limits: list[float] | tuple[float, ...] | None = None,
) -> list[dict[str, str]]:
    """Same as st_niveau_tider in the YAML version. `limits` (0.1.0b10) are the limits of level 2..N; when not given
    they are (mellem, fuld) as before."""
    if choice != LEVEL_AUTO:
        return [{"start": start_iso, "slut": end_iso, "niveau": choice if choice in LEVELS else LEVEL_LET}]
    lims = tuple(limits) if limits is not None else (mellem, fuld)
    s0 = datetime.fromisoformat(start_iso).timestamp()
    e0 = datetime.fromisoformat(end_iso).timestamp()
    out: list[dict[str, str]] = []
    cur: str | None = None
    since = s0
    for x in slots:
        if not (x.e > s0 and x.s < e0):
            continue
        t = level_for_price(x.p, *lims)
        xs = max(x.s, s0)
        if cur is None:
            cur, since = t, s0
        elif t != cur:
            at = xs if (level_up(cur, t) or xs - since >= hold_s) else since + hold_s  # only a step down waits
            if at < min(x.e, e0):
                out.append({"start": _iso(since, tz), "slut": _iso(at, tz), "niveau": cur})
                cur, since = t, at
    out.append({"start": _iso(since, tz), "slut": _iso(e0, tz), "niveau": cur or LEVEL_LET})
    return out


@dataclass
class PlanSettings:
    limit: float = 5.0
    min_hours: float = 4.0
    always: float = 8.0
    gap_min: float = 60.0
    when: str = "Over prisgrænsen"
    level: str = LEVEL_MELLEM
    auto_mellem: float = 6.5
    auto_fuld: float = 8.0
    hold_min: float = 30.0
    # 0.1.0b10: the limits of level 2..N (None: (auto_mellem, auto_fuld), i.e. 3 levels as before)
    limits: tuple[float, ...] | None = None
    spread: float = 0.0


def build_plan(slots: list[Slot], cfg: PlanSettings, tz: tzinfo) -> dict[str, list[dict[str, Any]]]:
    gap = cfg.gap_min * 60
    min_day = cfg.min_hours * 3600
    dlim = day_limits(slots, cfg.limit, cfg.spread, tz) if cfg.spread > 0 else None
    dyre = days(periods(slots, cfg.limit, gap, day_limits_map=dlim, tz=tz), None, min_day, cfg.always, tz)
    if cfg.when == WHEN_TOP:
        top = days(periods(slots, cfg.always, gap), True, min_day, cfg.always, tz)
        topdays = {p["dag"] for p in top}
        rest = [dict(p, kor=False) for p in dyre if p["dag"] not in topdays]
        plan = sorted(top + rest, key=lambda p: p["start"])
    elif cfg.when == WHEN_DAY:
        plan = []
        seen: set[str] = set()
        for p in dyre:
            if p["kor"] and p["dag"] not in seen:
                seen.add(p["dag"])
                d0 = datetime.combine(date.fromisoformat(p["dag"]), datetime.min.time(), tz)
                d1 = datetime.combine(date.fromisoformat(p["dag"]) + timedelta(days=1), datetime.min.time(), tz)
                # 0.1.0b13: a period of that day that goes on after midnight is not cut at midnight.
                end = max([d1.timestamp(), *(ts(q["slut"]) for q in dyre if q["dag"] == p["dag"])])
                plan.append(dict(p, start=d0.isoformat(), slut=_iso(end, tz) if end > d1.timestamp() else d1.isoformat()))
            elif not p["kor"]:
                plan.append(p)
    else:
        plan = dyre
    hold = cfg.hold_min * 60
    plan = [
        dict(p, niveauer=level_times(p["start"], p["slut"], cfg.level, slots, cfg.auto_mellem, cfg.auto_fuld, hold, tz,
                                     limits=cfg.limits))
        for p in plan
    ]
    return {"perioder": plan, "dyre": dyre}


def runs(p: dict[str, Any], follow: bool, skip_day: str | None, force_day: str | None) -> bool:
    """Does the plan run this period? Same as the YAML: not skipped, and (follow and kor) or forced day."""
    return p["dag"] != skip_day and ((follow and bool(p["kor"])) or p["dag"] == force_day)


def ts(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp()


def hhmm(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%H.%M")


def time_span(start: str, end: str) -> str:
    a, b = hhmm(start), hhmm(end)
    if a == "00.00" and ts(end) - ts(start) >= 23 * 3600:
        # 0.1.0b13: "Hele dagen" can go on after midnight when a period of the day does.
        return "hele dagen" if b == "00.00" else f"hele dagen og til kl. {b} natten efter"
    return f"kl. {a}–{b}"


def level_text(levels: list[dict[str, str]], names: dict[str, str] | None = None) -> str:
    nm = {**LEVEL_NAMES, **(names or {})}
    return ", ".join(f"{hhmm(x['start'])}–{hhmm(x['slut'])} {nm.get(x['niveau'], x['niveau'])}" for x in levels)


def kr(value: float) -> str:
    return f"{value:.2f}".replace(".", ",")
