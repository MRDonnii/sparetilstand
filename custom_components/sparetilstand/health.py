"""0.1.0b26 (forslag 7): Sundhedstjek.

Once a day, and again shortly before every planned period, Sparetilstand looks at everything it is set up to use:
the price sensor, every device it switches, every meter it reads and the phones it writes to. A device that is
gone or does not answer, a meter that has stopped reporting or shows a value that cannot be right, and a phone that
cannot get messages, are listed. The card shows "Alt klar" or the list; sensor.sparetilstand_sundhed holds the
same. When something is wrong before a day with planned saving, ONE message is sent (at most one per day).

Read only: the check never switches anything and never changes what is saved to put back."""

from __future__ import annotations

import logging
import math
import time
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import plan as P
from .const import (
    CONF_NOTIFY,
    CONF_NOTIFY_URL,
    CONF_PRINTER_PLUGS,
    CONF_PRINTER_POWER,
    CONF_PRINTER_STATUS,
)

if TYPE_CHECKING:
    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

DAILY_HOUR = 14  # the daily check: after tomorrow's prices are normally out (13-ish), so tomorrow can be warned about
BEFORE_MIN = 60  # the check before a planned period: this many minutes before it starts
STALE_H = 24.0  # a meter that has not reported anything for this long is "stopped"
MAX_POWER_W = 50000.0  # a single device above this is not a real reading
NOTIFY_TAG = "sparetilstand_sundhed"
NOTIFY_ICON = "mdi:clipboard-alert-outline"
NOTIFY_COLOR = "#f59e0b"
MAX_NAMES = 3

KIND_GONE = "findes_ikke"
KIND_OFF = "slaaet_fra"
KIND_DOWN = "svarer_ikke"
KIND_EMPTY = "ingen_vaerdi"
KIND_STALE = "staar_stille"
KIND_ODD = "maerkelig_vaerdi"
KIND_PRICE = "ingen_priser"
KIND_PHONE = "telefon"

TEXTS = {
    KIND_GONE: "findes ikke i Home Assistant",
    KIND_OFF: "er slået fra i Home Assistant",
    KIND_DOWN: "svarer ikke",
    KIND_EMPTY: "har ingen værdi",
    KIND_STALE: "har ikke meldt noget i over et døgn",
    KIND_ODD: "viser et tal, der ikke kan passe",
    KIND_PRICE: "giver ingen elpriser",
    KIND_PHONE: "kan ikke få beskeder",
}


def _num(state: Any) -> float | None:
    try:
        return float(state)
    except (TypeError, ValueError):
        return None


def judge_meter(state: Any, now: float, kind: str = "energy") -> str | None:
    """What is wrong with a meter's state (None: fine). Pure, for the tests."""
    if state is None:
        return KIND_GONE
    if state.state == STATE_UNAVAILABLE:
        return KIND_DOWN
    v = _num(state.state)
    if state.state == STATE_UNKNOWN or v is None:
        return KIND_EMPTY
    if not math.isfinite(v):  # NaN / infinite
        return KIND_ODD
    if kind == "power" and (v < -1.0 or v > MAX_POWER_W):
        return KIND_ODD
    if kind == "energy" and v < 0:
        return KIND_ODD
    seen = getattr(state, "last_reported", None) or state.last_updated
    try:
        age_h = (now - seen.timestamp()) / 3600
    except (AttributeError, TypeError):
        age_h = 0.0
    if age_h > STALE_H:
        return KIND_STALE
    return None


class Health:
    """Owned by the engine (engine.health). Keeps the last result in data["sundhed"] (small: problems + times)."""

    def __init__(self, engine: Engine) -> None:
        self.eng = engine
        self._before_done: set[str] = set()  # period starts already checked (memory only)

    # ------------------------------------------------------------------ storage
    def _d(self) -> dict[str, Any]:
        d = self.eng.data.get("sundhed")
        if not isinstance(d, dict):
            d = {"tid": None, "grund": "", "problemer": [], "tjekket": 0, "dag": "", "sendt_for": ""}
            self.eng.data["sundhed"] = d
        return d

    # ------------------------------------------------------------------ the check
    def _name(self, entity_id: str) -> str:
        st = self.eng.hass.states.get(entity_id)
        if st is not None and st.name:
            return str(st.name)
        ent = er.async_get(self.eng.hass).async_get(entity_id)
        if ent is not None and (ent.name or ent.original_name):
            return str(ent.name or ent.original_name)
        return entity_id

    def _printer_sleeping(self) -> set[str]:
        """A 3D printer is unavailable while its plug is off – that is not a fault."""
        o = self.eng.options
        plugs = list(o.get(CONF_PRINTER_PLUGS) or [])
        if not plugs:
            return set()
        hass = self.eng.hass
        if any((hass.states.get(p) is not None and hass.states.get(p).state == "on") for p in plugs):
            return set()
        out = set(o.get(CONF_PRINTER_STATUS) or [])
        pw = o.get(CONF_PRINTER_POWER)
        out |= set(pw if isinstance(pw, list) else [pw] if pw else [])
        return out

    def run_check(self, reason: str = "tjeneste") -> dict[str, Any]:
        """Look at everything now. Read only. Returns and keeps the result."""
        eng = self.eng
        hass = eng.hass
        now = time.time()
        reg = er.async_get(hass)
        problems: list[dict[str, Any]] = []
        seen: set[str] = set()
        skip = self._printer_sleeping() | eng.never_touch()

        def add(entity_id: str, kind: str, name: str | None = None) -> None:
            if entity_id in seen:
                return
            seen.add(entity_id)
            problems.append({"entity_id": entity_id, "navn": name or self._name(entity_id), "slags": kind,
                             "tekst": TEXTS[kind]})

        # Meters (the rows' energy/power meters) first: they get the meter rules (stale, odd values).
        meters: dict[str, str] = {}
        try:
            for src in eng.row_sources(fresh=True).values():
                for m in src.get("ids") or []:
                    meters[m] = src.get("kind") or "energy"
        except Exception:
            _LOGGER.debug("Sparetilstand: meter list for the health check failed", exc_info=True)
        for m, kind in meters.items():
            if m in skip:
                continue
            st = hass.states.get(m)
            why = judge_meter(st, now, kind)
            if why == KIND_GONE and reg.async_get(m) is not None:
                why = KIND_OFF
            if why:
                add(m, why)

        # Everything else it is set up to use.
        price = eng.options.get("price_entity")
        checked = 0
        for e in eng.configured_entities():
            checked += 1
            if e in seen or e in skip:
                continue
            st = hass.states.get(e)
            if st is None:
                ent = reg.async_get(e)
                add(e, KIND_OFF if ent is not None and ent.disabled_by else KIND_GONE)
            elif st.state == STATE_UNAVAILABLE:
                add(e, KIND_DOWN)
            elif st.state == STATE_UNKNOWN and (e == price or e.startswith("sensor.")):
                add(e, KIND_EMPTY)
        checked += len(meters)

        # Prices: without them the plan cannot run.
        if price and price not in seen and not eng.slots:
            add(price, KIND_PRICE)

        # Phones.
        for target in eng.options.get(CONF_NOTIFY) or []:
            svc = target.split(".", 1)[1] if target.startswith("notify.") else target
            if not hass.services.has_service("notify", svc):
                add(f"notify.{svc}", KIND_PHONE, svc.removeprefix("mobile_app_").replace("_", " "))

        d = self._d()
        d.update({"tid": dt_util.now().isoformat(timespec="seconds"), "grund": reason, "problemer": problems,
                  "tjekket": checked})
        if reason == "dagligt":
            d["dag"] = dt_util.now().date().isoformat()
        eng.save()
        eng.notify_entities()
        return self.view()

    # ------------------------------------------------------------------ when
    def _planned_days(self) -> list[str]:
        now = time.time()
        return sorted({p["dag"] for p in self.eng.plan.get("perioder") or []
                       if self.eng.runs(p) and P.ts(p["slut"]) > now})

    async def tick(self) -> None:
        """Every minute (from the engine's tick): the daily check and the check before a planned period."""
        eng = self.eng
        d = self._d()
        now = dt_util.now()
        today = now.date().isoformat()
        tomorrow = (now.date() + timedelta(days=1)).isoformat()
        if d.get("dag") != today and now.hour >= DAILY_HOUR:
            self.run_check("dagligt")
            if tomorrow in self._planned_days():
                await self._maybe_warn(tomorrow)
            return
        t = time.time()
        for p in eng.plan.get("perioder") or []:
            if not eng.runs(p):
                continue
            start = P.ts(p["start"])
            if 0 < start - t <= BEFORE_MIN * 60 and p["start"] not in self._before_done:
                self._before_done.add(p["start"])
                self.run_check("foer_perioden")
                await self._maybe_warn(p["dag"])
                return

    async def _maybe_warn(self, day: str) -> None:
        """ONE message per planned day, only when something is wrong."""
        eng = self.eng
        d = self._d()
        probs = d.get("problemer") or []
        if not probs or (d.get("sendt_for") or "") >= day or not eng.options.get(CONF_NOTIFY):
            return
        title, msg = self.message(day, probs)
        data: dict[str, Any] = {"tag": NOTIFY_TAG, "group": "sparetilstand", "notification_icon": NOTIFY_ICON,
                                "notification_icon_color": "white", "color": NOTIFY_COLOR}
        if eng.options.get(CONF_NOTIFY_URL):
            data["url"] = eng.options[CONF_NOTIFY_URL]
            data["clickAction"] = eng.options[CONF_NOTIFY_URL]
        sent = False
        for target in eng.options.get(CONF_NOTIFY) or []:
            svc = target.split(".", 1)[1] if target.startswith("notify.") else target
            if not eng.hass.services.has_service("notify", svc):
                continue
            sent |= await eng.call("notify", svc, {"title": title, "message": msg, "data": data}, check=False)
        if eng.simulating:
            eng.log(f"(prøvekørsel) sundhedsbesked for {day}: {msg}")
            if (d.get("sendt_for") or "") < day:
                d["sendt_for"] = day  # written down once; the dry run never sends
            return
        if sent:
            d["sendt_for"] = day
            eng.log(f"Sundhedsbesked for {day}: {msg}")
            eng.save()

    @staticmethod
    def message(day: str, probs: list[dict[str, Any]]) -> tuple[str, str]:
        today = dt_util.now().date().isoformat()
        when = "I dag" if day == today else "I morgen"
        lines = [f"{p['navn']} {p['tekst']}." for p in probs[:MAX_NAMES]]
        more = len(probs) - MAX_NAMES
        n = len(probs)
        head = f"{when} skal Sparetilstand spare strøm, men {n} ting virker ikke, som de skal:"
        tail = f" Og {more} mere." if more > 0 else ""
        msg = f"{head} {' '.join(lines)}{tail} Se listen på Sparetilstand-siden."
        return "Sparetilstand: noget skal ses efter", msg

    # ------------------------------------------------------------------ for the card / sensor
    def state(self) -> str | None:
        d = self._d()
        if not d.get("tid"):
            return None
        n = len(d.get("problemer") or [])
        return "Alt klar" if not n else f"{n} {'problem' if n == 1 else 'problemer'}"

    def view(self) -> dict[str, Any]:
        d = self._d()
        probs = list(d.get("problemer") or [])
        return {"ok": bool(d.get("tid")) and not probs, "tid": d.get("tid"), "grund": d.get("grund") or "",
                "problemer": probs, "antal": len(probs), "tjekket": int(d.get("tjekket") or 0),
                "besked_sendt_for": d.get("sendt_for") or ""}
