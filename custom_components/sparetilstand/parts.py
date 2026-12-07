"""The parts Sparetilstand switches. Each part saves exactly what it changes before changing it, and puts it
back when the part ends. A part is "applied" when engine.data["saved"][key] exists (also across restarts)."""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import plan as P
from .verify import BAD_STATES, CLIMATE_LISTS, LIGHT_COLOUR, capture, field_ok, legacy, same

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
    CONF_SCREEN_MODE,
    CONF_SCREEN_PRESENCE,
    CONF_VENT_AUTO_MODES,
    CONF_VENT_BOOST,
    CONF_VENT_CO2,
    CONF_VENT_CO2_LIMIT,
    CONF_VENT_HUM,
    CONF_VENT_HUM_LIMIT,
    CONF_VENT_LEVEL,
    CONF_VENT_LOWEST,
    CONF_VENT_MANUAL_MODES,
    CONF_VENT_MAX,
    CONF_VENT_MIN,
    CONF_VENT_MIN_VALUE,
    CONF_VENT_MODE,
    CONF_VENT_NORMAL,
    CONF_VENT_POWER,
    CONF_VENT_SAVE_MODE,
    DEFAULT_VENT_AUTO,
    DEFAULT_VENT_MANUAL,
    HP_AVAILABLE,
    HP_CLIMATE,
    HP_FLAGS,
    HP_POWER,
    HEAT_WAIT_MAX_S,
    HP_SUPPLY,
    LEVELS,
    PART_DECOR,
    PART_EXHAUST,
    PART_HEAT,
    PART_LIGHT,
    PART_PLUGS,
    PART_SCREEN,
    PART_VENT,
    SCREEN_ALWAYS,
    SCREEN_IDLE_S,
    VENT_CO2_HYST,
    VENT_HOLD_S,
    VENT_HUM_HYST,
    VENT_LOWEST,
    inherit_levels,
)

if TYPE_CHECKING:
    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

OFF_PUBLISH_S = 1.5  # 0.1.0b33: seconds HA gets to show "off" before anything is put back
STAGGER_S = 3.0  # 0.1.0b29: seconds between loads switched on again after a period
RUNNING_HVAC = ["heat", "heat_cool", "cool", "dry", "fan_only", "auto"]
RESTORABLE_HVAC = [*RUNNING_HVAC, "off"]
HEAT_START_S = 20.0  # a heat pump gets this long to start up after it is reachable again
HEAT_RESTORE_MAX_S = 600.0  # after this, try to put the settings back even if the unit does not look reachable
HEAT_SETTLE_S = 120.0  # 0.1.0b12: the longest wait for a unit to stop before its supply is cut
RESTORE_RETRY_MAX_S = 6 * 3600.0  # 0.1.0b18: a failed put-back is tried again this long
HEAT_GIVE_UP_S = 900.0  # 0.1.0b18: a unit that does not stop in this time keeps its supply this period
FORCED_AGAIN_S = 300.0  # 0.1.0b24: a forced part switched on by others is switched off again at most this often
HEAT_IDLE_W = 30.0  # 0.1.0b12: under this (or the standby limit) a unit counts as stopped
BAD = (STATE_UNAVAILABLE, STATE_UNKNOWN, None)


def _f(value: Any, default: float | None = 0.0) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------------------------- 0.1.0b21: "orig"
# The state from before the period, per entity: written the first time Sparetilstand is about to touch an entity in a
# period and never overwritten while the period lasts – not by a level change, a restart, a part (or one device) that
# is put back and taken again, a plug list that changes, or a device held by "Sluk med bekræft". Every part builds what
# it saves from it, so the end of the period always puts back the state from before the period. It lives in
# engine.data (on disk with the rest) as {"sid": session, "e": {entity: {"f": fields, "t": taken, flags}}}.
# Flags: "b" = put back at (no part holds it now), "ok" = seen back after that, "p" = a person took it over (left as the
# person set it), "skip" = deliberately not put back (e.g. decoration lights in daylight).
ORIG_KEY = "orig"


def _orig_store(engine: Engine) -> dict[str, Any] | None:
    d = getattr(engine, "data", None)
    if not isinstance(d, dict) or getattr(engine, "dry_run", False):
        return None  # a dry run touches nothing, so there is no "before" to keep
    st = d.get(ORIG_KEY)
    sid = d.get("session")
    if not isinstance(st, dict) or not isinstance(st.get("e"), dict):
        st = {"sid": sid, "e": {}}
        d[ORIG_KEY] = st
    elif st.get("sid") != sid:
        # A new period: only what an earlier period still holds (not put back yet) is kept.
        st = {"sid": sid, "e": {e: v for e, v in st["e"].items() if isinstance(v, dict) and "b" not in v}}
        d[ORIG_KEY] = st
    return st["e"]


def orig_entries(engine: Engine) -> dict[str, dict[str, Any]]:
    st = (getattr(engine, "data", None) or {}).get(ORIG_KEY)
    return st["e"] if isinstance(st, dict) and isinstance(st.get("e"), dict) else {}


def orig_take(engine: Engine, entity: str, live: dict[str, Any]) -> dict[str, Any]:
    """The fields of `entity` from before the period. The first call in a period stores `live` (the state now, which
    is still the state from before: Sparetilstand has not touched it). Later calls return the stored fields, unless a
    person took the device over or changed it after it was back."""
    store = _orig_store(engine)
    if store is None:
        return dict(live)
    ent = store.get(entity)
    fresh = ent is None or not isinstance(ent.get("f"), dict) or ent.get("p")
    if not fresh and "b" in ent and live.get("s") not in (*BAD_STATES, None) and not same(ent["f"], _State(entity, live)):
        # Taken again after it was put back, and it differs from the state from before now: either our put-back has
        # not landed yet (keep the stored state) or someone changed it after it was back (their state counts).
        # 0.1.0b24: only a PERSON's change counts (a tap in the app, a wall switch automation marked as manual, or a
        # change the read-back check saw a person make). An automation (e.g. a YAML guard or the room's own light
        # automation) that changed it after it was back never becomes the new "before": that gave on/off ping-pong
        # and the wrong state at the end of the period.
        left = float((getattr(getattr(engine, "verify", None), "left", None) or {}).get(entity, 0.0))
        fresh = left >= float(ent["b"]) or _person_changed(engine, entity, float(ent["b"]))
    if fresh:
        prep = getattr(engine, "prep_orig", None)
        if prep is not None:
            live = prep(entity, live)  # 0.1.0b27: prepared before the period – the value from before that counts
        ent = {"f": dict(live), "t": time.time()}
        store[entity] = ent
    for k in ("b", "ok", "skip"):
        ent.pop(k, None)
    return dict(ent["f"])


def _person_changed(engine: Engine, entity: str, since: float) -> bool:
    """0.1.0b24: the entity's last change after `since` was made by a person (user id, or a "manual" automation)."""
    hass = getattr(engine, "hass", None)
    st = hass.states.get(entity) if hass is not None else None
    ctx = getattr(st, "context", None)
    if st is None or ctx is None:
        return False
    try:
        if st.last_updated.timestamp() < since - 1:
            return False
    except (AttributeError, TypeError):
        return False
    if ctx.user_id:
        return True
    manual = getattr(engine, "manual_context", None)
    try:
        return bool(manual and manual(ctx))
    except Exception:  # noqa: BLE001
        return False


def orig_skip(engine: Engine, ids: Any, person: bool = False) -> None:
    """Deliberately not put back now (daylight, nobody there, safety): not counted as an error in the end report.
    `person`: a person changed it during the period – their state counts from now on (also if it is taken again)."""
    for e in ids:
        ent = orig_entries(engine).get(e)
        if ent is not None:
            ent["p" if person else "skip"] = True


def orig_set(engine: Engine, entity: str, field: str, value: Any) -> None:
    """Correct one field of the state from before (e.g. a set point raised by the pre-heating before the period)."""
    ent = orig_entries(engine).get(entity)
    if ent is not None and isinstance(ent.get("f"), dict):
        ent["f"][field] = value


def orig_held(engine: Engine) -> tuple[set[str], set[str]]:
    """(entities a saved part still holds, entities a person took over)."""
    d = engine.data
    held: set[str] = set()
    person: set[str] = set(engine.overridden())
    for key, sv in (d.get("saved") or {}).items():
        part = engine.part(key)
        if part is None or not isinstance(sv, dict):
            continue
        held |= part.held(sv)
        person |= part.person(sv)
    return held, person


def orig_sweep(engine: Engine) -> None:
    """After each part's step: mark what is put back ("b"), what is seen back ("ok") and what a person took over; the
    store is dropped once the period is over, nothing is held and the end report is done."""
    d = engine.data
    st = d.get(ORIG_KEY)
    if not isinstance(st, dict) or not isinstance(st.get("e"), dict):
        return
    held, person = orig_held(engine)
    now = time.time()
    for e, ent in st["e"].items():
        if not isinstance(ent, dict):
            continue
        if e in held:
            ent.pop("b", None)
            ent.pop("ok", None)
            continue
        if e in person:
            ent["p"] = True
        ent.setdefault("b", now)
        if not ent.get("ok") and same(ent.get("f") or {}, engine.hass.states.get(e)):
            ent["ok"] = True
    rep = d.get("slut")
    if not d.get("on") and not held and not (isinstance(rep, dict) and rep.get("status") == "venter"):
        d.pop(ORIG_KEY, None)


class _State:
    """A captured state that looks like a State (for same())."""

    def __init__(self, entity: str, f: dict[str, Any]) -> None:
        self.entity_id = entity
        self.state = f.get("s")
        self.attributes = {k: v for k, v in f.items() if k != "s"}


async def put_back_fields(engine: Engine, entity: str, f: dict[str, Any], back: bool | None = None) -> bool:
    """0.1.0b21: put `entity` back to the saved fields, one call per field that differs (a thermostat: mode first,
    then preset, fan, swing and the set point last; back to "off" at the very end). True when every call went through
    or nothing had to be done; False when a call failed or the device does not answer (try again later)."""
    f = legacy(f)
    s = f.get("s")
    if s in (*BAD_STATES, None):
        return True  # nothing known from before: nothing to put back
    hass = engine.hass
    st = hass.states.get(entity)
    if st is None or st.state in BAD_STATES:
        return False
    dom = entity.split(".", 1)[0]
    a = st.attributes
    results: list[bool] = []

    async def call(domain: str, service: str, data: dict[str, Any]) -> None:
        kw = {} if back is None else {"back": back}
        results.append(await engine.call(domain, service, {"entity_id": entity, **data}, **kw))

    def differs(k: str) -> bool:
        return f.get(k) is not None and not field_ok(k, f[k], a.get(k))

    if dom in SWITCH_LIKE:
        if s in ("on", "off") and st.state != s:
            await call("homeassistant", f"turn_{s}", {})
    elif dom == "light":
        if s == "off":
            if st.state != "off":
                await call("light", "turn_off", {})
        elif s == STATE_ON:
            data: dict[str, Any] = {}
            if isinstance(f.get("brightness"), (int, float)) and (st.state != STATE_ON or differs("brightness")):
                data["brightness"] = f["brightness"]
            attr = LIGHT_COLOUR.get(str(f.get("color_mode")))
            if attr and f.get(attr) is not None and (st.state != STATE_ON or differs(attr)):
                data[attr] = f[attr]
            if data or st.state != STATE_ON:
                await call("light", "turn_on", data)
    elif dom == "fan":
        if s == "off":
            if st.state != "off":
                await call("fan", "turn_off", {})
        elif s == STATE_ON:
            pct = f.get("percentage")
            if f.get("preset_mode") is not None:
                if st.state != STATE_ON:
                    await call("fan", "turn_on", {})
                if st.state != STATE_ON or differs("preset_mode"):
                    await call("fan", "set_preset_mode", {"preset_mode": f["preset_mode"]})
            elif isinstance(pct, (int, float)) and pct > 0 and (st.state != STATE_ON or differs("percentage")):
                await call("fan", "set_percentage", {"percentage": pct})
            elif st.state != STATE_ON:
                await call("fan", "turn_on", {})
            if isinstance(f.get("oscillating"), bool) and differs("oscillating"):
                await call("fan", "oscillate", {"oscillating": f["oscillating"]})
            if f.get("direction") is not None and differs("direction"):
                await call("fan", "set_direction", {"direction": f["direction"]})
    elif dom in ("select", "input_select"):
        if st.state != str(s):
            await call(dom, "select_option", {"option": str(s)})
    elif dom in ("number", "input_number"):
        num = _f(s, None)
        if num is not None and not field_ok("s", num, st.state):
            await call(dom, "set_value", {"value": num})
    elif dom == "climate":
        moved = False
        if s in RESTORABLE_HVAC and s != "off" and st.state != s:
            await call("climate", "set_hvac_mode", {"hvac_mode": s})
            moved = True  # a unit may reset its fan/preset when the mode changes: every field is sent again

        def needed(k: str) -> bool:
            if f.get(k) is None:
                return False
            options = a.get(CLIMATE_LISTS.get(k, ""))
            if isinstance(options, (list, tuple)) and f[k] not in options:
                return False  # the unit does not offer that value (any more): asking for it would only fail
            return moved or differs(k)

        for k in ("preset_mode", "fan_mode", "swing_mode", "swing_horizontal_mode"):
            if needed(k):
                await call("climate", f"set_{k}", {k: f[k]})
        temp: dict[str, Any] = {}
        if isinstance(f.get("temperature"), (int, float)):
            temp = {"temperature": f["temperature"]}
        elif isinstance(f.get("target_temp_low"), (int, float)) and isinstance(f.get("target_temp_high"), (int, float)):
            temp = {"target_temp_low": f["target_temp_low"], "target_temp_high": f["target_temp_high"]}
        if temp and (moved or any(differs(k) for k in temp)):
            await call("climate", "set_temperature", temp)
        if s == "off" and st.state != "off":
            await call("climate", "set_hvac_mode", {"hvac_mode": "off"})
    elif st.state != str(s):
        _LOGGER.debug("Sparetilstand: cannot put %s back (domain %s)", entity, dom)
    return all(results)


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

    def held(self, saved: dict[str, Any]) -> set[str]:
        """0.1.0b21: the entities this saved state still holds (has to put back)."""
        return set()

    def person(self, saved: dict[str, Any]) -> set[str]:
        """0.1.0b21: entities a person took over during the period (left as the person set them)."""
        return set()

    def take(self, entity: str | None) -> dict[str, Any]:
        """0.1.0b21: the fields of `entity` from before the period (see orig_take)."""
        if not entity:
            return {"s": None}
        return orig_take(self.engine, entity, capture(self.hass.states.get(entity)))

    def was(self, entity: str) -> str | None:
        """The state `entity` had before the period."""
        return self.take(entity).get("s")

    async def release(self, ctx: dict[str, Any], saved: dict[str, Any], entity: str) -> dict[str, Any]:
        """0.1.0b10: put one entity of this group back now (it is removed from the list); the rest stays saving."""
        return saved

    def saved_state(self, saved: dict[str, Any], entity: str) -> str | None:
        """0.1.0b13: the state `entity` had when this group switched it ("on" = we switched it off), None if not ours."""
        return None

    def forget(self, saved: dict[str, Any], entity: str) -> dict[str, Any]:
        """0.1.0b13: take `entity` out of the saved state without switching anything."""
        return saved

    def sel(self, ctx: dict[str, Any]) -> set[str] | None:
        """0.1.0b10: the entities of this group to switch off at this level (None: all, as before)."""
        v = (ctx.get("sel") or {}).get(self.key)
        return None if v is None else set(v)

    async def _on(self, ids: list[str]) -> bool:
        """True when nothing had to be done or the call went through (0.1.0b18: the result is passed on)."""
        if ids:
            return await self.engine.call("homeassistant", "turn_on", {"entity_id": ids})
        return True

    async def _off(self, ids: list[str]) -> bool:
        if ids:
            return await self.engine.call("homeassistant", "turn_off", {"entity_id": ids})
        return True

    def _retry(self, saved: dict[str, Any], **left: Any) -> dict[str, Any] | None:
        """0.1.0b18: a put-back that failed is kept and tried again on the next run (only what is still not back),
        for at most RESTORE_RETRY_MAX_S; then it is given up with a warning in the log."""
        now = time.time()
        t0 = float(saved.get("rf_t0") or now)
        if now - t0 >= RESTORE_RETRY_MAX_S:
            _LOGGER.warning("Sparetilstand: could not put %s back for %s h; gave up", self.key,
                            round(RESTORE_RETRY_MAX_S / 3600))
            self.engine.log(f"Kunne ikke sætte {self.key} tilbage i {round(RESTORE_RETRY_MAX_S / 3600)} timer – opgivet")
            return None
        if "rf_t0" not in saved:
            self.engine.log(f"Kunne ikke sætte {self.key} tilbage – prøver igen")
        return {**saved, **left, "rf_t0": t0}


# ---------------------------------------------------------------------------------------------- lights
class LightPart(Part):
    """Lights "Svagt"/"Slukket": ambient helpers off (restored after), optional automations off while
    "Slukket". The "Slukket" gate itself is binary_sensor.sparetilstand_lys_blokeret (a condition in the
    user's own light automations) and the dimming is done by the engine."""

    key = PART_LIGHT

    def entities(self) -> list[str]:
        return list(self.opts.get(CONF_LIGHT_AMBIENT, [])) + list(self.opts.get(CONF_LIGHT_AUTOMATIONS, []))

    def held(self, saved):
        return set(saved.get("amb") or {}) | set(saved.get("aut") or {})

    async def apply(self, ctx):
        amb = {e: self.was(e) for e in self.opts.get(CONF_LIGHT_AMBIENT, []) if self.engine.ambient_may_off(e)}
        aut = {}
        if ctx["light"] == "Slukket":
            aut = {e: self.was(e) for e in self.opts.get(CONF_LIGHT_AUTOMATIONS, [])}
        out = {"amb": amb, "aut": aut}
        await self.engine.pre_save(self.key, out)  # 0.1.0b20: on disk before anything is switched
        await self._off([e for e, s in {**amb, **aut}.items() if s == STATE_ON])
        return out

    async def keep(self, ctx, saved):
        # Lights may go from Slukket to Svagt (or back) while the part is on.
        aut = saved.get("aut", {})
        if ctx["light"] == "Slukket" and not aut and self.opts.get(CONF_LIGHT_AUTOMATIONS):
            aut = {e: self.was(e) for e in self.opts.get(CONF_LIGHT_AUTOMATIONS, [])}
            await self.engine.pre_save(self.key, dict(saved, aut=aut))
            await self._off([e for e, s in aut.items() if s == STATE_ON])
            return dict(saved, aut=aut)
        if ctx["light"] != "Slukket" and aut:
            await self._on([e for e, s in aut.items() if s == STATE_ON])
            return dict(saved, aut={})
        return saved

    async def restore(self, ctx, saved):
        back = {**saved.get("amb", {}), **saved.get("aut", {})}
        if not await self._on([e for e, s in back.items() if s == STATE_ON and self.state(e) != STATE_ON]):
            return self._retry(saved)
        return None


# ---------------------------------------------------------------------------------------------- screen
class ScreenPart(Part):
    """Screens: turned off at start when nobody is there (mode "absent") or always (mode "always"); their presence
    automations get the gate binary_sensor.sparetilstand_skaerm_blokeret (or are switched off, if listed).
    In mode "always" a screen woken by touch is switched off again after SCREEN_IDLE_S. Only the screen entities
    are switched (e.g. a display/DPMS light), never the computer behind them."""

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

    def _always(self) -> bool:
        return self.opts.get(CONF_SCREEN_MODE) == SCREEN_ALWAYS

    def _busy(self) -> bool:
        return any(self.state(e) == STATE_ON for e in self.opts.get(CONF_SCREEN_BUSY, []))

    def held(self, saved):
        return set(saved.get("s") or {}) | set(saved.get("aut") or {})

    async def apply(self, ctx):
        sel = self.sel(ctx)
        scr = {e: self.was(e) for e in self.opts.get(CONF_SCREEN_ENTITIES, []) if sel is None or e in sel}
        aut = {e: self.was(e) for e in self.opts.get(CONF_SCREEN_AUTOMATIONS, [])}
        out = {"s": scr, "aut": aut}
        await self.engine.pre_save(self.key, out)  # 0.1.0b20: on disk before anything is switched
        await self._off([e for e, s in aut.items() if s == STATE_ON])
        if not self._busy() and (self._always() or self._present() is not True):
            await self._off([e for e, s in scr.items() if s == STATE_ON])
        return out

    async def keep(self, ctx, saved):
        sel = self.sel(ctx)
        if sel is not None:
            # 0.1.0b10 (only with own cells): screens added to/left out of this level.
            scr = dict(saved.get("s", {}))
            for e in [x for x in scr if x not in sel]:
                saved = await self.release(ctx, saved, e)
            scr = dict(saved.get("s", {}))
            new = {e: self.was(e) for e in self.opts.get(CONF_SCREEN_ENTITIES, []) if e in sel and e not in scr}
            if new:
                saved = dict(saved, s={**scr, **new})
                await self.engine.pre_save(self.key, saved)
                if not self._busy() and (self._always() or self._present() is not True):
                    await self._off([e for e, s in new.items() if s == STATE_ON])
        # "always": a screen someone woke (touch) goes off again after a short while.
        if not self._always() or self._busy():
            return saved
        now = time.time()
        idle = []
        for e in self.opts.get(CONF_SCREEN_ENTITIES, []):
            if sel is not None and e not in sel:
                continue
            st = self.hass.states.get(e)
            if st is not None and st.state == STATE_ON and now - st.last_changed.timestamp() >= SCREEN_IDLE_S:
                idle.append(e)
        await self._off(idle)
        return saved

    def saved_state(self, saved, entity):
        return (saved.get("s") or {}).get(entity)

    def forget(self, saved, entity):
        return dict(saved, s={e: v for e, v in (saved.get("s") or {}).items() if e != entity})

    async def release(self, ctx, saved, entity):
        scr = dict(saved.get("s", {}))
        if entity in scr:
            if scr.pop(entity) == STATE_ON and self._present() is not False and self.state(entity) != STATE_ON:
                await self._on([entity])
            elif self._present() is False:
                orig_skip(self.engine, [entity])  # nobody there: its own automation switches it on
            saved = dict(saved, s=scr)
        return saved

    async def restore(self, ctx, saved):
        ok = await self._on([e for e, s in saved.get("aut", {}).items() if s == STATE_ON])
        present = self._present()
        if present is not False:
            ok = await self._on([e for e, s in saved.get("s", {}).items()
                                 if s == STATE_ON and self.state(e) != STATE_ON]) and ok
        else:
            orig_skip(self.engine, saved.get("s", {}))  # nobody there: its own automation switches it on
        return None if ok else self._retry(saved)


# ---------------------------------------------------------------------------------------------- decor
class DecorPart(Part):
    """Decoration/outdoor lights: their automation helpers off, the lights off; everything back after."""

    key = PART_DECOR

    def configured(self) -> bool:
        return bool(self.opts.get(CONF_DECOR_ENTITIES) or self.opts.get(CONF_DECOR_CONTROLLERS))

    def entities(self) -> list[str]:
        return [*self.opts.get(CONF_DECOR_CONTROLLERS, []), *self.opts.get(CONF_DECOR_ENTITIES, [])]

    def held(self, saved):
        return set(saved.get("ctl") or {}) | set(saved.get("ent") or {})

    async def apply(self, ctx):
        sel = self.sel(ctx)
        ctl = {e: self.was(e) for e in self.opts.get(CONF_DECOR_CONTROLLERS, [])}
        ent = {e: self.was(e) for e in self.opts.get(CONF_DECOR_ENTITIES, []) if sel is None or e in sel}
        w = sum(self.engine.power_of(e) for e, s in ent.items() if s == STATE_ON)
        out = {"ctl": ctl, "ent": ent, "w": round(w, 1)}
        await self.engine.pre_save(self.key, out)  # 0.1.0b20: on disk before anything is switched
        await self._off([e for e, s in ctl.items() if s == STATE_ON])
        await self._off([e for e, s in ent.items() if s == STATE_ON])
        return out

    def saved_state(self, saved, entity):
        return (saved.get("ent") or {}).get(entity)

    def forget(self, saved, entity):
        return dict(saved, ent={e: v for e, v in (saved.get("ent") or {}).items() if e != entity})

    async def release(self, ctx, saved, entity):
        ent = dict(saved.get("ent", {}))
        if entity in ent:
            if ent.pop(entity) == STATE_ON:
                await self._on([entity])
            saved = dict(saved, ent=ent)
        return saved

    async def keep(self, ctx, saved):
        """0.1.0b10 (only with own cells): lights added to/left out of this level are switched off/put back."""
        sel = self.sel(ctx)
        if sel is None:
            return saved
        ent = dict(saved.get("ent", {}))
        new = [e for e in self.opts.get(CONF_DECOR_ENTITIES, []) if e in sel and e not in ent]
        gone = [e for e in ent if e not in sel]
        if not new and not gone:
            return saved
        await self._on([e for e in gone if ent[e] == STATE_ON])
        for e in gone:
            ent.pop(e)
        add = {e: self.was(e) for e in new}
        ent.update(add)
        await self.engine.pre_save(self.key, dict(saved, ent=ent))
        await self._off([e for e, s in add.items() if s == STATE_ON])
        w = sum(self.engine.power_of(e) for e, s in ent.items() if s == STATE_ON)
        return dict(saved, ent=ent, w=round(w, 1))

    async def restore(self, ctx, saved):
        # 0.1.0b13: in daylight the lights stay off (the helpers that switch them come back on and do it at dusk).
        day = self.state("sun.sun") == "above_horizon" and not ctx.get("now")
        ok = True
        if not day:
            ok = await self._on([e for e, s in saved.get("ent", {}).items() if s == STATE_ON])
        else:
            orig_skip(self.engine, saved.get("ent", {}))
        ok = await self._on([e for e, s in saved.get("ctl", {}).items() if s == STATE_ON]) and ok
        return None if ok else self._retry(saved)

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

    def held(self, saved):
        out = set(saved.get("extra") or {})
        for r in [*self._rows(saved), *((saved.get("ud") or {}).get("u") or [])]:
            out |= {x for x in (r.get("id"), r.get("sup")) if x} | set(r.get("fl") or {})
        return out

    def person(self, saved):
        man = set(saved.get("man") or [])
        out = set(man)
        for u in self.units():
            if u.get(HP_CLIMATE) in man:
                out |= {x for x in (u.get(HP_SUPPLY),) if x} | set(u.get(HP_FLAGS, []))
        return out

    async def apply(self, ctx):
        extra = {e: self.was(e) for e in self.opts.get(CONF_HEAT_EXTRA_OFF, [])}
        sel = self.sel(ctx)
        units, w, wd = self._snap([u for u in self.units() if sel is None or u[HP_CLIMATE] in sel])
        saved = {"extra": extra, "u": units, "w": round(w, 1), "wd": round(wd, 1)}
        await self.engine.pre_save(self.key, saved)  # 0.1.0b20: on disk before anything is switched
        await self._off([e for e, s in extra.items() if s == STATE_ON])
        await self._switch_off(units)
        return saved

    def _snap(self, chosen: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], float, float]:
        units = []
        w = wd = 0.0
        for u in chosen:
            c = u[HP_CLIMATE]
            # 0.1.0b21: everything from the state before the period (taken once per period, see orig_take): mode,
            # set point(s), fan, swing, preset, the supply and the flags.
            fc = self.take(c)
            sup = u.get(HP_SUPPLY)
            q = self.was(sup) if sup else None
            live_q = self.state(sup) if sup else None
            power = self.num(u.get(HP_POWER), 0.0) if u.get(HP_POWER) and (not sup or live_q == STATE_ON) else 0.0
            mode = fc.get("s")
            t = self.engine.preheat_original(c, fc.get("temperature")) if mode not in BAD else None
            if isinstance(t, (int, float)) and fc.get("temperature") != t:
                orig_set(self.engine, c, "temperature", t)  # pre-heated before the period: back to the set point before
            if mode in RUNNING_HVAC:
                wd += power or 0.0
            elif sup:  # 0.1.0b21: a stopped unit only saves its standby when its supply gets cut
                w += power or 0.0
            units.append(
                {
                    # The unit's own entity ids are kept with the saved state, so it is put back right even if the
                    # settings change (or a unit is removed) while the mode is on.
                    "id": c, "sup": sup, "av": u.get(HP_AVAILABLE),
                    "c": mode,
                    # When the house was pre-heated, the set point to go back to is the one from before that.
                    "t": t,
                    "a": {k: v for k, v in fc.items() if k not in ("s", "temperature")},
                    "q": q,
                    "fl": {f: self.was(f) for f in u.get(HP_FLAGS, [])},
                    # 0.1.0b26: what the unit drew when it was taken (its standby when it was already off)
                    "pw": round(float(power or 0.0), 1) if u.get(HP_POWER) else None,
                }
            )
        return units, w, wd

    async def _switch_off(self, rows: list[dict[str, Any]]) -> None:
        running = [r["id"] for r in rows if self.state(r["id"]) not in ("off", *BAD)]
        if running:
            await self.engine.call("climate", "set_hvac_mode", {"entity_id": running, "hvac_mode": "off"})
        self._mark_off(rows)
        await self._cut_supply(rows)

    def _mark_off(self, rows: list[dict[str, Any]]) -> None:
        """0.1.0b13: remember that a unit was seen off after we switched it off ("so"); if it runs again later, a
        person switched it on (see _manual)."""
        if self.engine.simulating:
            return
        for r in rows:
            if self.state(r["id"]) == "off":
                r["so"] = True

    def _manual(self, saved: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
        """0.1.0b13: a unit switched on by hand during the period (seen off after our switch-off, now running) is left
        alone until the period ends: taken out of the saved rows (not cut again every minute, not put back after)."""
        if self.engine.simulating or saved.get("rs"):
            return saved
        self._mark_off([r for r in rows if not r.get("so")])
        # 0.1.0b21: a late put-back of our own that lands after the unit was taken again is not a person
        man = [r for r in rows if r.get("so") and self.state(r["id"]) not in ("off", *BAD) and not self._ours(r["id"])]
        if not man:
            return saved
        ids = {r["id"] for r in man}
        for c in sorted(ids):
            self.engine.log(f"Varmepumpe tændt i hånden: {c} får lov at køre resten af perioden")
        return {**saved, "u": [r for r in rows if r["id"] not in ids],
                "man": sorted(set(saved.get("man") or []) | ids)}

    def _ours(self, entity: str) -> bool:
        """The entity's last change came from a call of Sparetilstand itself."""
        st = self.hass.states.get(entity)
        own = getattr(self.engine, "_own_ctx", None) or {}
        return st is not None and (st.context.id in own or bool(st.context.parent_id and st.context.parent_id in own))

    def _settled(self, r: dict[str, Any]) -> bool:
        """0.1.0b12: the unit has stopped (mode off and drawing little), so its power may be cut without harm.
        0.1.0b18: with a power meter, a missing or unreadable reading does not count as low."""
        if self.state(r["id"]) != "off":
            return False
        unit = next((u for u in self.units() if u[HP_CLIMATE] == r["id"]), {})
        if not unit.get(HP_POWER):
            return True
        p = self.num(unit[HP_POWER], None)
        return p is not None and p < max(self.engine.number("standby_watt"), HEAT_IDLE_W)

    async def _cut_supply(self, rows: list[dict[str, Any]]) -> None:
        """Cut the supply of units whose supply we switch off – only once the unit has really stopped (never in the
        middle of a defrost or a running compressor). 0.1.0b18: no forced cut after a wait any more; a unit that has
        not stopped after HEAT_GIVE_UP_S keeps its supply for the rest of the period ("nc") and the log says so.
        Non-blocking: rows still waiting keep the time ("ps") and the engine looks again shortly."""
        now = time.time()
        cut = []
        for r in rows:
            sup = r.get("sup")
            if not sup or r.get("q") != STATE_ON or self.state(sup) != STATE_ON or r.get("nc"):
                r.pop("ps", None)
                continue
            if self.engine.simulating or self._settled(r):
                cut.append(sup)
                r.pop("ps", None)
            elif now - float(r.setdefault("ps", now)) >= HEAT_GIVE_UP_S:
                r.pop("ps", None)
                r["nc"] = True
                self.engine.log(f"{r['id']} stoppede ikke – strømmen til den bliver ved (afbrydes ikke under drift)")
                _LOGGER.warning("Sparetilstand: %s did not stop; its supply %s is kept on", r["id"], sup)
        await self._off(cut)
        if any(r.get("ps") for r in rows):
            self.engine.run_later(20)

    def _rows(self, saved: dict[str, Any]) -> list[dict[str, Any]]:
        """Saved rows with their entity ids (older saves only had the position in the settings)."""
        out = []
        units = self.units()
        for i, r in enumerate(saved.get("u", [])):
            if r.get("id"):
                out.append(r)
            elif i < len(units):
                u = units[i]
                out.append({**r, "id": u[HP_CLIMATE], "sup": u.get(HP_SUPPLY), "av": u.get(HP_AVAILABLE)})
        return out

    async def keep(self, ctx, saved):
        rows = self._rows(saved)
        saved = self._manual(saved, rows)
        rows = self._rows(saved)
        if saved.get("rs"):
            # The period started again while the units were being switched back on: off again (nothing is
            # saved again – the saved state is still the one from before the mode).
            await self._switch_off(rows)
            return {k: v for k, v in saved.items() if k != "rs"}
        late = [r for r in rows if r.get("so") and self.state(r["id"]) not in ("off", *BAD) and self._ours(r["id"])]
        if late:
            await self._switch_off(late)  # 0.1.0b21: our own late put-back landed while saving: off again
        sel = self.sel(ctx)
        if sel is None and saved.get("ud"):
            sel = {r["id"] for r in rows}  # a unit removed from the list is still being put back: go on with it
        if sel is not None:
            saved = await self._keep_sel(ctx, saved, rows, sel)
            rows = self._rows(saved)
        # Keep the supply off (a smart plug may switch itself on after a power cut), once the unit has stopped.
        if ctx.get("periodic") or any(r.get("ps") for r in rows):
            await self._cut_supply(rows)
        return saved

    async def release(self, ctx, saved, entity):
        rows = self._rows(saved)
        if entity not in {r["id"] for r in rows}:
            return saved
        return await self._keep_sel(ctx, saved, rows, {r["id"] for r in rows} - {entity}, add_new=False)

    async def _keep_sel(self, ctx, saved, rows, sel: set[str], add_new: bool = True) -> dict[str, Any]:
        """0.1.0b10 (only with own cells): units added to this level are switched off; units left out are put
        back step by step (the same steps as at the end) while the others stay off."""
        new = dict(saved)
        have = {r["id"] for r in rows} | {r["id"] for r in (saved.get("ud") or {}).get("u", [])}
        have |= set(saved.get("man") or [])  # 0.1.0b13: switched on by hand – not switched off again this period
        add, _w, _wd = self._snap([u for u in self.units() if add_new and u[HP_CLIMATE] in sel and u[HP_CLIMATE] not in have])
        if add:
            new["u"] = [*rows, *add]
            await self.engine.pre_save(self.key, new)  # 0.1.0b20
            await self._switch_off(add)
        out = [r for r in self._rows(new) if r["id"] not in sel]
        ud = dict(saved.get("ud") or {"u": []})
        if out:
            new["u"] = [r for r in self._rows(new) if r["id"] in sel]
            ud = {"u": [*ud.get("u", []), *out]}  # a new restore of these (already restored ones are left as they are)
        back = [r for r in ud.get("u", []) if r["id"] in sel]
        if back:  # chosen again before it was back: off again
            ud["u"] = [r for r in ud["u"] if r["id"] not in sel]
            ud.pop("rs", None)
            await self._switch_off(back)
            new["u"] = [*self._rows(new), *back]
        if ud.get("u"):
            left = await self.restore(ctx, {"u": ud["u"], "extra": {}, **({"rs": ud["rs"]} if ud.get("rs") else {})})
            if left:
                new["ud"] = {"u": ud["u"], "rs": left.get("rs")}
            else:
                new.pop("ud", None)
        else:
            new.pop("ud", None)
        return new

    def _reachable(self, r: dict[str, Any]) -> bool:
        if r.get("av"):
            return self.state(r["av"]) == STATE_ON
        return self.state(r["id"]) not in BAD

    async def restore(self, ctx, saved):
        """Step by step, never waiting inside the run: 1) the supply switches on (only where it was on before),
        2) each unit gets its mode, preset, fan, swing, set point and flags back once it is reachable again (and has
        had 20 s to start up) – after 10 minutes it is tried even if it does not look reachable, 3) the extra helpers.
        Returns the remaining work (the engine calls again) or None."""
        if saved.get("ud"):
            # Units being put back already (0.1.0b10 own cells): put back together with the others now.
            saved = {**saved, "u": [*self._rows(saved), *saved["ud"].get("u", [])]}
            saved.pop("ud")
        rows = self._rows(saved)
        now = time.time()
        rs = saved.get("rs")
        if rs is None:
            back = [r for r in rows if r.get("sup") and r.get("q") == STATE_ON and self.state(r["sup"]) != STATE_ON]
            await self._on([r["sup"] for r in back])
            rs = {"t0": now, "todo": [r["id"] for r in rows], "seen": {}, "sup": [r["id"] for r in back]}
        rs = {**rs, "seen": dict(rs.get("seen", {})), "todo": list(rs.get("todo", []))}
        dry = self.engine.simulating
        age = now - float(rs.get("t0", now))
        late = age >= HEAT_RESTORE_MAX_S  # after 10 min: try even if it does not look reachable
        give_up = age >= HEAT_WAIT_MAX_S or bool(ctx.get("now"))
        if rs.get("sup"):
            # 0.1.0b12: the supply must really be on again before anything else (a failed call is tried again).
            await self._on([s for s in (r.get("sup") for r in rows if r["id"] in rs["sup"]) if s and self.state(s) != STATE_ON])
        for r in rows:
            c = r["id"]
            if c not in rs["todo"]:
                continue
            if r.get("c") not in RESTORABLE_HVAC:
                # 0.1.0b21: nothing known about the unit from before (no power then, e.g. its supply was off): nothing
                # to wait for – only its flags. Its supply stays as it was (off).
                ok = await self._flags_back(r)
                if ok or give_up:
                    rs["todo"].remove(c)
                continue
            if not dry and not late:
                if not self._reachable(r):
                    rs["seen"].pop(c, None)
                    continue
                first = rs["seen"].setdefault(c, now)
                if c in rs.get("sup", []) and now - first < HEAT_START_S:
                    continue
            # 0.1.0b21: field by field – mode first, then preset, fan, swing and the set point (put_back_fields).
            ok = await (self._dry_fields(r) if dry else put_back_fields(self.engine, c, self.unit_fields(r)))
            ok = await self._flags_back(r) and ok
            if ok or give_up:
                if not ok:
                    _LOGGER.warning("Sparetilstand: could not put %s back after %s h; giving up", c, HEAT_WAIT_MAX_S // 3600)
                    self.engine.log(f"Kunne ikke sætte {c} tilbage – opgivet efter {HEAT_WAIT_MAX_S // 3600} timer")
                rs["todo"].remove(c)
        if rs["todo"]:
            self.engine.run_later(HEAT_START_S + 5 if not late else 60)
            return {**saved, "rs": rs}
        extra = saved.get("extra", {})
        await self._on([e for e, s in extra.items() if s == STATE_ON and self.state(e) != STATE_ON])
        return None

    @staticmethod
    def unit_fields(r: dict[str, Any]) -> dict[str, Any]:
        """The thermostat fields to put back for a saved row (rows from before 0.1.0b21 only had mode + set point)."""
        out = {"s": r.get("c"), **(r.get("a") or {})}
        if isinstance(r.get("t"), (int, float)):
            out["temperature"] = r["t"]
        return out

    async def _dry_fields(self, r: dict[str, Any]) -> bool:
        """Dry run (only written down): the mode and the set point as before 0.1.0b21, also when the unit does not
        answer."""
        c = r["id"]
        st = self.hass.states.get(c)
        ok = True
        t = r.get("t")
        if isinstance(t, (int, float)) and (st is None or st.attributes.get("temperature") != t):
            ok &= await self.engine.call("climate", "set_temperature", {"entity_id": c, "temperature": t})
        if r.get("c") in RESTORABLE_HVAC and self.state(c) != r["c"]:
            ok &= await self.engine.call("climate", "set_hvac_mode", {"entity_id": c, "hvac_mode": r["c"]})
        return ok

    async def _flags_back(self, r: dict[str, Any]) -> bool:
        ok = True
        for flag, val in r.get("fl", {}).items():
            if val in ("on", "off") and self.state(flag) != val:
                ok &= await self.engine.call("homeassistant", f"turn_{val}", {"entity_id": flag})
        return ok

    def watts(self, saved):
        if saved.get("rs"):
            return 0.0, 0.0
        w = _f(saved.get("w"), 0.0) or 0.0
        wd = _f(saved.get("wd"), 0.0) or 0.0
        return w + wd, wd


# ---------------------------------------------------------------------------------------------- ventilation
ESC_SAVE, ESC_STEP, ESC_NORMAL = 0, 1, 2
VENT_MODE_HOLD_S = 45 * 60  # 0.1.0b40: wait at least 45 min between price-driven step/lowest mode changes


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

    mode_override: bool | None = None  # 0.1.0b10: set by the engine from the level table (None: the setting)

    @property
    def lowest_mode(self) -> bool:
        if self.mode_override is not None:
            return self.mode_override
        return self.opts.get(CONF_VENT_SAVE_MODE) == VENT_LOWEST

    def held(self, saved):
        return {e for k, e in (self._ids(saved) or {}).items() if k != "mode" and e}

    def _ids(self, saved: dict[str, Any] | None = None) -> dict[str, str | None]:
        """The unit's entities: from the saved state when there is one (so it is put back right even if the
        settings change while the mode is on), else from the settings."""
        if saved and isinstance(saved.get("ids"), dict):
            return saved["ids"]
        o = self.opts
        return {"mode": o.get(CONF_VENT_MODE), "n": o.get(CONF_VENT_NORMAL), "x": o.get(CONF_VENT_MAX),
                "mi": o.get(CONF_VENT_MIN), "l": o.get(CONF_VENT_LEVEL)}

    def _read(self, ids: dict[str, str | None] | None = None) -> dict[str, Any]:
        o = self.opts
        ids = ids or self._ids()
        mini = self.num(ids.get("mi"), None) if ids.get("mi") else None
        if mini is None:
            mini = _f(o.get(CONF_VENT_MIN_VALUE), 1.0)
        return {
            "mode": self.state(ids.get("mode")) if ids.get("mode") else "manual",
            "mini": int(mini or 1),
            "norm": int(self.num(ids.get("n"), 0) or 0) if ids.get("n") else 0,
            "maks": int(self.num(ids.get("x"), 0) or 0) if ids.get("x") else 0,
            "mi": int(self.num(ids.get("mi"), 0) or 0) if ids.get("mi") else 0,
            "trin": int(self.num(ids.get("l"), 0) or 0) if ids.get("l") else 0,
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
        missing = [e for e in [*o.get(CONF_VENT_CO2, []), *o.get(CONF_VENT_HUM, [])] if self.num(e, None) is None]
        if missing and not boost:
            # 0.1.0b12: a CO2/humidity sensor that cannot be read -> only one step down (the safe side)
            return ESC_STEP, f"føler mangler: {self.engine.place_name(missing[0])}", True
        return vent_need(
            self._named(o.get(CONF_VENT_CO2, [])), self._named(o.get(CONF_VENT_HUM, [])), boost,
            float(o.get(CONF_VENT_CO2_LIMIT, 1000)), float(o.get(CONF_VENT_HUM_LIMIT, 65)),
            int(saved.get("esc", ESC_SAVE)), str(saved.get("why", "")), float(saved.get("esc_t", 0)), time.time(),
        )

    async def _set_level(self, ent: str, value: int) -> bool:
        if ent.startswith("select."):
            return await self.engine.call("select", "select_option", {"entity_id": ent, "option": str(value)})
        return await self.engine.call(ent.split(".")[0], "set_value", {"entity_id": ent, "value": value})

    async def _set_num(self, ent: str, value: int) -> bool:
        return await self.engine.call(ent.split(".")[0], "set_value", {"entity_id": ent, "value": value})

    async def _write(self, saved: dict[str, Any], t: dict[str, int]) -> bool:
        """Set the auto levels in a safe order, so the unit never sees min > max (some units then reset both):
        going up: max, normal, min; going down: min, normal, max."""
        ids = self._ids(saved)
        r = self._read(ids)
        ok = True
        if saved.get("m") in self._auto_modes():
            ne, xe, me = ids.get("n"), ids.get("x"), ids.get("mi")
            if xe and t["x"] and t["x"] > r["maks"]:
                ok &= await self._set_num(xe, t["x"])
            if me and t["mi"] and t["mi"] < r["mi"]:
                ok &= await self._set_num(me, t["mi"])
            if ne and t["n"] and t["n"] != r["norm"]:
                ok &= await self._set_num(ne, t["n"])
            if me and t["mi"] and t["mi"] > r["mi"]:
                ok &= await self._set_num(me, t["mi"])
            if xe and t["x"] and t["x"] < r["maks"]:
                ok &= await self._set_num(xe, t["x"])
        elif ids.get("l") and saved.get("m") == r["mode"] and t["l"] > 0 and t["l"] != r["trin"]:
            ok &= await self._set_level(ids["l"], t["l"])
        return ok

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
        # 0.1.0b21: the values from before the period (the ventilation goes down and up again many times a period
        # with the price; a put-back that has not landed yet must never become "the state from before").
        ids = self._ids()

        def before(k: str, now: int) -> int:
            v = _f(self.was(ids[k]), None) if ids.get(k) else None
            return int(v) if v is not None and v > 0 else now
        if is_auto:
            norm, maks = before("n", norm), before("x", maks)
            if ids.get("mi"):
                r["mi"] = before("mi", r["mi"])
        else:
            trin = before("l", trin)
        saved = {
            "ids": self._ids(),
            "m": mode, "n": norm, "x": maks, "l": trin, "mi": r["mi"], "mini": r["mini"],
            "w": self.num(o.get(CONF_VENT_POWER), 0.0) if o.get(CONF_VENT_POWER) else 0.0,
            "esc": ESC_SAVE, "why": "", "esc_t": 0.0,
        }
        esc, why, _fresh = self.safety(saved)
        saved.update(esc=esc, why=why, esc_t=time.time() if esc else 0.0)
        t = vent_targets(saved, esc, self.lowest_mode, int(o.get(CONF_VENT_LOWEST, 1)))
        saved.update(nn=t["n"], nx=t["x"], nl=t["l"])
        if self.mode_override is not None:
            saved["lm"] = self.lowest_mode
        saved["lm_t"] = time.time()
        await self.engine.pre_save(self.key, saved)  # 0.1.0b20: on disk before anything is set
        await self._write(saved, t)
        return saved

    async def _write_kept(self, saved: dict[str, Any], t: dict[str, Any]) -> dict[str, Any]:
        """0.1.0b18: write and remember a failed write ("pw"), so it is tried again on the next run (a safety raise
        for high CO2/humidity must not be lost when the controller missed it once)."""
        ok = await self._write(saved, t)
        if ok:
            return {k: v for k, v in saved.items() if k != "pw"}
        if not saved.get("pw"):
            self.engine.log("Ventilationen svarede ikke – prøver igen")
        return {**saved, "pw": True}

    async def keep(self, ctx, saved):
        if saved.get("rs"):
            saved = {k: v for k, v in saved.items() if k != "rs"}  # saving again while it waited to be put back
            esc = int(saved.get("esc", ESC_SAVE))
            t = vent_targets(saved, esc, self.lowest_mode, int(self.opts.get(CONF_VENT_LOWEST, 1)))
            saved = await self._write_kept(saved, t)
        elif saved.get("pw"):
            esc = int(saved.get("esc", ESC_SAVE))
            t = vent_targets(saved, esc, self.lowest_mode, int(self.opts.get(CONF_VENT_LOWEST, 1)))
            saved = await self._write_kept(saved, t)
        if (self.mode_override is not None or "lm" in saved) and bool(
            saved.get("lm", self.opts.get(CONF_VENT_SAVE_MODE) == VENT_LOWEST)) != self.lowest_mode:
            now = time.time()
            auto_mode = self.engine.data.get("level") == "Automatisk efter pris"
            if not auto_mode or now - float(saved.get("lm_t") or saved.get("_t") or 0) >= VENT_MODE_HOLD_S:
                # 0.1.0b10 / 0.1.0b40: another level with another ventilation choice, calmed in auto mode.
                esc = int(saved.get("esc", ESC_SAVE))
                t = vent_targets(saved, esc, self.lowest_mode, int(self.opts.get(CONF_VENT_LOWEST, 1)))
                saved = dict(saved, nn=t["n"], nx=t["x"], nl=t["l"], lm=self.lowest_mode, lm_t=now)
                saved = await self._write_kept(saved, t)
        esc, why, fresh = self.safety(saved)
        if esc == saved.get("esc", ESC_SAVE) and why == saved.get("why", "") and not (fresh and esc):
            return saved
        new = dict(saved, esc=esc, why=why)
        if fresh and esc:
            new["esc_t"] = time.time()  # the 10-minute hold counts from the last high reading
        if esc != saved.get("esc", ESC_SAVE):
            t = vent_targets(saved, esc, self.lowest_mode, int(self.opts.get(CONF_VENT_LOWEST, 1)))
            new.update(nn=t["n"], nx=t["x"], nl=t["l"])
            new = await self._write_kept(new, t)
        return new

    async def restore(self, ctx, saved):
        """0.1.0b12: the saved values are kept until the unit (e.g. a Pi controller) can be reached and every value
        was set; tried again every minute, for up to HEAT_WAIT_MAX_S."""
        t = vent_targets(saved, ESC_NORMAL, False, 1)
        if not saved.get("mi"):
            t["mi"] = 0
        rs = saved.get("rs") or {"t0": time.time()}
        give_up = time.time() - float(rs.get("t0") or 0) >= HEAT_WAIT_MAX_S or bool(ctx.get("now"))
        ids = self._ids(saved)
        reachable = all(self.state(e) not in BAD for e in (ids.get("n"), ids.get("x"), ids.get("mi"), ids.get("l")) if e)
        ok = (reachable or self.engine.simulating) and await self._write(saved, t)
        if ok or give_up:
            if not ok:
                _LOGGER.warning("Sparetilstand: could not put the ventilation back; giving up")
                self.engine.log("Kunne ikke sætte ventilationen tilbage – opgivet")
            return None
        self.engine.run_later(60)
        return {**{k: v for k, v in saved.items() if k != "rs"}, "rs": rs}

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
        if not ent or saved.get("rs"):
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

    def held(self, saved):
        return set(saved.get("off") or [])

    def _assess(self, only: list[str] | None, prev_waiting: list[str], force: Any = ()) -> dict[str, Any]:
        standby = self.engine.number("standby_watt")
        printer_free = self.engine.printer_free()
        printers = set(self.opts.get(CONF_PRINTER_PLUGS, []))
        off, wait, w = [], [], 0.0
        ov = self.engine.overridden()
        for e in self.engine.plug_candidates():
            if self.state(e) != STATE_ON or (only is not None and e not in only):
                continue
            if e in ov and e not in force:
                continue  # 0.1.0b15: switched on by hand during the period – left on until it ends
            p_ent = self.engine.power_entity(e)
            if e in printers:
                rest = stable = printer_free  # a printer that prints is never switched off, not even when forced
            elif e in force:
                rest = stable = True  # 0.1.0b11: "Sluk nu" on the question of "Sluk med bekræft"
            else:
                pw = self.num(p_ent, -1.0) if p_ent else -1.0
                rest = pw is not None and 0 <= pw < standby
                pst = self.hass.states.get(p_ent) if p_ent else None
                stable = rest and pst is not None and (time.time() - pst.last_changed.timestamp()) >= 180
            if rest and (stable or f"{e}*" in prev_waiting):
                self.take(e)  # 0.1.0b21: on before the period (only plugs that are on are switched off)
                off.append(e)
                w += self.num(p_ent, 0.0) or 0.0 if p_ent else 0.0
            else:
                wait.append(f"{e}*" if rest else e)
        return {"off": off, "wait": wait, "w": round(w, 1)}

    async def apply(self, ctx):
        sel = self.sel(ctx)
        a = self._assess(None if sel is None else list(sel), [], ctx.get("force") or ())
        out = {"off": a["off"], "wait": a["wait"], "w": a["w"], "wait_t": time.time()}
        if a["off"]:
            await self.engine.pre_save(self.key, out)  # 0.1.0b18: on disk before anything is switched
        await self._off(a["off"])
        return out

    async def keep(self, ctx, saved):
        ov = self.engine.overridden() - set(ctx.get("force") or ())
        if ov and (ov & set(saved.get("off", [])) or any(x.rstrip("*") in ov for x in saved.get("wait", []))):
            # 0.1.0b15: switched on by hand: forgotten (not switched off again, and not "put back" at the end).
            saved = dict(saved, off=[e for e in saved.get("off", []) if e not in ov],
                         wait=[x for x in saved.get("wait", []) if x.rstrip("*") not in ov])
        sel = self.sel(ctx)
        if sel is not None:
            # 0.1.0b10 (only with own cells): plugs left out of this level go back on; new ones wait like at the start.
            gone = [e for e in saved.get("off", []) if e not in sel]
            known = set(saved.get("off", [])) | {x.rstrip("*") for x in saved.get("wait", [])}
            new = [e for e in sel if e not in known]
            if gone or new or any(x.rstrip("*") not in sel for x in saved.get("wait", [])):
                await self._on(gone)
                a = self._assess(new, [], ctx.get("force") or ()) if new else {"off": [], "wait": [], "w": 0.0}
                saved = dict(saved, off=[e for e in saved.get("off", []) if e in sel] + a["off"],
                             wait=[x for x in saved.get("wait", []) if x.rstrip("*") in sel] + a["wait"])
                if a["off"]:
                    await self.engine.pre_save(self.key, saved)
                await self._off(a["off"])
                if a["wait"]:
                    # 0.1.0b15: a plug that just joined (e.g. switched on by hand to start a PC) gets its second
                    # check a minute later like at the start, not in this same run with an old timestamp.
                    saved["wait_t"] = time.time()
        waiting = [x.rstrip("*") for x in saved.get("wait", [])]
        # "Two checks in a row" means checks at least a minute apart.
        if not waiting or time.time() - float(saved.get("wait_t") or 0) < 60:
            return saved
        a = self._assess(waiting, saved.get("wait", []), ctx.get("force") or ())
        if a["off"] or a["wait"] != saved.get("wait"):
            new = dict(saved, off=saved.get("off", []) + a["off"], wait=a["wait"], wait_t=time.time(),
                       w=round((_f(saved.get("w"), 0.0) or 0.0) + a["w"], 1))
            if a["off"]:
                await self.engine.pre_save(self.key, new)
            await self._off(a["off"])
            return new
        return dict(saved, wait_t=time.time())

    def saved_state(self, saved, entity):
        if entity in saved.get("off", []):
            return STATE_ON
        return "wait" if any(x.rstrip("*") == entity for x in saved.get("wait", [])) else None

    def forget(self, saved, entity):
        return dict(saved, off=[e for e in saved.get("off", []) if e != entity],
                    wait=[x for x in saved.get("wait", []) if x.rstrip("*") != entity])

    async def release(self, ctx, saved, entity):
        if entity in saved.get("off", []):
            await self._on([entity])
        return dict(saved, off=[e for e in saved.get("off", []) if e != entity],
                    wait=[x for x in saved.get("wait", []) if x.rstrip("*") != entity])

    async def restore(self, ctx, saved):
        ids = list(saved.get("off", []))
        if len(ids) > 1 and ctx.get("periodic") and not ctx.get("haste"):
            # 0.1.0b29: one plug at a time, a few seconds apart (not every load starting in the same second)
            ok = True
            for i, e in enumerate(ids):
                if i:
                    await self.engine.sleep(STAGGER_S)
                ok = await self._on([e]) and ok
            if ok:
                return None
        elif await self._on(ids):
            return None
        return self._retry(saved, off=[e for e in ids if self.state(e) != STATE_ON])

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

    def held(self, saved):
        return {e for e in (saved.get("auto_id"), saved.get("sw_id")) if e}

    def needed(self) -> bool:
        o = self.opts
        if o.get(CONF_EXHAUST_CO2):
            limit = self.num(o.get(CONF_EXHAUST_CO2_LIMIT), None) if o.get(CONF_EXHAUST_CO2_LIMIT) else None
            if limit is None:
                limit = _f(o.get(CONF_EXHAUST_CO2_LIMIT_VALUE), 1200.0)
            co2 = self.num(o[CONF_EXHAUST_CO2], None)
            if co2 is None or co2 >= (limit or 1200.0):
                return True  # 0.1.0b12: no CO2 reading -> the exhaust is needed
        if o.get(CONF_EXHAUST_PRINTER) and not self.engine.printer_free():
            return True
        return any(self.state(e) == STATE_ON for e in o.get(CONF_EXHAUST_KEEP, []))

    async def _pause(self, saved: dict[str, Any]) -> None:
        await self._off([e for e in (saved.get("auto_id"), saved.get("sw_id")) if e])

    def _auto_state(self) -> str | None:
        o = self.opts
        return self.state(o[CONF_EXHAUST_AUTO]) if o.get(CONF_EXHAUST_AUTO) else STATE_ON

    async def _resume(self, saved: dict[str, Any]) -> None:
        """Back as before the pause: the automation helper on (if it was), and the fan itself on if it was on."""
        if saved.get("ga") == STATE_ON and saved.get("auto_id"):
            await self._on([saved["auto_id"]])
        if saved.get("gs") == STATE_ON and saved.get("sw_id") and self.state(saved["sw_id"]) != STATE_ON:
            await self._on([saved["sw_id"]])

    async def apply(self, ctx):
        o = self.opts
        ga = self.was(o[CONF_EXHAUST_AUTO]) if o.get(CONF_EXHAUST_AUTO) else STATE_ON
        saved = {"ga": ga, "auto_id": o.get(CONF_EXHAUST_AUTO), "sw_id": o.get(CONF_EXHAUST_SWITCH),
                 "gs": self.was(o.get(CONF_EXHAUST_SWITCH)) if o.get(CONF_EXHAUST_SWITCH) else None}
        saved["gp"] = ga == STATE_ON and not self.needed()
        if saved["gp"]:
            await self.engine.pre_save(self.key, saved)  # 0.1.0b20: on disk before anything is switched
            await self._pause(saved)
        return saved

    async def keep(self, ctx, saved):
        saved = {"auto_id": self.opts.get(CONF_EXHAUST_AUTO), "sw_id": self.opts.get(CONF_EXHAUST_SWITCH), **saved}
        need = self.needed()
        if saved.get("gp") and need:
            # Safety first: running again at once – the automation back on, and the fan itself on (an automation
            # that is switched back on does not notice a CO2 limit that was crossed while it was off).
            if saved.get("ga") == STATE_ON and saved.get("auto_id"):
                await self._on([saved["auto_id"]])
            if saved.get("sw_id") and self.state(saved["sw_id"]) != STATE_ON:
                await self._on([saved["sw_id"]])
            return dict(saved, gp=False)
        if not saved.get("gp") and saved.get("ga") == STATE_ON and not need and self._auto_state() == STATE_ON:
            await self._pause(saved)
            return dict(saved, gp=True)
        return saved

    async def restore(self, ctx, saved):
        saved = {"auto_id": self.opts.get(CONF_EXHAUST_AUTO), "sw_id": self.opts.get(CONF_EXHAUST_SWITCH), **saved}
        if saved.get("gp"):
            await self._resume(saved)
        elif saved.get("sw_id") and saved.get("auto_id"):
            # Not paused (safety made it run): left running, its own automation takes over again.
            orig_skip(self.engine, [saved["sw_id"]])
        elif saved.get("sw_id") and saved.get("gs") in ("on", "off") and self.state(saved["sw_id"]) != saved["gs"]:
            # 0.1.0b21: no automation to take over: the fan as it was before the period.
            if saved["gs"] == STATE_ON:
                await self._on([saved["sw_id"]])
            else:
                await self._off([saved["sw_id"]])


# ---------------------------------------------------------------------------------------------- custom parts
SWITCH_LIKE = ("switch", "input_boolean", "automation")
CUSTOM_DOMAINS = [*SWITCH_LIKE, "light", "fan", "select", "input_select", "number", "input_number", "climate"]
CUSTOM_HOLD_S = 300.0  # after "in use" ends, wait this long before saving again
CUSTOM_RESTORE_MAX_S = 6 * 3600.0  # keep trying to put back an unavailable entity this long
CUSTOM_CHEAP_MAX_H = 6.0  # 0.1.0b9: "put back in the cheapest hour" waits at most this long by default
# 0.1.0b20 (forslag 4): fridge/freezer by temperature – default limits and the margin before it may go off again
FRIDGE_MAX_C = 8.0
FREEZER_MAX_C = -15.0
TEMP_MARGIN_C = 2.0
TEMP_DOMAINS = (*SWITCH_LIKE, "light", "fan")
FREEZER_WORDS = ("frys", "freez", "kumme")


def custom_value_text(domain: str, value: Any, unit: str | None = None) -> str:
    """What a custom part does, in plain Danish (shown on the card)."""
    v = str(value)
    if v == "off":
        return "Slukkes"
    if v == "on":
        return "Tændes"
    num = _f(v, None)
    if domain == "light" and num is not None:
        return f"Dæmpes til {round(num)} %"
    if domain == "fan" and num is not None:
        return f"Kører {round(num)} %"
    if domain == "climate" and num is not None:
        return f"Sættes til {v.replace('.', ',')} °C"
    if num is not None:
        return f"Sættes til {v.replace('.', ',')}{(' ' + unit) if unit else ''}"
    return f"Sættes til {v}"


def custom_value_error(domain: str, value: Any, st: Any) -> str | None:
    """None when the value fits the entity, else an error key (shown in the options flow)."""
    v = str(value if value is not None else "").strip()
    if not v:
        return "value_missing"
    num = _f(v, None)
    attrs = st.attributes if st is not None else {}
    if domain in SWITCH_LIKE:
        return None if v in ("on", "off") else "value_on_off"
    if domain == "light":
        return None if v in ("on", "off") or (num is not None and 1 <= num <= 100) else "value_light"
    if domain == "fan":
        return None if v in ("on", "off") or (num is not None and 0 <= num <= 100) else "value_fan"
    if domain in ("select", "input_select"):
        opts = attrs.get("options") or []
        return None if not opts or v in opts else "value_option"
    if domain in ("number", "input_number"):
        if num is None:
            return "value_number"
        lo, hi = _f(attrs.get("min"), None), _f(attrs.get("max"), None)
        return "value_range" if (lo is not None and num < lo) or (hi is not None and num > hi) else None
    if domain == "climate":
        modes = attrs.get("hvac_modes") or []
        if num is not None:
            lo, hi = _f(attrs.get("min_temp"), None), _f(attrs.get("max_temp"), None)
            return "value_range" if (lo is not None and num < lo) or (hi is not None and num > hi) else None
        return None if v == "off" or not modes or v in modes else "value_mode"
    return "value_domain"


class CustomPart(Part):
    """Any switch/light/fan/select/number/climate entity: set to "the value while saving", and put back exactly
    as it was afterwards. Optional "in use" guard: it waits while the entity/sensor says it is in use, and if it
    gets used while saving, it is put back until it has been free for 5 minutes. Everything needed to put it back
    is kept with the saved state, so it is restored even if the part is deleted while the mode is on."""

    def __init__(self, engine: Engine, cfg: dict[str, Any]) -> None:
        super().__init__(engine)
        self.cfg = dict(cfg)
        self.key = f"custom_{cfg.get('id')}"
        self.waiting = False
        self.target: Any = None  # 0.1.0b10: the value for this level ("off"/"on" from the level table; None: own value)
        # 0.1.0b15: last time it was seen in use. From the start of the engine, so right after a restart a device
        # whose program only paused is not cut before it has been quiet for the whole rest time.
        self._busy_t = time.time()

    def value(self) -> Any:
        return self.target if self.target is not None else self.cfg.get("value", "off")

    @property
    def entity(self) -> str:
        return str(self.cfg.get("entity") or "")

    @property
    def domain(self) -> str:
        return self.entity.split(".", 1)[0]

    def configured(self) -> bool:
        return bool(self.entity) and self.domain in CUSTOM_DOMAINS

    def levels(self) -> list[str]:
        """0.1.0b10: none chosen = every level; levels added after it was saved follow its highest choosable level."""
        lv = self.cfg.get("levels")
        if not isinstance(lv, list) or not lv:
            return list(LEVELS)
        return inherit_levels(lv, self.cfg.get("levels_n"))

    def entities(self) -> list[str]:
        return [e for e in (self.entity, self.cfg.get("busy_entity"), self.cfg.get("temp_entity")) if e]

    # ------------------------------------------------------------------ 0.1.0b20: temperature guard (forslag 4)
    def is_freezer(self) -> bool:
        from .categories import fold  # noqa: PLC0415

        text = fold(f"{self.cfg.get('name') or ''} {self.entity}")
        return any(w in text for w in FREEZER_WORDS)

    def temp_default(self) -> float:
        return FREEZER_MAX_C if self.is_freezer() else FRIDGE_MAX_C

    def temp_limit(self) -> float:
        v = _f(self.cfg.get("temp_max"), None)
        return self.temp_default() if v is None else v

    def temp_guarded(self) -> bool:
        """A temperature sensor is set, and the device is switched off while saving."""
        return bool(self.cfg.get("temp_entity")) and self.domain in TEMP_DOMAINS and str(self.value()) == "off"

    def temp_now(self) -> float | None:
        return self.num(self.cfg.get("temp_entity"), None) if self.cfg.get("temp_entity") else None

    def temp_hot(self) -> bool:
        """Over the limit, or the sensor cannot be read (the safe side: on)."""
        t = self.temp_now()
        return t is None or t > self.temp_limit()

    def temp_cold(self) -> bool:
        t = self.temp_now()
        return t is not None and t <= self.temp_limit() - TEMP_MARGIN_C

    def _temp_text(self) -> str:
        t = self.temp_now()
        return "måleren kan ikke læses" if t is None else f"{t:g} °C".replace(".", ",")

    def rest_s(self) -> float:
        """0.1.0b15: how long it must be quiet (under the limit) before it counts as not in use. Own setting
        (busy_rest_min), else 15 min for washing machines, dishwashers and dryers (their programs have quiet pauses),
        else 1 min."""
        v = _f(self.cfg.get("busy_rest_min"), None)
        if v is not None:
            return max(0.0, v) * 60
        from .categories import fold  # noqa: PLC0415

        text = fold(f"{self.cfg.get('name') or ''} {self.entity}")
        machine = any(w in text for w in ("opvask", "vask", "tumbler", "torre", "washer", "washing", "dryer"))
        return (15 if machine else 1) * 60.0

    def busy(self) -> bool:
        """In use now, or in use less than the rest time ago."""
        if not self.cfg.get("busy_entity"):
            return False
        now = time.time()
        if self._busy_now():
            self._busy_t = now
            return True
        return now - self._busy_t < self.rest_s()

    def _busy_now(self, unreadable: bool = True) -> bool:
        b = self.cfg.get("busy_entity")
        if not b:
            return False
        st = self.state(b)
        if st in BAD:
            return unreadable  # 0.1.0b12: cannot tell -> in use (never switch off blind)
        states = [str(x).strip() for x in self.cfg.get("busy_states") or [] if str(x).strip()]
        if states and st in states:
            return True
        above = _f(self.cfg.get("busy_above"), None)
        v = self.num(b, None)
        return above is not None and v is not None and v >= above

    def held(self, saved):
        e = (saved.get("cfg") or {}).get("entity") or self.entity
        return {e} if e else set()

    def snapshot(self) -> dict[str, Any] | None:
        """The fields to put back, as the entity shows them now (None: it does not answer). 0.1.0b21: all of them –
        a thermostat's mode, set point(s), fan, swing and preset; a fan's speed/preset, swing and direction; a light's
        brightness and colour; a select's option; a number's value."""
        st = self.hass.states.get(self.entity)
        if st is None or st.state in BAD:
            return None
        return capture(st)

    async def _set(self, value: Any) -> bool:
        """0.1.0b18: True when every call went through (or nothing had to be done)."""
        e, dom, v = self.entity, self.domain, str(value)
        cur = self.hass.states.get(e)
        num = _f(v, None)
        results: list[bool] = []

        async def call(*args: Any) -> bool:
            r = await self.engine.call(*args)
            results.append(r)
            return r
        if dom in SWITCH_LIKE:
            if self.state(e) != v:
                await call("homeassistant", f"turn_{v}", {"entity_id": e})
        elif dom == "light":
            if v == "off":
                if self.state(e) != "off":
                    await call("light", "turn_off", {"entity_id": e})
            elif v == "on":
                if self.state(e) != STATE_ON:
                    await call("light", "turn_on", {"entity_id": e})
            elif num is not None:
                await call("light", "turn_on", {"entity_id": e, "brightness_pct": round(num)})
        elif dom == "fan":
            if v in ("on", "off"):
                if self.state(e) != v:
                    await call("fan", f"turn_{v}", {"entity_id": e})
            elif num is not None:
                await call("fan", "set_percentage", {"entity_id": e, "percentage": round(num)})
        elif dom in ("select", "input_select"):
            if self.state(e) != v:
                await call(dom, "select_option", {"entity_id": e, "option": v})
        elif dom in ("number", "input_number"):
            if num is not None and self.num(e, None) != num:
                await call(dom, "set_value", {"entity_id": e, "value": num})
        elif dom == "climate":
            if num is not None:
                if cur is None or _f(cur.attributes.get("temperature"), None) != num:
                    await call("climate", "set_temperature", {"entity_id": e, "temperature": num})
            elif self.state(e) != v:
                await call("climate", "set_hvac_mode", {"entity_id": e, "hvac_mode": v})
        return all(results)

    async def _put_back(self, prev: dict[str, Any]) -> bool:
        """Every saved field back (0.1.0b21: put_back_fields – also fan/swing/preset, colour, direction ...)."""
        return await put_back_fields(self.engine, self.entity, prev)

    def _forced(self, ctx: dict[str, Any]) -> bool:
        """0.1.0b11: switched off on "Sluk nu" (Sluk med bekræft): the in-use guard does not apply."""
        return self.entity in (ctx.get("force") or ())

    async def apply(self, ctx):
        if self.busy() and not self._forced(ctx):
            self.waiting = True
            return None
        if self.temp_guarded() and self.temp_hot():
            # 0.1.0b20: too warm (or the sensor cannot be read): it stays on until it is cold enough.
            if not self.waiting:
                self.engine.log(f"{self.cfg.get('name') or self.entity} er for varm ({self._temp_text()}) – "
                                "slukkes ikke nu")
            self.waiting = True
            return None
        self.waiting = False
        if self.snapshot() is None:
            return None  # unavailable now – try again on the next run
        prev = self.take(self.entity)  # 0.1.0b21: the state from before the period (also when taken again)
        out = {"cfg": dict(self.cfg), "prev": prev, "ot": time.time()}
        # 0.1.0b27: what it drew just before (a meter without history yet uses this as its usual use)
        pe = getattr(self.engine, "power_entity", None)
        p_ent = pe(self.entity) if pe is not None and self.domain in ("switch", "light", "fan") else None
        pw = self.num(p_ent, None) if p_ent else None
        if isinstance(pw, (int, float)) and pw >= 0:
            out["pw"] = round(float(pw), 1)
        if self.target is not None:
            out["v"] = self.value()
        await self.engine.pre_save(self.key, out)  # 0.1.0b18: the original state is on disk before it is changed
        await self._set(self.value())
        return out

    def max_off_s(self) -> float:
        """0.1.0b15: off at most this long at a time (0: no limit), e.g. a fridge or freezer."""
        return max(0.0, _f(self.cfg.get("max_off_min"), 0.0) or 0.0) * 60

    def on_s(self) -> float:
        return max(5.0, _f(self.cfg.get("on_min"), 30.0) or 30.0) * 60

    async def _cycle(self, saved: dict[str, Any], now: float) -> dict[str, Any] | None:
        """0.1.0b15 "Højst slukket": after max_off it is put back (on) for on_min, then off again (when not in use).
        Returns the new saved state, or None when there is nothing to do."""
        if not self.max_off_s() or str(self.value()) != "off":
            return None
        if saved.get("cyc"):
            if now - float(saved["cyc"]) >= self.on_s() and not self.busy():
                await self._set(self.value())
                self.engine.log(f"{self.cfg.get('name') or self.entity} slukkes igen")
                return dict({k: v for k, v in saved.items() if k != "cyc"}, ot=now)
            return saved
        ot = float(saved.get("ot") or saved.get("_t") or now)
        if now - ot >= self.max_off_s():
            await self._put_back(saved.get("prev") or {})
            self.engine.log(f"{self.cfg.get('name') or self.entity} har været slukket i "
                            f"{round(self.max_off_s() / 60)} min – tændes i {round(self.on_s() / 60)} min")
            return dict(saved, cyc=now)
        return None if "ot" in saved else dict(saved, ot=ot)

    async def keep(self, ctx, saved):
        if saved.get("rs") or "rt" in saved:
            # Saving again while it waited to be put back (unreachable, or waiting for a cheap hour).
            if self.temp_guarded() and self.temp_hot():
                return dict({k: v for k, v in saved.items() if k not in ("rs", "rt")}, th=time.time())
            await self._set(self.value())
            return {k: v for k, v in saved.items() if k not in ("rs", "rt")}
        now = time.time()
        if self.temp_guarded() and str(saved.get("v", self.cfg.get("value", "off"))) == "off":
            # 0.1.0b20: over the limit -> on at once, and held on until it is the margin under the limit again.
            name = self.cfg.get("name") or self.entity
            if saved.get("th"):
                if self.temp_cold():
                    await self._set(self.value())
                    self.engine.log(f"{name} er kølet ned ({self._temp_text()}) – slukkes igen")
                    return dict({k: v for k, v in saved.items() if k not in ("th", "cyc")}, ot=now)
                if self.state(self.entity) == "off":
                    await self._set("on")  # it must stay on while it is too warm
                return saved
            if self.temp_hot():
                await self._set("on")
                self.engine.log(f"{name} er for varm ({self._temp_text()}, grænse "
                                f"{self.temp_limit():g} °C) – tændt, til den er kølet ned".replace(".", ","))
                return dict({k: v for k, v in saved.items() if k != "cyc"}, th=now)
        if str(saved.get("v", self.cfg.get("value", "off"))) == str(self.value()):
            cyc = await self._cycle(saved, now)
            if cyc is not None:
                return cyc
        if (self._forced(ctx) and str(self.value()) == "off" and self.state(self.entity) == STATE_ON
                and now - float(saved.get("fx") or 0) >= FORCED_AGAIN_S):
            # 0.1.0b24: held by force (a light profile wins over its Adaptive Lighting switch) and switched on by
            # something else: off again – at most once per FORCED_AGAIN_S, so it never becomes a fast to and fro.
            await self._set("off")
            return dict(saved, fx=now)
        if saved.get("paused"):
            if self.busy():
                return dict(saved, pt=now)
            if now - float(saved.get("pt") or 0) >= CUSTOM_HOLD_S:
                await self._set(self.value())
                return dict({k: v for k, v in saved.items() if k not in ("paused", "pt")}, ot=now)
            return saved
        if self._busy_now(unreadable=False) and not self._forced(ctx):
            # Used while saving (a real reading over the limit – not the quiet time after a restart, and not a meter
            # that cannot be read: a device that is off is never switched on blind).
            self._busy_t = now
            await self._put_back(saved.get("prev") or {})
            return dict(saved, paused=True, pt=now)
        if str(saved.get("v", self.cfg.get("value", "off"))) != str(self.value()):
            # 0.1.0b10: another level with another action for this part (e.g. Sluk -> Tænd).
            await self._set(self.value())
            return dict({k: v for k, v in saved.items() if k != "cyc"}, v=self.value(), ot=now)
        return saved

    async def restore(self, ctx, saved):
        if self.snapshot() is None and not ctx.get("now"):
            rs = saved.get("rs") or {"t0": time.time()}
            if time.time() - float(rs.get("t0", 0)) < CUSTOM_RESTORE_MAX_S:
                return {**saved, "rs": rs}  # unavailable: put back when it is reachable again
            _LOGGER.warning("Sparetilstand: %s was not reachable for %s h; gave up putting it back", self.entity,
                            round(CUSTOM_RESTORE_MAX_S / 3600))
            return None
        if saved.get("paused"):
            return None
        prev = saved.get("prev") or {}
        changed = not self.still_saving(saved.get("v"))
        if changed and (self.only_if_unchanged() or _person_changed(
                self.engine, self.entity, float(_f(saved.get("ot"), None) or _f(saved.get("_t"), 0.0) or 0.0))):
            # changed while saving – by anyone for an "only if unchanged" part, else by a PERSON (0.1.0b24): leave it
            orig_skip(self.engine, [self.entity], person=True)
            return None
        if (self.cfg.get("restore_cheap") and not ctx.get("now") and not ctx.get("haste")
                and not same(prev, self.hass.states.get(self.entity))):
            now = time.time()
            at = saved.get("rt")
            if not isinstance(at, (int, float)):
                at = self.restore_time(now)
                if at > now + 60:
                    self.engine.log(f"{self.cfg.get('name') or self.entity} sættes tilbage kl. "
                                    f"{dt_util.as_local(dt_util.utc_from_timestamp(at)).strftime('%H:%M')} (billigste time)")
                saved = {**saved, "rt": at}
            if now < at and not self._must_put_back(saved, now):
                return saved
        if not await self._put_back(prev):
            return self._retry(saved)  # 0.1.0b18: the call failed – try again next run
        return None

    def _must_put_back(self, saved: dict[str, Any], now: float) -> bool:
        """0.1.0b24: waiting for the cheapest hour never beats the safety rules: a device that has been off for its
        "Højst slukket" time, or whose temperature is over the limit (or cannot be read), is put back now."""
        if str(saved.get("v", self.cfg.get("value", "off"))) != "off":
            return False
        if self.max_off_s():
            ot = _f(saved.get("ot"), None) or _f(saved.get("_t"), None)
            if ot is not None and now - ot >= self.max_off_s():
                self.engine.log(f"{self.cfg.get('name') or self.entity} har været slukket i "
                                f"{round(self.max_off_s() / 60)} min – sættes tilbage nu")
                return True
        if self.cfg.get("temp_entity") and self.domain in TEMP_DOMAINS and self.temp_hot():
            self.engine.log(f"{self.cfg.get('name') or self.entity} er for varm ({self._temp_text()}) – "
                            "sættes tilbage nu")
            return True
        return False

    def only_if_unchanged(self) -> bool:
        """Put back only when nobody changed it meanwhile. 0.1.0b13: Adaptive Lighting switches default to yes (other
        automations switch them during the period, and putting back an old state would undo that)."""
        v = self.cfg.get("only_if_unchanged")
        if v is not None:
            return bool(v)
        ent = er.async_get(self.hass).async_get(self.entity)
        return ent is not None and ent.platform == "adaptive_lighting"

    def restore_deadline(self, now: float) -> float:
        """Latest time to put it back: now + max hours, and not after the optional clock time (next occurrence)."""
        max_h = _f(self.cfg.get("restore_max_h"), CUSTOM_CHEAP_MAX_H) or CUSTOM_CHEAP_MAX_H
        deadline = now + max(0.25, min(24.0, max_h)) * 3600
        by = str(self.cfg.get("restore_by") or "").strip()
        if by:
            try:
                hh, mm = (int(x) for x in by.split(":")[:2])
                local = dt_util.as_local(dt_util.utc_from_timestamp(now))
                t = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
                if t.timestamp() <= now:
                    t = (local + timedelta(days=1)).replace(hour=hh, minute=mm, second=0, microsecond=0)
                deadline = min(deadline, t.timestamp())
            except (TypeError, ValueError):
                pass
        return deadline

    def restore_time(self, now: float) -> float:
        """The start of the cheapest hour from now to the deadline (an earlier hour wins when it is at most
        restore_tol dearer). Without prices: now."""
        slots = [x for x in (getattr(self.engine, "slots", None) or []) if x.e > now]
        at = P.cheapest_start(slots, now, self.restore_deadline(now), tol=_f(self.cfg.get("restore_tol"), 0.0) or 0.0)
        return now if at is None else at

    def still_saving(self, value: Any = None) -> bool:
        """True while the entity still has the value it got while saving (nobody changed it)."""
        e, dom = self.entity, self.domain
        v = str(value if value is not None else self.cfg.get("value", "off"))
        st = self.hass.states.get(e)
        if st is None or st.state in BAD:
            return True
        num = _f(v, None)
        if v in ("on", "off") or dom in SWITCH_LIKE:
            return st.state == v
        if dom in ("select", "input_select"):
            return st.state == v
        if dom in ("number", "input_number"):
            return num is not None and _f(st.state, None) == num
        if dom == "light":
            return st.state == STATE_ON and num is not None and abs(round((st.attributes.get("brightness") or 0) / 2.55) - num) <= 2
        if dom == "fan":
            return num is not None and _f(st.attributes.get("percentage"), None) == num
        if dom == "climate":
            return num is not None and _f(st.attributes.get("temperature"), None) == num
        return True

    def status(self, saved: dict[str, Any] | None, on: bool) -> tuple[str, str]:
        """(status text, tone) for the card."""
        if saved:
            if isinstance(saved.get("rt"), (int, float)):
                at = dt_util.as_local(dt_util.utc_from_timestamp(saved["rt"])).strftime("%H:%M")
                return f"Sættes tilbage kl. {at} (billigste time)", "wait"
            if saved.get("rs"):
                return "Sættes tilbage, når den svarer igen", "wait"
            if saved.get("th"):
                return f"For varm ({self._temp_text()}) – tændt, til den er kølet ned", "wait"
            if saved.get("paused"):
                return "I brug – sat tilbage så længe", "wait"
            return ("Slukket nu" if str(self.cfg.get("value")) == "off" else "Sparer nu"), "ok"
        if on and self.waiting:
            if self.temp_guarded() and self.temp_hot():
                return f"For varm ({self._temp_text()}) – slukkes ikke", "wait"
            return "Venter – i brug", "wait"
        return "", ""


PART_CLASSES = [LightPart, ScreenPart, DecorPart, HeatPart, VentPart, PlugsPart, ExhaustPart]
