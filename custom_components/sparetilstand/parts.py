"""The parts Sparetilstand switches. Each part saves exactly what it changes before changing it, and puts it
back when the part ends. A part is "applied" when engine.data["saved"][key] exists (also across restarts)."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN

from .const import (
    CONF_DECOR_CONTROLLERS,
    CONF_DECOR_ENTITIES,
    CONF_EXHAUST_AUTO,
    CONF_EXHAUST_CO2,
    CONF_EXHAUST_CO2_LIMIT,
    CONF_EXHAUST_CO2_LIMIT_VALUE,
    CONF_EXHAUST_KEEP,
    CONF_EXHAUST_PRINTER,
    CONF_EXHAUST_SWITCH,
    CONF_HEAT_EXTRA_OFF,
    CONF_HEAT_PUMPS,
    CONF_LIGHT_AMBIENT,
    CONF_LIGHT_AUTOMATIONS,
    CONF_PRINTER_PLUGS,
    CONF_SCREEN_AUTOMATIONS,
    CONF_SCREEN_BUSY,
    CONF_SCREEN_ENTITIES,
    CONF_SCREEN_PRESENCE,
    CONF_VENT_AUTO_MODES,
    CONF_VENT_BOOST,
    CONF_VENT_CO2,
    CONF_VENT_CO2_LIMIT,
    CONF_VENT_HUM,
    CONF_VENT_HUM_LIMIT,
    CONF_VENT_LEVEL,
    CONF_VENT_MANUAL_MODES,
    CONF_VENT_MAX,
    CONF_VENT_MIN,
    CONF_VENT_MIN_VALUE,
    CONF_VENT_MODE,
    CONF_VENT_NORMAL,
    CONF_VENT_POWER,
    CONF_VENT_LOWEST,
    CONF_VENT_SAVE_MODE,
    DEFAULT_VENT_AUTO,
    DEFAULT_VENT_MANUAL,
    HP_AVAILABLE,
    HP_CLIMATE,
    HP_FLAGS,
    HP_POWER,
    HP_SUPPLY,
    PART_DECOR,
    PART_EXHAUST,
    PART_HEAT,
    PART_LIGHT,
    PART_PLUGS,
    PART_SCREEN,
    PART_VENT,
    VENT_CO2_HYST,
    VENT_HOLD_S,
    VENT_HUM_HYST,
    VENT_LOWEST,
)

if TYPE_CHECKING:
    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

RUNNING_HVAC = ["heat", "heat_cool", "cool", "dry", "fan_only", "auto"]
RESTORABLE_HVAC = [*RUNNING_HVAC, "off"]
BAD = (STATE_UNAVAILABLE, STATE_UNKNOWN, None)


def _f(value: Any, default: float | None = 0.0) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class Part:
    key = ""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.hass = engine.hass

    @property
    def opts(self) -> dict[str, Any]:
        return self.engine.options

    def configured(self) -> bool:
        return True

    def state(self, entity_id: str | None) -> str | None:
        if not entity_id:
            return None
        st = self.hass.states.get(entity_id)
        return st.state if st else None

    def num(self, entity_id: str | None, default: float | None = 0.0) -> float | None:
        return _f(self.state(entity_id), default)

    async def apply(self, ctx: dict[str, Any]) -> dict[str, Any] | None:
        """Switch the part on. Return the saved state (None = not possible now, try again later)."""
        raise NotImplementedError

    async def keep(self, ctx: dict[str, Any], saved: dict[str, Any]) -> dict[str, Any]:
        """Called while the part is on. May return an updated saved state."""
        return saved

    async def restore(self, ctx: dict[str, Any], saved: dict[str, Any]) -> None:
        raise NotImplementedError

    def watts(self, saved: dict[str, Any]) -> tuple[float, float]:
        """(saved W, of which heat pumps that were heating W)."""
        return 0.0, 0.0

    def entities(self) -> list[str]:
        return []

    async def _on(self, ids: list[str]) -> None:
        if ids:
            await self.engine.call("homeassistant", "turn_on", {"entity_id": ids})

    async def _off(self, ids: list[str]) -> None:
        if ids:
            await self.engine.call("homeassistant", "turn_off", {"entity_id": ids})


# ---------------------------------------------------------------------------------------------- lights
class LightPart(Part):
    """Lights "Svagt"/"Slukket": ambient helpers off (restored after), optional automations off while
    "Slukket". The "Slukket" gate itself is binary_sensor.sparetilstand_lys_blokeret (a condition in the
    user's own light automations) and the dimming is done by the engine."""

    key = PART_LIGHT

    def entities(self) -> list[str]:
        return list(self.opts.get(CONF_LIGHT_AMBIENT, [])) + list(self.opts.get(CONF_LIGHT_AUTOMATIONS, []))

    async def apply(self, ctx):
        amb = {e: self.state(e) for e in self.opts.get(CONF_LIGHT_AMBIENT, [])}
        aut = {}
        if ctx["light"] == "Slukket":
            aut = {e: self.state(e) for e in self.opts.get(CONF_LIGHT_AUTOMATIONS, [])}
        await self._off([e for e, s in {**amb, **aut}.items() if s == STATE_ON])
        return {"amb": amb, "aut": aut}

    async def keep(self, ctx, saved):
        # Lights may go from Slukket to Svagt (or back) while the part is on.
        aut = saved.get("aut", {})
        if ctx["light"] == "Slukket" and not aut and self.opts.get(CONF_LIGHT_AUTOMATIONS):
            aut = {e: self.state(e) for e in self.opts.get(CONF_LIGHT_AUTOMATIONS, [])}
            await self._off([e for e, s in aut.items() if s == STATE_ON])
            return dict(saved, aut=aut)
        if ctx["light"] != "Slukket" and aut:
            await self._on([e for e, s in aut.items() if s == STATE_ON])
            return dict(saved, aut={})
        return saved

    async def restore(self, ctx, saved):
        back = {**saved.get("amb", {}), **saved.get("aut", {})}
        await self._on([e for e, s in back.items() if s == STATE_ON and self.state(e) != STATE_ON])


# ---------------------------------------------------------------------------------------------- screen
class ScreenPart(Part):
    """Screens: turned off at start when nobody is there; their presence automations get the gate
    binary_sensor.sparetilstand_skaerm_blokeret (or are switched off, if listed)."""

    key = PART_SCREEN

    def configured(self) -> bool:
        return bool(self.opts.get(CONF_SCREEN_ENTITIES) or self.opts.get(CONF_SCREEN_AUTOMATIONS))

    def entities(self) -> list[str]:
        o = self.opts
        return [
            *o.get(CONF_SCREEN_ENTITIES, []),
            *o.get(CONF_SCREEN_AUTOMATIONS, []),
            *o.get(CONF_SCREEN_BUSY, []),
            *([o[CONF_SCREEN_PRESENCE]] if o.get(CONF_SCREEN_PRESENCE) else []),
        ]

    def _present(self) -> bool | None:
        pres = self.opts.get(CONF_SCREEN_PRESENCE)
        return None if not pres else self.state(pres) == STATE_ON

    async def apply(self, ctx):
        scr = {e: self.state(e) for e in self.opts.get(CONF_SCREEN_ENTITIES, [])}
        aut = {e: self.state(e) for e in self.opts.get(CONF_SCREEN_AUTOMATIONS, [])}
        await self._off([e for e, s in aut.items() if s == STATE_ON])
        busy = any(self.state(e) == STATE_ON for e in self.opts.get(CONF_SCREEN_BUSY, []))
        if not busy and self._present() is not True:
            await self._off([e for e, s in scr.items() if s == STATE_ON])
        return {"s": scr, "aut": aut}

    async def restore(self, ctx, saved):
        await self._on([e for e, s in saved.get("aut", {}).items() if s == STATE_ON])
        present = self._present()
        if present is not False:
            await self._on([e for e, s in saved.get("s", {}).items() if s == STATE_ON and self.state(e) != STATE_ON])


# ---------------------------------------------------------------------------------------------- decor
class DecorPart(Part):
    """Decoration/outdoor lights: their automation helpers off, the lights off; everything back after."""

    key = PART_DECOR

    def configured(self) -> bool:
        return bool(self.opts.get(CONF_DECOR_ENTITIES) or self.opts.get(CONF_DECOR_CONTROLLERS))

    def entities(self) -> list[str]:
        return [*self.opts.get(CONF_DECOR_CONTROLLERS, []), *self.opts.get(CONF_DECOR_ENTITIES, [])]

    async def apply(self, ctx):
        ctl = {e: self.state(e) for e in self.opts.get(CONF_DECOR_CONTROLLERS, [])}
        ent = {e: self.state(e) for e in self.opts.get(CONF_DECOR_ENTITIES, [])}
        w = sum(self.engine.power_of(e) for e, s in ent.items() if s == STATE_ON)
        await self._off([e for e, s in ctl.items() if s == STATE_ON])
        await self._off([e for e, s in ent.items() if s == STATE_ON])
        return {"ctl": ctl, "ent": ent, "w": round(w, 1)}

    async def restore(self, ctx, saved):
        await self._on([e for e, s in saved.get("ent", {}).items() if s == STATE_ON])
        await self._on([e for e, s in saved.get("ctl", {}).items() if s == STATE_ON])

    def watts(self, saved):
        w = _f(saved.get("w"), 0.0) or 0.0
        if any(s == STATE_ON for s in saved.get("ctl", {}).values()) and self.state("sun.sun") == "below_horizon":
            w += self.engine.number("pynt_watt")
        return w, 0.0


# ---------------------------------------------------------------------------------------------- heat pumps
class HeatPart(Part):
    """Heat pumps: hvac mode off, then the supply switch off (the other heat source takes over). Mode,
    set point and flags are put back once the unit is reachable again."""

    key = PART_HEAT

    def configured(self) -> bool:
        return bool(self.opts.get(CONF_HEAT_PUMPS))

    def units(self) -> list[dict[str, Any]]:
        return list(self.opts.get(CONF_HEAT_PUMPS, []))

    def entities(self) -> list[str]:
        out = list(self.opts.get(CONF_HEAT_EXTRA_OFF, []))
        for u in self.units():
            out += [x for x in (u.get(HP_CLIMATE), u.get(HP_SUPPLY), u.get(HP_POWER), u.get(HP_AVAILABLE)) if x]
            out += list(u.get(HP_FLAGS, []))
        return out

    async def apply(self, ctx):
        extra = {e: self.state(e) for e in self.opts.get(CONF_HEAT_EXTRA_OFF, [])}
        units = []
        w = wd = 0.0
        for u in self.units():
            c = u[HP_CLIMATE]
            st = self.hass.states.get(c)
            sup = u.get(HP_SUPPLY)
            q = self.state(sup) if sup else None
            power = self.num(u.get(HP_POWER), 0.0) if u.get(HP_POWER) and (not sup or q == STATE_ON) else 0.0
            mode = st.state if st else None
            if mode in RUNNING_HVAC:
                wd += power or 0.0
            else:
                w += power or 0.0
            units.append(
                {
                    "c": mode,
                    # When the house was pre-heated, the set point to go back to is the one from before that.
                    "t": self.engine.preheat_original(c, st.attributes.get("temperature")) if st else None,
                    "q": q,
                    "fl": {f: self.state(f) for f in u.get(HP_FLAGS, [])},
                }
            )
        saved = {"extra": extra, "u": units, "w": round(w, 1), "wd": round(wd, 1)}
        await self._off([e for e, s in extra.items() if s == STATE_ON])
        running = [u[HP_CLIMATE] for u in self.units() if self.state(u[HP_CLIMATE]) not in ("off", *BAD)]
        if running:
            await self.engine.call("climate", "set_hvac_mode", {"entity_id": running, "hvac_mode": "off"})
            if any(u.get(HP_SUPPLY) for u in self.units()):
                await self.engine.sleep(10)
        await self._off([u[HP_SUPPLY] for u in self.units() if u.get(HP_SUPPLY) and self.state(u[HP_SUPPLY]) == STATE_ON])
        return saved

    async def keep(self, ctx, saved):
        # Keep the supply off (a smart plug may switch itself on after a power cut). Only on the periodic run.
        if ctx.get("periodic"):
            again = [
                u[HP_SUPPLY]
                for u, s in zip(self.units(), saved.get("u", []))
                if u.get(HP_SUPPLY) and s.get("q") == STATE_ON and self.state(u[HP_SUPPLY]) == STATE_ON
            ]
            await self._off(again)
        return saved

    async def restore(self, ctx, saved):
        units = self.units()
        rows = saved.get("u", [])
        back = [u for u, s in zip(units, rows) if u.get(HP_SUPPLY) and s.get("q") == STATE_ON and self.state(u[HP_SUPPLY]) != STATE_ON]
        if back:
            await self._on([u[HP_SUPPLY] for u in back])
            await self._wait_available(back, 300)
            await self.engine.sleep(20)
        for u, s in zip(units, rows):
            c = u[HP_CLIMATE]
            st = self.hass.states.get(c)
            t = s.get("t")
            if isinstance(t, (int, float)) and st is not None and st.attributes.get("temperature") != t:
                await self.engine.call("climate", "set_temperature", {"entity_id": c, "temperature": t})
            mode = s.get("c")
            if mode in RESTORABLE_HVAC and self.state(c) != mode:
                await self.engine.call("climate", "set_hvac_mode", {"entity_id": c, "hvac_mode": mode})
            for flag, val in s.get("fl", {}).items():
                if val in ("on", "off") and self.state(flag) != val:
                    await self.engine.call("homeassistant", f"turn_{val}", {"entity_id": flag})
        extra = saved.get("extra", {})
        await self._on([e for e, s in extra.items() if s == STATE_ON and self.state(e) != STATE_ON])

    async def _wait_available(self, units: list[dict[str, Any]], timeout: float) -> None:
        if self.engine.dry_run:
            return
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            waiting = []
            for u in units:
                ent = u.get(HP_AVAILABLE)
                if ent:
                    if self.state(ent) != STATE_ON:
                        waiting.append(ent)
                elif self.state(u[HP_CLIMATE]) in BAD:
                    waiting.append(u[HP_CLIMATE])
            if not waiting:
                return
            await asyncio.sleep(5)
        _LOGGER.warning("Sparetilstand: heat pumps still not reachable after %s s; restoring anyway", timeout)

    def watts(self, saved):
        w = _f(saved.get("w"), 0.0) or 0.0
        wd = _f(saved.get("wd"), 0.0) or 0.0
        return w + wd, wd


# ---------------------------------------------------------------------------------------------- ventilation
ESC_SAVE, ESC_STEP, ESC_NORMAL = 0, 1, 2


def vent_need(
    co2: list[tuple[str, float]],
    hum: list[tuple[str, float]],
    boost: str | None,
    co2_limit: float,
    hum_limit: float,
    prev: int,
    prev_why: str,
    since: float,
    now: float,
) -> tuple[int, str, bool]:
    """How much the ventilation may save now, with hysteresis so it does not hop.

    ESC_SAVE = the chosen saving (lowest level or one step down), ESC_STEP = only one step down (high CO2 or
    humidity somewhere), ESC_NORMAL = run as normal (the unit's own boost/cooling is running – never fight it).
    Back down only when every sensor is clearly under the limit (CO2 100 ppm, humidity 5 % under) and at least
    10 minutes after the last raise.
    """
    if boost:
        return ESC_NORMAL, boost, True
    high = [(v - co2_limit, f"CO2 {n} {round(v)} ppm") for n, v in co2 if v >= co2_limit]
    high += [(v - hum_limit, f"fugt {n} {round(v)} %") for n, v in hum if v >= hum_limit]
    if high:
        return ESC_STEP, max(high)[1], True
    calm = all(v < co2_limit - VENT_CO2_HYST for _, v in co2) and all(v < hum_limit - VENT_HUM_HYST for _, v in hum)
    if prev > ESC_SAVE and (not calm or now - since < VENT_HOLD_S):
        return ESC_STEP, prev_why or "", False
    return ESC_SAVE, "", False


def vent_targets(saved: dict[str, Any], esc: int, lowest_mode: bool, lowest: int) -> dict[str, int]:
    """The values to set for an escalation state. Keys: n (normal), x (max), mi (min), l (manual level)."""
    n, x, mi, lv, mini = (int(saved.get(k) or 0) for k in ("n", "x", "mi", "l", "mini"))
    mini = max(mini, 1)
    orig = {"n": n, "x": x, "mi": mi, "l": lv}
    step_n = max(n - 1, mini, 1)
    step = {"n": step_n, "x": max(x - 1, step_n), "mi": mi, "l": max(lv - 1, mini, 1) if lv > 0 else 0}
    if esc >= ESC_NORMAL or (not lowest_mode and esc == ESC_STEP):
        return orig
    if esc == ESC_STEP or not lowest_mode:
        return step
    lo = max(int(lowest), 1)
    return {"n": lo, "x": lo, "mi": min(mi, lo) if mi else 0, "l": lo if lv > 0 else 0}


class VentPart(Part):
    """Ventilation down in expensive periods: one step down, or (option) to the lowest level. It goes up again by
    itself while CO2 or humidity is high, and runs normally while the unit's own boost/cooling is on. Never off,
    and only through the normal/max/min level entities (nothing else on the unit is touched)."""

    key = PART_VENT

    def configured(self) -> bool:
        o = self.opts
        return bool(o.get(CONF_VENT_LEVEL) or (o.get(CONF_VENT_NORMAL) and o.get(CONF_VENT_MAX)))

    def entities(self) -> list[str]:
        o = self.opts
        keys = (CONF_VENT_MODE, CONF_VENT_NORMAL, CONF_VENT_MAX, CONF_VENT_MIN, CONF_VENT_LEVEL, CONF_VENT_POWER)
        return [o[k] for k in keys if o.get(k)] + list(o.get(CONF_VENT_CO2, [])) + list(o.get(CONF_VENT_HUM, []))

    @property
    def lowest_mode(self) -> bool:
        return self.opts.get(CONF_VENT_SAVE_MODE) == VENT_LOWEST

    def _read(self) -> dict[str, Any]:
        o = self.opts
        mini = self.num(o.get(CONF_VENT_MIN), None) if o.get(CONF_VENT_MIN) else None
        if mini is None:
            mini = _f(o.get(CONF_VENT_MIN_VALUE), 1.0)
        return {
            "mode": self.state(o.get(CONF_VENT_MODE)) if o.get(CONF_VENT_MODE) else "manual",
            "mini": int(mini or 1),
            "norm": int(self.num(o.get(CONF_VENT_NORMAL), 0) or 0) if o.get(CONF_VENT_NORMAL) else 0,
            "maks": int(self.num(o.get(CONF_VENT_MAX), 0) or 0) if o.get(CONF_VENT_MAX) else 0,
            "mi": int(self.num(o.get(CONF_VENT_MIN), 0) or 0) if o.get(CONF_VENT_MIN) else 0,
            "trin": int(self.num(o.get(CONF_VENT_LEVEL), 0) or 0) if o.get(CONF_VENT_LEVEL) else 0,
        }

    def _auto_modes(self) -> list[str]:
        return list(self.opts.get(CONF_VENT_AUTO_MODES) or DEFAULT_VENT_AUTO)

    def _manual_modes(self) -> list[str]:
        return list(self.opts.get(CONF_VENT_MANUAL_MODES) or DEFAULT_VENT_MANUAL)

    def _named(self, ids: list[str]) -> list[tuple[str, float]]:
        out = []
        for e in ids:
            v = self.num(e, None)
            if v is None:
                continue
            out.append((self.engine.place_name(e), v))
        return out

    def safety(self, saved: dict[str, Any]) -> tuple[int, str, bool]:
        o = self.opts
        boost = None
        for e in o.get(CONF_VENT_BOOST, []):
            s = self.state(e)
            v = _f(s, None)
            if s == STATE_ON or (v is not None and v > 0):
                boost = "ventilationens egen boost/køl kører"
                break
        return vent_need(
            self._named(o.get(CONF_VENT_CO2, [])), self._named(o.get(CONF_VENT_HUM, [])), boost,
            float(o.get(CONF_VENT_CO2_LIMIT, 1000)), float(o.get(CONF_VENT_HUM_LIMIT, 65)),
            int(saved.get("esc", ESC_SAVE)), str(saved.get("why", "")), float(saved.get("esc_t", 0)), time.time(),
        )

    async def _set_level(self, value: int) -> None:
        ent = self.opts[CONF_VENT_LEVEL]
        if ent.startswith("select."):
            await self.engine.call("select", "select_option", {"entity_id": ent, "option": str(value)})
        else:
            await self.engine.call(ent.split(".")[0], "set_value", {"entity_id": ent, "value": value})

    async def _set_num(self, ent: str, value: int) -> None:
        await self.engine.call(ent.split(".")[0], "set_value", {"entity_id": ent, "value": value})

    async def _write(self, saved: dict[str, Any], t: dict[str, int]) -> None:
        """Set the auto levels in a safe order, so the unit never sees min > max (some units then reset both):
        going up: max, normal, min; going down: min, normal, max."""
        o = self.opts
        r = self._read()
        if saved.get("m") in self._auto_modes():
            ne, xe, me = o.get(CONF_VENT_NORMAL), o.get(CONF_VENT_MAX), o.get(CONF_VENT_MIN)
            if xe and t["x"] and t["x"] > r["maks"]:
                await self._set_num(xe, t["x"])
            if me and t["mi"] and t["mi"] < r["mi"]:
                await self._set_num(me, t["mi"])
            if ne and t["n"] and t["n"] != r["norm"]:
                await self._set_num(ne, t["n"])
            if me and t["mi"] and t["mi"] > r["mi"]:
                await self._set_num(me, t["mi"])
            if xe and t["x"] and t["x"] < r["maks"]:
                await self._set_num(xe, t["x"])
        elif o.get(CONF_VENT_LEVEL) and saved.get("m") == r["mode"] and t["l"] > 0 and t["l"] != r["trin"]:
            await self._set_level(t["l"])

    async def apply(self, ctx):
        o = self.opts
        r = self._read()
        mode, norm, maks, trin = r["mode"], r["norm"], r["maks"], r["trin"]
        is_auto = mode in self._auto_modes() and o.get(CONF_VENT_NORMAL) and o.get(CONF_VENT_MAX)
        is_manual = mode in self._manual_modes() and o.get(CONF_VENT_LEVEL)
        if is_auto and not (norm > 0 and maks > 0):
            return None
        if not is_auto and not (is_manual and trin > 0):
            return None
        saved = {
            "m": mode, "n": norm, "x": maks, "l": trin, "mi": r["mi"], "mini": r["mini"],
            "w": self.num(o.get(CONF_VENT_POWER), 0.0) if o.get(CONF_VENT_POWER) else 0.0,
            "esc": ESC_SAVE, "why": "", "esc_t": 0.0,
        }
        esc, why, _fresh = self.safety(saved)
        saved.update(esc=esc, why=why, esc_t=time.time() if esc else 0.0)
        t = vent_targets(saved, esc, self.lowest_mode, int(o.get(CONF_VENT_LOWEST, 1)))
        saved.update(nn=t["n"], nx=t["x"], nl=t["l"])
        await self._write(saved, t)
        return saved

    async def keep(self, ctx, saved):
        esc, why, fresh = self.safety(saved)
        if esc == saved.get("esc", ESC_SAVE) and why == saved.get("why", "") and not (fresh and esc):
            return saved
        new = dict(saved, esc=esc, why=why)
        if fresh and esc:
            new["esc_t"] = time.time()  # the 10-minute hold counts from the last high reading
        if esc != saved.get("esc", ESC_SAVE):
            t = vent_targets(saved, esc, self.lowest_mode, int(self.opts.get(CONF_VENT_LOWEST, 1)))
            new.update(nn=t["n"], nx=t["x"], nl=t["l"])
            await self._write(new, t)
        return new

    async def restore(self, ctx, saved):
        t = vent_targets(saved, ESC_NORMAL, False, 1)
        if not saved.get("mi"):
            t["mi"] = 0
        await self._write(saved, t)

    def status(self, saved: dict[str, Any]) -> str:
        trin = saved.get("nn") if saved.get("m") in self._auto_modes() else saved.get("nl")
        esc = int(saved.get("esc", ESC_SAVE))
        if esc == ESC_NORMAL:
            return f"Kører normalt – {saved.get('why') or 'boost'}"
        if esc == ESC_STEP:
            return f"Trin {trin} – {saved.get('why')}" if saved.get("why") else f"Trin {trin} nu"
        return f"Trin {trin} nu" if trin else "Ét trin ned nu"

    def watts(self, saved):
        ent = self.opts.get(CONF_VENT_POWER)
        if not ent:
            return 0.0, 0.0
        now = self.num(ent, None)
        if now is None:
            return 0.0, 0.0
        return max((_f(saved.get("w"), 0.0) or 0.0) - now, 0.0), 0.0


# ---------------------------------------------------------------------------------------------- plugs
class PlugsPart(Part):
    """Standby plugs (listed or with the label). A plug is switched off only when what is on it is not in use:
    power under the standby limit at two checks in a row (or steady for 3 min). Printer plugs only when the
    printer is idle. Only plugs that were ON at the start are touched, and only those are switched on after."""

    key = PART_PLUGS

    def configured(self) -> bool:
        return bool(self.engine.plug_candidates())

    def entities(self) -> list[str]:
        return list(self.opts.get("plugs", [])) + list(self.opts.get(CONF_PRINTER_PLUGS, []))

    def _assess(self, only: list[str] | None, prev_waiting: list[str]) -> dict[str, Any]:
        standby = self.engine.number("standby_watt")
        printer_free = self.engine.printer_free()
        printers = set(self.opts.get(CONF_PRINTER_PLUGS, []))
        off, wait, w = [], [], 0.0
        for e in self.engine.plug_candidates():
            if self.state(e) != STATE_ON or (only is not None and e not in only):
                continue
            p_ent = self.engine.power_entity(e)
            if e in printers:
                rest = stable = printer_free
            else:
                pw = self.num(p_ent, -1.0) if p_ent else -1.0
                rest = pw is not None and 0 <= pw < standby
                pst = self.hass.states.get(p_ent) if p_ent else None
                stable = rest and pst is not None and (time.time() - pst.last_changed.timestamp()) >= 180
            if rest and (stable or f"{e}*" in prev_waiting):
                off.append(e)
                w += self.num(p_ent, 0.0) or 0.0 if p_ent else 0.0
            else:
                wait.append(f"{e}*" if rest else e)
        return {"off": off, "wait": wait, "w": round(w, 1)}

    async def apply(self, ctx):
        a = self._assess(None, [])
        await self._off(a["off"])
        return {"off": a["off"], "wait": a["wait"], "w": a["w"], "wait_t": time.time()}

    async def keep(self, ctx, saved):
        waiting = [x.rstrip("*") for x in saved.get("wait", [])]
        # "Two checks in a row" means checks at least a minute apart.
        if not waiting or time.time() - float(saved.get("wait_t") or 0) < 60:
            return saved
        a = self._assess(waiting, saved.get("wait", []))
        if a["off"] or a["wait"] != saved.get("wait"):
            await self._off(a["off"])
            return dict(saved, off=saved.get("off", []) + a["off"], wait=a["wait"], wait_t=time.time(),
                        w=round((_f(saved.get("w"), 0.0) or 0.0) + a["w"], 1))
        return dict(saved, wait_t=time.time())

    async def restore(self, ctx, saved):
        await self._on(list(saved.get("off", [])))

    def watts(self, saved):
        return _f(saved.get("w"), 0.0) or 0.0, 0.0


# ---------------------------------------------------------------------------------------------- exhaust
class ExhaustPart(Part):
    """An exhaust/fan automation paused. Safety first: it runs again at once when the safety condition says so
    (CO2 over the limit, the printer is busy, or one of the "keep running" entities is on)."""

    key = PART_EXHAUST

    def configured(self) -> bool:
        return bool(self.opts.get(CONF_EXHAUST_AUTO) or self.opts.get(CONF_EXHAUST_SWITCH))

    def entities(self) -> list[str]:
        o = self.opts
        keys = (CONF_EXHAUST_AUTO, CONF_EXHAUST_SWITCH, CONF_EXHAUST_CO2, CONF_EXHAUST_CO2_LIMIT)
        return [o[k] for k in keys if o.get(k)] + list(o.get(CONF_EXHAUST_KEEP, []))

    def needed(self) -> bool:
        o = self.opts
        if o.get(CONF_EXHAUST_CO2):
            limit = self.num(o.get(CONF_EXHAUST_CO2_LIMIT), None) if o.get(CONF_EXHAUST_CO2_LIMIT) else None
            if limit is None:
                limit = _f(o.get(CONF_EXHAUST_CO2_LIMIT_VALUE), 1200.0)
            if (self.num(o[CONF_EXHAUST_CO2], 0.0) or 0.0) >= (limit or 1200.0):
                return True
        if o.get(CONF_EXHAUST_PRINTER) and not self.engine.printer_free():
            return True
        return any(self.state(e) == STATE_ON for e in o.get(CONF_EXHAUST_KEEP, []))

    async def _pause(self) -> None:
        o = self.opts
        if o.get(CONF_EXHAUST_AUTO):
            await self._off([o[CONF_EXHAUST_AUTO]])
        if o.get(CONF_EXHAUST_SWITCH):
            await self._off([o[CONF_EXHAUST_SWITCH]])

    def _auto_state(self) -> str | None:
        o = self.opts
        return self.state(o[CONF_EXHAUST_AUTO]) if o.get(CONF_EXHAUST_AUTO) else STATE_ON

    async def apply(self, ctx):
        ga = self._auto_state()
        gp = ga == STATE_ON and not self.needed()
        if gp:
            await self._pause()
        return {"ga": ga, "gp": gp}

    async def keep(self, ctx, saved):
        o = self.opts
        need = self.needed()
        if saved.get("gp") and need:
            if saved.get("ga") == STATE_ON and o.get(CONF_EXHAUST_AUTO):
                await self._on([o[CONF_EXHAUST_AUTO]])
            return dict(saved, gp=False)
        if not saved.get("gp") and saved.get("ga") == STATE_ON and not need and self._auto_state() == STATE_ON:
            await self._pause()
            return dict(saved, gp=True)
        return saved

    async def restore(self, ctx, saved):
        o = self.opts
        if saved.get("gp") and saved.get("ga") == STATE_ON and o.get(CONF_EXHAUST_AUTO):
            await self._on([o[CONF_EXHAUST_AUTO]])


PART_CLASSES = [LightPart, ScreenPart, DecorPart, HeatPart, VentPart, PlugsPart, ExhaustPart]
