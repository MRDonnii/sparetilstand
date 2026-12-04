"""0.1.0b31: what a heat pump that is off uses, by outdoor temperature (plain math, no Home Assistant here).

A heat pump that stands on "off" with its supply on still uses power: the compressor's oil sump heater keeps the
compressor warm when it is cold outside (measured at the brother's: about 40 W at -2..0 °C, 2-5 W above 6 °C). When
Sparetilstand cuts the supply of a heat pump that was already off, that is what is saved – so its "usual use" is its
own measured use in hours it stood off with the supply on, at the same outdoor temperature (2 °C buckets). Fallbacks:
the neighbouring buckets, then the same hour of the day among the off hours, then all off hours.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import datetime, tzinfo
from statistics import mean

HOUR = 3600.0
BUCKET = 2.0


def intersect(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    out: list[list[float]] = []
    for x0, x1 in a:
        for y0, y1 in b:
            s, e = max(x0, y0), min(x1, y1)
            if e > s:
                out.append([s, e])
    return sorted(out)


def avg(vals: list[float], share: float = 0.0) -> float:
    """Mean (the energy counts; hours above 100 W are already left out). `share` trims each end when asked."""
    v = sorted(vals)
    k = int(len(v) * share)
    if k and len(v) - 2 * k > 0:
        v = v[k:len(v) - k]
    return mean(v)


def bucket(temp: float) -> str:
    return str(int(math.floor(temp / BUCKET) * BUCKET))


RUNNING_KWH = 0.1  # 0.1.0b32: an hour above 100 W on average was really running (another remote/controller)


def off_profile(rows: dict[float, float], temps: dict[float, float], off: Iterable[Iterable[float]], tz: tzinfo,
                min_n: int = 2, max_kwh: float = RUNNING_KWH) -> dict[str, dict[str, float] | float | int]:
    """rows {hour start: kWh}, temps {hour start: °C mean}, off = spans it stood off with the supply on.
    -> {"t": {bucket: kWh}, "h": {"h<hour>": kWh}, "all": kWh, "n": hours}. Empty dict when no hour qualifies."""
    spans = [tuple(map(float, x)) for x in off]
    by_t: dict[str, list[float]] = {}
    by_h: dict[str, list[float]] = {}
    vals: list[float] = []
    for ts, kwh in rows.items():
        if kwh is None or kwh < 0 or kwh > max_kwh or not any(a <= ts and ts + HOUR <= b for a, b in spans):
            continue
        vals.append(kwh)
        by_h.setdefault(f"h{datetime.fromtimestamp(ts, tz).hour}", []).append(kwh)
        t = temps.get(ts)
        if t is not None and math.isfinite(t):
            by_t.setdefault(bucket(t), []).append(kwh)
    if not vals:
        return {}
    # 0.1.0b32: the sump heater runs on and off, so it is the energy that counts: the mean of the off hours (the median
    # of an hour that is sometimes 0 and sometimes 8 W is too low); running hours (> 100 W) are left out above.
    return {
        "t": {k: round(avg(v), 5) for k, v in by_t.items() if len(v) >= min_n},
        "h": {k: round(avg(v), 5) for k, v in by_h.items() if len(v) >= min_n},
        "all": round(avg(vals), 5),
        "n": len(vals),
    }


def lookup(prof: dict | None, temp: float | None, hour: int) -> float | None:
    """kWh per hour for an off heat pump at `temp` °C and `hour` of day (see the module text for the order)."""
    if not prof:
        return None
    tb = prof.get("t") or {}
    if temp is not None and math.isfinite(temp) and tb:
        b = int(bucket(temp))
        for d in (0, 1, -1, 2, -2):
            v = tb.get(str(int(b + d * BUCKET)))
            if v is not None:
                return float(v)
    v = (prof.get("h") or {}).get(f"h{hour}")
    if v is not None:
        return float(v)
    return float(prof["all"]) if prof.get("all") is not None else None
