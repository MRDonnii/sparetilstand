"""Savings per part, as plain math (no Home Assistant here, so it is easy to test).

Baseline: what a part usually uses in the same hour of the day, taken from the recorder's hourly long-term
statistics for the last 14 days. The median is used, so one odd day (a party, a guest, a broken sensor) does not
move the number. Hours in which Sparetilstand itself had the part switched off are left out, so the baseline does
not shrink once the mode has been used.

"Forventet": baseline kWh in the planned period x the planned price of each quarter/hour.
"Sparet": baseline kWh for the time the part was really off minus what the meter really measured in that time
(never below 0), x the real price of each quarter/hour.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime, tzinfo
from statistics import median
from typing import Any

HOUR = 3600.0


def interval_overlaps(start: float, end: float, intervals: Iterable[Iterable[float]]) -> bool:
    return any(start < float(b) and float(a) < end for a, b in intervals)


def hourly_rows(
    stats: dict[str, list[dict[str, Any]]], kind: dict[str, str], exclude: Iterable[Iterable[float]] = ()
) -> dict[float, float]:
    """Sum the hourly kWh of one or more statistics into {hour start ts: kWh}.

    kind[stat_id] is "energy" (uses "change", kWh) or "power" (uses "mean", W -> kWh for one hour).
    An hour is kept only when every statistic has a value for it, and never when it overlaps `exclude`.
    """
    exclude = [tuple(x) for x in exclude]
    per: dict[float, list[float]] = {}
    for sid, rows in stats.items():
        k = kind.get(sid, "energy")
        for r in rows or []:
            start = r.get("start")
            if isinstance(start, datetime):
                start = start.timestamp()
            try:
                start = float(start)
            except (TypeError, ValueError):
                continue
            val = r.get("change") if k == "energy" else r.get("mean")
            if val is None:
                continue
            try:
                kwh = float(val) if k == "energy" else float(val) / 1000.0
            except (TypeError, ValueError):
                continue
            if kwh < 0:  # a meter reset that slipped through
                continue
            per.setdefault(start, []).append(kwh)
    need = len([s for s in stats if stats[s]])
    out: dict[float, float] = {}
    for start, vals in per.items():
        if len(vals) < need:
            continue
        if exclude and interval_overlaps(start, start + HOUR, exclude):
            continue
        out[start] = sum(vals)
    return out


def profile(rows: dict[float, float], tz: tzinfo, same_weekday: bool = False, min_samples: int = 3) -> dict[str, float]:
    """Median kWh per hour of day ("h13") and, when asked for, per weekday + hour ("d2h13").

    Keys are strings so the result can be stored as JSON.
    """
    by_hour: dict[int, list[float]] = {}
    by_day: dict[tuple[int, int], list[float]] = {}
    for ts, kwh in rows.items():
        t = datetime.fromtimestamp(ts, tz)
        by_hour.setdefault(t.hour, []).append(kwh)
        if same_weekday:
            by_day.setdefault((t.weekday(), t.hour), []).append(kwh)
    out: dict[str, float] = {}
    for h, vals in by_hour.items():
        if len(vals) >= min_samples:
            out[f"h{h}"] = round(median(vals), 5)
    for (d, h), vals in by_day.items():
        if len(vals) >= 2:
            out[f"d{d}h{h}"] = round(median(vals), 5)
    return out


def kwh_per_hour(prof: dict[str, float] | None, ts: float, tz: tzinfo) -> float | None:
    """Baseline kWh for the hour that contains ts (weekday value first, else the hour of day)."""
    if not prof:
        return None
    t = datetime.fromtimestamp(ts, tz)
    v = prof.get(f"d{t.weekday()}h{t.hour}")
    if v is None:
        v = prof.get(f"h{t.hour}")
    return v


def effective_price(price: float, heat: bool, cop: float, dh_price: float) -> float:
    """kr saved per kWh electricity not used. For a heat pump the heat now comes from the other source, whose
    cost (COP x district heating price per kWh electricity) is subtracted. Never below 0."""
    if heat:
        return max(price - cop * dh_price, 0.0)
    return max(price, 0.0)


def expected(
    prof: dict[str, float] | None,
    slots: Iterable[Any],
    start: float,
    end: float,
    tz: tzinfo,
    factor_at: Callable[[float], float],
    price_of: Callable[[float], float],
) -> tuple[float, float] | None:
    """Expected (kWh, kr) saved in [start, end): baseline kWh of each price slot (quarter or hour) x the part's
    factor at that time (0 = not switched then) x that slot's price. None when there is no baseline."""
    if not prof:
        return None
    kwh = kr = 0.0
    for s in slots:
        a, b = max(float(s.s), start), min(float(s.e), end)
        if b <= a:
            continue
        base = kwh_per_hour(prof, a, tz)
        if base is None:
            continue
        f = factor_at(a)
        if f <= 0:
            continue
        k = base * (b - a) / HOUR * f
        kwh += k
        kr += k * price_of(float(s.p))
    return round(kwh, 4), round(kr, 4)


# ---------------------------------------------------------------------------------------------- measured
def new_acc() -> dict[str, Any]:
    return {"day": "", "d_kwh": 0.0, "d_kr": 0.0, "t_kwh": 0.0, "t_kr": 0.0}


def session_value(sess: dict[str, Any] | None) -> tuple[float, float]:
    """(kWh, kr) saved in an open session: baseline minus measured, never below 0."""
    if not sess:
        return 0.0, 0.0
    return max(sess["b"] - sess["a"], 0.0), max(sess["bk"] - sess["ak"], 0.0)


def tick(
    acc: dict[str, Any],
    now: float,
    day: str,
    active: bool,
    base_kwh_h: float | None,
    reading: float | None,
    is_energy: bool,
    price: float,
    max_gap: float = 300.0,
) -> dict[str, Any] | None:
    """Advance one part's accumulator. Returns the closed session (for learning) or None.

    reading: the meter now (kWh for an energy sensor, W for a power sensor).
    A gap longer than max_gap (restart, HA was down) is not counted: the session goes on from now.
    """
    closed = None
    if acc.get("day") != day:
        # New day: fold the open session into the old day/total and start again from now.
        if acc.get("s"):
            closed = _close(acc)
            if active:
                acc["s"] = {"b": 0.0, "a": 0.0, "bk": 0.0, "ak": 0.0, "r": reading, "ts": now, "start": now}
        acc["day"] = day
        acc["d_kwh"] = 0.0
        acc["d_kr"] = 0.0
    sess = acc.get("s")
    if not active or base_kwh_h is None:
        if sess:
            closed = _close(acc)
        return closed
    if not sess:
        acc["s"] = {"b": 0.0, "a": 0.0, "bk": 0.0, "ak": 0.0, "r": reading, "ts": now, "start": now}
        return closed
    dt = now - float(sess["ts"])
    if dt <= 0:
        return closed
    if dt > max_gap:
        sess["ts"] = now
        sess["r"] = reading
        return closed
    base = base_kwh_h * dt / HOUR
    if reading is None:
        act = base  # meter gone: count nothing rather than a false saving
    elif is_energy:
        prev = sess.get("r")
        act = reading - float(prev) if prev is not None and reading >= float(prev) else 0.0
    else:
        act = max(reading, 0.0) * dt / HOUR / 1000.0
    sess["b"] += base
    sess["a"] += act
    sess["bk"] += base * price
    sess["ak"] += act * price
    sess["ts"] = now
    sess["r"] = reading
    return closed


def _close(acc: dict[str, Any]) -> dict[str, Any]:
    sess = acc.pop("s")
    kwh, kr = session_value(sess)
    acc["d_kwh"] = round(acc.get("d_kwh", 0.0) + kwh, 5)
    acc["d_kr"] = round(acc.get("d_kr", 0.0) + kr, 5)
    acc["t_kwh"] = round(acc.get("t_kwh", 0.0) + kwh, 5)
    acc["t_kr"] = round(acc.get("t_kr", 0.0) + kr, 5)
    return sess


def today(acc: dict[str, Any] | None, day: str) -> tuple[float, float]:
    if not acc:
        return 0.0, 0.0
    kwh, kr = session_value(acc.get("s"))
    if acc.get("day") == day:
        kwh += acc.get("d_kwh", 0.0)
        kr += acc.get("d_kr", 0.0)
    return round(kwh, 4), round(kr, 4)


def total(acc: dict[str, Any] | None) -> tuple[float, float]:
    if not acc:
        return 0.0, 0.0
    kwh, kr = session_value(acc.get("s"))
    return round(acc.get("t_kwh", 0.0) + kwh, 4), round(acc.get("t_kr", 0.0) + kr, 4)


def learn(old: float | None, sess: dict[str, Any] | None, min_kwh: float = 0.02) -> float | None:
    """Share of the baseline that was really saved, learned from finished sessions (half old, half new)."""
    if not sess or sess.get("b", 0.0) < min_kwh:
        return old
    share = min(max((sess["b"] - sess["a"]) / sess["b"], 0.0), 1.0)
    return round(share if old is None else (old + share) / 2, 3)


# ---------------------------------------------------------------------------------------------- machines
def runs_from_5min(rows: list[tuple[float, float]], on_w: float = 5.0, gap_s: float = 900.0) -> list[tuple[float, float, float]]:
    """Find machine runs in 5-minute mean power rows [(start ts, W)] -> [(start, end, kWh)]."""
    out: list[tuple[float, float, float]] = []
    cur: list[float] | None = None
    for ts, w in sorted(rows):
        if w is None:
            continue
        if w >= on_w:
            if cur and ts - cur[1] <= gap_s:
                cur[1] = ts + 300
                cur[2] += w * 300 / HOUR / 1000
            else:
                if cur:
                    out.append(tuple(cur))
                cur = [ts, ts + 300, w * 300 / HOUR / 1000]
    if cur:
        out.append(tuple(cur))
    return [r for r in out if r[1] - r[0] >= 900 and r[2] >= 0.05]


def best_start(slots: list[Any], earliest: float, latest_end: float, duration: float, step: float = 900.0) -> tuple[float, float] | None:
    """Cheapest start (start ts, average price) for a run of `duration` s inside [earliest, latest_end]."""
    best: tuple[float, float] | None = None
    t = earliest - (earliest % step) + (step if earliest % step else 0)
    while t + duration <= latest_end:
        avg = average_price(slots, t, t + duration)
        if avg is not None and (best is None or avg < best[1] - 1e-9):
            best = (t, avg)
        t += step
    return best


def average_price(slots: list[Any], start: float, end: float) -> float | None:
    tot = cov = 0.0
    for s in slots:
        a, b = max(float(s.s), start), min(float(s.e), end)
        if b > a:
            tot += float(s.p) * (b - a)
            cov += b - a
    if cov < (end - start) * 0.99:
        return None
    return tot / cov
