"""0.1.0b26 (forslag 8): Prøv i morgen.

Works out what tomorrow's plan would do – which level when, what each part would switch and when, and what would be
put back and to what – without touching anything. It uses the engine's own rules (level_for, level_moves,
wanted_for, profile_forced, selection, cell, runs), stepping through the day the way the one-minute run would, so the
trial and the real day give the same answer.

Read only: no service call, no write to the saved state, the store or the entities. The only thing set is the
engine's `_assume_home` flag for the duration of one synchronous call (no await in between, so nothing else runs
meanwhile): tomorrow is worked out as a day with somebody at home."""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from . import plan as P
from .const import (
    ACT_CONFIRM,
    LEVEL_AUTO,
    LIGHT_DIM,
    LIGHT_OFF,
    MATRIX_KEYS,
    PART_DECOR,
    PART_EXHAUST,
    PART_HEAT,
    PART_LIGHT,
    PART_PLUGS,
    PART_SCREEN,
    PART_VENT,
)

if TYPE_CHECKING:
    from .engine import Engine

MONTHS = ["januar", "februar", "marts", "april", "maj", "juni", "juli", "august", "september", "oktober",
          "november", "december"]
DEL_OF = {v: k for k, v in MATRIX_KEYS.items()} | {PART_LIGHT: "l"}
DEFAULT_NAMES = {PART_LIGHT: "Lys i rummene", PART_DECOR: "Pynt og udendørslys", PART_SCREEN: "Skærm",
                 PART_HEAT: "Varmepumper", PART_VENT: "Ventilation", PART_PLUGS: "Standby-stik",
                 PART_EXHAUST: "Udsugning"}
STATE_WORDS = {"on": "tændt", "off": "slukket", "heat": "varme", "cool": "køl", "auto": "automatik",
               "heat_cool": "automatik", "dry": "affugt", "fan_only": "kun blæser", "unavailable": "svarer ikke",
               "unknown": "ukendt"}
MINUTE = 60.0


def date_text(day: date) -> str:
    return f"{day.day}. {MONTHS[day.month - 1]} {day.year}"


def _hhmm(t: float) -> str:
    return datetime.fromtimestamp(t, dt_util.get_default_time_zone()).strftime("%H.%M")


def _kr(v: float | None) -> str | None:
    return None if v is None else f"{v:.2f}".replace(".", ",")


class TryDay:
    """engine.tryday.simulate(day) -> the timeline (dict, JSON-safe)."""

    def __init__(self, engine: Engine) -> None:
        self.eng = engine

    # ------------------------------------------------------------------ names and words
    def _name(self, key: str) -> str:
        eng = self.eng
        part = eng.parts.get(key)
        if key.startswith("custom_") and part is not None:
            st = eng.hass.states.get(part.entity)
            return str(part.cfg.get("name") or (st.name if st else part.entity))
        own = {PART_LIGHT: "light_name", PART_DECOR: "decor_name", PART_SCREEN: "screen_name",
               PART_EXHAUST: "exhaust_name"}.get(key)
        return str((eng.options.get(own) if own else None) or DEFAULT_NAMES.get(key, key))

    def _ent_name(self, e: str) -> str:
        st = self.eng.hass.states.get(e)
        return str(st.name) if st is not None and st.name else e

    def _state_word(self, e: str) -> str:
        st = self.eng.hass.states.get(e)
        if st is None:
            return "findes ikke"
        if e.startswith("climate.") and st.attributes.get("temperature") is not None and st.state not in ("off",):
            t = str(st.attributes.get("temperature")).replace(".", ",")
            return f"{STATE_WORDS.get(st.state, st.state)} {t} °C"
        unit = st.attributes.get("unit_of_measurement")
        word = STATE_WORDS.get(st.state, st.state)
        return f"{word} {unit}" if unit and word == st.state else word

    def _rows(self) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for r in self.eng.parts_list(estimates=False):
            out.setdefault("c:" + r["id"] if r.get("del") == "c" else r.get("del") or "", []).append(r)
        return out

    def _does(self, key: str, level: str, rows: dict[str, list[dict[str, Any]]]) -> str:
        """What the part does on this level, in plain words (the same texts as the card's level table)."""
        eng = self.eng
        if key == PART_LIGHT:
            light = eng.data.get("light")
            pct = int(eng.number("svagt_procent"))
            return {LIGHT_DIM: f"tænder højst {pct} %", LIGHT_OFF: "tænder ikke af sig selv"}.get(light, "som normalt")
        if key.startswith("custom_"):
            r = (rows.get("c:" + key) or [{}])[0]
            txt = str(r.get("gor") or "slukkes").lower()
        else:
            r = (rows.get(DEL_OF.get(key, "")) or [{}])[0]
            txt = str(r.get("gor") or "slukkes").lower()
        if key == PART_VENT:
            txt += " (kun i de dyreste timer)"
        return txt

    def _devices(self, key: str, sel: Any) -> list[str]:
        """The devices of a part (the level's own choice when the table has one)."""
        eng = self.eng
        part = eng.parts.get(key)
        if key.startswith("custom_") and part is not None:
            return [part.entity]
        if sel is not None:
            return sorted(str(x) for x in sel)
        if key == PART_PLUGS:
            return list(eng.plug_candidates())
        if key == PART_HEAT:
            return [u.get("climate") for u in eng.options.get("heat_pumps") or [] if u.get("climate")]
        if key == PART_DECOR:
            return list(eng.options.get("decor_entities") or [])
        if key == PART_SCREEN:
            return list(eng.options.get("screen_entities") or [])
        if key == PART_EXHAUST:
            sw = eng.options.get("exhaust_switch")
            return [sw] if sw else []
        if key == PART_VENT:
            m = eng.options.get("vent_mode")
            return [m] if m else []
        return []

    def _back_text(self, key: str, devices: list[str], rows: dict[str, list[dict[str, Any]]]) -> str:
        if key == PART_LIGHT:
            return "Lyset tænder og slukker som det plejer igen"
        if key == PART_VENT:
            return "Ventilationen går tilbage til sit normale trin"
        parts = [f"{self._ent_name(e)}: {self._state_word(e)}" for e in devices[:8]]
        txt = "Tilbage som nu – " + ", ".join(parts) if parts else "Sættes tilbage, som det var"
        if len(devices) > 8:
            txt += f" og {len(devices) - 8} mere"
        if key.startswith("custom_"):
            info = str((rows.get("c:" + key) or [{}])[0].get("info") or "")
            if "billigste time" in info and " – " in info:
                when = info.split(" – ", 1)[1].split(". ", 1)[0]
                txt += f". Tændes {when}"
        return txt

    # ------------------------------------------------------------------ the simulation
    def _state_at(self, t: float, level: str, sel_cache: dict[str, Any]) -> dict[str, tuple[bool, tuple[str, ...]]]:
        """{part key: (switched, devices)} at time t on this level – the run's own rules."""
        eng = self.eng
        if level not in sel_cache:
            sel_cache[level] = eng.selection(level)
        sel = sel_cache[level]
        expensive = any(P.ts(p["start"]) <= t < P.ts(p["slut"]) for p in eng.plan.get("dyre") or [])
        wanted = eng.wanted_for(level, True, expensive, sel)
        for cp in eng.profile_forced(True):
            wanted[cp.key] = True
        jobs = {j.get("entity") for j in (eng.data.get("machine_jobs") or {}).values() if isinstance(j, dict)}
        out: dict[str, tuple[bool, tuple[str, ...]]] = {}
        for key in eng.part_order():
            part = eng.part(key)
            if part is None or not part.configured():
                continue
            on = bool(wanted.get(key))
            devs = self._devices(key, sel.get(key))
            if jobs:
                if key.startswith("custom_") and part.entity in jobs:
                    on = False  # a planned machine start: left alone (machines_filter)
                devs = [x for x in devs if x not in jobs]
                if key == PART_PLUGS and on and not devs:
                    on = False
            out[key] = (on, tuple(devs) if on else ())
        return out

    def simulate(self, day: date | None = None) -> dict[str, Any]:
        eng = self.eng
        tz = dt_util.get_default_time_zone()
        today = dt_util.now().date()
        day = day or today + timedelta(days=1)
        day_s = day.isoformat()
        start_day = datetime.combine(day, datetime.min.time(), tz).timestamp()
        end_day = start_day + 86400 + 3600  # (a period over midnight still counts for its own day)
        now = time.time()
        out: dict[str, Any] = {
            "dag": day_s, "dato_tekst": date_text(day), "beregnet": dt_util.now().isoformat(timespec="seconds"),
            "priser": False, "koerer": False, "perioder": [], "tidslinje": [], "dele": [], "noter": [], "forbered": [],
            "provekorsel": eng.dry_run, "niveau_valg": eng.data.get("level"),
        }
        slots = list(eng.slots)
        out["priser"] = any(start_day <= s.s < start_day + 86400 and s.e <= (eng.real_end or 0) for s in slots)
        if day > today and not out["priser"]:
            out["noter"].append("Priserne for i morgen er ikke kommet endnu. De kommer normalt omkring kl. 13.")
            return out
        rows = self._rows()
        cur = eng.data.get("active_level")
        since = float(eng.data.get("active_since") or 0)
        hold = eng.number("auto_hold_min") * 60
        names = eng.level_names()
        parts_seen: dict[str, dict[str, Any]] = {}
        sel_cache: dict[str, Any] = {}
        eng._assume_home = True
        try:
            periods = sorted(eng.plan.get("perioder") or [], key=lambda p: P.ts(p["start"]))
            for p in periods:
                ps, pe = P.ts(p["start"]), P.ts(p["slut"])
                if pe <= now or ps >= end_day:
                    continue
                ours = p["dag"] == day_s
                runs = eng.runs(p)
                if ours:
                    why = ""
                    if not runs:
                        if eng.period_skipped(p) or p["dag"] == eng.data.get("skip_day"):
                            why = "Sprunget over"
                        elif not p.get("kor") and p["dag"] != eng.data.get("force_day"):
                            why = "Prisen er ikke høj nok længe nok – Sparetilstand er ikke nødvendig"
                        else:
                            why = "Venter på dit ja (beskeden om i morgen)"
                    out["perioder"].append({"start": p["start"], "slut": p["slut"], "fra": P.hhmm(p["start"]),
                                            "til": P.hhmm(p["slut"]), "koerer": runs, "grund": why, "niveauer": []})
                if not runs:
                    continue
                if ours:
                    self._prepare(p, ps, now, slots, out)  # 0.1.0b27: Forbered før perioden
                # Step through the period like the one-minute run: at every price change, every start/end of an
                # expensive stretch and when a held level may step down.
                marks = {ps, pe}
                marks |= {s.s for s in slots if ps < s.s < pe}
                for d in eng.plan.get("dyre") or []:
                    marks |= {x for x in (P.ts(d["start"]), P.ts(d["slut"])) if ps < x < pe}
                if ps > now:
                    cur, since = self._before(ps, cur, since, slots)
                t = max(ps, now)
                prev: dict[str, tuple[bool, tuple[str, ...]]] = {}
                first = True
                timeline = out["tidslinje"] if ours else None
                lv_list = out["perioder"][-1]["niveauer"] if ours else None
                while t < pe:
                    price = P.price_at(slots, t)
                    target = eng.level_for(p, price if price is not None else 0.0)
                    held = (t - since) / 60
                    if cur is None or eng.level_moves(cur, target, True, held):
                        changed = cur != target
                        cur, since = target, t
                        if ours and (changed or first):
                            lv_list.append({"fra": _hhmm(t), "niveau": cur, "navn": names.get(cur, cur),
                                            "pris": _kr(price)})
                            timeline.append({"tid": _hhmm(t), "ts": t, "slags": "start" if first else "niveau",
                                             "tekst": (f"{'Sparetilstand starter' if ps >= now else 'I gang nu'} på {names.get(cur, cur)}" if first
                                                       else f"Niveau {names.get(cur, cur)}")
                                             + (f" (strømmen koster {_kr(price)} kr)" if price is not None else "")})
                    elif ours and first:
                        lv_list.append({"fra": _hhmm(t), "niveau": cur, "navn": names.get(cur, cur), "pris": _kr(price)})
                        timeline.append({"tid": _hhmm(t), "ts": t, "slags": "start",
                                         "tekst": f"{'Sparetilstand starter' if ps >= now else 'I gang nu'} på {names.get(cur, cur)}"})
                    state = self._state_at(t, cur, sel_cache)
                    if ours:
                        for key, (on, devs) in state.items():
                            was_on, was_devs = prev.get(key, (False, ()))
                            if on and not was_on:
                                ps_ = parts_seen.setdefault(key, {"id": key, "navn": self._name(key), "gange": []})
                                ps_["gange"].append({"fra": _hhmm(t), "til": None, "gor": self._does(key, cur, rows),
                                                     "enheder": [self._ent_name(e) for e in devs]})
                                confirm = any(eng.cell(r, cur) == ACT_CONFIRM for r in
                                              ([key] if key.startswith("custom_") else [f"stik:{e}" for e in devs]))
                                timeline.append({"tid": _hhmm(t), "ts": t, "slags": "til", "del": key,
                                                 "navn": self._name(key), "tekst": self._does(key, cur, rows)
                                                 + (" – spørger først, hvis den er i brug" if confirm else "")})
                            elif on and devs != was_devs:
                                # Same part, other devices on this level: the new ones are switched, the ones left
                                # out are put back.
                                g = parts_seen[key]["gange"][-1]
                                more = [e for e in devs if e not in was_devs]
                                less = [e for e in was_devs if e not in devs]
                                g["enheder"] = list(dict.fromkeys([*g["enheder"], *(self._ent_name(e) for e in more)]))
                                if more:
                                    timeline.append({"tid": _hhmm(t), "ts": t, "slags": "til", "del": key,
                                                     "navn": self._name(key), "tekst": self._does(key, cur, rows)
                                                     + ": " + ", ".join(self._ent_name(e) for e in more)})
                                if less:
                                    timeline.append({"tid": _hhmm(t), "ts": t, "slags": "tilbage", "del": key,
                                                     "navn": self._name(key),
                                                     "tekst": self._back_text(key, less, rows)})
                            elif was_on and not on:
                                self._close(parts_seen, key, t)
                                timeline.append({"tid": _hhmm(t), "ts": t, "slags": "tilbage", "del": key,
                                                 "navn": self._name(key),
                                                 "tekst": self._back_text(key, list(was_devs), rows)})
                    prev = state
                    first = False
                    nxt = min([m for m in marks if m > t] or [pe])
                    if cur != target:
                        due = since + hold
                        if t < due < nxt:
                            nxt = -(-due // MINUTE) * MINUTE  # the first one-minute run once the hold time is over
                    t = nxt
                if ours:
                    for key, (on, devs) in prev.items():
                        if on:
                            self._close(parts_seen, key, pe)
                            timeline.append({"tid": _hhmm(pe), "ts": pe, "slags": "tilbage", "del": key,
                                             "navn": self._name(key), "tekst": self._back_text(key, list(devs), rows)})
                    timeline.append({"tid": _hhmm(pe), "ts": pe, "slags": "slut",
                                     "tekst": "Perioden slutter – alt er sat tilbage"})
        finally:
            eng._assume_home = False
        out["koerer"] = any(x["koerer"] for x in out["perioder"])
        out["dele"] = list(parts_seen.values())
        out["tidslinje"].sort(key=lambda x: (x["ts"], {"slut": 3, "tilbage": 0, "forbered": 0, "start": 1, "niveau": 1,
                                                       "til": 2}.get(x["slags"], 2)))
        if not out["perioder"]:
            out["noter"].append("Strømmen bliver ikke dyr nok til, at Sparetilstand skal spare.")
        elif not out["koerer"]:
            out["noter"].append("Sparetilstand kører ikke den dag.")
        if eng.data.get("level") == LEVEL_AUTO:
            out["noter"].append("Niveauet følger prisen, som det står i planen.")
        if eng.away_cells() or eng.data.get("away_full"):
            out["noter"].append("Regnet ud, som om nogen er hjemme. Er alle væk, sparer den mere.")
        if eng.dry_run:
            out["noter"].append("Prøvekørsel er slået til – i virkeligheden bliver intet slukket.")
        return out

    def _prepare(self, p: dict[str, Any], ps: float, now: float, slots: list[Any], out: dict[str, Any]) -> None:
        """0.1.0b27: the rows with "Forbered før perioden" – the same rule as the run (prepare.py): the first cheap
        minute in the window before the start, and only rows the level table really switches in the period."""
        from .prepare import first_cheap  # noqa: PLC0415

        eng = self.eng
        if float(eng.data.get("pause_until") or 0) > ps:
            return
        limit = eng.prep_limit()
        dyre = eng.plan.get("dyre") or []
        for row, c in sorted(eng.prep_cfg().items()):
            if not isinstance(c, dict) or eng.prep_choices(row) is None or not eng.prep_switched(row, p):
                continue
            t0 = max(ps - float(c.get("min") or 0) * 60, now)
            tp = first_cheap(slots, dyre, limit, t0, ps) if t0 < ps else None
            if tp is None:
                continue
            name = eng.prep_row_name(row)
            what = eng.prep_text(row, c)
            out["forbered"].append({"del": row, "navn": name, "fra": _hhmm(tp), "til": _hhmm(ps), "tekst": what})
            out["tidslinje"].append({"tid": _hhmm(tp), "ts": tp, "slags": "forbered", "del": row, "navn": name,
                                     "tekst": f"Forbereder: {what} – bagefter sættes den tilbage, som den var før"})

    def _before(self, ps: float, cur: str | None, since: float, slots: list[Any]) -> tuple[str | None, float]:
        """The level just before a period starts. While Sparetilstand is off, the run follows the price at once
        (no hold), so the level is the one for the price the minute before, set when that price stretch began."""
        eng = self.eng
        t = ps - MINUTE
        lv = eng.level_for(None, self._price(slots, t))
        if lv == cur:
            return cur, since
        start = t
        for s in sorted((x for x in slots if x.e <= ps), key=lambda x: -x.s):
            if s.s < since or eng.level_for(None, s.p) != lv:
                break
            start = s.s
        return lv, max(start, since)

    @staticmethod
    def _price(slots: list[Any], t: float) -> float:
        p = P.price_at(slots, t)
        return p if p is not None else 0.0

    @staticmethod
    def _close(seen: dict[str, dict[str, Any]], key: str, t: float) -> None:
        g = (seen.get(key) or {}).get("gange") or []
        if g and g[-1]["til"] is None:
            g[-1]["til"] = _hhmm(t)
