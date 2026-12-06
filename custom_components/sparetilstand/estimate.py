"""Savings per part, as plain math (no Home Assistant here, so it is easy to test).

Baseline: what a part usually uses in the same hour of the day, taken from the recorder's hourly long-term
statistics for the last 14 days. The median is used, so one odd day (a party, a guest, a broken sensor) does not
move the number. Hours in which Sparetilstand itself had the part switched off are left out, so the baseline does
not shrink once the mode has been used.

"Forventet": baseline kWh in the planned period x the planned price of each quarter/hour.
"Sparet": baseline kWh for the time the part was really off minus what the meter really measured in that time
(never below 0), x the real price of each quarter/hour.

0.1.0b18 – three kinds of rows (KIND_*):
  spar     what was not used is saved (lights, standby, a heat pump that is only comfort).
  indhent  the part catches up afterwards (fridge, freezer, a part with "højst slukket", ventilation). After it is let
           go, its use above the baseline is measured in a window ("efter"), and that extra use x the price then is
           subtracted from what the session saved.
  udskudt  a machine that is only moved (dishwasher, washer, dryer). The kWh are not saved, only the price
           difference: the kWh it caught up later (measured above its baseline) x (price in the period - price when
           it ran). Nothing is counted before it has really run, and nothing when it did not run within the window.

0.1.0b26 – only what is really saved by switching off:
  A machine that is only moved (udskudt) is switched off in dear hours because it is not used then anyway: what it
  saves is its standby in those hours (counted like "spar" by the caller, with the standby as its baseline). The price
  difference of "Start når billigst" is a matter of its own.
  A part that was already off before Sparetilstand took it only saves its standby too (the caller caps the baseline).
  Parts that run by themselves (fridge, ventilation) use the plain mean of the hour, not the median (a fridge's median
  hour is almost 0). A meter with a short history uses what it has (one day is enough).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime, tzinfo
from statistics import mean, median
from typing import Any

HOUR = 3600.0

KIND_PLAIN = "spar"
KIND_REBOUND = "indhent"
KIND_SHIFTED = "udskudt"
KINDS = (KIND_PLAIN, KIND_REBOUND, KIND_SHIFTED)
# Window after a part is let go: (longest s, quiet s that ends it once its use has risen, rise kWh, rise share).
WINDOWS = {
    KIND_REBOUND: (8 * HOUR, 1800.0, 0.02, 0.25),  # a fridge may be kept off for hours more, then catches up
    KIND_SHIFTED: (14 * HOUR, 3600.0, 0.1, 0.3),  # a postponed machine runs later the same evening or night
}

# Words (folded: lower case, æ->ae, ø->o, å->a) that tell the kind of a row by its name or entity id.
SHIFTED_WORDS = ("opvask", "vaskemaskine", "vasker", "torretumbler", "tumbler", "torreskab", "dishwasher", "washer",
                 "washing", "dryer")
REBOUND_WORDS = ("koleskab", "fryser", "frys", "kummefryser", "fridge", "freezer", "vinkoler", "kolerum")


def fold(text: Any) -> str:
    return str(text or "").lower().replace("æ", "ae").replace("ø", "o").replace("å", "a")


def kind_from_text(*texts: Any) -> str | None:
    """KIND_SHIFTED / KIND_REBOUND when a name or entity id says so, else None."""
    t = " ".join(fold(x) for x in texts)
    if any(w in t for w in SHIFTED_WORDS):
        return KIND_SHIFTED
    if any(w in t for w in REBOUND_WORDS):
        return KIND_REBOUND
    return None


def trimmed_mean(vals: list[float], share: float = 0.1) -> float:
    """Mean without the highest and lowest values (10 % at each end, at least one each from 5 values)."""
    v = sorted(vals)
    n = len(v)
    k = max(int(n * share), 1 if n >= 5 else 0)
    if k and n - 2 * k > 0:
        v = v[k:n - k]
    return mean(v)


def on_intervals(changes: Iterable[tuple[float, str]], start: float, end: float,
                 on_states: Iterable[str] = ("on",)) -> list[list[float]]:
    """[(ts, state)] sorted by time -> the [a, b] spans inside [start, end] in which the state was "on"."""
    on = set(on_states)
    out: list[list[float]] = []
    cur: float | None = None
    for ts, st in sorted(changes, key=lambda x: x[0]):
        ts = min(max(float(ts), start), end)
        if st in on:
            if cur is None:
                cur = ts
        elif cur is not None:
            if ts > cur:
                out.append([cur, ts])
            cur = None
    if cur is not None and end > cur:
        out.append([cur, end])
    return out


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


def profile(rows: dict[float, float], tz: tzinfo, same_weekday: bool = False, min_samples: int = 3,
            method: str = "median") -> dict[str, float]:
    """Median kWh per hour of day ("h13") and, when asked for, per weekday + hour ("d2h13").

    method "trim" uses the trimmed mean instead (0.1.0b18, for machines that run on some days only: their median
    hour is 0). Keys are strings so the result can be stored as JSON.
    0.1.0b26: method "mean" is the plain mean (parts that run by themselves, such as a fridge).
    """
    avg = trimmed_mean if method == "trim" else (mean if method == "mean" else median)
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
            out[f"h{h}"] = round(avg(vals), 5)
    for (d, h), vals in by_day.items():
        if len(vals) >= 2:
            out[f"d{d}h{h}"] = round(avg(vals), 5)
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


def standby_w(rows: dict[float, float] | Iterable[float], share: float = 0.2) -> float | None:
    """0.1.0b26: the part's rest use in W: the 20 % lowest hour of the history (a machine that is not running a
    programme, a heat pump that is off). None without history."""
    vals = sorted(float(v) for v in (rows.values() if isinstance(rows, dict) else rows) if v is not None and v >= 0)
    if not vals:
        return None
    return round(vals[min(int(len(vals) * share), len(vals) - 1)] * 1000.0, 2)


def flat_profile(w: float) -> dict[str, float]:
    """A baseline with the same W in every hour (standby, a fixed watt)."""
    return {f"h{h}": round(max(w, 0.0) / 1000.0, 6) for h in range(24)}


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


def session_value(sess: dict[str, Any] | None, kind: str = KIND_PLAIN) -> tuple[float, float]:
    """(kWh, kr) saved in an open session: baseline minus measured, never below 0.
    A moved machine (KIND_SHIFTED) has saved nothing yet while it waits: only the price difference counts later."""
    if not sess or kind == KIND_SHIFTED:
        return 0.0, 0.0
    return max(sess["b"] - sess["a"], 0.0), max(sess["bk"] - sess["ak"], 0.0)


def post_value(p: dict[str, Any] | None) -> tuple[float, float]:
    """(kWh, kr) of a finished session in its window after the part was let go (0.1.0b18).

    indhent: what the session saved minus the use above the baseline since it was let go (x the price then).
    udskudt: no kWh saved; kr = the kWh caught up (at most what was moved) x (price in the period - price later).
    """
    if not p:
        return 0.0, 0.0
    dk, dkr, e = float(p["dk"]), float(p["dkr"]), float(p["e"])
    later = float(p["xk"]) / float(p["x"]) if float(p["x"]) > 0 else 0.0
    extra = max(e, 0.0)
    if p.get("k") == KIND_SHIFTED:
        caught = min(dk, extra)
        if caught <= 0 or dk <= 0:
            return 0.0, 0.0
        return 0.0, round(caught * (dkr / dk - later), 5)
    return round(max(dk - extra, 0.0), 5), round(max(dkr - extra * later, 0.0), 5)


def post_extra(p: dict[str, Any] | None) -> tuple[float, float]:
    """(kWh, kr) used above the baseline since the part was let go so far (for showing "indhentet")."""
    if not p:
        return 0.0, 0.0
    extra = max(float(p["e"]), 0.0)
    later = float(p["xk"]) / float(p["x"]) if float(p["x"]) > 0 else 0.0
    return round(extra, 4), round(extra * later, 4)


def _measure(obj: dict[str, Any], now: float, base_kwh_h: float | None, reading: float | None, is_energy: bool,
             max_gap: float) -> tuple[float, float] | None:
    """(baseline kWh, measured kWh) since the last tick, or None (no time, a gap, no baseline). Moves ts/r on."""
    dt = now - float(obj["ts"])
    if dt <= 0:
        return None
    prev = obj.get("r")
    obj["ts"] = now
    obj["r"] = reading
    if dt > max_gap or base_kwh_h is None:
        return None
    base = base_kwh_h * dt / HOUR
    if reading is None:
        act = base  # meter gone: count nothing rather than a false saving
    elif is_energy:
        act = reading - float(prev) if prev is not None and reading >= float(prev) else 0.0
    else:
        act = max(reading, 0.0) * dt / HOUR / 1000.0
    return base, act


def _new_session(reading: float | None, now: float) -> dict[str, Any]:
    return {"b": 0.0, "a": 0.0, "bk": 0.0, "ak": 0.0, "r": reading, "ts": now, "start": now}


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
    kind: str = KIND_PLAIN,
) -> dict[str, Any] | None:
    """Advance one part's accumulator. Returns the closed session (for learning) or None.

    reading: the meter now (kWh for an energy sensor, W for a power sensor).
    A gap longer than max_gap (restart, HA was down) is not counted: the session goes on from now.
    0.1.0b18: for KIND_REBOUND/KIND_SHIFTED a closed session opens a window "p" after it; the window's end is
    returned as {"post": True, "start", "ts"} (left out of the baseline, not learned from).
    """
    closed = None
    acc["k"] = kind
    if acc.get("day") != day:
        # New day: fold the open session into the old day/total and start again from now. A part that catches up
        # or is moved keeps its session and window (they are counted when they end).
        if acc.get("s") and kind == KIND_PLAIN:
            closed = _close(acc, now, reading)
            if active:
                acc["s"] = _new_session(reading, now)
        acc["day"] = day
        acc["d_kwh"] = 0.0
        acc["d_kr"] = 0.0
    post = acc.get("p")
    if post:
        if active:
            closed = _end_post(acc, now)  # Sparetilstand takes it again: the window ends here
        else:
            step = _measure(post, now, base_kwh_h, reading, is_energy, max_gap)
            if step:
                inc = step[1] - step[0]
                post["e"] += inc
                if inc > 0:
                    post["x"] += inc
                    post["xk"] += inc * price
                post["lo"] = min(post["lo"], post["e"])
                if not post["rose"] and post["e"] - post["lo"] >= post["thr"]:
                    post["rose"], post["hi"], post["hi_ts"] = True, post["e"], now
                elif post["rose"] and post["e"] > post["hi"] + 1e-6:
                    post["hi"], post["hi_ts"] = post["e"], now
            if now - float(post["start"]) >= float(post["mx"]) or (
                    post["rose"] and now - float(post["hi_ts"]) >= float(post["q"])):
                closed = _end_post(acc, now)
            return closed
    sess = acc.get("s")
    if not active or base_kwh_h is None:
        if sess:
            closed = _close(acc, now, reading)
        return closed
    if not sess:
        acc["s"] = _new_session(reading, now)
        return closed
    t_prev = float(sess["ts"])
    sess.pop("st", None)
    step = _measure(sess, now, base_kwh_h, reading, is_energy, max_gap)
    if step:
        base, act = step
        sess["b"] += base
        sess["a"] += act
        sess["bk"] += base * price
        sess["ak"] += act * price
        # 0.1.0b26: the last step (s, baseline kWh, measured kWh) – the W saved now is worked out from these.
        sess["st"] = [round(now - t_prev, 1), round(base, 7), round(act, 7)]
    return closed


def _close(acc: dict[str, Any], now: float | None = None, reading: float | None = None) -> dict[str, Any]:
    sess = acc.pop("s")
    kind = acc.get("k", KIND_PLAIN)
    if kind in WINDOWS:
        dk, dkr = max(sess["b"] - sess["a"], 0.0), max(sess["bk"] - sess["ak"], 0.0)
        if dk >= 0.001:
            t = float(now if now is not None else sess["ts"])
            mx, quiet, rise_kwh, rise_share = WINDOWS[kind]
            acc["p"] = {
                "k": kind, "dk": round(dk, 5), "dkr": round(dkr, 5), "e": 0.0, "x": 0.0, "xk": 0.0, "lo": 0.0,
                "hi": 0.0, "hi_ts": t, "rose": False, "thr": round(max(rise_kwh, rise_share * dk), 4), "mx": mx,
                "q": quiet, "start": t, "ts": t, "r": reading if reading is not None else sess.get("r"),
                "day": acc.get("day", ""),
            }
            return sess
        if kind == KIND_SHIFTED:
            return sess  # nothing was moved: nothing to count
    kwh, kr = session_value(sess, kind)
    _add(acc, kwh, kr, True)
    return sess


def five_minute_kwh(stats: dict[str, list[dict[str, Any]]], kind: str) -> dict[float, float]:
    """0.1.0b29: {start ts: kWh} per 5 minutes from the recorder's short-term statistics, summed over the meters.
    A 5 minutes is kept only when every meter has a value for it."""
    per: dict[float, list[float]] = {}
    for rows in stats.values():
        for r in rows or []:
            st = r.get("start")
            if isinstance(st, datetime):
                st = st.timestamp()
            try:
                st = float(st)
                v = float(r.get("change") if kind == "energy" else r.get("mean"))
            except (TypeError, ValueError):
                continue
            per.setdefault(st, []).append(max(v, 0.0) if kind == "energy" else max(v, 0.0) / 1000.0 / 12.0)
    need = len([s for s in stats.values() if s])
    return {t: sum(v) for t, v in per.items() if len(v) >= need and need}


def worked_out(start: float, end: float, base_at: Callable[[float], float | None], measured: dict[float, float],
               price_at: Callable[[float], float], step: float = 300.0) -> dict[str, float]:
    """0.1.0b29: baseline/measured kWh and kr for [start, end) in 5-minute steps (each step weighted by the part of
    it inside the span). A step without a baseline or without a measurement saves nothing (measured = baseline)."""
    out = {"b": 0.0, "a": 0.0, "bk": 0.0, "ak": 0.0}
    t = start - (start % step)
    while t < end:
        a, b = max(t, start), min(t + step, end)
        if b > a:
            mid = (a + b) / 2
            base = base_at(mid)
            share = (b - a) / step
            if base is not None:
                bk = base * (b - a) / HOUR
                ak = measured[t] * share if t in measured else bk
                price = price_at(mid)
                out["b"] += bk
                out["a"] += ak
                out["bk"] += bk * price
                out["ak"] += ak * price
        t += step
    return {k: round(v, 6) for k, v in out.items()}


def close_all(acc: dict[str, Any], now: float) -> bool:
    """0.1.0b26: the part is gone (removed from the settings): count what its open session saved and end its window.
    A moved machine's open session saved nothing. Returns True when something was closed."""
    done = False
    if acc.get("s"):
        if acc.get("k") == KIND_SHIFTED:
            acc.pop("s")
        else:
            acc["k"] = KIND_PLAIN  # no window after it: nothing measures it any more
            _close(acc, now)
        done = True
    if acc.get("p"):
        _end_post(acc, now)
        done = True
    return done


def _add(acc: dict[str, Any], kwh: float, kr: float, same_day: bool) -> None:
    if same_day:
        acc["d_kwh"] = round(acc.get("d_kwh", 0.0) + kwh, 5)
        acc["d_kr"] = round(acc.get("d_kr", 0.0) + kr, 5)
    acc["t_kwh"] = round(acc.get("t_kwh", 0.0) + kwh, 5)
    acc["t_kr"] = round(acc.get("t_kr", 0.0) + kr, 5)


def _end_post(acc: dict[str, Any], now: float) -> dict[str, Any]:
    p = acc.pop("p")
    kwh, kr = post_value(p)
    _add(acc, kwh, kr, p.get("day") == acc.get("day"))
    xk, xkr = post_extra(p)
    acc["last_post"] = {"k": p.get("k"), "dk": p["dk"], "dkr": p["dkr"], "extra": xk, "extra_kr": xkr, "kr": kr, "end": round(now),
                        "day": acc.get("day", "")}
    return {"post": True, "start": p["start"], "ts": now}


def prepend_session(acc: dict[str, Any], day: str, start: float, end: float, vals: dict[str, float],
                    reading: float | None, now: float, kind: str = KIND_PLAIN) -> None:
    """0.1.0b21: put a worked-out part [start, end) in front of today's open session, or open the session with it
    (end = now then). vals holds baseline/measured kWh and kr ("b", "a", "bk", "ak") for that time, counted like
    tick() would have. From here tick() goes on as usual; the session's start moves back, so those hours are also
    left out of later baselines. The added amounts are kept in "bf" so they can be taken out again (undo_backfill)."""
    if acc.get("day") != day and not acc.get("s"):
        acc["day"] = day
        acc["d_kwh"] = 0.0
        acc["d_kr"] = 0.0
    acc["k"] = kind
    add = {k: round(float(vals.get(k) or 0.0), 6) for k in ("b", "a", "bk", "ak")}
    sess = acc.get("s")
    if sess is None:
        sess = acc["s"] = _new_session(reading, now)
    for k, v in add.items():
        sess[k] = sess.get(k, 0.0) + v
    sess["bf"] = {**add, "start": round(start), "end": round(end), "old_start": sess.get("start", end)}
    sess["start"] = start


def add_closed(acc: dict[str, Any], day: str, vals: dict[str, float]) -> tuple[float, float]:
    """0.1.0b21: count a worked-out part of today as a finished session (baseline minus measured, never below 0)."""
    if acc.get("day") != day and not acc.get("s"):
        acc["day"] = day
        acc["d_kwh"] = 0.0
        acc["d_kr"] = 0.0
    kwh = max(float(vals["b"]) - float(vals["a"]), 0.0)
    kr = max(float(vals["bk"]) - float(vals["ak"]), 0.0)
    _add(acc, kwh, kr, acc.get("day") == day)
    return kwh, kr


def remove_closed(acc: dict[str, Any], kwh: float, kr: float) -> None:
    for k, v in (("d_kwh", kwh), ("d_kr", kr), ("t_kwh", kwh), ("t_kr", kr)):
        acc[k] = round(max(float(acc.get(k, 0.0)) - v, 0.0), 5)


def undo_backfill(sess: dict[str, Any]) -> None:
    """Take a worked-out part out of a session again (before it is worked out once more)."""
    bf = sess.pop("bf", None)
    if not bf:
        return
    for k in ("b", "a", "bk", "ak"):
        sess[k] = max(sess.get(k, 0.0) - float(bf.get(k) or 0.0), 0.0)
    sess["start"] = bf.get("old_start", sess.get("start"))


def today(acc: dict[str, Any] | None, day: str) -> tuple[float, float]:
    if not acc:
        return 0.0, 0.0
    kwh = kr = 0.0
    if acc.get("day") == day:
        # 0.1.0b26: an open session only counts on its own day (one left open by a removed part stays in its day).
        kwh, kr = session_value(acc.get("s"), acc.get("k", KIND_PLAIN))
        kwh += acc.get("d_kwh", 0.0)
        kr += acc.get("d_kr", 0.0)
    p = acc.get("p")
    if p and p.get("day") == day:
        pk, pkr = post_value(p)
        kwh += pk
        kr += pkr
    return round(kwh, 4), round(kr, 4)


def total(acc: dict[str, Any] | None) -> tuple[float, float]:
    if not acc:
        return 0.0, 0.0
    kwh, kr = session_value(acc.get("s"), acc.get("k", KIND_PLAIN))
    pk, pkr = post_value(acc.get("p"))
    return round(acc.get("t_kwh", 0.0) + kwh + pk, 4), round(acc.get("t_kr", 0.0) + kr + pkr, 4)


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


def best_start(
    slots: list[Any],
    earliest: float,
    latest_end: float,
    duration: float,
    step: float = 900.0,
    avoid: list[tuple[float, float]] | None = None,
    avoid_tol: float = 0.10,
) -> tuple[float, float] | None:
    """Cheapest start (start ts, average price) for a run of `duration` s inside [earliest, latest_end].
    When `avoid` intervals are given (other planned machines), a non-overlapping window that is at most
    `avoid_tol` kr/kWh dearer is preferred so machines do not stack on top of each other unnecessarily."""
    best: tuple[float, float] | None = None
    best_clear: tuple[float, float] | None = None
    t = earliest - (earliest % step) + (step if earliest % step else 0)
    while t + duration <= latest_end:
        avg = average_price(slots, t, t + duration)
        if avg is not None:
            if best is None or avg < best[1] - 1e-9:
                best = (t, avg)
            if avoid and not any(t < e and t + duration > s for s, e in avoid) and (best_clear is None or avg < best_clear[1] - 1e-9):
                best_clear = (t, avg)
        t += step
    if best is not None and best_clear is not None and best_clear[1] <= best[1] + max(avoid_tol, 0.0) + 1e-9:
        return best_clear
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
