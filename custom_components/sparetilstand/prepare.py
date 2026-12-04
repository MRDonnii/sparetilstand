"""0.1.0b27 (plan Udvidelse 2, b24 point 1): "Forbered før perioden" – pre-cool / pre-heat before a planned period.

A row (an own part, a heat pump or the ventilation) can get a head start in the cheap minutes right before a planned
period, so it can stay off longer while the power is expensive: a fridge/freezer a bit colder (or kept on), a heat
pump a bit warmer (or colder when it cools), the ventilation on a higher step.

Safety rules:
- Off for every row until the user chooses it (data["forbered"] is empty by default).
- Only while Sparetilstand is not saving, the price now is under the start limit and not in an expensive stretch, the
  next period will run (not skipped/paused) and the level table really switches this row off in that period
  ("Sluk med bekræft" rows and machines waiting for their cheap start are left alone).
- Never an entity under "Rør aldrig disse" (the engine's call guard refuses it as well), never a climate that the old
  "Forvarmning" switch already handles, never something a part holds right now.
- The value from before is kept per entity (data["prep"]). When the period starts and a part takes the entity, the
  part's "state from before" is built from that value (orig_take asks prep_orig), so the end of the period puts back
  the value from BEFORE the preparation, exactly as with the snapshot rules. When no part takes it (the period was
  skipped, the row is not switched after all, a device in use waits) it is put back by this module at the latest
  PREP_GRACE_S after the start. A person (or anything else) that changes the entity in the meantime wins: it is left
  as they set it.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from . import plan as P
from .const import ACT_CONFIRM, ACT_OFF, ACT_VALUE, CONF_HEAT_PUMPS, CONF_PREHEAT_CLIMATES, HP_CLIMATE, PART_HEAT, PART_VENT
from .verify import BAD_STATES

if TYPE_CHECKING:
    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

PREP_CFG = "forbered"  # data: {row id: {"min": minutes, "maal": mode, "vaerdi": number}}
PREP_RUN = "prep"  # data: {entity: {"row", "start", "t", "f": {field: before}, "set": {field: ours}, "n", "r"?}}
PREP_DRY = "prep_dry"  # data: {row id: period start} – written down once in dry run
PREP_DONE = "prep_done"  # data: {row id: period start} – prepared once per period, never again (a person may have changed it)
PREP_GRACE_S = 300.0  # not taken by a part this long after the start: put back by this module
PREP_KEEP_S = 600.0  # a put-back entry is kept this long, so a late part still sees the value from before
PREP_SETTLE_S = 120.0  # a device gets this long to show our value before a difference counts as a person's change
PREP_GIVE_UP_S = 6 * 3600.0  # a put-back that keeps failing is given up after this
PREP_MINUTES = (15, 30, 45, 60, 90, 120, 180, 240)

M_COLD, M_WARM, M_ON, M_STEP = "koldere", "varmere", "taendt", "trin"
MODE_NAMES = {M_COLD: "Koldere", M_WARM: "Varmere", M_ON: "Hold tændt", M_STEP: "Højere trin"}
DEG_RANGE = (0.5, 5.0)
STEP_RANGE = (1, 10)
TEMP_FLOOR, TEMP_TOP = 10.0, 26.0  # a climate is never prepared outside these (heat pumps)
ON_DOMAINS = ("switch", "input_boolean")
NUM_DOMAINS = ("number", "input_number")


def _f(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def cheap_at(slots: list[Any], dyre: list[dict[str, Any]], limit: float, t: float) -> bool:
    """The price at t is under the start limit and t is not in an expensive stretch of the plan."""
    if any(P.ts(d["start"]) <= t < P.ts(d["slut"]) for d in dyre or []):
        return False
    p = P.price_at(slots, t)
    return p is not None and p < limit


def first_cheap(slots: list[Any], dyre: list[dict[str, Any]], limit: float, t0: float, start: float) -> float | None:
    """The first moment in [t0, start) the price is cheap (the run checks every minute; prices change at slot
    starts), or None. Shared by the run and "Prøv i morgen" so both say the same."""
    marks = sorted({t0, *(s.s for s in slots if t0 < s.s < start),
                    *(x for d in dyre or [] for x in (P.ts(d["start"]), P.ts(d["slut"])) if t0 < x < start)})
    for t in marks:
        if t < start and cheap_at(slots, dyre, limit, t):
            return t
    return None


class PrepareMixin:
    """Needs the Engine."""

    # ------------------------------------------------------------------ what a row can do
    def prep_choices(self: Engine, row: str) -> dict[str, Any] | None:
        """{"modes": [...], "enhed": "°C"|"trin"|"", "entities": [...]} for a row that can be prepared, else None."""
        never = self.never_touch()
        if row.startswith("custom_"):
            cp = self.parts.get(row)
            if cp is None or not getattr(cp, "entity", "") or cp.entity in never:
                return None
            dom = cp.domain
            if dom == "climate":
                return {"modes": [M_COLD, M_WARM], "enhed": "°C", "entities": [cp.entity]}
            if dom in NUM_DOMAINS:
                return {"modes": [M_COLD, M_WARM], "enhed": "°C", "entities": [cp.entity]}
            if dom in ON_DOMAINS:
                return {"modes": [M_ON], "enhed": "", "entities": [cp.entity]}
            return None
        if row.startswith("varme:"):
            c = row.split(":", 1)[1]
            if c in never or c not in {u.get(HP_CLIMATE) for u in self.options.get(CONF_HEAT_PUMPS) or []}:
                return None
            if self.data.get("preheat_on") and c in (self.options.get(CONF_PREHEAT_CLIMATES) or []):
                return None  # the old "Forvarmning" switch already handles this climate
            return {"modes": [M_WARM, M_COLD], "enhed": "°C", "entities": [c]}
        if row == "ventilation":
            vp = self.parts.get(PART_VENT)
            if vp is None or not vp.configured():
                return None
            ids = vp._ids()  # noqa: SLF001
            ents = [e for e in (ids.get("x"), ids.get("n"), ids.get("l")) if e]
            if any(e in never for e in ents):
                return None
            return {"modes": [M_STEP], "enhed": "trin", "entities": ents}
        return None

    def prep_cfg(self: Engine) -> dict[str, dict[str, Any]]:
        c = self.data.get(PREP_CFG)
        return c if isinstance(c, dict) else {}

    async def set_prepare(self: Engine, row: str, minutes: int, mode: str | None = None,
                          value: float | None = None) -> None:
        """The service set_forbered: 0 minutes = off. Raises ValueError with a plain Danish text."""
        cfg = dict(self.prep_cfg())
        minutes = int(minutes or 0)
        if minutes <= 0:
            cfg.pop(row, None)
            self.data[PREP_CFG] = cfg
            self.save()
            self.request_run("forbered")
            return
        ch = self.prep_choices(row)
        if ch is None:
            raise ValueError("Den enhed kan ikke forberedes (kun egne enheder med temperatur eller tænd/sluk, "
                             "varmepumper og ventilationen – aldrig noget under «Rør aldrig disse»)")
        if not 5 <= minutes <= 240:
            raise ValueError("Vælg mellem 5 minutter og 4 timer")
        mode = mode or ch["modes"][0]
        if mode not in ch["modes"]:
            raise ValueError(f"Vælg en af: {', '.join(MODE_NAMES[m] for m in ch['modes'])}")
        if mode == M_STEP:
            v = int(value if value is not None else 3)
            if not STEP_RANGE[0] <= v <= STEP_RANGE[1]:
                raise ValueError("Trinnet skal være mellem 1 og 10")
        elif mode in (M_COLD, M_WARM):
            v = float(value if value is not None else 1.0)
            if not DEG_RANGE[0] <= v <= DEG_RANGE[1]:
                raise ValueError("Vælg mellem 0,5 og 5 grader")
        else:
            v = None
        cfg[row] = {"min": minutes, "maal": mode, **({"vaerdi": v} if v is not None else {})}
        self.data[PREP_CFG] = cfg
        self.save()
        self.request_run("forbered")

    # ------------------------------------------------------------------ the plan
    def prep_limit(self: Engine) -> float:
        return float(self.level_limit(self.levels()[0]))

    def prep_switched(self: Engine, row: str, p: dict[str, Any]) -> bool:
        """The level table really switches this row in period p (at some price step of the period)."""
        ps, pe = P.ts(p["start"]), P.ts(p["slut"])
        slots = list(self.slots)
        dyre = self.plan.get("dyre") or []
        marks = sorted({ps, *(s.s for s in slots if ps < s.s < pe),
                        *(x for d in dyre for x in (P.ts(d["start"]), P.ts(d["slut"])) if ps < x < pe)})
        jobs = {j.get("entity") for j in (self.data.get("machine_jobs") or {}).values() if isinstance(j, dict)}
        for t in marks:
            price = P.price_at(slots, t)
            level = self.level_for(p, price if price is not None else 0.0)
            expensive = any(P.ts(d["start"]) <= t < P.ts(d["slut"]) for d in dyre)
            sel = self.selection(level)
            wanted = self.wanted_for(level, True, expensive, sel)
            if row.startswith("custom_"):
                cp = self.parts.get(row)
                if cp is None or cp.entity in jobs:
                    return False
                if wanted.get(row) and self.cell(row, level) in (ACT_OFF, ACT_VALUE):
                    return True
            elif row.startswith("varme:"):
                c = row.split(":", 1)[1]
                s = sel.get(PART_HEAT)
                if wanted.get(PART_HEAT) and (s is None or c in s) and self.cell(row, level) != ACT_CONFIRM:
                    return True
            elif row == "ventilation" and wanted.get(PART_VENT):
                return True
        return False

    def prep_next(self: Engine) -> dict[str, Any] | None:
        now = time.time()
        for p in sorted(self.plan.get("perioder") or [], key=lambda x: P.ts(x["start"])):
            if P.ts(p["start"]) > now and self.runs(p):
                return p
        return None

    # ------------------------------------------------------------------ values
    def _prep_targets(self: Engine, row: str, c: dict[str, Any]) -> list[tuple[str, str, Any, Any]]:
        """[(entity, field, before, ours)] in the order they are set (put back in the reverse order)."""
        mode, v = c.get("maal"), c.get("vaerdi")
        out: list[tuple[str, str, Any, Any]] = []
        if row == "ventilation":
            vp = self.parts.get(PART_VENT)
            ids = vp._ids()  # noqa: SLF001
            step = int(v or 0)
            r = vp._read(ids)  # noqa: SLF001
            if r["mode"] in vp._auto_modes() and ids.get("n") and ids.get("x"):  # noqa: SLF001
                if r["norm"] <= 0 or step <= r["norm"]:
                    return []
                if r["maks"] < step:
                    out.append((ids["x"], "s", self.hass.states.get(ids["x"]).state, step))  # max up first
                out.append((ids["n"], "s", self.hass.states.get(ids["n"]).state, step))
            elif ids.get("l") and r["mode"] in vp._manual_modes() and 0 < r["trin"] < step:  # noqa: SLF001
                out.append((ids["l"], "s", self.hass.states.get(ids["l"]).state, step))
            return out
        ent = row.split(":", 1)[1] if row.startswith("varme:") else self.parts[row].entity
        st = self.hass.states.get(ent)
        if st is None or st.state in BAD_STATES:
            return []
        dom = ent.split(".", 1)[0]
        if mode == M_ON:
            return [(ent, "s", st.state, "on")] if st.state == "off" else []
        sign = -1.0 if mode == M_COLD else 1.0
        if dom == "climate":
            t = _f(st.attributes.get("temperature"))
            if t is None or st.state == "off":
                return []
            if row.startswith("varme:") and st.state not in (("heat",) if mode == M_WARM else ("cool",)):
                return []  # a heat pump is only pre-heated while it heats and pre-cooled while it cools
            new = t + sign * float(v or 1.0)
            lo, hi = _f(st.attributes.get("min_temp")), _f(st.attributes.get("max_temp"))
            if row.startswith("varme:"):
                lo, hi = max(lo or TEMP_FLOOR, TEMP_FLOOR), min(hi or TEMP_TOP, TEMP_TOP)
            new = max(lo, new) if lo is not None else new
            new = min(hi, new) if hi is not None else new
            new = round(new * 2) / 2
            return [(ent, "temperature", t, new)] if new != t else []
        if dom in NUM_DOMAINS:
            t = _f(st.state)
            if t is None:
                return []
            new = t + sign * float(v or 1.0)
            lo, hi = _f(st.attributes.get("min")), _f(st.attributes.get("max"))
            new = max(lo, new) if lo is not None else new
            new = min(hi, new) if hi is not None else new
            return [(ent, "s", st.state, new)] if new != t else []
        return []

    async def _prep_set(self: Engine, ent: str, field: str, value: Any) -> bool:
        dom = ent.split(".", 1)[0]
        if field == "temperature":
            return await self.call("climate", "set_temperature", {"entity_id": ent, "temperature": value})
        if value == "on":
            return await self.call("homeassistant", "turn_on", {"entity_id": ent})
        if ent.startswith("select."):
            return await self.call("select", "select_option", {"entity_id": ent, "option": str(int(value))})
        return await self.call(dom, "set_value", {"entity_id": ent, "value": value})

    def prep_orig(self: Engine, entity: str, live: dict[str, Any]) -> dict[str, Any]:
        """Used by orig_take: the state from before a preparation counts as the state from before the period."""
        info = (self.data.get(PREP_RUN) or {}).get(entity)
        if not isinstance(info, dict) or not isinstance(info.get("f"), dict):
            return live
        return {**live, **info["f"]}

    def _prep_live(self: Engine, ent: str, field: str) -> Any:
        st = self.hass.states.get(ent)
        if st is None or st.state in BAD_STATES:
            return None
        return st.attributes.get(field) if field != "s" else st.state

    def _prep_is(self: Engine, live: Any, want: Any) -> bool:
        if live is None:
            return False
        a, b = _f(live), _f(want)
        if a is not None and b is not None:
            return abs(a - b) < 0.01
        return str(live) == str(want)

    # ------------------------------------------------------------------ the run (every minute, after the parts)
    async def handle_prepare(self: Engine) -> None:
        d = self.data
        run = d.setdefault(PREP_RUN, {})
        now = time.time()
        await self._prep_finish(run, now)
        cfg = self.prep_cfg()
        if not cfg or d.get("on"):
            return
        p = self.prep_next()
        if p is None:
            return
        start = P.ts(p["start"])
        if float(d.get("pause_until") or 0) > start:
            return
        if not cheap_at(list(self.slots), self.plan.get("dyre") or [], self.prep_limit(), now):
            return
        from .parts import orig_held  # noqa: PLC0415

        held, _person = orig_held(self)
        never = self.never_touch()
        done = {r: t for r, t in (d.get(PREP_DONE) or {}).items() if isinstance(t, (int, float)) and t > now - 86400}
        d[PREP_DONE] = done
        for row, c in cfg.items():
            if not isinstance(c, dict) or not (start - float(c.get("min") or 0) * 60 <= now < start):
                continue
            if done.get(row) == start:
                continue  # once per period
            ch = self.prep_choices(row)
            if ch is None or c.get("maal") not in ch["modes"] or any(e in run for e in ch["entities"]):
                continue
            if any(e in held or e in never for e in ch["entities"]) or not self.prep_switched(row, p):
                continue
            targets = self._prep_targets(row, c)
            if not targets:
                continue
            name = self.prep_row_name(row)
            if self.dry_run:
                dry = d.setdefault(PREP_DRY, {})
                if dry.get(row) != p["start"]:
                    dry[row] = p["start"]
                    self.log(f"(prøvekørsel) ville forberede {name}: {self.prep_text(row, c)}")
                continue
            done[row] = start
            for i, (ent, field, before, ours) in enumerate(targets):
                run[ent] = {"row": row, "start": start, "t": now, "f": {field: before}, "set": {field: ours}, "n": i}
                await self.flush()  # 0.1.0b29: on disk now, before it is changed (a restart in between puts it back)
                if not await self._prep_set(ent, field, ours):
                    run.pop(ent, None)
                    self.log(f"Forbered: {name} svarede ikke – springes over")
                    break
            else:
                self.log(f"Forbereder {name} før kl. {P.hhmm(p['start'])}: {self.prep_text(row, c)}")
        self.save()

    async def _prep_finish(self, run: dict[str, Any], now: float) -> None:
        """Hand over to a part, leave it to a person, or put back what is no longer wanted."""
        from .parts import orig_entries  # noqa: PLC0415
        from .parts import put_back_fields  # noqa: PLC0415

        orig = orig_entries(self)
        cfg = self.prep_cfg()
        nxt = self.prep_next()
        back: list[tuple[str, dict[str, Any]]] = []
        for ent, info in list(run.items()):
            if not isinstance(info, dict):
                run.pop(ent, None)
                continue
            if info.get("r"):
                if now - float(info["r"]) > PREP_KEEP_S:
                    run.pop(ent, None)
                continue
            o = orig.get(ent)
            if isinstance(o, dict) and float(o.get("t") or 0) >= float(info.get("t") or 0):
                run.pop(ent, None)  # a part took it: its "before" is the value from before the preparation
                continue
            field, ours = next(iter(info["set"].items()))
            live = self._prep_live(ent, field)
            if now - float(info.get("t") or 0) >= PREP_SETTLE_S and live is not None and not self._prep_is(live, ours):
                run.pop(ent, None)  # someone changed it (or put it back): theirs from now on
                self.log(f"Forbered: {self.place_name(ent)} blev ændret af andre – får lov at blive, som den er")
                continue
            start = float(info.get("start") or 0)
            row = info.get("row")
            c = cfg.get(row) if isinstance(row, str) else None
            wanted = c is not None and now < start + PREP_GRACE_S and (
                now >= start or (nxt is not None and abs(P.ts(nxt["start"]) - start) < 60
                                 and start - float(c.get("min") or 0) * 60 - 60 <= now
                                 and self.prep_switched(row, nxt)))
            if not wanted:
                back.append((ent, info))
        for ent, info in sorted(back, key=lambda x: -int(x[1].get("n") or 0)):  # reverse order (ventilation: normal before max)
            field, before = next(iter(info["f"].items()))
            st = self.hass.states.get(ent)
            f = {"s": st.state if st is not None else None, field: before} if field != "s" else {"s": before}
            ok = await put_back_fields(self, ent, f, back=True)
            if ok:
                info["r"] = now
                self.log(f"Forbered slut: {self.place_name(ent)} tilbage som før")
            elif now - float(info.get("t") or 0) > PREP_GIVE_UP_S:
                run.pop(ent, None)
                self.log(f"Forbered: kunne ikke sætte {self.place_name(ent)} tilbage – opgivet")

    # ------------------------------------------------------------------ texts
    def prep_row_name(self: Engine, row: str) -> str:
        if row.startswith("custom_"):
            cp = self.parts.get(row)
            return str((cp.cfg.get("name") if cp else None) or (cp.entity if cp else row))
        if row.startswith("varme:"):
            c = row.split(":", 1)[1]
            for u in self.options.get(CONF_HEAT_PUMPS) or []:
                if u.get(HP_CLIMATE) == c and u.get("name"):
                    return str(u["name"])
            return self.place_name(c)
        return "Ventilationen"

    def prep_text(self: Engine, row: str, c: dict[str, Any]) -> str:
        mode, v = c.get("maal"), c.get("vaerdi")
        deg = str(v).replace(".", ",").removesuffix(",0") if v is not None else ""
        if mode == M_COLD:
            return f"{deg} grader koldere i {c.get('min')} min"
        if mode == M_WARM:
            return f"{deg} grader varmere i {c.get('min')} min"
        if mode == M_STEP:
            return f"trin {int(v or 0)} i {c.get('min')} min"
        return f"holdes tændt i {c.get('min')} min"

    def prep_row_info(self: Engine, row: str) -> dict[str, Any] | None:
        """For the card's (i) on a row: what can be chosen, what is chosen and what happens now."""
        ch = self.prep_choices(row)
        if ch is None:
            return None
        c = self.prep_cfg().get(row) or {}
        run = self.data.get(PREP_RUN) or {}
        now_txt = ""
        for e in ch["entities"]:
            info = run.get(e)
            if isinstance(info, dict) and not info.get("r"):
                tz = dt_util.get_default_time_zone()
                now_txt = (f"Forbereder nu – perioden starter kl. "
                           f"{datetime.fromtimestamp(float(info['start']), tz).strftime('%H.%M')}")
        return {"valg": [{"id": m, "navn": MODE_NAMES[m]} for m in ch["modes"]], "enhed": ch["enhed"],
                "minutter": list(PREP_MINUTES), "min": int(c.get("min") or 0), "maal": c.get("maal") or ch["modes"][0],
                "vaerdi": c.get("vaerdi"), "tekst": self.prep_text(row, c) if c else "", "nu": now_txt}


PREP_HELP = {
    "titel": "Forbered før perioden",
    "tekst": "En enhed kan få et forspring i de billige minutter lige før en dyr periode: et køleskab eller en fryser "
             "køles lidt ekstra (eller holdes tændt), en varmepumpe varmer lidt mere, ventilationen kører et trin "
             "højere. Så kan den være slukket længere, mens strømmen er dyr. Det sker kun, når prisen er lav lige "
             "før, perioden faktisk kører, og enheden faktisk bliver slukket i perioden. Når perioden er slut, "
             "sættes alt tilbage, som det var FØR forberedelsen. Ændrer nogen selv enheden imens, får den lov at "
             "blive. Det er slået fra, til du vælger det på en enhed (tryk på (i)). Køkkenets køleskab og fryser og "
             "alt under «Rør aldrig disse» røres aldrig.",
}

