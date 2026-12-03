"""0.1.0b25: the overview – what is switched off right now, the saving over time and the expected saving per hour.

1. "Det er slukket lige nu" (`off_now`): one row per device Sparetilstand holds right now, with its status in plain
   words (slukket af Sparetilstand / tændt af en person / venter / fejlede / venter på den billigste time) and a
   "Tænd igen" button (`release`, service `taend_igen`). A released device is put back at once (no waiting for the
   cheapest hour) and left alone for the rest of the period – the same rule as a device a person switched on
   ("overstyret"), which is forgotten when the period ends.
2. "Besparelse over tid" (`History`): the saving per day (kr + kWh + per device), from 0.1.0b18's real savings (the
   same running totals as the month report of 0.1.0b23), kept in its own store for at most HISTORY_DAYS days. The
   year view uses the month reports for months before the daily history began.
3. "Forventet besparelse pr. time" (`hour_savings`): the expected saving of each price slot (quarter or hour) of the
   planned periods – the same rule as the forecast ("Forventet"), only split per slot. Shown in the price charts.

Everything here is a nicety: errors are logged, never raised into the run.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import estimate as E
from . import plan as P
from .const import DOMAIN, PART_DECOR, PART_EXHAUST, PART_HEAT, PART_PLUGS, PART_SCREEN, PART_VENT
from .report import MONTHS, month_key, month_name

if TYPE_CHECKING:
    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

HISTORY_DAYS = 400
HISTORY_VERSION = 1
TOP = 5
HOUR_CACHE_S = 300.0

# Status of a row in "Det er slukket lige nu" (also the card's filter/colour keys)
ST_OFF = "slukket"  # switched off (or turned down) by Sparetilstand
ST_PERSON = "overstyret"  # switched on by a person (or "Tænd igen") – left alone for the rest of the period
ST_WAIT = "venter"  # in use – waits until it is free; or being put back
ST_FAIL = "fejl"  # did not do what it was told (the read-back check)
ST_CHEAP = "billig"  # waits for the cheapest hour before it is put back
STATUS_TEXT = {
    ST_OFF: "Slukket af Sparetilstand", ST_PERSON: "Tændt af en person", ST_WAIT: "Venter",
    ST_FAIL: "Fejlede", ST_CHEAP: "Venter på den billigste time",
}
ORDER = {ST_FAIL: 0, ST_OFF: 1, ST_CHEAP: 2, ST_WAIT: 3, ST_PERSON: 4}
# Releasable row ids: "<group>:<entity>" for single devices inside a group, the part key for a whole part.
GROUP_PREFIX = {"stik": PART_PLUGS, "varme": PART_HEAT}
WHOLE = (PART_VENT, PART_EXHAUST, PART_DECOR, PART_SCREEN)
WHOLE_NAMES = {PART_VENT: "Ventilation", PART_EXHAUST: "Udsugning", PART_DECOR: "Pynt og udendørslys",
               PART_SCREEN: "Skærm"}
WHOLE_ICONS = {PART_VENT: "mdi:fan", PART_EXHAUST: "mdi:fan-off", PART_DECOR: "mdi:string-lights",
               PART_SCREEN: "mdi:monitor"}
KEY_RELEASED = "frigivet"


def _hm(t: float) -> str:
    return dt_util.as_local(dt_util.utc_from_timestamp(t)).strftime("%H.%M")


def _iso(t: float) -> str:
    return dt_util.as_local(dt_util.utc_from_timestamp(t)).isoformat()


def _clean(name: str) -> str:
    return re.sub(r"\s*\([^)]*\)\s*$", "", str(name or "")).strip()


# ---------------------------------------------------------------------------------------------- 1. off right now
class Overview:
    """One per engine (engine.overview)."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.history = History(engine)
        self._hours: tuple[Any, list[dict[str, Any]]] | None = None

    # ------------------------------------------------------------------ released devices
    @property
    def released(self) -> dict[str, Any]:
        r = self.engine.data.get(KEY_RELEASED)
        return r if isinstance(r, dict) else {}

    def released_entities(self) -> set[str]:
        return {k.split(":", 1)[1] for k in self.released if ":" in k}

    def apply(self, wanted: dict[str, bool]) -> None:
        """Hook in the run (after the level's wishes, before the parts switch): released whole parts and own parts are
        not wanted for the rest of the period; released single devices are taken out of their group's selection, so
        the group does not switch them off again."""
        e = self.engine
        rel = self.released
        if not rel:
            return
        if not e.data.get("on"):
            e.data.pop(KEY_RELEASED, None)  # the period is over: everything is free to save again next time
            return
        for key in rel:
            if ":" not in key and key in wanted:
                wanted[key] = False
        ents = self.released_entities()
        for part, sel in list(e._sel.items()):  # noqa: SLF001
            if sel is not None and ents & set(sel):
                e._sel[part] = set(sel) - ents  # noqa: SLF001

    def _name(self, entity: str) -> str:
        st = self.engine.hass.states.get(entity)
        return _clean(st.name) if st is not None and st.name else entity

    def _icon(self, entity: str, default: str) -> str:
        st = self.engine.hass.states.get(entity)
        return (st.attributes.get("icon") if st is not None else None) or default

    # ------------------------------------------------------------------ the list
    def off_now(self) -> list[dict[str, Any]]:
        try:
            return self._off_now()
        except Exception:  # noqa: BLE001 - never break the sensor
            _LOGGER.exception("Sparetilstand: the list of what is off now failed")
            return []

    def _off_now(self) -> list[dict[str, Any]]:  # noqa: C901 - one branch per kind of part
        e = self.engine
        d = e.data
        rows: dict[str, dict[str, Any]] = {}
        on = bool(d.get("on"))
        dry = bool(e.dry_run)

        def add(rid: str, name: str, icon: str, status: str, text: str, since: Any = None, can: bool = True,
                entity: str | None = None) -> None:
            rows[rid] = {"id": rid, "navn": name, "ikon": icon, "status": status, "status_tekst": STATUS_TEXT[status],
                         "tekst": text, "siden": _iso(float(since)) if isinstance(since, (int, float)) else None,
                         "kan_taendes": bool(can), "entity_id": entity}

        for key, sv in (d.get("saved") or {}).items():
            if not isinstance(sv, dict) or (sv.get("_dry") and not dry):
                continue
            t0 = sv.get("_t")
            restoring = bool(sv.get("_restoring"))
            if key == PART_PLUGS:
                for ent in sv.get("off") or []:
                    add(f"stik:{ent}", self._name(ent), self._icon(ent, "mdi:power-plug-outline"),
                        ST_WAIT if restoring else ST_OFF, "Tændes igen nu" if restoring else "Står på standby",
                        t0, not restoring, ent)
                for w in sv.get("wait") or []:
                    ent = w.rstrip("*")
                    add(f"stik:{ent}", self._name(ent), self._icon(ent, "mdi:power-plug-outline"), ST_WAIT,
                        "I brug – slukkes, når den er færdig", None, True, ent)
            elif key == PART_HEAT:
                part = e.parts.get(PART_HEAT)
                rws = part._rows(sv) if part is not None else []  # noqa: SLF001
                for r in rws:
                    ent = r.get("id")
                    if ent:
                        add(f"varme:{ent}", self._heat_name(ent), "mdi:heat-pump-outline",
                            ST_WAIT if restoring else ST_OFF,
                            "Tændes igen – venter på at den svarer" if restoring else "Den anden varme tager over",
                            t0, not restoring, ent)
                for r in (sv.get("ud") or {}).get("u") or []:
                    ent = r.get("id")
                    if ent:
                        add(f"varme:{ent}", self._heat_name(ent), "mdi:heat-pump-outline", ST_WAIT,
                            "Tændes igen – venter på at den svarer", None, False, ent)
            elif key in WHOLE:
                if key == PART_EXHAUST and not sv.get("gp") and not restoring:
                    continue  # the exhaust runs (safety) – nothing is off
                if key == PART_SCREEN and not any(
                        s == "on" and (e.hass.states.get(x) is None or e.hass.states.get(x).state != "on")
                        for x, s in (sv.get("s") or {}).items()):
                    continue  # no screen is off right now (somebody is there)
                text = {PART_VENT: "Kører et trin lavere", PART_EXHAUST: "Holder pause",
                        PART_DECOR: "", PART_SCREEN: "Når ingen er der"}[key]
                if key == PART_VENT:
                    try:
                        text = e.parts[PART_VENT].status(sv)
                    except Exception:  # noqa: BLE001
                        pass
                add(key, WHOLE_NAMES[key], WHOLE_ICONS[key], ST_WAIT if restoring else ST_OFF,
                    "Sættes tilbage nu" if restoring else text, t0, not restoring)
            elif key.startswith("custom_"):
                part = e.part(key)
                if part is None:
                    continue
                ent = getattr(part, "entity", None)
                name = _clean(str(part.cfg.get("name") or (self._name(ent) if ent else key)))
                icon = part.cfg.get("icon") or (self._icon(ent, "mdi:tune-variant") if ent else "mdi:tune-variant")
                if isinstance(sv.get("rt"), (int, float)):
                    add(key, name, icon, ST_CHEAP, f"Tændes kl. {_hm(float(sv['rt']))}, når strømmen er billigst",
                        t0, True, ent)
                elif sv.get("rs"):
                    add(key, name, icon, ST_WAIT, "Tændes igen, når den svarer", t0, False, ent)
                elif sv.get("th"):
                    add(key, name, icon, ST_WAIT, "For varm – tændt, til den er kølet ned", t0, False, ent)
                elif sv.get("paused"):
                    add(key, name, icon, ST_WAIT, "I brug – tændt så længe", t0, True, ent)
                elif restoring:
                    add(key, name, icon, ST_WAIT, "Sættes tilbage nu", t0, False, ent)
                else:
                    off = str(part.cfg.get("value", "off")) == "off"
                    add(key, name, icon, ST_OFF, "" if off else "Skruet ned", t0, True, ent)

        # Own parts in use: waiting until they are free (only while saving).
        if on:
            for cp in e.custom_parts():
                if cp.key not in rows and cp.key not in (d.get("saved") or {}) and getattr(cp, "waiting", False):
                    add(cp.key, _clean(str(cp.cfg.get("name") or self._name(cp.entity))),
                        cp.cfg.get("icon") or self._icon(cp.entity, "mdi:tune-variant"), ST_WAIT,
                        "I brug – venter, til den er færdig", None, True, cp.entity)

        # Switched on by a person (or "Tænd igen") – left on for the rest of the period.
        by_ent = {r["entity_id"]: r for r in rows.values() if r.get("entity_id")}
        ov = d.get("overstyret") if isinstance(d.get("overstyret"), dict) else {}
        rel = self.released
        rel_ents = {k.split(":", 1)[1] if ":" in k else (getattr(e.part(k), "entity", None) or k): (k, v)
                    for k, v in rel.items()}
        if on:
            for ent, v in ov.items():
                if ent in rel_ents:
                    continue
                t = (v or {}).get("t") if isinstance(v, dict) else None
                rid = self._rid_for(ent)
                rows.pop(by_ent.get(ent, {}).get("id", ""), None)
                add(rid, self._name(ent), self._icon(ent, "mdi:power"), ST_PERSON,
                    (f"Tændt i hånden kl. {_hm(float(t))}" if t else "Tændt i hånden") + " – slukkes ikke igen i denne periode",
                    t, False, ent)
            for ent, (k, v) in rel_ents.items():
                t = (v or {}).get("t") if isinstance(v, dict) else None
                rows.pop(by_ent.get(ent, {}).get("id", ""), None)
                rows.pop(k, None)
                name = WHOLE_NAMES.get(k) or (self._heat_name(ent) if k.startswith("varme:") else None)
                if name is None:
                    part = e.part(k)
                    name = _clean(str(part.cfg.get("name"))) if part is not None and part.cfg.get("name") else self._name(ent)
                add(k, name, WHOLE_ICONS.get(k) or self._icon(ent, "mdi:power"), ST_PERSON,
                    (f"Tændt igen kl. {_hm(float(t))}" if t else "Tændt igen") + " – slukkes ikke igen i denne periode",
                    t, False, ent if ent != k else None)

        # Did not follow (the read-back check of 0.1.0b20): shown on the device's row, or as a row of its own.
        try:
            failed = list(e.verify.failed.values())
        except Exception:  # noqa: BLE001
            failed = []
        for f in failed:
            ent = f.get("entity")
            r = by_ent.get(ent) if ent else None
            if r is not None and r["id"] in rows:
                rows[r["id"]].update(status=ST_FAIL, status_tekst=STATUS_TEXT[ST_FAIL], tekst=f.get("tekst") or "Fejlede")
            else:
                rid = self._rid_for(ent) if ent else f"fejl:{f.get('navn')}"
                add(rid, _clean(f.get("navn") or ent or "Enhed"), self._icon(ent, "mdi:alert-circle-outline") if ent
                    else "mdi:alert-circle-outline", ST_FAIL, f.get("tekst") or "Gjorde ikke som den skulle",
                    f.get("t"), False, ent)
        out = list(rows.values())
        out.sort(key=lambda r: (ORDER.get(r["status"], 9), str(r["navn"]).lower()))
        return out

    def _heat_name(self, ent: str) -> str:
        from .const import CONF_HEAT_PUMPS, HP_CLIMATE, HP_NAME  # noqa: PLC0415

        for u in self.engine.options.get(CONF_HEAT_PUMPS) or []:
            if u.get(HP_CLIMATE) == ent and u.get(HP_NAME):
                return _clean(str(u[HP_NAME]))
        return self._name(ent)

    def _rid_for(self, ent: str) -> str:
        e = self.engine
        for cp in e.custom_parts():
            if cp.entity == ent:
                return cp.key
        if ent in e.plug_candidates():
            return f"stik:{ent}"
        return f"enhed:{ent}"

    def summary(self, rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        rows = self.off_now() if rows is None else rows
        cnt = {k: 0 for k in STATUS_TEXT}
        for r in rows:
            cnt[r["status"]] = cnt.get(r["status"], 0) + 1
        return {"antal": len(rows), "slukket": cnt[ST_OFF] + cnt[ST_CHEAP], "pr_status": cnt}

    # ------------------------------------------------------------------ "Tænd igen"
    async def release(self, rid: str, context: Any = None) -> dict[str, Any]:
        """Put one row back now and leave it alone for the rest of the period. Raises ValueError for an unknown row."""
        e = self.engine
        d = e.data
        row = next((r for r in self.off_now() if r["id"] == rid), None)
        if row is None:
            raise ValueError(f"{rid} er ikke slukket af Sparetilstand lige nu")
        if not row["kan_taendes"]:
            raise ValueError(f"{row['navn']} kan ikke tændes herfra lige nu")
        uid = getattr(context, "user_id", None) if context is not None else None
        now = time.time()
        async with e._lock:  # noqa: SLF001
            rel = dict(self.released)
            rel[rid] = {"t": now, "person": bool(uid)}
            d[KEY_RELEASED] = rel
            ctx = {**e._ctx(), "haste": True}  # noqa: SLF001 - no waiting for the cheapest hour
            ents: list[str] = []
            if ":" in rid:
                group = GROUP_PREFIX.get(rid.split(":", 1)[0])
                ent = rid.split(":", 1)[1]
                ents = [ent]
                saved = d["saved"].get(group) if group else None
                part = e.parts.get(group) if group else None
                if saved is not None and part is not None:
                    prev = e._real_task  # noqa: SLF001
                    e._real_task = None if saved.get("_dry") else asyncio.current_task()  # noqa: SLF001
                    try:
                        d["saved"][group] = await part.release(ctx, saved, ent)
                    finally:
                        e._real_task = prev  # noqa: SLF001
                if group == PART_PLUGS:
                    # the existing hand rule: a plug switched on during the period stays on until it ends
                    ov = dict(d.get("overstyret") or {})
                    ov[ent] = {"t": now, "person": bool(uid), "kort": True}
                    d["overstyret"] = ov
            else:
                part = e.part(rid)
                saved = d["saved"].get(rid)
                if part is not None and saved is not None:
                    ent = getattr(part, "entity", None)
                    ents = [ent] if ent else sorted(part.held(saved))
                    await e._step(rid, part, saved, False, ctx)  # noqa: SLF001 - the normal put-back, at once
            e.log(f"{row['navn']} tændt igen fra kortet – lades være resten af perioden")
            try:
                from .logbook import K_BACK, WHO_PERSON, WHO_SELF  # noqa: PLC0415

                person = e.logbook.person_name(uid) if uid else None
                e.logbook.add(K_BACK, "Tændt igen fra kortet – slukkes ikke igen i denne periode",
                              [x for x in ents if x], WHO_PERSON if uid else WHO_SELF, person)
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Sparetilstand: log book line for release failed", exc_info=True)
            e.save()
        e.notify_entities()
        e.request_run("release")
        return {"del": rid, "navn": row["navn"]}

    # ------------------------------------------------------------------ 3. expected saving per price slot
    def hour_savings(self) -> list[dict[str, Any]]:
        """[{start, slut, kr, kwh}] per price slot of the planned periods (both days), slots without a saving left out.
        Cached for five minutes (and until the plan or the prices change)."""
        e = self.engine
        try:
            pp = [p for p in e.plan.get("perioder") or []
                  if (p.get("kor") or e.runs(p)) and not e.period_skipped(p)]
            key = (tuple((p["start"], p["slut"], tuple((n.get("start"), n.get("niveau")) for n in p.get("niveauer") or []))
                         for p in pp), len(e.slots), e.slots[0].s if e.slots else 0, e.data.get("level"),
                   e.data.get("light"), id(e.baselines), len(e.baselines), int(time.time() // HOUR_CACHE_S))
            if self._hours is not None and self._hours[0] == key:
                return self._hours[1]
            out = self._hour_savings(pp)
            self._hours = (key, out)
            return out
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Sparetilstand: expected saving per hour failed")
            return []

    def _hour_savings(self, pp: list[dict[str, Any]]) -> list[dict[str, Any]]:
        e = self.engine
        if not pp or not e.slots:
            return []
        tz = dt_util.get_default_time_zone()
        cop, dh = e.heat_costs()
        acc: dict[float, list[float]] = {}
        spans = [(P.ts(p["start"]), P.ts(p["slut"]), p) for p in pp]
        for row, src in e.row_sources().items():
            prof = e.baselines.get(row)
            if not prof or e.savings_kind(row, src) == E.KIND_SHIFTED:
                continue
            heat = e.heat_replaced(src)
            for a0, b0, p in spans:
                for s in e.slots:
                    a, b = max(float(s.s), a0), min(float(s.e), b0)
                    if b <= a:
                        continue
                    base = E.kwh_per_hour(prof, a, tz)
                    if base is None:
                        continue
                    f = e._factor_at(row, src["part"], p, a)  # noqa: SLF001
                    if f <= 0:
                        continue
                    k = base * (b - a) / 3600.0 * f
                    x = acc.setdefault(float(s.s), [float(s.e), 0.0, 0.0])
                    x[1] += k
                    x[2] += k * E.effective_price(float(s.p), heat, cop, dh)
        return [{"start": _iso(t), "slut": _iso(v[0]), "kwh": round(v[1], 4), "kr": round(v[2], 3)}
                for t, v in sorted(acc.items()) if v[2] >= 0.0005 or v[1] >= 0.0005]


# ---------------------------------------------------------------------------------------------- 2. history
class History:
    """The saving per day, kept in its own store (sparetilstand.<entry>.historik) for at most HISTORY_DAYS days."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.store: Store = Store(engine.hass, HISTORY_VERSION, f"{DOMAIN}.{engine.entry.entry_id}.historik")
        self.data: dict[str, Any] = {"dage": [], "aaben": None, "navne": {}}
        self._loaded = False

    async def async_load(self) -> None:
        try:
            got = await self.store.async_load()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Sparetilstand: could not read the saving history")
            got = None
        if isinstance(got, dict):
            self.data = {"dage": [x for x in got.get("dage") or [] if isinstance(x, dict) and x.get("d")],
                         "aaben": got.get("aaben") if isinstance(got.get("aaben"), dict) else None,
                         "navne": dict(got.get("navne") or {})}
        self._loaded = True

    def _save(self) -> None:
        if self.engine._stopping:  # noqa: SLF001
            return
        self.store.async_delay_save(lambda: self.data, 5)

    def totals(self) -> dict[str, list[float]]:
        return {r: [round(float(x), 5) for x in E.total(a)] for r, a in (self.engine.est().get("acc") or {}).items()}

    def today_values(self, day: str) -> dict[str, list[float]]:
        return {r: [float(x) for x in E.today(a, day)] for r, a in (self.engine.est().get("acc") or {}).items()}

    # ------------------------------------------------------------------ every minute
    def tick(self, now: datetime | None = None) -> None:
        try:
            self._tick(now or dt_util.now())
        except Exception:  # noqa: BLE001 - never break the run
            _LOGGER.exception("Sparetilstand: saving history failed")

    def _tick(self, now: datetime) -> None:
        if not self._loaded:
            return
        day = now.date().isoformat()
        op = self.data.get("aaben")
        if not op:
            # First time: today counts from midnight (what is saved today so far), later days from the totals.
            tot = self.totals()
            td = self.today_values(day)
            self.data["aaben"] = {"d": day, "tot": {r: [v[0] - td.get(r, [0, 0])[0], v[1] - td.get(r, [0, 0])[1]]
                                                    for r, v in tot.items()}}
            self._save()
            return
        if op.get("d") != day:
            self.close(day)

    def _rows(self, open_tot: dict[str, Any], tot: dict[str, list[float]]) -> dict[str, list[float]]:
        out = {}
        for r, (k, x) in tot.items():
            o = open_tot.get(r) or [0.0, 0.0]
            dk, dx = k - float(o[0]), x - float(o[1])
            if abs(dx) >= 0.005 or abs(dk) >= 0.0005:
                out[r] = [round(dk, 4), round(dx, 3)]
        return out

    def _names(self) -> dict[str, str]:
        try:
            return self.engine.month._names()  # noqa: SLF001 - the same names as the month report
        except Exception:  # noqa: BLE001
            return {}

    def close(self, new_day: str) -> dict[str, Any]:
        op = self.data["aaben"]
        tot = self.totals()
        rows = self._rows(op.get("tot") or {}, tot)
        rec = {"d": op["d"], "kr": round(sum(v[1] for v in rows.values()), 2),
               "kwh": round(sum(v[0] for v in rows.values()), 3), "e": rows}
        self.data["navne"].update({r: n for r, n in self._names().items() if r in rows})
        days = [x for x in self.data["dage"] if x.get("d") != rec["d"]] + [rec]
        days.sort(key=lambda x: x["d"])
        self.data["dage"] = days[-HISTORY_DAYS:]
        self.data["aaben"] = {"d": new_day, "tot": tot}
        self._save()
        return rec

    def today(self) -> dict[str, Any] | None:
        op = self.data.get("aaben")
        if not op:
            return None
        rows = self._rows(op.get("tot") or {}, self.totals())
        return {"d": op["d"], "kr": round(sum(v[1] for v in rows.values()), 2),
                "kwh": round(sum(v[0] for v in rows.values()), 3), "e": rows}

    # ------------------------------------------------------------------ view
    def view(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or dt_util.now()
        days = list(self.data["dage"])
        td = self.today()
        if td is not None:
            days = [x for x in days if x["d"] != td["d"]] + [td]
        names = {**self.data["navne"], **self._names()}
        this_month = month_key(now.date())
        # Months: from the days where there are days, else from the month reports (0.1.0b23) – the last 12 months.
        by_month: dict[str, dict[str, Any]] = {}
        for x in days:
            m = x["d"][:7]
            b = by_month.setdefault(m, {"kr": 0.0, "kwh": 0.0, "e": {}, "kilde": "dage"})
            b["kr"] += x["kr"]
            b["kwh"] += x["kwh"]
            for r, v in (x.get("e") or {}).items():
                b["e"][r] = b["e"].get(r, 0.0) + float(v[1])
        try:
            reports = list(self.engine.month.store.get("hist") or [])
            cur = self.engine.month.current()
        except Exception:  # noqa: BLE001
            reports, cur = [], None
        for rep in [*reports, *([cur] if cur else [])]:
            m = rep.get("maaned")
            if not m or (m in by_month and by_month[m]["kilde"] == "dage" and not self._partial(m, days)):
                continue
            if m in by_month and abs(by_month[m]["kr"]) >= abs(float(rep.get("kr") or 0)):
                continue  # the days hold at least as much as the report (the report began later)
            by_month[m] = {"kr": float(rep.get("kr") or 0), "kwh": float(rep.get("kwh") or 0),
                           "e": {x["id"]: float(x.get("kr") or 0) for x in rep.get("enheder") or [] if x.get("id")},
                           "kilde": "rapport"}
            for x in rep.get("enheder") or []:
                if x.get("id") and x.get("navn"):
                    names.setdefault(x["id"], x["navn"])
        months = []
        y, mo = now.year, now.month
        for _ in range(12):
            k = f"{y:04d}-{mo:02d}"
            b = by_month.get(k) or {"kr": 0.0, "kwh": 0.0, "e": {}, "kilde": None}
            months.append({"maaned": k, "navn": month_name(k), "kort": MONTHS[mo - 1][:3], "kr": round(b["kr"], 2),
                           "kwh": round(b["kwh"], 3), "kilde": b["kilde"]})
            mo -= 1
            if mo == 0:
                y, mo = y - 1, 12
        months.reverse()

        def top(e: dict[str, float]) -> list[dict[str, Any]]:
            lst = [(r, v) for r, v in e.items() if v >= 0.005]
            lst.sort(key=lambda x: (-x[1], names.get(x[0], x[0]).lower()))
            return [{"id": r, "navn": names.get(r) or self.engine.row_name(r), "kr": round(v, 2)} for r, v in lst[:TOP]]

        year_e: dict[str, float] = {}
        for m in months:
            for r, v in (by_month.get(m["maaned"]) or {}).get("e", {}).items():
                year_e[r] = year_e.get(r, 0.0) + v
        mb = by_month.get(this_month) or {"kr": 0.0, "kwh": 0.0, "e": {}}
        return {
            "dage": [[x["d"], round(x["kr"], 2), round(x["kwh"], 3)] for x in days[-HISTORY_DAYS:]],
            "maaneder": months,
            "maaned_kr": round(mb["kr"], 2), "maaned_kwh": round(mb["kwh"], 3),
            "aar_kr": round(sum(m["kr"] for m in months), 2), "aar_kwh": round(sum(m["kwh"] for m in months), 3),
            "top_maaned": top(mb["e"]), "top_aar": top(year_e),
            "fra": days[0]["d"] if days else None,
            "forklaring": "Det, Sparetilstand har sparet hver dag – det samme tal som «Sparet i dag». Året viser de "
                          "sidste 12 måneder. Enheder uden måler er ikke talt med.",
        }

    @staticmethod
    def _partial(month: str, days: list[dict[str, Any]]) -> bool:
        """True when the daily history starts inside this month (the month report may know more)."""
        first = next((x["d"] for x in days), None)
        return bool(first and first[:7] == month and first[8:] != "01")

    def state(self) -> float:
        try:
            return self.view()["aar_kr"]
        except Exception:  # noqa: BLE001
            return 0.0



def register_services(hass: Any, engines: Any) -> None:
    """0.1.0b25: "Tænd igen" from the card (called from async_setup)."""
    import voluptuous as vol  # noqa: PLC0415
    from homeassistant.core import SupportsResponse  # noqa: PLC0415
    from homeassistant.exceptions import ServiceValidationError  # noqa: PLC0415
    from homeassistant.helpers import config_validation as cv  # noqa: PLC0415

    async def _release(call: Any) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for eng in engines(hass):
            try:
                out = await eng.overview.release(call.data["del"], call.context)
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
        return out

    hass.services.async_register(DOMAIN, "taend_igen", _release, schema=vol.Schema({vol.Required("del"): cv.string}),
                                 supports_response=SupportsResponse.OPTIONAL)
