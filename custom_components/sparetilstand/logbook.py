"""0.1.0b23: the log book – what Sparetilstand switched off/on/turned down/put back, what a person switched on by hand,
what it asked and what was answered, when Sparetilstand was switched on/off or paused. With who did it (Sparetilstand
itself, a named person or "udefra" = an automation or the device itself) and why, in plain Danish.

Kept for the last 7 days in the integration's store (data["logbog"]); the card shows the newest entries and can ask
for every entry of one device with the service `logbog`. The same thing done again within a few minutes is counted
on the last entry ("n") instead of a new line, so a light that is dimmed every few minutes does not fill the book.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from .const import (
    SOURCE_CHEAP,
    SOURCE_DOWNTIME,
    SOURCE_MANUAL,
    SOURCE_MANUAL_OFF,
    SOURCE_PAUSE,
    SOURCE_PLAN,
    SOURCE_PLAN_END,
)

if TYPE_CHECKING:
    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

KEEP_S = 7 * 86400  # seven days
MAX_ENTRIES = 1500  # a hard cap on top of the seven days (the store must stay small)
MERGE_S = 15 * 60  # the same thing again within 15 minutes: counted on the last line
VIEW_ENTRIES = 80  # newest entries on the sensor (the card asks the service for more)
ACTOR_S = 10.0  # a person's tap is linked to a change of the main switch within 10 s

WHO_SELF = "integration"
WHO_PERSON = "person"
WHO_OTHER = "udefra"

# Kinds (also the filter values in the card)
K_OFF = "slukket"
K_ON = "taendt"
K_DOWN = "skruet_ned"
K_CHANGED = "aendret"
K_BACK = "sat_tilbage"
K_OVERRIDE = "overstyret"
K_ASKED = "spurgt"
K_ANSWERED = "svaret"
K_MAIN_ON = "til"
K_MAIN_OFF = "fra"
K_PAUSE = "pause"
K_RESUME = "fortsat"

KIND_TEXT = {
    K_OFF: "Slukket", K_ON: "Tændt", K_DOWN: "Skruet ned", K_CHANGED: "Ændret", K_BACK: "Sat tilbage som før",
    K_OVERRIDE: "Tændt i hånden", K_ASKED: "Spurgt", K_ANSWERED: "Svaret", K_MAIN_ON: "Sparetilstand slået til",
    K_MAIN_OFF: "Sparetilstand slået fra", K_PAUSE: "Pause", K_RESUME: "Pausen stoppet",
}

# Domains/services that are not something done to a device (messages, speech, helpers of the light guard).
SKIP_DOMAINS = {"notify", "persistent_notification", "tts", "media_player", "adaptive_lighting", "recorder",
                "homeassistant_alerts", "logbook", "script", "automation"}
SKIP_SERVICES = {("scene", "create"), ("scene", "delete"), ("homeassistant", "update_entity"),
                 ("homeassistant", "reload_config_entry")}
OFF_SERVICES = {"turn_off"}
DOWN_SERVICES = {"set_temperature", "set_fan_mode", "set_percentage", "set_preset_mode", "set_swing_mode"}

ANSWER_TEXT = {
    "SLUKNU": "Sluk nu", "FAERDIG": "Sluk, når den er færdig", "UDSAET": "30 min mere",
    "LADKOER": "Lad den køre", "IKKEIDAG": "Lad den køre",
}
SOURCE_WHY = {
    SOURCE_PLAN: "Strømmen er dyr – planen startede",
    SOURCE_PLAN_END: "Perioden med dyr strøm er slut",
    SOURCE_MANUAL: "Slået til i hånden",
    SOURCE_MANUAL_OFF: "Slået fra i hånden",
    SOURCE_DOWNTIME: "Home Assistant var slukket for længe – alt blev sat tilbage for en sikkerheds skyld",
    SOURCE_CHEAP: "Strømmen er billig igen",
    SOURCE_PAUSE: "Pause – alt sættes tilbage",
}


def async_describe_events(hass: Any, async_describe_event: Any) -> None:
    """HA loads a file named logbook.py as the integration's platform for HA's own logbook. Sparetilstand fires no
    events of its own there, so there is nothing to describe (this keeps HA's logbook from failing on the file)."""


def _ids(data: dict[str, Any]) -> list[str]:
    ids = data.get("entity_id")
    if isinstance(ids, str):
        return [ids]
    if isinstance(ids, (list, tuple, set)):
        return [str(e) for e in ids]
    return []


def kind_of(domain: str, service: str, data: dict[str, Any], back: bool) -> str | None:
    """The log kind of a service call made by Sparetilstand, or None when it is not something done to a device."""
    if domain in SKIP_DOMAINS or (domain, service) in SKIP_SERVICES or not _ids(data):
        return None
    if back:
        return K_BACK
    if service in OFF_SERVICES or (service == "set_hvac_mode" and data.get("hvac_mode") == "off"):
        return K_OFF
    if service in DOWN_SERVICES:
        return K_DOWN
    if service == "turn_on":
        if domain == "light" and any(k in data for k in ("brightness", "brightness_pct", "brightness_step_pct")):
            return K_DOWN
        return K_ON
    return K_CHANGED


class Logbook:
    """One per engine (engine.logbook)."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._actor: tuple[str | None, float] | None = None
        self._busy = False

    # ------------------------------------------------------------------ storage
    @property
    def entries(self) -> list[dict[str, Any]]:
        lst = self.engine.data.get("logbog")
        if not isinstance(lst, list):
            lst = self.engine.data["logbog"] = []
        return lst

    def _prune(self, now: float) -> None:
        lst = self.entries
        cut = now - KEEP_S
        if lst and (float(lst[0].get("t") or 0) < cut or len(lst) > MAX_ENTRIES):
            keep = [e for e in lst if float(e.get("t") or 0) >= cut][-MAX_ENTRIES:]
            lst[:] = keep

    def add(self, kind: str, why: str = "", entities: list[str] | None = None, who: str = WHO_SELF,
            name: str | None = None, text: str | None = None, now: float | None = None) -> dict[str, Any] | None:
        """Write one line. Never raises (the log book must not break anything)."""
        try:
            return self._add(kind, why, entities or [], who, name, text, now)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Sparetilstand: log book entry failed", exc_info=True)
            return None

    def _add(self, kind: str, why: str, entities: list[str], who: str, name: str | None, text: str | None,
             now: float | None) -> dict[str, Any]:
        now = time.time() if now is None else now
        ents = list(dict.fromkeys(entities))
        lst = self.entries
        who_name = name or ("Sparetilstand" if who == WHO_SELF else "En person" if who == WHO_PERSON else
                            "En automation eller enheden selv")
        # The same thing again shortly after: count it on the last line of that kind for those devices.
        for e in reversed(lst[-20:]):
            if now - float(e.get("t") or 0) > MERGE_S:
                break
            if e.get("type") == kind and e.get("enheder") == ents and e.get("hvorfor") == why and e.get("hvem") == who_name:
                e["n"] = int(e.get("n") or 1) + 1
                e["sidst"] = round(now)
                self.engine.save()
                return e
        entry = {
            "t": round(now, 1), "type": kind, "af": who, "hvem": who_name, "hvorfor": why,
            "enheder": ents, "navne": [self.name(x) for x in ents],
            "tekst": text or self._text(kind, ents),
        }
        lst.append(entry)
        self._prune(now)
        self.engine.save()
        return entry

    def _text(self, kind: str, ents: list[str]) -> str:
        what = KIND_TEXT.get(kind, kind)
        if not ents:
            return what
        names = [self.name(x) for x in ents]
        shown = ", ".join(names[:4]) + (f" og {len(names) - 4} mere" if len(names) > 4 else "")
        return f"{what}: {shown}"

    def name(self, entity_id: str) -> str:
        st = self.engine.hass.states.get(entity_id)
        if st is not None and st.name:
            return str(st.name)
        return entity_id.split(".", 1)[-1].replace("_", " ").capitalize()

    # ------------------------------------------------------------------ who
    def person_name(self, user_id: str | None) -> str | None:
        """The person entity linked to this user (sync – no auth lookup), else None."""
        if not user_id:
            return None
        for st in self.engine.hass.states.async_all("person"):
            if st.attributes.get("user_id") == user_id:
                return str(st.name)
        return None

    def set_actor(self, context: Any) -> None:
        """A person's tap (switch/service) just before the main switch changes: name them in the line."""
        uid = getattr(context, "user_id", None) if context is not None else None
        self._actor = (uid, time.monotonic())

    def _take_actor(self) -> tuple[str | None, str | None]:
        """(who, name) of the tap just before, or (None, None): a user = that person, no user = an automation."""
        a, self._actor = self._actor, None
        if not a or time.monotonic() - a[1] > ACTOR_S:
            return None, None
        return (WHO_PERSON, self.person_name(a[0])) if a[0] else (WHO_OTHER, None)

    # ------------------------------------------------------------------ why
    def why_now(self, back: bool) -> str:
        e = self.engine
        d = e.data
        if back:
            if not d.get("on"):
                return SOURCE_WHY.get(str(d.get("source")), "Sparetilstand er slået fra")
            return "Det nuværende niveau sparer ikke på den"
        lvl = d.get("active_level") or d.get("level")
        try:
            name = e.level_names().get(lvl or "", lvl or "")
            price = e.price_now()
        except Exception:  # noqa: BLE001
            name, price = lvl or "", None
        from .plan import kr  # noqa: PLC0415

        price_txt = f", strømmen koster {kr(price)} kr" if isinstance(price, (int, float)) and price > 0 else ""
        return f"Sparer på niveau {name}{price_txt}" if name else "Sparer på strømmen"

    # ------------------------------------------------------------------ hooks
    def on_call(self, domain: str, service: str, data: dict[str, Any], back: bool) -> None:
        """engine.call() went through (not in dry run)."""
        try:
            self.check_main()
            kind = kind_of(domain, service, data, back)
            if kind is None:
                return
            self.add(kind, self.why_now(back), _ids(data))
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Sparetilstand: log book call entry failed", exc_info=True)

    def on_override(self, entity_id: str, context: Any) -> None:
        uid = getattr(context, "user_id", None)
        person = self.person_name(uid)
        who = WHO_PERSON if uid else WHO_OTHER
        self.add(K_OVERRIDE, "Tændt mens der blev sparet – den slukkes ikke igen i denne periode", [entity_id], who,
                 person)

    def on_asked(self, name: str, entities: list[str], why: str = "") -> None:
        self.add(K_ASKED, why or "Den er i brug – spørger, før den slukkes", entities, WHO_SELF,
                 text=f"Spurgt om {name} må slukkes")

    def on_answer(self, name: str, entities: list[str], verb: str, where: str = "telefonen") -> None:
        answer = ANSWER_TEXT.get(verb.upper(), verb)
        self.add(K_ANSWERED, f"Svar fra {where}", entities, WHO_PERSON, text=f"Svaret «{answer}» om {name}")

    def check_main(self) -> None:
        """Write a line when Sparetilstand was switched on/off or paused since last time (called from save())."""
        if self._busy:
            return
        self._busy = True
        try:
            self._check_main()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Sparetilstand: log book main check failed", exc_info=True)
        finally:
            self._busy = False

    def _check_main(self) -> None:
        d = self.engine.data
        on = bool(d.get("on"))
        src = str(d.get("source") or "")
        p = d.get("pause") if isinstance(d.get("pause"), dict) else None
        ptil = float(p.get("til") or 0) if p else 0.0
        last = d.get("logbog_main")
        if not isinstance(last, dict) or self.engine.simulating:  # first time / dry run: only remember it
            d["logbog_main"] = {"on": on, "src": src, "pause": ptil}
            return
        if last.get("on") == on and last.get("src") == src and float(last.get("pause") or 0) == ptil:
            return
        d["logbog_main"] = {"on": on, "src": src, "pause": ptil}
        actor, person = self._take_actor()
        if ptil and float(last.get("pause") or 0) != ptil:
            end = dt_util.as_local(dt_util.utc_from_timestamp(ptil))
            when = "resten af dagen" if p.get("dag") else f"til kl. {end.strftime('%H.%M')}"
            # A pause is always asked for (card, phone button or service).
            self.add(K_PAUSE, f"Pause {when} – alt sættes tilbage", [], actor or WHO_PERSON, person,
                     text=f"Pause {when}")
            return
        if not ptil and float(last.get("pause") or 0):
            self.add(K_RESUME, "Planen fortsætter", [], actor or WHO_SELF, person)
            if last.get("on") == on:
                return
        if last.get("on") == on:
            return
        why = SOURCE_WHY.get(src, "")
        if actor is None:
            actor = WHO_PERSON if src in (SOURCE_MANUAL, SOURCE_MANUAL_OFF) else WHO_SELF
        if on and src == SOURCE_PLAN and actor != WHO_SELF:
            why = "Slået til igen – følger planen"
        self.add(K_MAIN_ON if on else K_MAIN_OFF, why, [], actor, person)

    # ------------------------------------------------------------------ views
    def _out(self, e: dict[str, Any]) -> dict[str, Any]:
        local = dt_util.as_local(dt_util.utc_from_timestamp(float(e["t"])))
        out = {**e, "tid": local.isoformat(timespec="seconds"), "klokken": local.strftime("%H.%M"),
               "dato": local.date().isoformat(), "slags": KIND_TEXT.get(str(e.get("type")), e.get("type"))}
        if e.get("sidst"):
            out["sidst_tid"] = dt_util.as_local(dt_util.utc_from_timestamp(float(e["sidst"]))).strftime("%H.%M")
        return out

    def query(self, entity: str | None = None, kind: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        """Newest first, optionally for one device (entity id) and/or one kind."""
        self._prune(time.time())
        out = []
        for e in reversed(self.entries):
            if entity and entity not in (e.get("enheder") or []):
                continue
            if kind and e.get("type") != kind:
                continue
            out.append(self._out(e))
            if limit and len(out) >= limit:
                break
        return out

    def devices(self) -> list[dict[str, str]]:
        """Every device in the book (for the card's filter), most used first."""
        count: dict[str, int] = {}
        names: dict[str, str] = {}
        for e in self.entries:
            for i, x in enumerate(e.get("enheder") or []):
                count[x] = count.get(x, 0) + 1
                nm = (e.get("navne") or [])
                names[x] = nm[i] if i < len(nm) else x
        return [{"id": x, "navn": names[x], "antal": n}
                for x, n in sorted(count.items(), key=lambda kv: (-kv[1], names[kv[0]].lower()))]

    def state(self) -> int:
        """Number of lines in the last 24 hours."""
        cut = time.time() - 86400
        return sum(1 for e in self.entries if float(e.get("t") or 0) >= cut)

    def view(self) -> dict[str, Any]:
        return {"poster": self.query(limit=VIEW_ENTRIES), "enheder": self.devices(), "antal": len(self.entries),
                "dage": KEEP_S // 86400, "slags": KIND_TEXT}
