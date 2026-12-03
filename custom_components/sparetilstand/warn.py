"""0.1.0b11: "Sluk med bekræft" (cell action sluk_bekraeft) – a device that is in use is never switched off by itself.

For a row set to sluk_bekraeft on the active level:
  * off already             -> nothing to do (the part notes it as off).
  * on, not in use          -> switched off as with "Sluk" (standby: power under the standby limit; a printer plug:
                               the printer is free).
  * on and in use           -> one question on the phone ("Sluk nu" / "Sluk når den er færdig" / "Lad den køre i
                               dag") and, outside the quiet hours, a friendly message on the row's speaker. It is left
                               on while in use and switched off when it goes to standby – or at once on "Sluk nu"
                               (never a printer that is printing).
  * "Lad den køre i dag"    -> left alone until the quiet hours end the next morning (also in a later period).
  * switched on again after it was off (0.1.0b18) -> the question comes again at once, as at the start of the
                               period (once per switch-on), and it is never switched off without an answer. "Sluk
                               når den er færdig" then switches it off when it is idle after use (or 15 min idle).
                               After "Lad den køre i dag" it asks again only when it was switched off and on again.
Held devices are simply left out of their group's selection (the b10 selection logic), so a device that is held after
it was switched off is put back on, and one whose hold ends is switched off like a newly chosen device.

The state per row is kept in the Store (data["adv_run"]), the settings per row in data["advarsel"].
Speech: the text is made into a sound file once (Home Assistant Cloud TTS, else the first TTS entity) and kept in
/config/www/tale, so playing it does not need the internet. Music Assistant players get play_announcement (music
goes on after it), others media_player.play_media with announce. Without a file: tts.speak. Then the reserve speaker.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from datetime import timedelta
from typing import Any

from homeassistant.core import Event, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import (
    ACT_CONFIRM,
    CONF_DECOR_ENTITIES,
    CONF_EXHAUST_SWITCH,
    CONF_HEAT_PUMPS,
    CONF_NOTIFY,
    CONF_PRINTER_PLUGS,
    CONF_SCREEN_ENTITIES,
    HP_CLIMATE,
    HP_POWER,
    NOTIFY_ICON,
    PART_DECOR,
    PART_EXHAUST,
    PART_HEAT,
    PART_PLUGS,
    PART_SCREEN,
)

_LOGGER = logging.getLogger(__name__)

ADV_PREFIX = "SPAREADV_"
# 0.1.0b21: the buttons are "Sluk nu" / "30 min mere" (UDSAET) / "Lad den køre" (LADKOER); FAERDIG and IKKEIDAG are
# still taken from older messages (IKKEIDAG = LADKOER) and FAERDIG is the printer's button.
ADV_VERBS = ("SLUKNU", "UDSAET", "LADKOER", "FAERDIG", "IKKEIDAG")
SNOOZE_S = 1800
ADV_KEYS = ("hoejttaler", "reserve", "tekst", "lydstyrke", "notify")
QUIET_DEFAULT = {"fra": 21, "til": 7}
MANUAL_IDLE_S = 900  # 0.1.0b18: switched on again + "Sluk når den er færdig" but never used: off after 15 min idle
GROUP_OF = {"stik": PART_PLUGS, "pynt": PART_DECOR, "skaerm": PART_SCREEN, "varme": PART_HEAT}
OFF_STATES = ("off", "unavailable", "unknown", "standby", None)
TTS_DIR = ("www", "tale")
CLOUD_TTS = "tts.home_assistant_cloud"


def adv_tag(rid: str) -> str:
    """One notification tag per row: a new question replaces the old one, and an answer can take it away."""
    return "sparetilstand_adv_" + hashlib.sha1(rid.encode()).hexdigest()[:8]


def _f(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class WarnMixin:
    """Needs the Engine (hass, options, data, parts, cell_rows(), cell(), plug_candidates(), printer_free(),
    power_entity(), number(), call(), log(), save(), request_run(), simulating, dry_run, _sel)."""

    def _warn_init(self) -> None:
        self._force: set[str] = set()

    # ------------------------------------------------------------------ settings
    def adv_settings(self, row: str) -> dict[str, Any]:
        return dict((self.data.get("advarsel") or {}).get(row) or {})

    def adv_quiet(self) -> dict[str, int]:
        q = self.data.get("adv_quiet") or {}
        return {"fra": int(q.get("fra", QUIET_DEFAULT["fra"])), "til": int(q.get("til", QUIET_DEFAULT["til"]))}

    def adv_quiet_now(self) -> bool:
        h = dt_util.now().hour
        q = self.adv_quiet()
        a, b = q["fra"], q["til"]
        if a == b:
            return False
        return (h >= a or h < b) if a > b else (a <= h < b)

    async def set_advarsel(self, row: str, values: dict[str, Any]) -> None:
        """Speaker, reserve speaker, own text, volume, phone targets for one row; stille_fra/stille_til for all.
        An empty value removes the setting. Raises ValueError for a row that cannot ask first."""
        if row and row not in self.adv_rows():
            raise ValueError(f"{row} kan ikke bruge Sluk med bekræft")
        if "stille_fra" in values or "stille_til" in values:
            q = self.adv_quiet()
            for k, key in (("stille_fra", "fra"), ("stille_til", "til")):
                if values.get(k) is not None:
                    q[key] = int(values[k]) % 24
            self.data["adv_quiet"] = q
        if row:
            allc = dict(self.data.get("advarsel") or {})
            cfg = dict(allc.get(row) or {})
            for k in ADV_KEYS:
                if k not in values:
                    continue
                v = values[k]
                if v in (None, "", []):
                    cfg.pop(k, None)
                else:
                    cfg[k] = v
            if cfg:
                allc[row] = cfg
            else:
                allc.pop(row, None)
            self.data["advarsel"] = allc
            self.log(f"Bekræft-indstillinger for {row}: {cfg}")
        self.save()
        self.notify_entities()
        self.task(self.adv_prepare_audio(), "sparetilstand_adv_audio")

    # ------------------------------------------------------------------ which rows, and their device
    def adv_rows(self) -> dict[str, dict[str, Any]]:
        o = self.options
        printers = set(o.get(CONF_PRINTER_PLUGS) or [])
        out: dict[str, dict[str, Any]] = {}
        for r in self.cell_rows():
            if ACT_CONFIRM not in r["handlinger"]:
                continue
            rid, grp = r["id"], r["gruppe"]
            if grp in GROUP_OF and ":" in rid:
                e, part, kind = rid.split(":", 1)[1], GROUP_OF[grp], "sel"
            elif rid == "skaerm" and o.get(CONF_SCREEN_ENTITIES):
                e, part, kind = o[CONF_SCREEN_ENTITIES][0], PART_SCREEN, "sel"
            elif rid == "udsugning" and o.get(CONF_EXHAUST_SWITCH):
                e, part, kind = o[CONF_EXHAUST_SWITCH], PART_EXHAUST, "part"
            elif grp == "egne" and r.get("entity_id"):
                e, part, kind = r["entity_id"], rid, "part"
            else:
                continue
            out[rid] = {"part": part, "entity": e, "kind": kind, "navn": r["navn"], "printer": e in printers}
        return out

    def group_entities(self, part: str) -> list[str]:
        o = self.options
        if part == PART_PLUGS:
            return self.plug_candidates()
        if part == PART_DECOR:
            return list(o.get(CONF_DECOR_ENTITIES) or [])
        if part == PART_SCREEN:
            return list(o.get(CONF_SCREEN_ENTITIES) or [])
        if part == PART_HEAT:
            return [u[HP_CLIMATE] for u in o.get(CONF_HEAT_PUMPS) or []]
        return []

    def _adv_off(self, entity: str) -> bool:
        st = self.hass.states.get(entity)
        return st is not None and st.state == "off"

    def _adv_on(self, entity: str) -> bool:
        st = self.hass.states.get(entity)
        return st is not None and st.state not in OFF_STATES

    def adv_in_use(self, t: dict[str, Any]) -> tuple[bool, float | None]:
        """(in use, watt). Without a power reading a device that is on counts as in use (the safe side)."""
        e = t["entity"]
        if not self._adv_on(e):
            return False, None
        pent: str | None = None
        if t["printer"]:
            pst = self.hass.states.get(self.options.get("printer_power") or "")
            return (not self.printer_free()), (_f(pst.state) if pst else None)
        part = self.parts.get(t["part"])
        limit = self.number("standby_watt")
        if t["kind"] == "part" and part is not None and hasattr(part, "busy") and part.cfg.get("busy_entity"):
            b = part.cfg["busy_entity"]
            st = self.hass.states.get(b)
            return bool(part.busy()), _f(st.state) if st else None
        if t["part"] == PART_HEAT:
            unit = next((u for u in self.options.get(CONF_HEAT_PUMPS) or [] if u[HP_CLIMATE] == e), {})
            pent = unit.get(HP_POWER)
        pent = pent or self.power_entity(e)
        if not pent:
            return True, None
        st = self.hass.states.get(pent)
        w = _f(st.state) if st else None
        if w is None:
            return True, None
        return w >= limit, w

    # ------------------------------------------------------------------ the run
    def _skip_valid(self, day: str) -> bool:
        now = dt_util.now()
        today = now.date()
        return day == today.isoformat() or (
            day == (today - timedelta(days=1)).isoformat() and now.hour < self.adv_quiet()["til"]
        )

    def _adv_reset(self) -> None:
        """The mode or the row ended: forget everything but "Lad den køre i dag"."""
        run = self.data.get("adv_run") or {}
        keep = {r: {"skip": s["skip"]} for r, s in run.items() if s.get("skip") and self._skip_valid(s["skip"])}
        if keep != run:
            self.data["adv_run"] = keep

    async def adv_filter(self, level: str | None, on: bool, wanted: dict[str, bool]) -> set[str]:
        """Called in the run after the selection is made. Leaves held devices out of their group's selection (or
        does not want their part yet) and returns the devices to switch off now even if in use ("Sluk nu")."""
        force: set[str] = set()
        if not on:
            self._adv_reset()
            return force
        rows = self.adv_rows()
        run = self.data.setdefault("adv_run", {})
        active: list[str] = []
        held: dict[str, set[str]] = {}
        for rid, t in rows.items():
            if self.cell(rid, level) != ACT_CONFIRM or not wanted.get(t["part"]):
                continue
            if t["kind"] == "sel":
                sel = self._sel.get(t["part"])
                if sel is not None and t["entity"] not in sel:
                    continue
            active.append(rid)
            verdict = await self._adv_decide(rid, t)
            if verdict == "hold":
                held.setdefault(t["part"], set()).add(t["entity"])
            elif verdict == "force":
                force.add(t["entity"])
        for rid in list(run):
            if rid not in active:
                st = run[rid]
                if st.get("skip") and self._skip_valid(st["skip"]):
                    run[rid] = {"skip": st["skip"]}
                else:
                    run.pop(rid)
        for rid in active:
            t = rows[rid]
            part = t["part"]
            if t["kind"] == "sel":
                sel = self._sel.get(part)
                full = set(sel) if sel is not None else set(self.group_entities(part))
                self._sel[part] = full - held.get(part, set())
            elif part in held:
                wanted[part] = False
        return force

    async def _adv_decide(self, rid: str, t: dict[str, Any]) -> str:
        """"hold" (leave it on), "go" (switch off as usual) or "force" (switch off even if in use)."""
        run = self.data["adv_run"]
        st = dict(run.get(rid) or {})
        now = time.time()
        e = t["entity"]
        on = self._adv_on(e)
        use, watt = self.adv_in_use(t)
        out = "go"
        if st.get("skip"):
            if self._skip_valid(st["skip"]):
                # 0.1.0b18: "Lad den køre" lasts until it is switched off and on again; then it asks again.
                if self._adv_off(e):
                    if st.get("seen") and not st.get("off"):
                        run[rid] = {**st, "off": True}
                    return "hold"
                if not on:
                    return "hold"
                if not st.get("off") or self.dry_run:
                    if not st.get("seen"):
                        run[rid] = {**st, "seen": True}
                    return "hold"
                st = {"cut": now}
            else:
                st = {}
        if st.get("snooze"):
            # 0.1.0b21: "30 min mere" – left on for 30 minutes, then asked again (when still in use or switched on
            # by hand; a device that is idle by then is switched off as usual).
            if not on:
                run[rid] = {"cut": now}
                return "go"
            if now < float(st["snooze"]):
                run[rid] = st
                return "hold"
            st.pop("snooze", None)
            st.pop("asked", None)
            if use or st.get("manual"):
                st["asked"] = now
                run[rid] = st
                self.log(f"30 min er gået: spørger igen om {t['navn']}")
                await self._adv_ask(rid, t, watt)
                return "hold"
        if st.get("now"):
            if t["printer"] and use:
                out = "hold"  # a printer that prints is never switched off
            elif on:
                out = "force"
            else:
                st, out = {"cut": now, "forced": True}, "force"
        elif st.get("cut") and on and not self.dry_run:
            # 0.1.0b18: switched on (by hand) after it was off – ask again just like at the start of the period, once
            # for this switch-on, and never switch it off without an answer.
            st, out = {"manual": now, "asked": now}, "hold"
            self.log(f"Tændt igen: {t['navn']} – spørger, før den slukkes")
            await self._adv_ask(rid, t, watt)
        elif st.get("cut"):
            out = "force" if st.get("forced") else "go"
        elif st.get("manual"):
            if not on:
                st = {"cut": now}  # off again: the next switch-on asks again
            elif st.get("ok") and not use and (st.get("used") or now - float(st.get("ok_t") or now) >= MANUAL_IDLE_S):
                out = "go"  # "Sluk når den er færdig": it has been used and is idle now (or never used)
            else:
                if st.get("ok") and use:
                    st["used"] = now
                out = "hold"
        if out == "go" and not st.get("cut") and not st.get("manual"):
            if not on:
                st = {"cut": now}  # off (by us, by hand or from the start): a later switch-on asks again
            elif use:
                if not st.get("asked"):
                    st = {"asked": now}
                    await self._adv_ask(rid, t, watt)
                out = "hold"
        if st:
            run[rid] = st
        else:
            run.pop(rid, None)
        return out

    # ------------------------------------------------------------------ answers from the phone
    @callback
    def _adv_on_action(self, event: Event) -> None:
        a = str(event.data.get("action") or "")
        if not a.startswith(ADV_PREFIX):
            return
        verb, _, rid = a[len(ADV_PREFIX):].partition(":")
        pid = None
        if "@" in rid:
            rid, _, pid = rid.rpartition("@")
        # 0.1.0b13: only our own buttons for a row that can ask (another app's action is ignored).
        if verb.upper() not in ADV_VERBS or rid not in self.adv_rows():
            _LOGGER.debug("Sparetilstand: ignored notification action %s", a)
            return
        self.task(self.adv_answer(rid, verb, pid), "sparetilstand_adv_answer")

    def adv_period_id(self) -> str:
        """0.1.0b13: id of the running period (session), so "Sluk nu" from an old message does not hit a new one."""
        return str(int(float(self.data.get("session") or 0)))

    async def adv_answer(self, rid: str, verb: str, pid: str | None = None) -> None:
        run = self.data.setdefault("adv_run", {})
        st = dict(run.get(rid) or {})
        verb = verb.upper()
        if verb in ("SLUKNU", "FAERDIG", "UDSAET") and pid is not None and (not self.data.get("on") or pid != self.adv_period_id()):
            self.log(f"Svar {verb} for {rid} hørte til en tidligere periode – ignoreret")
            return
        if verb == "SLUKNU":
            st.pop("snooze", None)
            st["now"] = time.time()
        elif verb in ("IKKEIDAG", "LADKOER"):
            st = {"skip": dt_util.now().date().isoformat()}
        elif verb == "UDSAET":
            if not self.data.get("on"):
                return
            st.pop("now", None)
            st["snooze"] = time.time() + SNOOZE_S
        elif verb == "FAERDIG":
            st["ok"] = True
            st["ok_t"] = time.time()
        else:
            return
        run[rid] = st
        self.log(f"Svar på bekræft-besked: {verb} for {rid}")
        t = self.adv_rows().get(rid) or {}
        self.logbook.on_answer(str(t.get("navn") or rid), [t["entity"]] if t.get("entity") else [], verb,
                               "telefonen" if pid is not None else "kortet")  # 0.1.0b23
        self.save()
        self.request_run("advarsel")
        # 0.1.0b21: the question is answered – take it off every phone (an answer on the kiosk counts too).
        self.task(self.clear_message(adv_tag(rid), self._adv_targets(self.adv_settings(rid))), "sparetilstand_adv_clear")

    # ------------------------------------------------------------------ the question
    def adv_message(self, rid: str, t: dict[str, Any] | None = None, watt: float | None = None,
                    quiet: bool | None = None) -> dict[str, Any]:
        t = t or self.adv_rows().get(rid) or {"navn": rid, "printer": False, "entity": ""}
        cfg = self.adv_settings(rid)
        navn = t["navn"]
        quiet = self.adv_quiet_now() if quiet is None else quiet
        speaker = cfg.get("hoejttaler")
        speech = (cfg.get("tekst") or f"Strømmen er dyr lige nu. Sluk gerne {navn}, når du er færdig.").strip()
        spoken = bool(speaker) and not quiet
        w = f" og bruger {round(watt)} W" if watt is not None else ""
        if t["printer"]:
            msg = f"Strømmen er dyr lige nu, og {navn} er i gang{w}. Den slukkes først, når printet er færdigt."
            buttons = [("FAERDIG", "Sluk når den er færdig"), ("LADKOER", "Lad den køre")]
        else:
            msg = (f"Strømmen er dyr lige nu, og {navn} er i gang{w}. Skal den slukkes? Den slukkes ikke, mens den "
                   "bruges – først når den er færdig.")
            buttons = [("SLUKNU", "Sluk nu"), ("UDSAET", "30 min mere"), ("LADKOER", "Lad den køre")]
        if spoken:
            msg += " Der er sagt en venlig besked i højttaleren."
        return {
            "titel": f"{navn} er i gang",
            "besked": msg,
            "knapper": [{"action": f"{ADV_PREFIX}{v}:{rid}" + ("" if v in ("IKKEIDAG", "LADKOER") else f"@{self.adv_period_id()}"),
                         "title": title, "svar": v} for v, title in buttons],
            "hoejttaler": speaker if spoken else None,
            "reserve": cfg.get("reserve") if spoken else None,
            "tale": speech,
            "lydstyrke": cfg.get("lydstyrke"),
            "notify": self._adv_targets(cfg),
        }

    def _adv_targets(self, cfg: dict[str, Any]) -> list[str]:
        t = cfg.get("notify") or self.options.get(CONF_NOTIFY) or []
        return [t] if isinstance(t, str) else list(t)

    async def _adv_ask(self, rid: str, t: dict[str, Any], watt: float | None) -> dict[str, Any]:
        m = self.adv_message(rid, t, watt)
        tag = adv_tag(rid)
        data = {"tag": tag, "group": "sparetilstand", "notification_icon": NOTIFY_ICON,
                "notification_icon_color": "white",
                "actions": [{"action": k["action"], "title": k["title"]} for k in m["knapper"]]}
        title = m["titel"]
        for target in m["notify"]:
            svc = target.split(".", 1)[1] if target.startswith("notify.") else target
            payload = {"title": title, "message": m["besked"], "data": data}
            await self.call("notify", svc, payload, check=False)
        if m["hoejttaler"]:
            if self.simulating:
                self.log(f"(prøvekørsel) ville sige i {m['hoejttaler']}: {m['tale']}")
            else:
                self.task(
                    self.adv_speak(m["hoejttaler"], m["reserve"], m["tale"], m["lydstyrke"]), "sparetilstand_adv_speak")
        self.log(f"Spurgt om {t['navn']} må slukkes (i brug)")
        self.logbook.on_asked(str(t["navn"]), [t["entity"]] if t.get("entity") else [])  # 0.1.0b23
        return m

    # ------------------------------------------------------------------ speech
    def _tts_engine(self) -> str | None:
        if self.hass.states.get(CLOUD_TTS) is not None:
            return CLOUD_TTS
        ids = self.hass.states.async_entity_ids("tts")
        return ids[0] if ids else None

    def _audio_name(self, text: str, engine: str) -> str:
        return "sparetilstand_" + hashlib.sha1(f"{engine}|{text}".encode()).hexdigest()[:12]

    def _find_audio(self, folder: str, name: str) -> str | None:
        try:
            return next((f for f in os.listdir(folder) if f.startswith(name + ".")), None)
        except OSError:
            return None

    async def adv_audio_url(self, text: str, make: bool = True) -> str | None:
        """The local URL of the sound file for the text (made once with TTS). None when it cannot be made."""
        from homeassistant.helpers.network import NoURLAvailableError, get_url  # noqa: PLC0415

        engine = self._tts_engine()
        if not engine:
            return None
        folder = self.hass.config.path(*TTS_DIR)
        name = self._audio_name(text, engine)
        fname = await self.hass.async_add_executor_job(self._find_audio, folder, name)
        if fname is None and make:
            fname = await self._make_audio(text, engine, folder, name)
        if fname is None:
            return None
        try:
            base = get_url(self.hass, allow_external=False, allow_cloud=False, prefer_external=False)
        except NoURLAvailableError:
            return None
        return f"{base}/local/{'/'.join(TTS_DIR[1:])}/{fname}"

    async def _make_audio(self, text: str, engine: str, folder: str, name: str) -> str | None:
        from homeassistant.components import tts  # noqa: PLC0415

        try:
            msid = tts.generate_media_source_id(self.hass, text, engine=engine, cache=False)
            async with asyncio.timeout(45):
                ext, audio = await tts.async_get_media_source_audio(self.hass, msid)
        except Exception as err:  # noqa: BLE001 - no internet/TTS: speak live later (tts.speak)
            _LOGGER.warning("Sparetilstand: could not make the sound file (%s)", err)
            return None
        fname = f"{name}.{ext or 'mp3'}"

        def _write() -> None:
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, fname), "wb") as fh:
                fh.write(audio)

        await self.hass.async_add_executor_job(_write)
        self.log(f"Lydfil lavet: {fname}")
        return fname

    async def adv_prepare_audio(self) -> None:
        """Make the sound files of all rows with a speaker now (so the house needs no internet when it speaks)."""
        for rid in self.data.get("advarsel") or {}:
            m = self.adv_message(rid)
            if self.adv_settings(rid).get("hoejttaler"):
                try:
                    await self.adv_audio_url(m["tale"])
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Sparetilstand: sound file for %s failed", rid)

    async def adv_speak(self, speaker: str, reserve: str | None, text: str, volume: Any = None) -> bool:
        hass = self.hass
        try:
            url = await self.adv_audio_url(text)
        except Exception:  # noqa: BLE001
            url = None
        for ent in [x for x in (speaker, reserve) if x]:
            st = hass.states.get(ent)
            if st is None or st.state in ("unavailable", "unknown"):
                continue
            reg = er.async_get(hass).async_get(ent)
            try:
                async with asyncio.timeout(90):
                    if url and reg is not None and reg.platform == "music_assistant" and hass.services.has_service(
                        "music_assistant", "play_announcement"
                    ):
                        data: dict[str, Any] = {"entity_id": ent, "url": url}
                        if _f(volume) is not None:
                            data["announce_volume"] = int(_f(volume))
                        await hass.services.async_call("music_assistant", "play_announcement", data, blocking=True)
                    elif url:
                        await hass.services.async_call("media_player", "play_media", {
                            "entity_id": ent, "media_content_id": url, "media_content_type": "music", "announce": True,
                        }, blocking=True)
                    else:
                        engine = self._tts_engine()
                        if not engine:
                            return False
                        await hass.services.async_call("tts", "speak", {
                            "entity_id": engine, "media_player_entity_id": ent, "message": text, "cache": False,
                        }, blocking=True)
                self.log(f"Sagt i {ent}: {text}")
                return True
            except Exception as err:  # noqa: BLE001 - try the reserve speaker
                _LOGGER.warning("Sparetilstand: speaking on %s failed: %s", ent, err)
        return False

    async def adv_test(self, rid: str, only_show: bool = False) -> dict[str, Any]:
        """The card's "Prøv beskeden": what would be sent; sent for real only when only_show is False."""
        t = self.adv_rows().get(rid)
        if t is None:
            raise ValueError(f"{rid} kan ikke bruge Sluk med bekræft")
        _use, watt = self.adv_in_use(t)
        if only_show:
            m = self.adv_message(rid, t, watt, quiet=False)
            m["lydfil"] = await self.adv_audio_url(m["tale"]) if m["hoejttaler"] else None
            return m
        # Sent for real (the user pressed the button), also in dry run and in the quiet hours, but without the
        # answer buttons: a test must never switch anything.
        m = self.adv_message(rid, t, watt, quiet=False)
        for target in m["notify"]:
            svc = target.split(".", 1)[1] if target.startswith("notify.") else target
            await self.hass.services.async_call("notify", svc, {
                "title": "Prøve: " + m["titel"], "message": m["besked"],
                "data": {"tag": "sparetilstand_adv_test", "group": "sparetilstand", "notification_icon": NOTIFY_ICON,
                         "notification_icon_color": "white"},
            }, blocking=True)
        if m["hoejttaler"]:
            m["sagt"] = await self.adv_speak(m["hoejttaler"], m["reserve"], m["tale"], m["lydstyrke"])
        return m

    def adv_row_info(self, rid: str) -> dict[str, Any]:
        """For del_matrix: the row's settings and what is going on now."""
        cfg = self.adv_settings(rid)
        st = (self.data.get("adv_run") or {}).get(rid) or {}
        if st.get("skip"):
            status = "koerer_i_dag"
        elif st.get("snooze"):
            status = "udsat"
        elif st.get("now"):
            status = "slukkes_nu"
        elif st.get("manual"):
            status = "taendt_i_haanden"
        elif st.get("asked"):
            status = "spurgt"
        elif st.get("cut"):
            status = "slukket"
        else:
            status = None
        out = {**{k: cfg.get(k) for k in ADV_KEYS}, "status": status}
        if st.get("snooze"):
            out["udsat_til"] = dt_util.as_local(dt_util.utc_from_timestamp(float(st["snooze"]))).isoformat()
        return out

    def adv_questions(self) -> list[dict[str, Any]]:
        """0.1.0b21: the open questions (asked, not answered yet) – the card shows them with the same buttons, so a
        kiosk or wall tablet can answer too."""
        if not self.data.get("on"):
            return []
        out = []
        rows = self.adv_rows()
        for rid, st in (self.data.get("adv_run") or {}).items():
            if rid not in rows or not (st.get("asked") or st.get("snooze")):
                continue
            if st.get("now") or st.get("skip") or st.get("cut") or st.get("ok"):
                continue
            m = self.adv_message(rid, rows[rid], quiet=True)
            sn = st.get("snooze")
            out.append({
                "del": rid, "navn": rows[rid]["navn"], "titel": m["titel"], "besked": m["besked"],
                "spurgt": dt_util.as_local(dt_util.utc_from_timestamp(float(st.get("asked") or time.time()))).isoformat(),
                "udsat_til": dt_util.as_local(dt_util.utc_from_timestamp(float(sn))).isoformat() if sn else None,
                "knapper": [{"svar": k["svar"], "titel": k["title"]} for k in m["knapper"]],
            })
        return out
