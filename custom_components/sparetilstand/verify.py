"""0.1.0b20 – safety: "Tjek efter hver handling" (forslag 1) and "Rapport ved periodens slut" (forslag 2).

Tjek efter hver handling
  After Sparetilstand switches or sets something (a plug, an own device, a heat pump, the ventilation, a screen, the
  exhaust, decorations) the device's state is read back a few seconds later. When it does not match, the same call is
  sent again, at most three times with a longer pause each time (10 s, 30 s, 60 s), and then one message lists what did
  not follow. The same principle as the light guard (lightguard.py): a person who changes the device in between wins
  (a change by a person/automation, or any change away from the wanted state after it was reached once, stops the
  retries); a device that is unavailable is not retried (a heat pump whose supply was cut is unavailable on purpose,
  so an "off" counts as done); a device that failed three times rests for an hour (one check, no retries, no new
  message). A newer call for the same device replaces the old check, and a check only lives as long as the period it
  was made in (a switch-off check stops when the period ends, a put-back check when a new period starts).

Rapport ved periodens slut
  When a period ends, every device that was put back is checked against what it should be, once everything is back
  (or after 30 minutes at the latest). All OK: only the log and the card. Something wrong: one phone message with the
  list and a "Prøv igen" button (and the card shows it with the same button).
  0.1.0b21: every device Sparetilstand touched is compared field by field with the state from before the period
  (parts.orig_take: mode, set points, fan, swing, preset, supply, options, values, brightness, colour ...), and what does
  not match is listed in plain Danish; "Prøv igen" sends every field from before again. A period switched off by hand
  gets the report too.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from homeassistant.core import Event, callback
from homeassistant.util import dt as dt_util

from .const import CONF_NOTIFY, NOTIFY_ICON

if TYPE_CHECKING:
    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

CHECK_FIRST_S = 5.0  # the first read-back ("efter et par sekunder")
CHECK_RETRY_S = (10.0, 30.0, 60.0)  # the wait after retry 1, 2 and 3 (longer each time)
FAILED_REST_S = 3600.0  # a device that failed three times is not retried (or messaged again) for an hour
PUSH_BATCH_S = 60.0  # failures within this time go in one message
REPORT_MIN_S = 30.0  # the end report waits at least this long after the period ended
REPORT_MAX_S = 1800.0
SECOND_TRY_S = 45.0  # 0.1.0b33: an automation changed a put-back device: one more try after this long  # ... and at most this long for parts that are still being put back
BAD_STATES = ("unavailable", "unknown")
ACTION_RETRY = "SPARETJEK_IGEN"
NOTE_ID = "sparetilstand_tjek"

ON_OFF_DOMAINS = ("switch", "light", "fan", "input_boolean", "automation")
NUMBER_DOMAINS = ("number", "input_number")
SELECT_DOMAINS = ("select", "input_select")


def _f(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ 0.1.0b21: the state from before, field by field
CLIMATE_FIELDS = ("temperature", "target_temp_low", "target_temp_high", "fan_mode", "swing_mode",
                  "swing_horizontal_mode", "preset_mode")
CLIMATE_LISTS = {"fan_mode": "fan_modes", "swing_mode": "swing_modes",
                 "swing_horizontal_mode": "swing_horizontal_modes", "preset_mode": "preset_modes"}
LIGHT_COLOUR = {"color_temp": "color_temp_kelvin", "hs": "hs_color", "rgb": "rgb_color", "rgbw": "rgbw_color",
                "rgbww": "rgbww_color", "xy": "xy_color"}
TOLERANCE = {"temperature": 0.25, "target_temp_low": 0.25, "target_temp_high": 0.25, "brightness": 3.0,
             "percentage": 1.0, "color_temp_kelvin": 60.0, "hs_color": 2.0, "rgb_color": 4.0, "rgbw_color": 4.0,
             "rgbww_color": 4.0, "xy_color": 0.01}
FIELD_NAMES = {"s": "tilstand", "temperature": "temperatur", "target_temp_low": "laveste temperatur",
               "target_temp_high": "højeste temperatur", "fan_mode": "blæser", "swing_mode": "lameller op/ned",
               "swing_horizontal_mode": "lameller til siden", "preset_mode": "forvalg", "percentage": "hastighed",
               "oscillating": "svingning", "direction": "retning", "brightness": "lysstyrke",
               "color_temp_kelvin": "farvetemperatur", "hs_color": "farve", "rgb_color": "farve",
               "rgbw_color": "farve", "rgbww_color": "farve", "xy_color": "farve"}
HVAC_NAMES = {"heat": "varme", "cool": "køl", "heat_cool": "varme/køl", "auto": "auto", "dry": "affugt",
              "fan_only": "kun blæser", "off": "slukket"}


def _plain(v: Any) -> Any:
    """Tuples as lists (what the Store gives back after a restart), so a value compares the same before and after."""
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v


def capture(st: Any) -> dict[str, Any]:
    """Every field Sparetilstand may have to put back for one entity, read from its state: "s" (the state) and, for a
    thermostat, set points, fan, swing and preset; for a fan, speed (or preset), swing and direction; for a light that
    is on, brightness and colour."""
    if st is None:
        return {"s": None}
    out: dict[str, Any] = {"s": st.state}
    if st.state in BAD_STATES:
        return out
    dom = st.entity_id.split(".", 1)[0]
    a = st.attributes
    if dom == "climate":
        for k in CLIMATE_FIELDS:
            if a.get(k) is not None:
                out[k] = _plain(a[k])
    elif dom == "fan" and st.state == "on":
        if a.get("preset_mode") is not None:
            out["preset_mode"] = a["preset_mode"]  # a preset sets the speed itself
        elif a.get("percentage") is not None:
            out["percentage"] = a["percentage"]
        for k in ("oscillating", "direction"):
            if a.get(k) is not None:
                out[k] = a[k]
    elif dom == "light" and st.state == "on":
        if a.get("brightness") is not None:
            out["brightness"] = a["brightness"]
        attr = LIGHT_COLOUR.get(str(a.get("color_mode")))
        if attr and a.get(attr) is not None:
            out["color_mode"] = a["color_mode"]
            out[attr] = _plain(a[attr])
    return out


def legacy(f: dict[str, Any]) -> dict[str, Any]:
    """Snapshots saved before 0.1.0b21 used short keys (b, pct, t)."""
    out = {k: v for k, v in f.items() if k not in ("b", "pct", "t")}
    for old, new in (("b", "brightness"), ("pct", "percentage"), ("t", "temperature")):
        if f.get(old) is not None and new not in out:
            out[new] = f[old]
    return out


def field_ok(key: str, want: Any, got: Any) -> bool:
    if want is None:
        return True
    if isinstance(want, (list, tuple)):
        if not isinstance(got, (list, tuple)) or len(got) != len(want):
            return False
        return all(field_ok(key, w, g) for w, g in zip(want, got, strict=True))
    if isinstance(want, bool) or isinstance(got, bool):
        return str(want) == str(got)
    w, g = _f(want), _f(got)
    if w is not None and g is not None:
        return abs(w - g) <= TOLERANCE.get(key, 0.01)
    return str(want) == str(got)


def diff(f: dict[str, Any], st: Any) -> list[tuple[str, Any, Any]]:
    """The fields of the saved state `f` that the entity does not show now: [(field, wanted, now)]. A different
    state ("s") is the only thing listed then (a light that is off has no brightness to compare)."""
    f = legacy(f)
    live = capture(st)
    if f.get("s") in (*BAD_STATES, None):
        return []  # nothing was known about it before
    if not field_ok("s", f.get("s"), live.get("s")):
        return [("s", f.get("s"), live.get("s"))]
    out = []
    for k, w in f.items():
        if k in ("s", "color_mode") or w is None:
            continue
        g = live.get(k)
        if g is None and k not in ("preset_mode", *LIGHT_COLOUR.values()):
            continue  # not shown in this state (e.g. a set point while the unit is off)
        if not field_ok(k, w, g):
            out.append((k, w, g))
    return out


def same(f: dict[str, Any], st: Any) -> bool:
    return not diff(f, st)


def fmt(key: str, v: Any, domain: str = "") -> str:
    """A value in plain Danish."""
    if v is None or v in BAD_STATES:
        return "svarer ikke" if key == "s" else "ingen"
    if key == "s":
        if v == "on":
            return "tændt"
        if v == "off":
            return "slukket"
        if domain == "climate":
            return f"«{HVAC_NAMES.get(str(v), v)}»"
        n = _f(v)
        return f"{n:g}".replace(".", ",") if n is not None else f"«{v}»"
    if isinstance(v, bool):
        return "til" if v else "fra"
    if key in ("temperature", "target_temp_low", "target_temp_high") and _f(v) is not None:
        return f"{_f(v):g} °C".replace(".", ",")
    if key == "brightness" and _f(v) is not None:
        return f"{round(_f(v) / 2.55)} %"
    if key == "percentage" and _f(v) is not None:
        return f"{_f(v):g} %"
    if key == "color_temp_kelvin" and _f(v) is not None:
        return f"{round(_f(v))} K"
    if isinstance(v, (list, tuple)):
        return "(" + ", ".join(f"{x:g}" if isinstance(x, (int, float)) else str(x) for x in v) + ")"
    return f"«{v}»"


def diff_text(entity: str, diffs: list[tuple[str, Any, Any]]) -> str:
    """E.g. "skulle være tændt, men er slukket" or "blæser skulle være «auto», men er «low»; temperatur ..."."""
    dom = entity.split(".", 1)[0]
    parts = []
    for k, w, g in diffs:
        if k == "s":
            parts.append(f"skulle være {fmt(k, w, dom)}, men " + ("svarer ikke" if g in (*BAD_STATES, None)
                                                                    else f"er {fmt(k, g, dom)}"))
        else:
            parts.append(f"{FIELD_NAMES.get(k, k)} skulle være {fmt(k, w, dom)}, men er {fmt(k, g, dom)}")
    return "; ".join(parts)


def _ids(data: dict[str, Any]) -> list[str]:
    ids = data.get("entity_id")
    if isinstance(ids, str):
        return [e.strip() for e in ids.split(",") if e.strip()]
    return [str(e) for e in ids or []]


def expectation(domain: str, service: str, data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """What each entity of a call should show afterwards: {entity: {"s": state} | {"a": attr, "v": value, "tol": x}}.
    "off" marks an effect where an unavailable device counts as done: only a heat pump set to off (its supply is cut
    next). 0.1.0b29: a switch or light that does not answer is never counted as switched off.
    Calls that are not a plain switch/set (notifications, scenes, dimming with transitions) give {}."""
    out: dict[str, dict[str, Any]] = {}
    for e in _ids(data):
        ed = e.split(".", 1)[0]
        want: dict[str, Any] | None = None
        if service in ("turn_on", "turn_off") and domain in ("homeassistant", *ON_OFF_DOMAINS) and ed in ON_OFF_DOMAINS:
            on = service == "turn_on"
            # 0.1.0b29: a switch/light that does not answer is never taken as switched off (only a heat pump
            # whose supply is cut right after may be unavailable on purpose, see set_hvac_mode below).
            want = {"s": "on" if on else "off"}
            if on and ed == "light":
                if isinstance(data.get("brightness"), (int, float)):
                    want.update(a="brightness", v=float(data["brightness"]), tol=3.0)
                elif isinstance(data.get("brightness_pct"), (int, float)):
                    want.update(a="brightness", v=float(data["brightness_pct"]) * 2.55, tol=6.0)
        elif service == "select_option" and domain in SELECT_DOMAINS and ed == domain:
            want = {"s": str(data.get("option"))}
        elif service == "set_value" and domain in NUMBER_DOMAINS and ed == domain and _f(data.get("value")) is not None:
            want = {"n": _f(data.get("value"))}
        elif domain == "climate" and ed == "climate" and service == "set_hvac_mode" and data.get("hvac_mode"):
            want = {"s": str(data["hvac_mode"]), "off": data["hvac_mode"] == "off"}
        elif domain == "climate" and ed == "climate" and service == "set_temperature" and _f(data.get("temperature")) is not None:
            want = {"a": "temperature", "v": _f(data.get("temperature")), "tol": 0.5}
        elif domain == "climate" and ed == "climate" and service == "set_temperature" and (
                _f(data.get("target_temp_low")) is not None or _f(data.get("target_temp_high")) is not None):
            want = {"x": {k: _f(data[k]) for k in ("target_temp_low", "target_temp_high") if _f(data.get(k)) is not None}}
        elif domain == "climate" and ed == "climate" and service in CLIMATE_SERVICES and data.get(CLIMATE_SERVICES[service]):
            want = {"x": {CLIMATE_SERVICES[service]: data[CLIMATE_SERVICES[service]]}}
        elif domain == "fan" and ed == "fan" and service == "set_percentage" and _f(data.get("percentage")) is not None:
            want = {"a": "percentage", "v": _f(data.get("percentage")), "tol": 5.0}
        elif domain == "fan" and ed == "fan" and service in FAN_SERVICES and data.get(FAN_SERVICES[service]) is not None:
            want = {"s": "on", "x": {FAN_SERVICES[service]: data[FAN_SERVICES[service]]}}
        if want is not None and ed == "light" and want.get("s") == "on":
            col = {k: _plain(data[k]) for k in LIGHT_COLOUR.values() if data.get(k) is not None}
            if col:
                want["x"] = col
        if want is not None:
            out[e] = want
    return out


CLIMATE_SERVICES = {"set_fan_mode": "fan_mode", "set_swing_mode": "swing_mode",
                    "set_swing_horizontal_mode": "swing_horizontal_mode", "set_preset_mode": "preset_mode"}
FAN_SERVICES = {"set_preset_mode": "preset_mode", "oscillate": "oscillating", "set_direction": "direction"}


def matches(state: Any, want: dict[str, Any]) -> bool:
    if state is None or state.state in BAD_STATES:
        return False
    if "s" in want and state.state != want["s"]:
        return False
    if "n" in want:
        got = _f(state.state)
        step = _f(state.attributes.get("step")) or 0.0
        if got is None or abs(got - want["n"]) > max(step / 2, 0.01):
            return False
    if "a" in want:
        got = _f(state.attributes.get(want["a"]))
        if got is None or abs(got - float(want["v"])) > float(want.get("tol", 0.01)):
            return False
    for k, v in (want.get("x") or {}).items():
        if not field_ok(k, v, state.attributes.get(k)):
            return False
    return True


def want_text(want: dict[str, Any]) -> str:
    """The wanted state in plain Danish."""
    if want.get("s") == "off":
        return "slukket"
    if "x" in want:
        return "sat til " + ", ".join(f"{FIELD_NAMES.get(k, k)} {fmt(k, v)}" for k, v in want["x"].items())
    if want.get("s") == "on" and "a" not in want:
        return "tændt"
    if "n" in want:
        return f"sat til {want['n']:g}".replace(".", ",")
    if want.get("a") == "temperature":
        return f"sat til {float(want['v']):g} °C".replace(".", ",")
    if want.get("a") == "brightness":
        return f"tændt på {round(float(want['v']) / 2.55)} %"
    if want.get("a") == "percentage":
        return f"sat til {float(want['v']):g} %"
    if "s" in want:
        return f"sat til «{want['s']}»"
    return "sat"


@dataclass
class Check:
    entity: str
    domain: str
    service: str
    data: dict[str, Any]
    want: dict[str, Any]
    on: bool  # Sparetilstand was on when the call was made (a switch-off), else a put-back
    session: Any
    back: bool = False  # part of putting things back at the end of a period (for the end report)
    held: bool = False  # 0.1.0b24: a saved part held the device when the check started (a switch-off)
    tries: int = 0
    seen_ok: bool = False
    t0: float = field(default_factory=time.time)


class Verifier:
    """One per engine."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.hass = engine.hass
        self.checks: dict[str, Check] = {}
        self.failed: dict[str, dict[str, Any]] = {}  # entity -> {"t", "navn", "tekst"} (still not right)
        self.rest: dict[str, float] = {}  # entity -> when it failed three times
        self.left: dict[str, float] = {}  # entity -> when a person changed it during a check
        self.ok_at: dict[str, float] = {}  # entity -> when a check last saw it right
        # 0.1.0b33: put-back devices changed by an automation, or given up by the guard (a warning in the end report)
        self.warns: dict[str, dict[str, Any]] = {}
        self.second: dict[str, float] = {}  # entity -> when its one extra try was planned (still running)
        self.wait = asyncio.sleep
        self._push_due: Any = None
        self._push_list: list[str] = []

    # ------------------------------------------------------------------ settings
    @property
    def on(self) -> bool:
        return bool(self.engine.data.get("check_on", True))

    def name(self, entity: str) -> str:
        st = self.hass.states.get(entity)
        return str(st.attributes.get("friendly_name") or entity) if st else entity

    # ------------------------------------------------------------------ starting checks
    def started(self, domain: str, service: str, data: dict[str, Any], back: bool) -> None:
        """Called by engine.call after a real call went through."""
        eng = self.engine
        wants = expectation(domain, service, data)
        if not wants:
            return
        d = eng.data
        rep = d.get("slut")
        if back and isinstance(rep, dict) and rep.get("status") == "venter":
            for e, w in wants.items():
                rep.setdefault("want", {})[e] = {"d": domain, "s": service, "data": {**data, "entity_id": e}, "w": w}
        if not self.on:
            return
        held = self._held() if d.get("on") else set()
        for e, w in wants.items():
            chk = Check(e, domain, service, {**data, "entity_id": e}, w, bool(d.get("on")), d.get("session"), back,
                        held=e in held)
            self.checks[e] = chk
            eng.task(self._run(chk), "sparetilstand_check")

    def _held(self) -> set[str]:
        """0.1.0b24: the devices a saved part holds now."""
        try:
            from .parts import orig_held  # noqa: PLC0415

            return orig_held(self.engine)[0]
        except Exception:  # noqa: BLE001 - only a safety net
            _LOGGER.debug("Sparetilstand: held list failed", exc_info=True)
            return set()

    def current(self, chk: Check) -> bool:
        eng = self.engine
        if eng._stopping or eng.simulating or self.checks.get(chk.entity) is not chk:  # noqa: SLF001
            return False
        if chk.entity in eng.never_touch():
            return False
        if chk.on and chk.held and chk.entity not in self._held():
            return False  # 0.1.0b24: the part was put back (level down, pause, "Lad den køre"): the old off is void
        d = eng.data
        # A switch-off check ends with the period; a put-back check ends when a new period starts.
        return bool(d.get("on")) == chk.on and (not chk.on or d.get("session") == chk.session)

    async def _run(self, chk: Check) -> None:
        e = chk.entity
        resting = time.time() - self.rest.get(e, 0.0) < FAILED_REST_S
        waits = [CHECK_FIRST_S, *CHECK_RETRY_S]
        try:
            for i, delay in enumerate(waits):
                await self.wait(delay)
                if not self.current(chk):
                    return
                st = self.hass.states.get(e)
                if matches(st, chk.want):
                    await self._ok(chk)
                    return
                if (
                    chk.back
                    and "adaptive_lighting" in e
                    and st is not None
                    and st.state == "off"
                    and st.context is not None
                    and st.context.parent_id
                    and st.context.parent_id not in self.engine._own_ctx
                ):
                    self.left[e] = time.time()
                    await self._ok(chk)
                    return
                if st is None or st.state in BAD_STATES:
                    if chk.want.get("off"):
                        await self._ok(chk)  # an unavailable device is not drawing power
                        return
                    continue  # not retried while it does not answer; looked at again later
                if resting or i == len(waits) - 1:
                    break
                chk.tries += 1
                eng = self.engine
                eng.log(f"Tjek: {self.name(e)} blev ikke {want_text(chk.want)} – prøver igen ({chk.tries}/3)")
                await eng.call(chk.domain, chk.service, chk.data, check=False)
            if self.current(chk):
                await self._fail(chk, resting)
        finally:
            if self.checks.get(e) is chk:
                self.checks.pop(e, None)

    async def _ok(self, chk: Check) -> None:
        e = chk.entity
        self.ok_at[e] = time.time()
        self.rest.pop(e, None)
        if self.failed.pop(e, None) is not None:
            self.engine.log(f"Tjek: {self.name(e)} er i orden igen")
            await self._note()
            self.engine.notify_entities()

    async def _fail(self, chk: Check, resting: bool) -> None:
        e = chk.entity
        now = time.time()
        st = self.hass.states.get(e)
        tekst = (f"skulle være {want_text(chk.want)}, men " +
                 ("svarer ikke" if st is None or st.state in BAD_STATES else f"er {self._now_text(st, chk.want)}"))
        new = e not in self.failed
        self.failed[e] = {"t": now, "navn": self.name(e), "tekst": tekst, "entity": e,
                          "d": chk.domain, "s": chk.service, "data": chk.data, "w": chk.want,
                          "on": chk.on, "sess": chk.session}
        if not resting:
            self.rest[e] = now
            self.engine.log(f"Tjek: {self.name(e)} {tekst} efter tre forsøg")
            _LOGGER.warning("Sparetilstand: %s did not follow %s.%s after three tries", e, chk.domain, chk.service)
        await self._note()
        self.engine.notify_entities()
        rep = self.engine.data.get("slut")
        in_report = chk.back and isinstance(rep, dict) and rep.get("status") == "venter"
        if new and not resting and not in_report:
            self._queue_push(e)

    @staticmethod
    def _now_text(st: Any, want: dict[str, Any]) -> str:
        if "x" in want and st.state not in BAD_STATES and not (want.get("s") == "on" and st.state == "off"):
            return ", ".join(f"{FIELD_NAMES.get(k, k)} {fmt(k, st.attributes.get(k))}" for k in want["x"])
        if st.state == "on" and want.get("s") in ("on", "off") and "a" not in want:
            return "tændt"
        if st.state == "off":
            return "slukket"
        if want.get("a"):
            v = _f(st.attributes.get(want["a"]))
            if v is not None:
                return want_text({"a": want["a"], "v": v}).replace("sat til ", "").replace("tændt på ", "")
        return f"«{st.state}»"

    # ------------------------------------------------------------------ a person changed it
    @callback
    def on_state(self, event: Event) -> None:
        e = event.data.get("entity_id")
        if e not in self.checks and e not in self.failed:
            return
        new = event.data.get("new_state")
        chk = self.checks.get(e)
        want = chk.want if chk else self.failed[e]["w"]
        if matches(new, want):
            if chk:
                chk.seen_ok = True
            elif e in self.failed:
                self.engine.task(self._ok(Check(e, "", "", {}, want, False, None)), "sparetilstand_check_ok")
            return
        if chk is None or new is None or new.state in BAD_STATES:
            return
        ctx = event.context
        own = self.engine._own_ctx  # noqa: SLF001
        if ctx.id in own or (ctx.parent_id and ctx.parent_id in own):
            return
        if ctx.user_id or ((ctx.parent_id or chk.seen_ok) and (not chk.back or ("adaptive_lighting" in e and new.state == "off"))):
            # A person changed it (or, while switching off / AL in empty room, an automation): they win.
            self.checks.pop(e, None)
            self.left[e] = time.time()
            self.engine.log(f"Tjek: {self.name(e)} blev ændret udefra – prøver ikke igen")
        elif ctx.parent_id or chk.seen_ok:
            # 0.1.0b33: put back, then changed by an automation (or by itself): one more try a little later, and a
            # warning in the end report until it is right again.
            self.checks.pop(e, None)
            self.warn(e, f"blev ændret af en automation lige efter og står «{new.state}»")
            if e not in self.second:
                self.second[e] = time.time()
                self.engine.log(f"Tjek: {self.name(e)} blev ændret udefra – prøver én gang igen om "
                                f"{SECOND_TRY_S:g} s")
                self.engine.task(self._second_try(chk), "sparetilstand_check_second")
            else:
                self.engine.log(f"Tjek: {self.name(e)} blev ændret udefra – prøver ikke igen")

    def warn(self, entity: str, tekst: str) -> None:
        """0.1.0b33: a put-back that did not stay (counts as a warning in the end report, not as "in order")."""
        self.warns[entity] = {"t": time.time(), "tekst": tekst}

    async def _second_try(self, chk: Check) -> None:
        e = chk.entity
        eng = self.engine
        try:
            await self.wait(SECOND_TRY_S)
            if eng._stopping or eng.data.get("on") or e in eng.never_touch():  # noqa: SLF001
                return  # a new period started (or it may not be touched): nothing to put back now
            st = self.hass.states.get(e)
            if matches(st, chk.want):
                self.warns.pop(e, None)
                return
            if st is not None and st.context is not None and st.context.user_id:
                self.warns.pop(e, None)  # a person set it since: theirs
                self.left[e] = time.time()
                return
            eng.log(f"Tjek: {self.name(e)} står stadig forkert – prøver igen (sidste forsøg)")
            await eng.call(chk.domain, chk.service, chk.data, check=False, back=True)
            await self.wait(CHECK_FIRST_S)
            st = self.hass.states.get(e)
            if matches(st, chk.want):
                self.warns.pop(e, None)
                eng.log(f"Tjek: {self.name(e)} er i orden efter andet forsøg")
            else:
                now_txt = "svarer ikke" if st is None or st.state in BAD_STATES else f"står «{st.state}»"
                self.warn(e, f"blev ændret af en automation lige efter og {now_txt} – også efter andet forsøg")
        finally:
            self.second.pop(e, None)

    # ------------------------------------------------------------------ messages
    async def _note(self) -> None:
        eng = self.engine
        if not self.failed:
            await eng.call("persistent_notification", "dismiss", {"notification_id": NOTE_ID}, check=False)
            return
        lines = [f"- {v['navn']} {v['tekst']}" for v in self.failed.values()]
        await eng.call("persistent_notification", "create", {
            "notification_id": NOTE_ID,
            "title": "Sparetilstand: noget fulgte ikke med",
            "message": "Sparetilstand prøvede tre gange, men disse gjorde ikke, som de skulle:\n" + "\n".join(lines)
                       + "\n\nTjek dem selv – eller tryk «Prøv igen» i Sparetilstand-kortet.",
        }, check=False)

    def _queue_push(self, entity: str) -> None:
        if entity not in self._push_list:
            self._push_list.append(entity)
        if self._push_due is not None:
            return
        from homeassistant.helpers.event import async_call_later  # noqa: PLC0415

        @callback
        def _go(_now: Any) -> None:
            self._push_due = None
            self.engine.task(self._send_push(), "sparetilstand_check_push")

        self._push_due = async_call_later(self.hass, PUSH_BATCH_S, _go)

    def cancel(self) -> None:
        self.checks.clear()
        if self._push_due is not None:
            self._push_due()
            self._push_due = None

    async def _send_push(self) -> None:
        items = [self.failed[e] for e in self._push_list if e in self.failed]
        self._push_list = []
        if not items:
            return
        msg = "Disse gjorde ikke, som Sparetilstand bad om (prøvet tre gange): " + "; ".join(
            f"{v['navn']} {v['tekst']}" for v in items)
        await self.push("Sparetilstand: noget fulgte ikke med", msg, "sparetilstand_tjek")

    async def push(self, title: str, msg: str, tag: str) -> bool:
        eng = self.engine
        targets = eng.options.get(CONF_NOTIFY) or []
        data = {"tag": tag, "group": "sparetilstand", "notification_icon": NOTIFY_ICON,
                "notification_icon_color": "white", "color": "#d84315",
                "actions": [{"action": ACTION_RETRY, "title": "Prøv igen"}]}
        sent = False
        for target in targets:
            svc = target.split(".", 1)[1] if target.startswith("notify.") else target
            sent |= await eng.call("notify", svc, {"title": title, "message": msg, "data": data}, check=False)
        eng.log(f"Besked: {msg}" if sent else f"Besked kunne ikke sendes: {msg}")
        return sent

    # ------------------------------------------------------------------ the end report (forslag 2)
    def start_report(self) -> None:
        """A period ended: collect what is put back from now on."""
        d = self.engine.data
        d["slut"] = {"status": "venter", "t0": time.time(), "want": {}, "sid": d.get("session")}
        self.warns = {}

    def report_waiting(self) -> list[str]:
        """Parts still being put back (not counting a deliberate wait for the cheapest hour)."""
        out = []
        for key, v in (self.engine.data.get("saved") or {}).items():
            if v.get("_dry") and not self.engine.dry_run:
                continue
            if isinstance(v.get("rt"), (int, float)):
                continue
            out.append(key)
        return out

    def cheap_waits(self) -> list[dict[str, Any]]:
        out = []
        for key, v in (self.engine.data.get("saved") or {}).items():
            if isinstance(v.get("rt"), (int, float)):
                at = dt_util.as_local(dt_util.utc_from_timestamp(v["rt"])).strftime("%H.%M")
                out.append({"navn": self.engine.row_name(key), "tekst": f"tændes kl. {at} (billigste time)"})
        return out

    async def check_report(self) -> None:
        """Every run: finish the end report when everything is back (or after REPORT_MAX_S)."""
        d = self.engine.data
        rep = d.get("slut")
        if not isinstance(rep, dict) or rep.get("status") != "venter":
            return
        if d.get("on"):
            d.pop("slut", None)  # a new period started before the report: it is not needed any more
            return
        now = time.time()
        t0 = float(rep.get("t0") or now)
        want = rep.get("want") or {}
        busy = [e for e in want if e in self.checks] + list(self.second)
        waiting = self.report_waiting()
        if now - t0 < REPORT_MIN_S or ((busy or waiting) and now - t0 < REPORT_MAX_S):
            return
        await self.finish_report(rep, waiting)

    async def finish_report(self, rep: dict[str, Any], waiting: list[str]) -> None:
        eng = self.engine
        d = eng.data
        t0 = float(rep.get("t0") or time.time())
        fejl, ok = [], 0
        # 0.1.0b21: what Sparetilstand changed is compared field by field with the state from before the period
        # (mode, set point, fan, swing, preset, supply, options, values, brightness ...), not only with the calls made.
        from .parts import orig_entries, orig_held  # noqa: PLC0415

        orig = orig_entries(eng)
        held = orig_held(eng)[0] if orig else set()
        warns = {e: w for e, w in self.warns.items() if float(w.get("t") or 0) >= t0}

        def warning(e: str) -> None:
            fejl.append({"entity": e, "navn": self.name(e), "tekst": warns.pop(e)["tekst"], "advarsel": True})

        for e, ent in orig.items():
            if e in held or ent.get("p") or ent.get("skip"):
                continue  # still being put back (listed below), taken over by a person, or left as it is on purpose
            st = self.hass.states.get(e)
            miss = diff(ent.get("f") or {}, st)
            if not miss:
                ok += 1
                warns.pop(e, None)
                continue
            if e in warns:
                warning(e)  # 0.1.0b33: changed by an automation / given up – not "in order"
                continue
            if ent.get("ok") or self.left.get(e, 0) >= t0:
                ok += 1  # it was back, and a person changed it afterwards
                continue
            if (ent.get("f") or {}).get("s") == "off" and (st is None or st.state in BAD_STATES):
                ok += 1  # off before, unavailable now: not running either
                continue
            fejl.append({"entity": e, "navn": self.name(e), "tekst": diff_text(e, miss), "orig": ent.get("f")})
        for e, info in (rep.get("want") or {}).items():
            if e in orig:
                continue  # compared with the state from before (above)
            st = self.hass.states.get(e)
            if matches(st, info["w"]):
                ok += 1
                warns.pop(e, None)
                continue
            if e in warns:
                warning(e)
                continue
            if self.left.get(e, 0) >= t0 or (self.ok_at.get(e, 0) >= t0 and st is not None and st.state not in BAD_STATES):
                ok += 1  # it was right, and a person changed it afterwards
                continue
            if info["w"].get("off") and (st is None or st.state in BAD_STATES):
                ok += 1
                continue
            now_txt = "svarer ikke" if st is None or st.state in BAD_STATES else f"er {self._now_text(st, info['w'])}"
            fejl.append({"entity": e, "navn": self.name(e), "tekst": f"skulle være {want_text(info['w'])}, men {now_txt}",
                         "d": info["d"], "s": info["s"], "data": info["data"], "w": info["w"]})
        for e in list(warns):
            warning(e)  # e.g. an Adaptive Lighting switch the guard gave up on
        for key in waiting:
            fejl.append({"entity": "", "navn": eng.row_name(key), "tekst": "er ikke sat tilbage endnu (svarer ikke)"})
        res = {"status": "fejl" if fejl else "ok", "t": time.time(), "t0": t0, "ok": ok, "fejl": fejl,
               "venter": self.cheap_waits(), "sid": rep.get("sid")}
        d["slut"] = res
        if orig and not d.get("on") and not held:
            d.pop("orig", None)  # 0.1.0b21: everything is back and compared: the state from before is not needed now
        eng.save()
        if not fejl:
            eng.log(f"Slut-tjek: alt er sat tilbage ({ok} enheder i orden)")
        else:
            names = "; ".join(f"{x['navn']} {x['tekst']}" for x in fejl)
            if all(x.get("advarsel") for x in fejl):
                eng.log(f"Slut-tjek: {ok} i orden, {len(fejl)} advarsel – {names}")
            else:
                eng.log(f"Slut-tjek: {len(fejl)} ikke i orden – {names}")
            if d.get("end_report", True):
                await self.push("Sparetilstand: ikke alt kom tilbage",
                                f"Perioden er slut, men {len(fejl)} ting er ikke, som de var før: {names}",
                                "sparetilstand_slut")
        eng.notify_entities()

    async def retry(self) -> int:
        """"Prøv igen" (the button on the message or the card): send the put-back calls again and report again."""
        eng = self.engine
        d = eng.data
        items: dict[str, dict[str, Any]] = {}
        rep = d.get("slut")
        on = bool(d.get("on"))
        if isinstance(rep, dict) and not on:
            # 0.1.0b24: the end report's put-backs only while Sparetilstand is off (an old button pressed in a new
            # period must never switch a device on in the middle of it)
            for x in rep.get("fejl") or []:
                if x.get("entity") and (x.get("d") or isinstance(x.get("orig"), dict)):
                    items[x["entity"]] = x
        for e, x in self.failed.items():
            if "on" in x and (bool(x["on"]) != on or (on and x.get("sess") != d.get("session"))):
                continue  # 0.1.0b24: a check from another period / state: void now
            items.setdefault(e, x)
        held = self._held() if on else set()
        for e in list(items):
            x = items[e]
            st = self.hass.states.get(e)
            want = x.get("w") if isinstance(x.get("w"), dict) else None
            if (not on and e in held) or (want and st is not None and matches(st, want)) or (
                    isinstance(x.get("orig"), dict) and st is not None and same(x["orig"], st)):
                items.pop(e)  # already right (or still held by a part): nothing to send
                if e not in held:
                    self.failed.pop(e, None)
        if not items:
            return 0
        self.rest = {k: v for k, v in self.rest.items() if k not in items}
        self.failed = {k: v for k, v in self.failed.items() if k not in items}
        await self._note()
        if not d.get("on"):
            self.start_report()
        eng.log(f"Prøver igen: {', '.join(x.get('navn') or e for e, x in items.items())}")
        from .parts import put_back_fields  # noqa: PLC0415

        for e, x in items.items():
            if isinstance(x.get("orig"), dict):
                await put_back_fields(eng, e, x["orig"], back=not d.get("on"))  # 0.1.0b21: every field from before
            else:
                await eng.call(x["d"], x["s"], {**x["data"], "entity_id": e}, back=not d.get("on"))
        eng.notify_entities()
        return len(items)

    @callback
    def on_action(self, event: Event) -> None:
        if str(event.data.get("action") or "") == ACTION_RETRY:
            self.engine.task(self.retry(), "sparetilstand_check_retry")

    # ------------------------------------------------------------------ for the card
    def view(self) -> dict[str, Any]:
        rep = self.engine.data.get("slut")
        slut = None
        if isinstance(rep, dict):
            slut = {"status": rep.get("status"), "ok": rep.get("ok", 0),
                    "fejl": [{"navn": x.get("navn"), "tekst": x.get("tekst")} for x in rep.get("fejl") or []],
                    "venter": rep.get("venter") or [],
                    "tid": dt_util.as_local(dt_util.utc_from_timestamp(float(rep.get("t") or rep.get("t0") or 0)))
                    .strftime("%d/%m %H.%M") if rep.get("t") or rep.get("t0") else None}
        return {"til": self.on, "slutrapport": bool(self.engine.data.get("end_report", True)),
                "fejl": [{"navn": v["navn"], "tekst": v["tekst"]} for v in self.failed.values()],
                "igang": len(self.checks), "slut": slut}
