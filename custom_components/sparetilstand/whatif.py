"""0.1.0b36: 'Hvad ville jeg have sparet?' – what-if savings simulator on the user's own meters and prices."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from . import estimate as E
from . import plan as P
from .const import CONF_PRICE_ENTITY, LEVEL_LET, PART_HEAT

if TYPE_CHECKING:
    from .engine import Engine

_LOGGER = logging.getLogger(__name__)


def _hour_in_window(hour: int, fra: int, til: int) -> bool:
    if fra == til:
        return False
    return (hour >= fra or hour < til) if fra > til else (fra <= hour < til)


def _slots_from_stats(rows: list[dict[str, Any]]) -> list[P.Slot]:
    out: list[P.Slot] = []
    for r in rows or []:
        start = r.get("start")
        val = r.get("mean")
        if start is None or val is None:
            continue
        if isinstance(start, datetime):
            ts = start.timestamp()
        else:
            try:
                ts = float(start)
            except (TypeError, ValueError):
                continue
        try:
            p = float(val)
        except (TypeError, ValueError):
            continue
        out.append(P.Slot(ts, ts + 3600.0, p))
    return P.clean_slots(out)


def _slots_from_changes(changes: list[tuple[float, str]], end_ts: float) -> list[P.Slot]:
    """Convert recorder state changes [(ts, state)] into hourly average price slots."""
    pts: list[tuple[float, float]] = []
    for ts, st in sorted(changes, key=lambda x: x[0]):
        try:
            p = float(st)
        except (TypeError, ValueError):
            continue
        pts.append((float(ts), p))
    if not pts:
        return []
    raw: list[P.Slot] = []
    for i, (ts, p) in enumerate(pts):
        nxt = pts[i + 1][0] if i + 1 < len(pts) else end_ts
        e = min(nxt, ts + 3600.0)
        if e > ts:
            raw.append(P.Slot(ts, e, p))
    return P.to_hours(P.clean_slots(raw))


def _periods_hours(periods: list[dict[str, Any]]) -> float:
    return sum(max(0.0, P.ts(p["slut"]) - P.ts(p["start"])) / 3600.0 for p in periods)


def _slot_covered(s: P.Slot, periods: list[dict[str, Any]]) -> bool:
    mid = (s.s + s.e) / 2
    return any(P.ts(p["start"]) <= mid < P.ts(p["slut"]) for p in periods)


def _saving_for_slots(eng: Engine, slots: list[P.Slot], level: str, tz: Any) -> tuple[float, float]:
    """(kWh, kr) saved on `slots` at `level` using the user's own measured baselines."""
    if not slots:
        return 0.0, 0.0
    srcs = eng.row_sources()
    cop, dh = eng.heat_costs()
    tot_kwh = tot_kr = 0.0
    for row, src in srcs.items():
        part = src.get("part") or ""
        if not eng._cell_saves(row, part, level):  # noqa: SLF001
            continue
        prof = eng.count_profile(row, src)
        if not prof:
            continue
        heat = eng.heat_replaced(src)
        light_choice = eng._light_for(level)  # noqa: SLF001
        fac = eng.default_factor(row, part, light_choice)
        if fac <= 0:
            continue
        for s in slots:
            dur_h = (s.e - s.s) / 3600.0
            if dur_h <= 0:
                continue
            base = E.kwh_per_hour(prof, s.s, tz)
            if base is None or base <= 0:
                continue
            kwh = base * dur_h * fac
            eff_p = E.effective_price(s.p, heat and part == PART_HEAT, cop, dh)
            tot_kwh += kwh
            tot_kr += kwh * eff_p
    return tot_kwh, tot_kr


async def simulate_what_if(
    eng: Engine,
    days: int = 30,
    limit: float | None = None,
    spread: float | None = None,
) -> dict[str, Any]:
    """Estimate extra savings (kr/md, kr/år) for lower limit, spread, away-saving and night-saving."""
    days = max(1, min(int(days or 30), 90))
    tz = dt_util.get_default_time_zone()
    price_ent = eng.options.get(CONF_PRICE_ENTITY)
    hist_slots: list[P.Slot] = []
    source = "historik"
    if price_ent:
        try:
            stats = await eng._stats({price_ent}, timedelta(days=days), "hour", {"mean"})  # noqa: SLF001
            hist_slots = _slots_from_stats(stats.get(price_ent) or [])
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Sparetilstand: what_if stats read failed", exc_info=True)
        if len(hist_slots) < 12:
            try:
                end_dt = dt_util.utcnow()
                changes = await eng._read_changes({price_ent}, end_dt - timedelta(days=days), end_dt)  # noqa: SLF001
                hist_slots = _slots_from_changes(changes.get(price_ent) or [], end_dt.timestamp())
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Sparetilstand: what_if history read failed", exc_info=True)
    if len(hist_slots) < 12:
        hist_slots = P.to_hours(eng.slots) if eng.slots else []
        source = "aktuelle_priser"
    if not hist_slots:
        return {
            "ok": False,
            "tekst": "Der er ikke nok prisdata til at regne scenarier ud endnu.",
            "scenarier": [],
        }

    span_days = max((hist_slots[-1].e - hist_slots[0].s) / 86400.0, 1.0)
    to_month = 30.0 / span_days
    to_year = 365.0 / span_days

    base_cfg = eng.settings()
    base_plan = P.build_plan(hist_slots, base_cfg, tz)
    base_periods = [p for p in base_plan["perioder"] if p.get("kor")]
    base_kwh, base_kr, _ = eng.expect_periods(base_periods)
    base_h = _periods_hours(base_periods)

    # 1. Lower price limit
    cur_lim = float(base_cfg.limit)
    test_lim = float(limit) if limit is not None else round(max(1.0, cur_lim - 1.5), 2)
    low_cfg = P.PlanSettings(**{**base_cfg.__dict__, "limit": test_lim})
    low_plan = P.build_plan(hist_slots, low_cfg, tz)
    low_periods = [p for p in low_plan["perioder"] if p.get("kor")]
    low_kwh, low_kr, _ = eng.expect_periods(low_periods)
    low_extra_kr = max(0.0, low_kr - base_kr)
    low_extra_h = max(0.0, _periods_hours(low_periods) - base_h)

    # 2. Daily price spread (prisspring)
    test_spread = float(spread) if spread is not None else (float(base_cfg.spread) if base_cfg.spread > 0 else 2.0)
    spr_cfg = P.PlanSettings(**{**base_cfg.__dict__, "spread": test_spread})
    spr_plan = P.build_plan(hist_slots, spr_cfg, tz)
    spr_periods = [p for p in spr_plan["perioder"] if p.get("kor")]
    _, spr_kr, _ = eng.expect_periods(spr_periods)
    spr_extra_kr = max(0.0, spr_kr - base_kr)
    spr_extra_h = max(0.0, _periods_hours(spr_periods) - base_h)

    # 3. Away saving (tomt hus outside current periods)
    away_intervals: list[list[float]] = []
    try:
        away_intervals = await eng._read_away()  # noqa: SLF001
    except Exception:  # noqa: BLE001
        away_intervals = []
    away_measured = bool(away_intervals)
    vaek_lim = eng.number("vaek_pris_graense")
    away_slots: list[P.Slot] = []
    for s in hist_slots:
        if _slot_covered(s, base_periods) or (vaek_lim > 0 and s.p < vaek_lim):
            continue
        if away_measured:
            if E.interval_overlaps(s.s, s.e, away_intervals):
                away_slots.append(s)
        else:
            dt = datetime.fromtimestamp(s.s, tz)
            if dt.weekday() < 5 and 9 <= dt.hour < 15:
                away_slots.append(s)
    away_level = eng.levels()[0] if eng.levels() else LEVEL_LET
    away_kwh, away_kr = _saving_for_slots(eng, away_slots, away_level, tz)
    away_h = sum((s.e - s.s) / 3600.0 for s in away_slots)

    # 4. Night saving (nat_fra -> nat_til outside current periods)
    fra = int(eng.number("nat_fra")) % 24
    til = int(eng.number("nat_til")) % 24
    nat_lim = eng.number("nat_pris_graense")
    night_slots = [
        s for s in hist_slots
        if not _slot_covered(s, base_periods)
        and (nat_lim <= 0 or s.p >= nat_lim)
        and _hour_in_window(datetime.fromtimestamp(s.s, tz).hour, fra, til)
    ]
    night_kwh, night_kr = _saving_for_slots(eng, night_slots, away_level, tz)
    night_h = sum((s.e - s.s) / 3600.0 for s in night_slots)

    def _row(key: str, titel: str, tekst: str, extra_kr: float, extra_kwh: float, extra_h: float, aktiv: bool) -> dict[str, Any]:
        return {
            "id": key,
            "titel": titel,
            "tekst": tekst,
            "ekstra_kr_md": round(extra_kr * to_month, 1),
            "ekstra_kr_aar": round(extra_kr * to_year),
            "ekstra_kwh_md": round(extra_kwh * to_month, 1),
            "ekstra_timer_md": round(extra_h * to_month, 1),
            "aktiv": aktiv,
        }

    scenarier = [
        _row(
            "vaek_spar",
            "Spar når huset er tomt",
            ("Baseret på dine egne fraværstimer" if away_measured else "Skønnet ud fra 6 hverdags-timer (kl. 09–15)")
            + (f" over {P.kr(vaek_lim)} kr" if vaek_lim > 0 else " (alle priser)"),
            away_kr, away_kwh, away_h, bool(eng.data.get("away_save")),
        ),
        _row(
            "nat_spar",
            f"Nat-sparing (kl. {fra:02d}–{til:02d})",
            f"Laveste niveau ({eng.level_name(away_level)}) i nattetimerne"
            + (f" over {P.kr(nat_lim)} kr" if nat_lim > 0 else " (alle priser)"),
            night_kr, night_kwh, night_h, bool(eng.data.get("night_save")),
        ),
        _row(
            "prisspring",
            f"Dagens prisspring på {P.kr(test_spread)} kr",
            "Sænker grænsen automatisk på dage med store udsving under din normale prisgrænse",
            spr_extra_kr, 0.0, spr_extra_h, float(base_cfg.spread) > 0,
        ),
        _row(
            "lavere_graense",
            f"Prisgrænse på {P.kr(test_lim)} kr (nu {P.kr(cur_lim)} kr)",
            "Hvis du sænker startgrænsen og tager flere dyre timer med",
            low_extra_kr, max(0.0, low_kwh - base_kwh), low_extra_h, False,
        ),
    ]

    return {
        "ok": True,
        "dage": round(span_days, 1),
        "kilde": source,
        "nuvaerende": {
            "pris_graense": cur_lim,
            "kr_md": round(base_kr * to_month, 1),
            "kr_aar": round(base_kr * to_year),
            "kwh_md": round(base_kwh * to_month, 1),
            "timer_md": round(base_h * to_month, 1),
        },
        "scenarier": scenarier,
        "tekst": f"Beregnet ud fra {round(span_days)} dages priser og dine egne målere.",
    }
