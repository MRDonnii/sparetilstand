"""0.1.0b21: control – pause, skip a period, lock the level for a day, the plan for tomorrow, the start message and
one robust handler for the buttons in the phone messages.

Pause ("Pause i 1/2/3/4 timer / resten af dagen"):
  * everything is put back at once (no waiting for the cheapest hour), the plan does not start while paused;
  * the pause is kept in the Store (data["pause"] + data["pause_until"]), so it survives a restart;
  * when it ends the plan goes on by itself (a period that is still running starts again); a mode that was switched
    on by hand before the pause is switched on again by hand.
Skip a period: data["skip_periods"] holds the start times (timestamps) of periods the plan must leave out.
Lock the level: data["lock_level"] = {"dag": "YYYY-MM-DD", "niveau": level id} – that day's periods use that level.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

from homeassistant.core import Event, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from . import plan as P
from .const import ACTION_PREFIX, CONF_NOTIFY, CONF_NOTIFY_URL, NOTIFY_ICON, SOURCE_MANUAL, SOURCE_PAUSE, SOURCE_PLAN

_LOGGER = logging.getLogger(__name__)

PAUSE_PREFIX = "SPAREPAUSE_"
PAUSE_HOURS = (1, 2, 3, 4)
PAUSE_DAY = "DAG"
PAUSE_END = "SLUT"
START_TAG = "sparetilstand_start"
ACTION_DEDUP_S = 5.0
AL_PREFIX = "switch.adaptive_lighting"
AL_GUARD_S = 300
AL_GUARD_MAX_S = 6 * 3600
MONTHS = ("januar", "februar", "marts", "april", "maj", "juni", "juli", "august", "september", "oktober", "november",
          "december")
ACTION_PREFIXES = (ACTION_PREFIX, PAUSE_PREFIX, "SPAREADV_", "SPARETJEK_")


def date_text(day: str) -> str:
    """"4. december" for "2026-12-04"."""
    try:
        d = datetime.fromisoformat(day).date()
    except (TypeError, ValueError):
        return str(day)
    return f"{d.day}. {MONTHS[d.month - 1]}"


def iso_local(ts: float | None) -> str | None:
    if not ts:
        return None
    return dt_util.as_local(dt_util.utc_from_timestamp(float(ts))).isoformat()


class ControlMixin:
    """Mixed into Engine (uses its data, plan, run and notification helpers)."""

    def _control_init(self) -> None:
        self._al_guard_t = 0.0  # 0 = the first run after a start checks at once
        self._spar_ctx: dict[str, float] = {}  # 0.1.0b24: contexts of the automation.sparetilstand_* runs
        self._al_first = True  # after a start the contexts are new: one try even when it looks foreign
        self._pause_timer: Any = None
        self._seen_actions: dict[str, float] = {}
        self.tomorrow: dict[str, Any] | None = None

    # ------------------------------------------------------------------ pause
    def pause_info(self) -> dict[str, Any] | None:
        """The running pause, or None (a pause whose time has passed counts as over)."""
        p = self.data.get("pause")
        if not isinstance(p, dict):
            return None
        try:
            if float(p.get("til") or 0) <= time.time():
                return None
        except (TypeError, ValueError):
            return None
        return p

    def pause_view(self) -> dict[str, Any] | None:
        p = self.pause_info()
        if p is None:
            return None
        return {"til": iso_local(p["til"]), "fra": iso_local(p.get("fra")), "resten_af_dagen": bool(p.get("dag")),
                "genoptager": "manuel" if p.get("manuel") else "plan"}

    def _pause_end_ts(self, rest_of_day: bool, hours: float | None) -> float:
        if rest_of_day:
            tomorrow = dt_util.now().date() + timedelta(days=1)
            return datetime.combine(tomorrow, datetime.min.time(), dt_util.get_default_time_zone()).timestamp()
        return time.time() + float(hours or 0) * 3600

    async def pause(self, hours: float | None = None, rest_of_day: bool = False, by: str = "kort") -> float:
        """Pause for `hours` (1-4) or the rest of the day. Returns the end (timestamp)."""
        if not rest_of_day and (hours is None or not 0 < float(hours) <= 24):
            raise ValueError("Vælg 1–4 timer eller resten af dagen")
        d = self.data
        now = time.time()
        until = self._pause_end_ts(rest_of_day, hours)
        old = self.pause_info() or {}
        manual = bool(old.get("manuel")) or (bool(d["on"]) and d.get("source") == SOURCE_MANUAL)
        async with self._lock:
            d["pause"] = {"til": until, "fra": float(old.get("fra") or now), "dag": bool(rest_of_day), "manuel": manual,
                          "sess": int(float(old.get("sess") or d.get("session") or 0))}
            d["pause_until"] = until
            if d["on"]:
                d["on"] = False
                d["source"] = SOURCE_PAUSE
                d.pop("run_period", None)
                if any(not v.get("_dry") for v in d["saved"].values()):
                    self.verify.start_report()
            when = "resten af dagen" if rest_of_day else f"til kl. {dt_util.as_local(dt_util.utc_from_timestamp(until)).strftime('%H.%M')}"
            self.log(f"Pause {when} ({by}) – alt sættes tilbage nu")
            self.save()
        # 0.1.0b24: put back at once, no waiting for the cheapest hour. Set before anything is awaited and kept until
        # a run with Sparetilstand off has put things back (a state run may take the lock first).
        self._haste = True
        await self.async_save_now()  # written at once: the pause must survive a restart right after
        self._arm_pause_timer()
        await self.async_run(reason="pause")
        return until

    async def resume(self, by: str = "kort") -> None:
        """End the pause now: the plan goes on (a mode switched on by hand before the pause is switched on again)."""
        d = self.data
        p = d.get("pause")
        if not isinstance(p, dict):
            return
        self._end_pause(p, f"Pausen er stoppet ({by}) – planen fortsætter", force=True)
        self.save()
        self.request_run("genoptag")

    def _end_pause(self, p: dict[str, Any], text: str, force: bool = False) -> None:
        d = self.data
        d["pause"] = None
        try:
            mine = float(d.get("pause_until") or 0) <= float(p.get("til") or 0) + 1
        except (TypeError, ValueError):
            mine = True
        if force or mine:
            d["pause_until"] = 0.0  # a later "off for the rest of the period" is kept
        if self._pause_timer:
            self._pause_timer()
            self._pause_timer = None
        self.log(text)
        if p.get("manuel") and not d["on"] and self.current_block() is None:
            now = time.time()
            d.update(on=True, source=SOURCE_MANUAL, session=now, light_since=now)

    def pause_tick(self) -> None:
        """Called at the start of every run: a pause whose time has come ends (also after a restart)."""
        p = self.data.get("pause")
        if isinstance(p, dict) and self.pause_info() is None:
            self._end_pause(p, "Pausen er slut – planen fortsætter af sig selv")
            self.save()

    def _arm_pause_timer(self) -> None:
        """Run right when the pause ends (the minute tick is the safety net)."""
        if self._pause_timer:
            self._pause_timer()
            self._pause_timer = None
        p = self.pause_info()
        if p is None:
            return

        async def _due(_now: Any) -> None:
            self._pause_timer = None
            await self.async_run(reason="pause slut")

        self._pause_timer = async_call_later(self.hass, max(1.0, float(p["til"]) - time.time() + 1), _due)

    def pause_text(self) -> str | None:
        p = self.pause_info()
        if p is None:
            return None
        if p.get("dag"):
            return "Pause resten af dagen · planen fortsætter i morgen"
        end = dt_util.as_local(dt_util.utc_from_timestamp(float(p["til"])))
        day = "" if end.date() == dt_util.now().date() else "i morgen "
        return f"Pause til {day}kl. {end.strftime('%H.%M')} · så fortsætter planen"

    async def start_until_cheap(self) -> None:
        """0.1.0b21: "Start nu – til strømmen er billig": on now, off by itself when the price is under the limit (and
        no plan period runs). Kept in the Store (survives a restart); switching off by hand ends it."""
        if not self.data["on"]:
            await self.set_on(True)
        self.data["until_cheap"] = True
        self.log("Startet til strømmen er billig")
        self.save()
        self.request_run("til billig")

    # ------------------------------------------------------------------ Adaptive Lighting back as before (guard)
    def al_note(self) -> None:
        """Remember the state from before of every Adaptive Lighting switch an own part changed (once per period)."""
        d = self.data
        watch = d.setdefault("al_watch", {})
        now = time.time()
        for key, saved in (d.get("saved") or {}).items():
            part = self.parts.get(key)
            ent = getattr(part, "entity", "") or ""
            if not self.is_al(ent) or saved.get("_dry"):
                continue
            want = (saved.get("prev") or {}).get("s")
            if want in ("on", "off") and ent not in watch:
                watch[ent] = {"want": want, "t": now, "n": 0}
        # 0.1.0b24: a switch someone else took over during the period (switched on from outside, or a person changed
        # it) is theirs: the guard must not fight it after the period.
        ov = d.get("overstyret") if isinstance(d.get("overstyret"), dict) else {}
        orig = (d.get("orig") or {}).get("e") if isinstance(d.get("orig"), dict) else None
        for x in watch.values():
            # 0.1.0b33: the 6 hours to give up count from the end of the period, not from when it was noted (a long
            # period made the guard give up at once)
            if d.get("on"):
                x.pop("off_t", None)
            else:
                x.setdefault("off_t", now)
        for ent in list(watch):
            if ent in ov or (isinstance(orig, dict) and isinstance(orig.get(ent), dict) and orig[ent].get("p")):
                watch.pop(ent, None)

    def is_al(self, ent: str) -> bool:
        if not ent.startswith("switch."):
            return False
        reg = er.async_get(self.hass).async_get(ent)
        if reg is not None:
            return reg.platform == "adaptive_lighting"  # 0.1.0b24: the registry decides (renamed switches too)
        return ent.startswith(AL_PREFIX)

    def own_context(self, ctx: Any) -> bool:
        """0.1.0b24: a change made by the integration itself or by one of the Sparetilstand YAML automations
        (automation.sparetilstand_*, e.g. the AL guard) – not someone else's."""
        ids = {ctx.id, ctx.parent_id or ""}
        return any(i in self._own_ctx or i in self._spar_ctx for i in ids if i)

    def profile_al_entities(self) -> set[str]:
        """The Adaptive Lighting switches of the rooms whose light profile is in use now: the profile wins, they stay
        off (0.1.0b21 – no on/off ping-pong with an AL row that says "leave/put back" on that level)."""
        # Claude AI 2026-12-08: not a room switched on at the wall - there Adaptive Lighting stays on.
        rooms = set(self.profile_rooms()) - self.held_rooms()
        if not rooms:
            return set()
        lamps = [e for r in rooms for e in (self.profiles().get(r) or {}).get("lys") or []]
        return set(self.al_switches(lamps)) if lamps else set()

    async def al_guard(self) -> None:
        """While Sparetilstand is off (every 5 min, and at once after a start): every Adaptive Lighting switch it
        changed must be as before, and lamps it put under manual control are handed back. Retried until it is so
        (the b20 check reads it back after each call), given up after 6 hours."""
        d = self.data
        now = time.time()
        if d.get("on") or now - self._al_guard_t < AL_GUARD_S:
            return
        self._al_guard_t = now
        first, self._al_first = self._al_first, False
        if d.get("al_manual") and not self.profile_rooms():
            await self.release_profiles()
        watch = d.get("al_watch") or {}
        busy = {getattr(self.parts.get(k), "entity", None) for k in d.get("saved") or {}}
        for ent, x in list(watch.items()):
            if ent in busy:
                continue  # still being put back by its part
            st = self.hass.states.get(ent)
            if st is None or st.state not in ("on", "off"):
                continue  # not reachable now – next round
            if st.state == x["want"]:
                watch.pop(ent, None)
                continue
            foreign = st.context is not None and not self.own_context(st.context)
            if foreign and (int(x.get("n") or 0) >= 1 or not first):
                # someone else (a person or the room's own automation) set it after us: theirs, not ours to undo
                watch.pop(ent, None)
                self.log(f"{ent} er ændret af andre efter perioden – lades være")
                if not st.context.user_id:
                    self.verify.warn(ent, f"blev ændret af en automation efter perioden og står «{st.state}» "
                                          f"(skulle være «{x['want']}»)")
                continue
            if now - float(x.get("off_t") or x.get("t") or now) > AL_GUARD_MAX_S:
                watch.pop(ent, None)
                self.log(f"{ent} kom ikke tilbage til «{x['want']}» – giver op")
                self.verify.warn(ent, f"kom ikke tilbage til «{x['want']}» (står «{st.state}»)")
                continue
            x["n"] = int(x.get("n") or 0) + 1
            self.log(f"Vagt: {ent} står «{st.state}», skulle være «{x['want']}» – sætter den tilbage (forsøg {x['n']})")
            await self.call("homeassistant", "turn_on" if x["want"] == "on" else "turn_off", {"entity_id": ent})
        self.save()

    async def release_unused_profiles(self) -> None:
        """A level that no longer uses a room's light profile: that room's lamps go back to Adaptive Lighting now."""
        held = set(self.data.get("al_manual") or [])
        if not held:
            return
        rooms = set(self.profile_rooms())
        if not rooms:
            await self.release_profiles()
            return
        keep = self._expand([e for r in rooms for e in (self.profiles().get(r) or {}).get("lys") or []])
        free = sorted(held - keep)
        if free:
            await self._al_manual(free, False)

    # ------------------------------------------------------------------ skip a period / lock the level
    def period_skipped(self, p: dict[str, Any]) -> bool:
        skip = self.data.get("skip_periods") or []
        if not skip:
            return False
        try:
            s = P.ts(p["start"])
        except (KeyError, TypeError, ValueError):
            return False
        return any(abs(float(x) - s) < 1 for x in skip)

    async def skip_period(self, start: str, skip: bool = True) -> None:
        try:
            s = P.ts(str(start))
        except (TypeError, ValueError) as err:
            raise ValueError("Ukendt periode") from err
        if not any(abs(P.ts(p["start"]) - s) < 1 for p in self.plan["perioder"]):
            raise ValueError("Perioden findes ikke i planen (længere)")
        if skip and s + 86400 < time.time():
            raise ValueError("Perioden er slut")
        d = self.data
        keep = [float(x) for x in d.get("skip_periods") or [] if float(x) > time.time() - 2 * 86400 and abs(float(x) - s) >= 1]
        if skip:
            keep.append(s)
        d["skip_periods"] = keep
        span = P.time_span(P._iso(s, dt_util.get_default_time_zone()), next(  # noqa: SLF001
            p["slut"] for p in self.plan["perioder"] if abs(P.ts(p["start"]) - s) < 1))
        self.log(f"Perioden {span} springes over" if skip else f"Perioden {span} kører alligevel")
        self.save()
        self.compute_plan()
        self.request_run("spring")

    def locked_level(self, day: str | None) -> str | None:
        lk = self.data.get("lock_level") or {}
        if not isinstance(lk, dict) or not day or lk.get("dag") != day:
            return None
        lv = lk.get("niveau")
        return lv if lv in self.levels() else None

    async def lock_level(self, day: str | None, level: str | None) -> None:
        day = day or (dt_util.now().date() + timedelta(days=1)).isoformat()
        if day < dt_util.now().date().isoformat():
            raise ValueError("Dagen er gået")
        if level and level not in self.levels():
            raise ValueError(f"Ukendt niveau: {level}")
        self.data["lock_level"] = {"dag": day, "niveau": level} if level else {}
        self.log(f"Niveau låst til {self.level_name(level)} den {date_text(day)}" if level
                 else f"Niveaulås fjernet for {date_text(day)}")
        self._level_now = True
        self.save()
        self.compute_plan()
        self.request_run("laas")

    def mark_plan(self) -> None:
        """After build_plan: ids, skipped flags and a locked level on the periods of that day."""
        for p in self.plan.get("perioder") or []:
            p["id"] = p["start"]
            p["sprunget_over"] = self.period_skipped(p)
            lv = self.locked_level(p.get("dag"))
            if lv:
                p["niveauer"] = [{"start": p["start"], "slut": p["slut"], "niveau": lv}]
                p["laast"] = True

    # ------------------------------------------------------------------ plan for tomorrow
    def level_devices(self, levels: list[str]) -> dict[str, list[str]]:
        prev = self.level_preview()
        return {lv: prev.get(lv, []) for lv in levels}

    @staticmethod
    def _short_names(lines: list[str], most: int = 6) -> str:
        names = [x.split(":", 1)[0].strip() for x in lines if x.strip()]
        names = [n[:1].lower() + n[1:] if i else n for i, n in enumerate(names)]
        if len(names) > most:
            return ", ".join(names[:most]) + f" og {len(names) - most} mere"
        return ", ".join(names)

    def levels_diff_text(self, levels: list[str], dev: dict[str, list[str]]) -> str:
        """"Mellem: pynt, skærm; Høj: også varmepumper" – a higher level only names what it adds."""
        names = self.level_names()
        seen: set[str] = set()
        out = []
        for lv in levels:
            lines = [x for x in dev.get(lv) or [] if x.split(":", 1)[0].strip() not in seen]
            if not lines:
                continue
            txt = self._short_names(lines)
            out.append(f"{names.get(lv, lv)}: {'også ' + txt[:1].lower() + txt[1:] if seen else txt}")
            seen |= {x.split(":", 1)[0].strip() for x in dev.get(lv) or []}
        return "; ".join(out)

    def compute_tomorrow(self) -> None:
        try:
            self.tomorrow = self._tomorrow()
        except Exception:  # noqa: BLE001 - the card part must never stop a run
            _LOGGER.exception("Sparetilstand: plan for tomorrow failed")
            self.tomorrow = None

    def _tomorrow(self) -> dict[str, Any] | None:
        day = (dt_util.now().date() + timedelta(days=1)).isoformat()
        pp = [p for p in self.plan["perioder"] if p["dag"] == day]
        names = self.level_names()
        cols = self.level_colours()
        out: list[dict[str, Any]] = []
        used: list[str] = []
        tk = tkr = 0.0
        any_f = False
        for p in pp:
            runs = self.runs(p)
            lv = [{"start": x["start"], "slut": x["slut"], "niveau": x["niveau"], "navn": names.get(x["niveau"], x["niveau"]),
                   "farve": cols.get(x["niveau"])} for x in p.get("niveauer") or []]
            for x in lv:
                if x["niveau"] not in used:
                    used.append(x["niveau"])
            f = self.expect_periods([p]) if (p.get("kor") or runs) else None
            if f and runs:
                tk += f[0]
                tkr += f[1]
                any_f = True
            out.append({"id": p["start"], "start": p["start"], "slut": p["slut"], "kor": bool(p.get("kor")), "korer": runs,
                        "sprunget_over": self.period_skipped(p), "maks": p.get("maks"), "niveauer": lv,
                        "forventet_kr": round(f[1], 2) if f else None, "forventet_kwh": round(f[0], 3) if f else None})
        used.sort(key=lambda x: self.levels().index(x) if x in self.levels() else 99)
        lk = self.locked_level(day)
        res = {
            "dag": day, "dato": date_text(day), "priser_klar": self.tomorrow_has_prices(),
            "laast_niveau": lk, "laast_navn": names.get(lk) if lk else None,
            "kan_laase": [{"id": x, "navn": names[x], "farve": cols.get(x)} for x in self.levels()],
            "perioder": out, "niveau_enheder": self.level_devices(used),
            "forventet_kr": round(tkr, 2) if any_f else None, "forventet_kwh": round(tk, 3) if any_f else None,
        }
        res["tekst"] = self.tomorrow_text(res)
        return res

    def tomorrow_text(self, t: dict[str, Any] | None = None) -> str:
        """Plain words: "Kl. 07.00–09.00 Mellem, kl. 17.00–20.00 Høj. Høj: pynt, skærm …" (only periods that run)."""
        t = t if t is not None else self.tomorrow
        if not t:
            return ""
        run = [p for p in t["perioder"] if p["korer"]]
        if not run:
            return ""
        parts = [f"kl. {P.hhmm(x['start'])}–{P.hhmm(x['slut'])} {x['navn']}" for p in run for x in p["niveauer"]]
        txt = (", ".join(parts)).capitalize() + "."
        used = [lv for lv in t["niveau_enheder"] if any(x["niveau"] == lv for p in run for x in p["niveauer"])]
        per = self.levels_diff_text(used, t["niveau_enheder"])
        if per:
            txt += " " + per + "."
        return txt

    # ------------------------------------------------------------------ the start message (with pause buttons)
    async def maybe_start_message(self) -> None:
        d = self.data
        if not d.get("on") or d.get("source") != SOURCE_PLAN or not d.get("start_msg", True):
            return
        targets = self.options.get(CONF_NOTIFY) or []
        sess = int(float(d.get("session") or 0))
        if not targets or not sess or int(d.get("start_msg_for") or 0) == sess or self.adv_quiet_now():
            return
        blk = self.current_block()
        end = f" til kl. {P.hhmm(blk['slut'])}" if blk else ""
        lvl = self.level_name(d.get("active_level") or d["level"], d["level"] == "Automatisk efter pris")
        msg = (f"Strømmen er dyr nu. Sparetilstand kører{end} på niveau {lvl}. Har I brug for strømmen, kan I holde "
               "pause – alt tændes igen med det samme, og planen fortsætter bagefter.")
        actions = [{"action": f"{PAUSE_PREFIX}1@{sess}", "title": "Pause 1 time"},
                   {"action": f"{PAUSE_PREFIX}2@{sess}", "title": "Pause 2 timer"},
                   {"action": f"{PAUSE_PREFIX}{PAUSE_DAY}@{sess}", "title": "Pause resten af dagen"}]
        d["start_msg_for"] = sess
        if self.simulating:
            self.log(f"(prøvekørsel) startbesked: {msg}")
            return
        await self._send_all("Sparetilstand er i gang", msg, actions, START_TAG,
                             self.level_colours().get(d.get("active_level") or "", None))

    async def _send_all(self, title: str, msg: str, actions: list[dict[str, str]], tag: str,
                        colour: str | None = None) -> bool:
        data: dict[str, Any] = {"tag": tag, "group": "sparetilstand", "notification_icon": NOTIFY_ICON,
                                "notification_icon_color": "white", "color": colour or "#16a34a"}
        if actions:
            data["actions"] = actions
        if self.options.get(CONF_NOTIFY_URL):
            data["url"] = self.options[CONF_NOTIFY_URL]
            data["clickAction"] = self.options[CONF_NOTIFY_URL]
        sent = False
        for target in self.options.get(CONF_NOTIFY) or []:
            svc = target.split(".", 1)[1] if target.startswith("notify.") else target
            sent |= await self.call("notify", svc, {"title": title, "message": msg, "data": data}, check=False)
        return sent

    async def clear_message(self, tag: str, targets: list[str] | None = None) -> None:
        """Take an answered question off the phones (all phones get the same tag)."""
        for target in targets if targets is not None else self.options.get(CONF_NOTIFY) or []:
            svc = target.split(".", 1)[1] if target.startswith("notify.") else target
            await self.call("notify", svc, {"message": "clear_notification", "data": {"tag": tag}}, check=False)

    async def _pause_answer(self, what: str, sess: str | None) -> None:
        d = self.data
        cur = str(int(float(d.get("session") or 0)))
        p = self.pause_info()
        if what == PAUSE_END:
            if p is not None:
                await self.resume("telefonen")
                await self._send_all("Sparetilstand kører igen", "Pausen er stoppet. Planen fortsætter.", [], START_TAG)
            return
        ok = (d.get("on") and sess == cur) or (p is not None and sess == str(int(float(p.get("sess") or 0))))
        if not ok:
            self.log(f"Pause-knap fra en ældre besked ({what}) – ignoreret")
            return
        until = await self.pause(None if what == PAUSE_DAY else float(what), what == PAUSE_DAY, by="telefonen")
        txt = self.pause_text() or ""
        end = dt_util.as_local(dt_util.utc_from_timestamp(until)).strftime("%H.%M")
        msg = ("Sparetilstand holder pause resten af dagen. Alt er tændt igen." if what == PAUSE_DAY else
               f"Sparetilstand holder pause til kl. {end}. Alt er tændt igen, og planen fortsætter bagefter.")
        await self._send_all("Sparetilstand holder pause", msg or txt,
                             [{"action": f"{PAUSE_PREFIX}{PAUSE_END}", "title": "Fortsæt nu"}], START_TAG)

    # ------------------------------------------------------------------ one handler for all phone buttons
    @callback
    def on_notify_action(self, event: Event) -> None:
        """mobile_app_notification_action (and the old iOS event ios.notification_action_fired with actionName).
        The same tap can arrive twice (two events, a retry): an action seen within a few seconds is ignored."""
        a = str(event.data.get("action") or event.data.get("actionName") or "").strip()
        if not a or not a.upper().startswith(ACTION_PREFIXES):
            return
        now = time.monotonic()
        self._seen_actions = {k: t for k, t in self._seen_actions.items() if now - t < 60}
        if now - self._seen_actions.get(a, -1e9) < ACTION_DEDUP_S:
            _LOGGER.debug("Sparetilstand: action %s seen twice – once is enough", a)
            return
        self._seen_actions[a] = now
        ev = SimpleNamespace(data={**dict(event.data), "action": a})
        if a.upper().startswith(PAUSE_PREFIX):
            rest = a[len(PAUSE_PREFIX):]
            what, _, sess = rest.partition("@")
            what = what.upper()
            if what not in {str(h) for h in PAUSE_HOURS} | {PAUSE_DAY, PAUSE_END}:
                _LOGGER.debug("Sparetilstand: ignored notification action %s", a)
                return
            self.task(self._pause_answer(what, sess or None), "sparetilstand_pause_answer")
            return
        for handler in (self._on_action, self._adv_on_action, self.verify.on_action):
            try:
                handler(ev)
            except Exception:  # noqa: BLE001 - one handler must not stop the others
                _LOGGER.exception("Sparetilstand: notification action %s failed", a)
