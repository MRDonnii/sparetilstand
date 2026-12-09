"""The Sparetilstand engine: plan from prices, plan control, active level, parts on/off with exact restore,
light dimming, savings and the notification the day before. Everything it needs to remember is kept in a
Store, so it survives a restart."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any, ClassVar

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_CALL_SERVICE, EVENT_HOMEASSISTANT_STARTED, EVENT_STATE_CHANGED, STATE_ON
from homeassistant.core import Context, CoreState, Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import estimate as E
from . import plan as P
from .away import AwayMixin
from .control import ControlMixin
from .categories import CategoriesMixin
from .suggest import SuggestMixin
from .cells import CellsMixin
from .const import (
    ACT_BLOCK,
    ACT_DIM,
    ACT_PRESET,
    ACT_LEAVE,
    ACT_LOWEST,
    ACT_CONFIRM,
    ACT_OFF,
    ACT_ON,
    ACTION_PREFIX,
    CONF_CUSTOM_PARTS,
    CONF_DIM_AREAS,
    CONF_LIGHT_AMBIENT_ROOMS,
    CONF_DIM_EXCLUDE,
    CONF_DIM_EXCLUDE_PATTERN,
    CONF_EXHAUST_CO2,
    CONF_HEAT_PUMPS,
    CONF_MANUAL_AUTOMATIONS,
    CONF_NEVER_TOUCH,
    CONF_NOTIFY,
    CONF_NOTIFY_AFTER,
    CONF_NOTIFY_URL,
    CONF_PLUG_LABEL,
    CONF_PLUGS,
    CONF_PRICE_ENTITY,
    CONF_PRINTER_IDLE_STATES,
    CONF_PRINTER_PLUGS,
    CONF_PRINTER_POWER,
    CONF_PRINTER_POWER_MAX,
    CONF_PRINTER_STATUS,
    CONF_RESOLUTION,
    CONF_RESOLUTION_ENTITY,
    CONF_TOMORROW_ENTITY,
    CONF_VENT_BOOST,
    CONF_VENT_CO2,
    CONF_VENT_HUM,
    CONF_VENT_LOWEST,
    CUSTOM_PREFIX,
    DEFAULT_MATRIX,
    DEFAULT_PLUG_LABEL,
    DEFAULT_PRINTER_IDLE,
    DOMAIN,
    FORBIDDEN_DOMAINS,
    HP_AVAILABLE,
    HP_CLIMATE,
    HP_NAME,
    LEVEL_AUTO,
    LEVEL_COUNT_DEFAULT,
    LEVEL_LET,
    LEVEL_LIMIT_KEYS,
    LEVEL_MELLEM,
    LEVEL_NAMES,
    LEVELS,
    LIGHT_DIM,
    LIGHT_NORMAL,
    LIGHT_OFF,
    LIGHT_OPTIONS,
    MATRIX_KEYS,
    MATRIX_TEXT_ROWS,
    MISSING_GRACE_S,
    NOTIFY_COLOR,
    NOTIFY_ICON,
    NUMBERS,
    PART_EXHAUST,
    PART_HEAT,
    PART_LIGHT,
    PART_ORDER,
    PART_PLUGS,
    PART_SCREEN,
    PART_VENT,
    PRICE_MISSING_ISSUE_S,
    RES_ENTITY,
    RES_HOUR,
    SIGNAL_UPDATE,
    SOURCE_AWAY,
    SOURCE_CHEAP,
    SOURCE_DOWNTIME,
    SOURCE_MANUAL,
    SOURCE_MANUAL_OFF,
    SOURCE_NIGHT,
    SOURCE_PLAN,
    SOURCE_PLAN_END,
    STATE_DEBOUNCE_S,
    STORAGE_VERSION,
    WHEN_OPTIONS,
    WHEN_OVER,
    WHEN_TOP,
    active_levels,
    auto_light_level,
    level_colours,
    level_name,
    SERVICE_TIMEOUT_S,
    PRINTER_COOL_S,
    PRINTER_ENDED,
    PRINTER_LOW_S,
    PRINTER_UNSURE,
)
from .extras import COUNT_RULES, ExtrasMixin, default_est, is_self_use
from .prepare import PrepareMixin
from .parts import OFF_PUBLISH_S, PART_CLASSES, STAGGER_S, CustomPart, Part, custom_value_text, orig_sweep
from .lightguard import LightGuard
from .machines import MachinesMixin
from .health import Health
from .setupio import SetupIO
from .tryday import TryDay
from .verify import Verifier
from .logbook import Logbook
from .report import MonthReport
from .overview import Overview
from .warn import WarnMixin

_LOGGER = logging.getLogger(__name__)

NO_DAY = "2000-01-01"


ANSWERS = ("JA", "NEJ", "SPRING", "TVING", "OK")


def default_data() -> dict[str, Any]:
    return {
        "on": False,
        "auto": False,
        "varsel": True,
        "dry_run": True,  # safe start: compute and log only, until the user switches it off
        "level": LEVEL_MELLEM,
        "light": LIGHT_DIM,
        "when": WHEN_OVER,
        "numbers": {k: v[0] for k, v in NUMBERS.items()},
        "matrix": json.loads(json.dumps(DEFAULT_MATRIX)),
        "source": SOURCE_MANUAL_OFF,
        "pause_until": 0.0,
        "skip_day": NO_DAY,
        "force_day": NO_DAY,
        "notified_for": NO_DAY,
        "active_level": None,
        "active_since": 0.0,
        # 0.1.0b10: number of levels (1-5) and the user's own level names {id: name} (missing = default name)
        "level_count": LEVEL_COUNT_DEFAULT,
        "level_names": {},
        # 0.1.0b10: own cells of the per-part level table {row id: {level id: action}} (see cells.py)
        "cells": {},
        "light_since": 0.0,
        "saved": {},
        "saved_today": 0.0,
        "saved_today_date": "",
        "saved_total": 0.0,
        # 0.1.0b3
        "est": default_est(),
        "profiles": {},
        "profiles_on": False,
        "al_manual": [],
        "report": True,
        "away_full": False,
        "machines_on": False,
        "preheat_on": False,
        "preheat": {},
        # 0.1.0b27: "Forbered før perioden" – settings per row (off for all) and what is prepared now (prepare.py)
        "forbered": {},
        "prep": {},
        # 0.1.0b11: Sluk med bekræft – settings per row, state per row, quiet hours (no speaker)
        "advarsel": {},
        "adv_run": {},
        "adv_quiet": {"fra": 21, "til": 7},
        # 0.1.0b7: the last prices seen (day-ahead prices do not change), so a price sensor that is briefly
        # unavailable (or loads late after a restart) does not end or restart a running period.
        "price_cache": [],
        "no_price_since": 0.0,
        # 0.1.0b20: read back after every call / end report (both on), heartbeat for the downtime brake
        "check_on": True,
        "end_report": True,
        "alive_t": 0.0,
        # 0.1.0b21: pause (survives a restart), skipped periods (start timestamps), level locked for a day, the
        # start message with pause buttons (on) and the period it was sent for
        "pause": None,
        "skip_periods": [],
        "lock_level": {},
        "start_msg": True,
        "start_msg_for": 0,
        # 0.1.0b21: "Start nu – til strømmen er billig" (on by hand, off by itself when the price is under the limit)
        "until_cheap": False,
        # 0.1.0b23: the log book (last 7 days), the month report (open totals, finished months) and its message (on)
        "logbog": [],
        "maaned": {},
        "month_report": True,
        # 0.1.0b36: automatic saving when nobody is home or at night (both off by default)
        "away_save": False,
        "night_save": False,
        "away_skip": 0.0,
        "night_skip": "",
    }


def normalise_matrix(raw: Any, keep: dict[str, dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """Same rule as st_niveau_dele: unknown keys/values fall back to the default. 0.1.0b10: a row missing from raw is
    taken from `keep` when given (used for the rows of levels 4/5, which the text entity does not show)."""
    g = raw if isinstance(raw, dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for lvl, std in DEFAULT_MATRIX.items():
        x = g.get(lvl) if isinstance(g.get(lvl), dict) else None
        if x is None:
            x = (keep or {}).get(lvl) if isinstance((keep or {}).get(lvl), dict) else {}
        row: dict[str, Any] = {}
        for k, v in std.items():
            val = x.get(k, v)
            if k == "l":
                row[k] = val if val in LIGHT_OPTIONS else v
            else:
                row[k] = 1 if val in (1, "1", True) else 0
        out[lvl] = row
    return out


class Engine(ControlMixin, AwayMixin, MachinesMixin, CellsMixin, CategoriesMixin, ExtrasMixin, WarnMixin, SuggestMixin,
             PrepareMixin):
    """One per config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.options: dict[str, Any] = {**entry.data, **entry.options}
        self.store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.data: dict[str, Any] = default_data()
        self.parts: dict[str, Part] = {cls.key: cls(self) for cls in PART_CLASSES}
        for cfg in self.options.get(CONF_CUSTOM_PARTS) or []:
            if isinstance(cfg, dict) and cfg.get("id") and cfg.get("entity"):
                part = CustomPart(self, cfg)
                self.parts[part.key] = part
        self.slots: list[P.Slot] = []
        self._prev_prof_rooms: set[str] | None = None
        self._boot_t: float = time.monotonic()
        self.real_end = 0.0  # 0.1.0b13: end of the last real price (later slots are forecast guesses)
        self._restore_now = False  # True when removing the integration: put everything back at once
        self.plan: dict[str, list[dict[str, Any]]] = {"perioder": [], "dyre": []}
        self.dry_log: deque[str] = deque(maxlen=60)
        self._lock = asyncio.Lock()
        self._dirty = False
        self._level_now = False
        self._sel: dict[str, Any] = {}
        self._manual_ctx: dict[str, float] = {}
        self._ambient_ctx: dict[str, float] = {}  # 0.1.0b24: contexts of ambient light automation runs
        self._own_ctx: dict[str, float] = {}  # 0.1.0b15: contexts of the integration's own service calls
        self._ov_watch: set[str] = set()
        self._unsubs: list[Any] = []
        self._dim_timer: Any = None
        self._started = False
        self._last_minute = 0.0
        self._stopping = False
        self._real_task: asyncio.Task | None = None
        self._later: Any = None
        self._prices_live = False
        self._no_start_logged = False
        self._start_t = time.time()
        self._debouncer: Debouncer | None = None
        self.light_guard = LightGuard(self)
        self.verify = Verifier(self)  # 0.1.0b20: read back after every call, end report
        self.logbook = Logbook(self)  # 0.1.0b23: who did what and why, last 7 days
        self.month = MonthReport(self)  # 0.1.0b23: saved per month + the message on the 1st
        self.overview = Overview(self)  # 0.1.0b25: off right now, saving over time, expected per hour
        self.health = Health(self)  # 0.1.0b26: daily check + before every planned period (health.py)
        self.tryday = TryDay(self)  # 0.1.0b26: "Prøv i morgen" (tryday.py, read only)
        self.setup_io = SetupIO(self)  # 0.1.0b26: "Kopiér opsætning" (setupio.py)
        self._assume_home = False  # 0.1.0b26: only True inside one TryDay.simulate call
        self._back_task: asyncio.Task | None = None  # 0.1.0b20: the run task while a part is put back
        self._published_on: bool | None = None  # 0.1.0b33: the on/off the entities last showed (None = not yet)
        self._haste = False  # 0.1.0b20: put back at once (no waiting for the cheapest hour) – after a long downtime
        self.down_s = 0.0  # 0.1.0b20: how long HA was down before this start (from the last heartbeat)
        self._extras_init()
        self._warn_init()
        self._control_init()
        self._printer_low_since: float | None = None

    # ------------------------------------------------------------------ persistence
    async def async_load(self) -> None:
        stored = await self.store.async_load()
        await self.overview.history.async_load()  # 0.1.0b25
        self.fresh_install = stored is None  # 0.1.0b11: only a new install makes its own page by itself
        if isinstance(stored, dict):
            base = default_data()
            base.update(stored)
            base["numbers"] = {**default_data()["numbers"], **(stored.get("numbers") or {})}
            base["matrix"] = normalise_matrix(stored.get("matrix"))
            base["est"] = {**default_est(), **(stored.get("est") or {})}
            self.data = base
            alive = float(stored.get("alive_t") or 0)
            self.down_s = max(0.0, time.time() - alive) if alive else 0.0
        self._fix_levels()
        self.compute_plan()

    def save(self) -> None:
        if self._stopping:
            return  # 0.1.0b13: after unload the new engine owns the store (no stale writes after a reload)
        self.logbook.check_main()  # 0.1.0b23: a line when Sparetilstand was switched on/off or paused
        self.store.async_delay_save(lambda: self.data, 1)

    def task(self, coro: Any, name: str = "sparetilstand") -> None:
        """0.1.0b13: background work tied to the config entry (cancelled on unload); nothing new once stopping."""
        if self._stopping:
            coro.close()
            return
        self.entry.async_create_background_task(self.hass, coro, name)

    def cancel_timers(self) -> None:
        if self._later:
            self._later()
            self._later = None
        if self._dim_timer:
            self._dim_timer()
            self._dim_timer = None

    async def async_save_now(self) -> None:
        await self.store.async_save(self.data)

    # ------------------------------------------------------------------ start/stop
    async def async_start(self) -> None:
        hass = self.hass

        async def _go(_now: Any = None) -> None:
            if self._stopping:
                return
            self._started = True
            await self.async_run(reason="start", periodic=True)
            await self.async_refresh_baselines(force=True)
            if not self._stopping and int(self.data.get("count_rules") or 0) < COUNT_RULES:
                try:  # 0.1.0b29: today was counted with older rules – work it out again once
                    await self.recalc_today()
                except Exception:  # noqa: BLE001 - the counting goes on as it is
                    _LOGGER.exception("Sparetilstand: working today's saving out again failed")
            if self._stopping:
                return  # 0.1.0b24: unloaded meanwhile – register nothing new (it would never be cancelled)
            await self.async_refresh_machines()
            if self._stopping:
                return
            self.task(self.adv_prepare_audio(), "sparetilstand_adv_audio")
            # 0.1.0b15: the page is made or brought up to date at every start (where the options say).
            self.task(self._sync_page(), "sparetilstand_page")
            # 0.1.0b24: the weekly suggestions (new devices, level limits): ten minutes after the start, then 6-hourly.
            self._unsubs.append(async_call_later(hass, 600, self.async_suggest_weekly))
            self._unsubs.append(async_track_time_interval(hass, self.async_suggest_weekly, timedelta(hours=6)))

        if hass.state is CoreState.running:
            self.task(self.emergency_brake(), "sparetilstand_brake")
            self._unsubs.append(async_call_later(hass, 30, _go))
        else:
            @callback
            def _on_started(_ev: Event) -> None:
                # The one-time listener is gone once it has fired; do not try to remove it again on unload.
                if unsub_started in self._unsubs:
                    self._unsubs.remove(unsub_started)
                # The price integration may have loaded after us: show the plan now, not only after the first run.
                self.refresh_plan()
                self.task(self.emergency_brake(), "sparetilstand_brake")  # 0.1.0b20: at once, not after a minute
                if not self._stopping:
                    self._unsubs.append(async_call_later(hass, 60, _go))

            unsub_started = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _on_started)
            self._unsubs.append(unsub_started)

        async def _tick(_now: Any) -> None:
            self.data["alive_t"] = time.time()  # 0.1.0b20: heartbeat (saved with the next run) for the downtime brake
            if self._started:
                await self.async_run(reason="tick", periodic=True)
                try:
                    self.count_savings()
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Sparetilstand: savings count failed")
                self.month.tick()  # 0.1.0b23: closes a finished month, sends the report on the 1st
                self.overview.history.tick()  # 0.1.0b25: the saving per day
                try:
                    await self.health.tick()  # 0.1.0b26: read only; never stops the tick
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Sparetilstand: health check failed")
                # Once an hour, and soon after a meter shows up (after a restart some load late).
                key = json.dumps({r: v["ids"] for r, v in self.row_sources().items()}, sort_keys=True)
                age = time.time() - self._base_t
                if age >= 3600 or (key != self._base_key and age >= 120):
                    self.task(self.async_refresh_baselines(), "sparetilstand_baselines")
                if self.options.get("machines") and time.time() - self._mach_t >= 6 * 3600:
                    self.task(self.async_refresh_machines(), "sparetilstand_machines")

        async def _state_run() -> None:
            await self.async_run(reason="state")

        self._debouncer = Debouncer(hass, _LOGGER, cooldown=STATE_DEBOUNCE_S, immediate=True, function=_state_run)
        self._unsubs.append(async_track_time_interval(hass, _tick, timedelta(minutes=1)))
        self._unsubs.append(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._on_registry))
        # 0.1.0b21: one handler for every button in our messages (plan answers, Sluk med bekræft, pause, Prøv igen),
        # also the old iOS event, and a tap that arrives twice is only acted on once.
        self._unsubs.append(hass.bus.async_listen("mobile_app_notification_action", self.on_notify_action))
        self._unsubs.append(hass.bus.async_listen("ios.notification_action_fired", self.on_notify_action))
        self._arm_pause_timer()
        self._unsubs.append(hass.bus.async_listen(EVENT_CALL_SERVICE, self._on_service_call))
        self._unsubs.append(hass.bus.async_listen(EVENT_CALL_SERVICE, self.light_guard.on_service))
        self._unsubs.append(hass.bus.async_listen(EVENT_STATE_CHANGED, self.light_guard.on_state))
        self._unsubs.append(hass.bus.async_listen(EVENT_STATE_CHANGED, self.verify.on_state))
        self._unsubs.append(hass.bus.async_listen("automation_triggered", self._on_automation))
        self._unsubs.append(hass.bus.async_listen(EVENT_STATE_CHANGED, self._on_override,
                                                  event_filter=self._override_filter))
        self._unsubs.append(hass.bus.async_listen(EVENT_STATE_CHANGED, self._on_al_switch_changed))
        watch = [e for e in self.watch_entities() if e]
        if watch:
            self._unsubs.append(async_track_state_change_event(hass, watch, self._on_watched))

    async def _sync_page(self) -> None:
        from .page import PageError, async_sync_page  # noqa: PLC0415

        try:
            await async_sync_page(self.hass, self)
        except PageError as err:  # a page that is not ours is where ours should be: leave it
            self.log(f"Siden blev ikke lavet: {err}")
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Sparetilstand: making the page failed")

    _first_page = _sync_page

    async def async_stop(self) -> None:
        self._stopping = True
        self.light_guard.cancel_all()
        self.verify.cancel()
        self.data["alive_t"] = time.time()
        if self._debouncer:
            self._debouncer.async_cancel()
        self.cancel_timers()
        if self._pause_timer:
            self._pause_timer()
            self._pause_timer = None
        for u in self._unsubs:
            try:
                u()
            except Exception:  # noqa: BLE001
                pass
        self._unsubs.clear()
        self.cancel_timers()
        # Let a run that is busy finish first, so what it changed is saved (and can be put back after the restart).
        try:
            async with asyncio.timeout(30):
                await self._lock.acquire()
            self._lock.release()
        except TimeoutError:
            _LOGGER.warning("Sparetilstand: a run was still busy when stopping")
        await self.async_save_now()

    def watch_entities(self) -> list[str]:
        """Entities whose changes should be acted on soon (safety and prices); the rest is read every minute."""
        o = self.options
        out = [o.get(CONF_PRICE_ENTITY), o.get(CONF_TOMORROW_ENTITY), o.get(CONF_RESOLUTION_ENTITY),
               self.away_entity(),
               o.get(CONF_EXHAUST_CO2), *o.get(CONF_PRINTER_STATUS, []), *o.get(CONF_VENT_CO2, []),
               *o.get(CONF_VENT_HUM, []), *o.get(CONF_VENT_BOOST, [])]
        out += [u.get(HP_AVAILABLE) or u.get(HP_CLIMATE) for u in o.get(CONF_HEAT_PUMPS, [])]
        for part in self.parts.values():
            if isinstance(part, CustomPart):
                out += part.entities()
        return list(dict.fromkeys(e for e in out if e))

    def price_entities(self) -> list[str]:
        o = self.options
        return [e for e in (o.get(CONF_PRICE_ENTITY), o.get(CONF_TOMORROW_ENTITY), o.get(CONF_RESOLUTION_ENTITY)) if e]

    @callback
    def refresh_plan(self) -> None:
        """Recompute the plan from the prices (no part is switched): after a restart and before the first run."""
        if self._stopping:
            return
        self.compute_plan()
        self.notify_entities()

    @callback
    def _on_watched(self, event: Event) -> None:
        if self._stopping:
            return
        if not self._started:
            # Before the first run (just after a restart) the prices often arrive late: keep the plan up to date.
            if event.data.get("entity_id") in self.price_entities():
                self.refresh_plan()
            return
        # Sensors such as CO2 or power can change every few seconds: at most one run per STATE_DEBOUNCE_S.
        if self._debouncer is None:
            return
        self.task(self._debouncer.async_call(), "sparetilstand_state")

    @callback
    def _on_al_switch_changed(self, event: Event) -> None:
        if self._stopping or self.dry_run:
            return
        eid = event.data.get("entity_id")
        ns = event.data.get("new_state")
        os_ = event.data.get("old_state")
        if not eid or ns is None or ns.state != STATE_ON:
            return
        if eid.startswith("light.") and os_ is not None and os_.state in ("unavailable", "unknown"):
            # Claude AI 2026-12-08: a lamp coming back online only concerns its own room.
            rooms = set(self.profile_rooms()) & {self.lights_in_areas(set(self.profile_rooms())).get(eid)}
            if rooms:
                self.task(self.sync_profile_rooms(set(), rooms, startup=True), "sparetilstand_boot_light_sync")
            return
        area = self.al_switch_map().get(eid)
        if not area or area not in self.profile_rooms() or area in self.held_rooms():
            return

        async def _turn_off_al() -> None:
            if not ns.context.parent_id:
                await asyncio.sleep(5)
            if area in self.profile_rooms() and area not in self.held_rooms() and not self.dry_run:
                cur = self.hass.states.get(eid)
                if cur is not None and cur.state == STATE_ON:
                    await self.call("switch", "turn_off", {"entity_id": eid}, check=False)

        self.task(_turn_off_al(), f"sparetilstand_al_off_{area}")

    @callback
    def request_run(self, reason: str = "change") -> None:
        if self._stopping:
            return
        if not self._started:
            self.compute_plan()
            self.notify_entities()
            return
        self.task(self.async_run(reason=reason), "sparetilstand_run")

    @callback
    def run_later(self, seconds: float) -> None:
        """One extra run after this many seconds (e.g. to finish putting back a heat pump)."""
        if self._later or self._stopping:
            return

        @callback
        def _go(_now: Any) -> None:
            self._later = None
            self.request_run("later")

        self._later = async_call_later(self.hass, seconds, _go)

    # ------------------------------------------------------------------ helpers
    @property
    def dry_run(self) -> bool:
        return bool(self.data.get("dry_run"))

    @property
    def simulating(self) -> bool:
        """True when calls are only written down (dry run). A change that was made for real is put back for real,
        also in dry run: only the task doing that is let through (other tasks, timers and automations that this
        task's changes set off are never), so it cannot leak."""
        return self.dry_run and (self._real_task is None or asyncio.current_task() is not self._real_task)

    def number(self, key: str) -> float:
        try:
            return float(self.data["numbers"].get(key, NUMBERS[key][0]))
        except (TypeError, ValueError):
            return float(NUMBERS[key][0])

    def log(self, text: str) -> None:
        stamp = dt_util.now().strftime("%d/%m %H.%M.%S")
        self.dry_log.appendleft(f"{stamp} {text}")

    # Services that only switch something (back) on: allowed on "never touch" entities, so a device added to that list
    # while it was off is still put back.
    ON_SERVICES: ClassVar[set[tuple[str, str]]] = {
        ("homeassistant", "turn_on"), ("switch", "turn_on"), ("light", "turn_on"), ("fan", "turn_on"),
        ("input_boolean", "turn_on"),
    }

    def never_touch(self) -> set[str]:
        """0.1.0b12: entities the user listed under "Rør aldrig disse"; call() refuses to switch them off/change them."""
        return set(self.options.get(CONF_NEVER_TOUCH) or [])

    def _guard_never(self, domain: str, service: str, data: dict[str, Any], ids: list[str], never: set[str]) -> list[str]:
        """0.1.0b18: "Rør aldrig disse" also inside groups, and a protected entity is only switched back on (a plain
        turn_on, no brightness/colour) when Sparetilstand itself has it in what it must put back."""
        plain_on = (domain, service) in self.ON_SERVICES and set(data) <= {"entity_id"}
        saved_txt = json.dumps(self.data.get("saved") or {}, default=str) if plain_on else ""
        out: list[str] = []
        refused: list[str] = []
        for e in ids:
            members = self._expand([e]) - {e}
            if e in never:
                if plain_on and f'"{e}"' in saved_txt:
                    out.append(e)  # putting back what we switched off before it was protected
                else:
                    refused.append(e)
            elif members & never:
                # A group with a protected member: only its other (leaf) members.
                leaves = [m for m in sorted(members) if m not in never and not (self._expand([m]) - {m})]
                refused += sorted(members & never)
                out += [m for m in leaves if m not in out]
            elif e not in out:
                out.append(e)
        if refused:
            _LOGGER.warning("Sparetilstand refused %s.%s on %s (on the never-touch list)", domain, service, refused)
            self.log(f"Rører ikke {', '.join(dict.fromkeys(refused))} (står under Rør aldrig disse)")
        return out

    async def call(self, domain: str, service: str, data: dict[str, Any], check: bool = True,
                   back: bool | None = None) -> bool:
        """Call a service on devices. True when it was done (or only written down in dry run), False when refused or
        it failed – a part only forgets what it must put back once the call went through.
        0.1.0b20: afterwards the devices are read back and the call is repeated if they did not follow (verify.py);
        `check=False` for calls that have their own guard (lights, notifications), `back` marks a put-back."""
        ids = data.get("entity_id")
        ids_l = ids if isinstance(ids, list) else [ids] if ids else []
        if any(str(e).split(".")[0] in FORBIDDEN_DOMAINS for e in ids_l):
            _LOGGER.error("Sparetilstand refused to touch %s (forbidden domain)", ids_l)
            return False
        never = self.never_touch()
        if never and ids_l:
            ids_l = self._guard_never(domain, service, data, [str(e) for e in ids_l], never)
            if not ids_l:
                return False
            data = {**data, "entity_id": ids_l if isinstance(ids, list) or len(ids_l) > 1 else ids_l[0]}
        if not ids_l and "entity_id" in data:
            return True
        text = f"{domain}.{service} {json.dumps(data, ensure_ascii=False, default=str)}"
        if self.simulating:
            self.log(f"(prøvekørsel) ville kalde {text}")
            _LOGGER.info("Sparetilstand dry run: would call %s", text)
            return True
        self.log(text)
        # 0.1.0b15: our own context, so a change we made is never taken for a person switching it on.
        own = Context()
        now = time.time()
        if len(self._own_ctx) > 300:
            self._own_ctx = {k: t for k, t in self._own_ctx.items() if now - t < 3600}
        self._own_ctx[own.id] = now
        try:
            async with asyncio.timeout(SERVICE_TIMEOUT_S):
                await self.hass.services.async_call(domain, service, data, blocking=True, context=own)
        except Exception as err:  # noqa: BLE001 - one failing device must not stop the rest
            _LOGGER.warning("Sparetilstand: %s.%s failed: %s", domain, service, err)
            return False
        self.logbook.on_call(domain, service, data, back if back is not None else (
            self._back_task is not None and asyncio.current_task() is self._back_task))  # 0.1.0b23
        if check:
            try:
                is_back = back if back is not None else (
                    self._back_task is not None and asyncio.current_task() is self._back_task)
                self.verify.started(domain, service, data, is_back)
            except Exception:  # noqa: BLE001 - the check is a safety net; never fail the call for it
                _LOGGER.debug("Sparetilstand: starting the check failed", exc_info=True)
        return True

    async def sleep(self, seconds: float) -> None:
        if not self.dry_run:
            await asyncio.sleep(seconds)

    def power_entity(self, entity_id: str) -> str | None:
        """sensor.<object_id>_power, else a power sensor on the same device (never the device's own use)."""
        guess = f"sensor.{entity_id.split('.', 1)[1]}_power"
        reg = er.async_get(self.hass)
        if self.hass.states.get(guess) is not None and not is_self_use(guess, reg.async_get(guess)):
            return guess
        ent = reg.async_get(entity_id)
        if ent and ent.device_id:
            for e in er.async_entries_for_device(reg, ent.device_id):
                if e.domain != "sensor" or is_self_use(e.entity_id, e):
                    continue
                st = self.hass.states.get(e.entity_id)
                if st and st.attributes.get("device_class") == "power":
                    return e.entity_id
        return None

    def power_of(self, entity_id: str) -> float:
        p = self.power_entity(entity_id)
        if not p:
            return 0.0
        try:
            return float(self.hass.states.get(p).state)
        except (TypeError, ValueError, AttributeError):
            return 0.0

    def plug_candidates(self) -> list[str]:
        o = self.options
        out = list(o.get(CONF_PLUGS, [])) + list(o.get(CONF_PRINTER_PLUGS, []))
        label = o.get(CONF_PLUG_LABEL, DEFAULT_PLUG_LABEL)
        if label:
            reg = er.async_get(self.hass)
            for e in er.async_entries_for_label(reg, label) if hasattr(er, "async_entries_for_label") else []:
                out.append(e.entity_id)
        never = self.never_touch()
        return sorted(
            dict.fromkeys(e for e in out if e.split(".")[0] in ("switch", "light") and e.split(".")[0] not in FORBIDDEN_DOMAINS
                          and e not in never)
        )

    def printer_free(self) -> bool:
        """True only when the printer is surely not printing (0.1.0b12, stricter):
        - every status sensor is in an idle state; while a printer plug is on, unknown/unavailable/offline count as
          busy (the printer integration may simply be down);
        - a print that ended (finish/failed) less than PRINTER_COOL_S ago is still busy (nozzle cooling);
        - the printer's power has been under the limit for PRINTER_LOW_S in a row; no reading = busy."""
        o = self.options
        now = time.time()
        idle = [s.strip() for s in (o.get(CONF_PRINTER_IDLE_STATES) or DEFAULT_PRINTER_IDLE)]
        plug_on = any(self.hass.states.get(e) is not None and self.hass.states.get(e).state == "on"
                      for e in o.get(CONF_PRINTER_PLUGS, []))
        plugs = o.get(CONF_PRINTER_PLUGS, [])
        if plugs and all(self.hass.states.get(e) is not None and self.hass.states.get(e).state == "off" for e in plugs):
            # 0.1.0b14: every printer plug is off (e.g. switched off by Sparetilstand): no power, no print – the
            # printer integration is naturally unavailable then. Only a power reading over the limit says otherwise.
            pst = self.hass.states.get(o[CONF_PRINTER_POWER]) if o.get(CONF_PRINTER_POWER) else None
            try:
                high = pst is not None and float(pst.state) >= float(o.get(CONF_PRINTER_POWER_MAX, 30))
            except (TypeError, ValueError):
                high = False
            if not high:
                self._printer_low_since = None
                return True
        for e in o.get(CONF_PRINTER_STATUS, []):
            st = self.hass.states.get(e)
            state = st.state if st else "unavailable"
            if state not in idle:
                return False
            if plug_on and state in PRINTER_UNSURE:
                return False
            if st is not None and state in PRINTER_ENDED and now - st.last_changed.timestamp() < PRINTER_COOL_S:
                return False
        if o.get(CONF_PRINTER_POWER):
            st = self.hass.states.get(o[CONF_PRINTER_POWER])
            try:
                low = float(st.state) < float(o.get(CONF_PRINTER_POWER_MAX, 30))
            except (TypeError, ValueError, AttributeError):
                low = False  # no reading of the printer's power -> it may be printing
            if not low:
                self._printer_low_since = None
                return False
            if self._printer_low_since is None:
                # Low already for a while (e.g. just after a restart): count from the reading's own time.
                self._printer_low_since = st.last_changed.timestamp() if st is not None else now
            if now - self._printer_low_since < PRINTER_LOW_S:
                return False
        return True

    def _value(self, ent_key: str, val_key: str, default: float) -> float:
        ent = self.options.get(ent_key)
        if ent:
            st = self.hass.states.get(ent)
            try:
                return float(st.state)
            except (TypeError, ValueError, AttributeError):
                pass
        try:
            return float(self.options.get(val_key, default))
        except (TypeError, ValueError):
            return default

    # ------------------------------------------------------------------ prices and plan
    def _cache_from(self, now: float) -> float:
        """0.1.0b13: remembered prices are kept from midnight yesterday (local), so a running period is worked out
        from the whole day when the price sensor is briefly gone (plan.days() needs every slot of the day)."""
        local = dt_util.as_local(dt_util.utc_from_timestamp(now))
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        return (midnight - timedelta(days=1)).timestamp()

    def _cached_slots(self) -> list[P.Slot]:
        out = []
        for x in self.data.get("price_cache") or []:
            try:
                out.append(P.Slot(float(x[0]), float(x[1]), float(x[2])))
            except (TypeError, ValueError, IndexError):
                continue
        return out

    def read_slots(self) -> list[P.Slot]:
        o = self.options
        lists: list[list[P.Slot]] = []
        guesses: list[list[P.Slot]] = []  # 0.1.0b13: "forecast" prices are guesses: only after the last real price
        for ent, tomorrow in ((o.get(CONF_PRICE_ENTITY), False), (o.get(CONF_TOMORROW_ENTITY), True)):
            st = self.hass.states.get(ent) if ent else None
            if st is None:
                continue
            if tomorrow and st.domain == "binary_sensor" and st.state != STATE_ON:
                continue
            attrs = st.attributes
            for key in ("prices", "raw_today", "today_prices", "forecast"):
                if key in attrs and not (tomorrow and key == "raw_today" and ent == o.get(CONF_PRICE_ENTITY)):
                    (guesses if key == "forecast" else lists).append(P.parse_price_list(attrs.get(key)))
            if attrs.get("tomorrow_valid", True) is not False:
                for key in ("raw_tomorrow", "tomorrow_prices"):
                    if key in attrs:
                        lists.append(P.parse_price_list(attrs.get(key)))
        real = P.merge_slots(*lists)
        now = time.time()
        since = self._cache_from(now)
        cache = self._cached_slots()
        if real:
            self._prices_live = True
            # A sensor that only lists the hours from now on: the earlier hours of the day come from the cache.
            first = real[0].s
            last = real[-1].e
            # 0.1.0b24: and real prices already received for after the live list (a tomorrow sensor that drops out
            # for a while) are kept too, so a running period is not cut at midnight.
            loc = dt_util.as_local(dt_util.utc_from_timestamp(last))
            day_end = loc.hour == 0 and loc.minute == 0  # the live list ends at midnight: tomorrow's list is missing
            real = P.merge_slots(real, [x for x in cache if (x.e <= first and x.e > since) or (day_end and x.s >= last)])
            keep = [[x.s, x.e, x.p] for x in real if x.e > since][-800:]
            if keep != self.data.get("price_cache"):
                self.data["price_cache"] = keep
            self.data["no_price_since"] = 0.0
        else:
            self._prices_live = False
            if not self.data.get("no_price_since"):
                self.data["no_price_since"] = now
            real = [x for x in cache if x.e > since]
        self.real_end = max((x.e for x in real), default=0.0)
        guess = [x for x in P.merge_slots(*guesses) if x.s >= self.real_end] if real else []
        slots = P.merge_slots(real, guess) if guess else real
        res = o.get(CONF_RESOLUTION)
        hour = res == RES_HOUR
        if res == RES_ENTITY and o.get(CONF_RESOLUTION_ENTITY):
            st = self.hass.states.get(o[CONF_RESOLUTION_ENTITY])
            hour = bool(st and st.state in ("hour", "time", "60"))
        return P.to_hours(slots) if hour else slots

    def real_price_now(self) -> bool:
        """0.1.0b13: the price for now is a real price (not a forecast guess)."""
        return time.time() < float(getattr(self, "real_end", 0.0) or 0.0)

    def settings(self) -> P.PlanSettings:
        n = self.number
        return P.PlanSettings(
            limit=n("pris_graense"), min_hours=n("mindste_timer"), always=n("altid_over"), gap_min=n("hul_minutter"),
            when=self.data["when"], level=self.selected_level(), auto_mellem=n("auto_mellem"), auto_fuld=n("auto_fuld"),
            hold_min=n("auto_hold_min"), limits=tuple(self.auto_limits()), spread=n("prisspring"),
        )

    def compute_plan(self) -> None:
        self.slots = self.read_slots()
        try:
            plan = P.build_plan(self.slots, self.settings(), dt_util.get_default_time_zone())
            # 0.1.0b13: yesterday's prices are only there so a period over midnight is worked out whole; periods that
            # ended before today are left out (as before).
            today = dt_util.start_of_local_day().timestamp()
            self.plan = {k: [p for p in v if P.ts(p["slut"]) > today] for k, v in plan.items()}
            self.mark_plan()  # 0.1.0b21: ids, skipped periods, a locked level
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Sparetilstand: could not compute the plan")
            self.plan = {"perioder": [], "dyre": []}

    def prices_live(self) -> bool:
        return self._prices_live

    def price_now(self) -> float:
        p = P.price_at(self.slots, time.time())
        if p is None:
            st = self.hass.states.get(self.options.get(CONF_PRICE_ENTITY, ""))
            try:
                p = float(st.state)
            except (TypeError, ValueError, AttributeError):
                p = 0.0
        return round(p, 3)

    def runs(self, p: dict[str, Any]) -> bool:
        if self.period_skipped(p):
            return False  # 0.1.0b21: the user skipped this period
        return P.runs(p, bool(self.data["auto"]), self.data["skip_day"], self.data["force_day"])

    def blocks(self) -> list[dict[str, str]]:
        return [{"start": p["start"], "end": p["slut"]} for p in self.plan["perioder"] if self.runs(p)]

    def current_block(self) -> dict[str, Any] | None:
        now = time.time()
        for p in self.plan["perioder"]:
            if self.runs(p) and P.ts(p["start"]) <= now < P.ts(p["slut"]):
                return p
        return None

    def period_end_now(self) -> str | None:
        now = time.time()
        out = None
        for p in self.plan["perioder"]:
            if P.ts(p["start"]) <= now < P.ts(p["slut"]):
                out = p["slut"]
        return out

    def plan_active(self) -> bool:
        return self.current_block() is not None and time.time() >= float(self.data.get("pause_until") or 0)

    def frozen_period_active(self) -> bool:
        """0.1.0b13: while the prices are not live, a period the plan is running keeps the start/end it had when the
        prices were last seen (a gap in the price sensor never switches it off and on again)."""
        d = self.data
        rp = d.get("run_period")
        if self._prices_live or not d.get("on") or d.get("source") != SOURCE_PLAN or not isinstance(rp, dict):
            return False
        try:
            now = time.time()
            return P.ts(rp["start"]) <= now < P.ts(rp["slut"]) and now >= float(d.get("pause_until") or 0)
        except (KeyError, TypeError, ValueError):
            return False

    def expensive_now(self) -> bool:
        now = time.time()
        return any(P.ts(p["start"]) <= now < P.ts(p["slut"]) for p in self.plan["dyre"])

    def matrix_row(self, level: str | None) -> dict[str, Any]:
        m = self.data["matrix"]
        return m.get(level or "", m.get("Let", DEFAULT_MATRIX["Let"]))

    # ------------------------------------------------------------------ 0.1.0b10: 1-5 levels
    def level_count(self) -> int:
        return len(active_levels(self.data.get("level_count", LEVEL_COUNT_DEFAULT)))

    def levels(self) -> list[str]:
        """The ids of the levels in use, lowest first ("Let", "Mellem", "Fuld", "Niveau4", "Niveau5")."""
        return active_levels(self.data.get("level_count", LEVEL_COUNT_DEFAULT))

    def top_level(self) -> str:
        return self.levels()[-1]

    def level_options(self) -> list[str]:
        """The states of select.sparetilstand_niveau: the levels in use + "Automatisk efter pris"."""
        return [*self.levels(), LEVEL_AUTO]

    def level_names(self) -> dict[str, str]:
        """{id: name} for every level (the user's own name, else the default) and "Automatisk efter pris"."""
        own = self.data.get("level_names") or {}
        return {lv: (str(own.get(lv)).strip() if own.get(lv) and str(own.get(lv)).strip() else LEVEL_NAMES[lv])
                for lv in [*LEVELS, LEVEL_AUTO]}

    def level_colours(self) -> dict[str, str]:
        """{id: hex colour} for the levels in use (the scale depends on the number of levels)."""
        return dict(zip(self.levels(), level_colours(self.level_count()), strict=True))

    def level_name(self, level: str | None, auto: bool = False) -> str:
        return level_name(level, auto, self.level_names())

    def level_limit(self, level: str) -> float:
        """"fra X kr" of a level (level 1: the plan's start limit pris_graense)."""
        return self.number(LEVEL_LIMIT_KEYS[level])

    def auto_limits(self) -> list[float]:
        """The limits of level 2..N for "Automatisk efter pris"."""
        return [self.level_limit(lv) for lv in self.levels()[1:]]

    def auto_light_level(self) -> str:
        return auto_light_level(self.level_count())

    def selected_level(self) -> str:
        """The chosen level; a manual level above the number of levels counts as the highest level in use."""
        lvl = self.data.get("level")
        if lvl in LEVELS and lvl not in self.levels():
            return self.top_level()
        return lvl if lvl in self.level_options() else LEVEL_MELLEM if LEVEL_MELLEM in self.levels() else LEVEL_LET

    def _fix_levels(self) -> None:
        d = self.data
        d["level_count"] = self.level_count()
        if not d.get("levels_seen"):
            d["levels_seen"] = d["level_count"]  # 0.1.0b13: levels up to here have been set up by the user
        if not isinstance(d.get("level_names"), dict):
            d["level_names"] = {}
        if d.get("level") not in self.level_options():
            d["level"] = self.selected_level()

    def target_level(self) -> str:
        d = self.data
        if d.get("on") and d.get("source") == SOURCE_NIGHT:
            return self.levels()[0]
        if self.away_full():
            return self.top_level()
        if d.get("on") and d.get("source") == SOURCE_AWAY:
            return self.levels()[0]
        return self.level_for(self.current_block(), self.price_now())

    def level_for(self, blk: dict[str, Any] | None, price: float) -> str:
        """The level for a plan period at a price (without "Når ingen er hjemme"). 0.1.0b26: also used by "Prøv i
        morgen" (tryday.py), so the trial shows exactly what the run would choose."""
        locked = self.locked_level(blk.get("dag")) if blk else None
        if locked:
            return locked  # 0.1.0b21: the level was locked for this day
        lvl = self.selected_level()
        if lvl in LEVELS:
            return lvl
        return P.level_for_price(price, *self.auto_limits())

    def level_moves(self, cur: str | None, target: str, on: bool, held_min: float, now_flag: bool = False) -> bool:
        """0.1.0b9: the hold time only delays a step DOWN in Automatisk; a step up, a new choice and new limits apply
        at once. 0.1.0b26: one place for the run and "Prøv i morgen"."""
        return target != cur and (
            self.data["level"] != LEVEL_AUTO or not on or cur not in self.levels() or now_flag
            or P.level_up(cur, target) or held_min >= self.number("auto_hold_min")
        )

    def wanted_for(self, level: str, on: bool, expensive: bool, sel: dict[str, Any]) -> dict[str, bool]:
        """Which parts the level table wants (step 3 of a run, before away/machines/Sluk med bekræft/hand-switched).
        0.1.0b26: no side effects, so "Prøv i morgen" uses the very same rule."""
        row = self.matrix_row(level)
        wanted: dict[str, bool] = {PART_LIGHT: on and self.data["light"] != LIGHT_NORMAL}
        for k, part in MATRIX_KEYS.items():
            wanted[part] = on and bool(row.get(k))
        for part, s in sel.items():
            if s is not None:
                wanted[part] = on and bool(s)
        wanted[PART_VENT] = on and self.cell("ventilation", level) != ACT_LEAVE and expensive
        for cp in self.custom_parts():
            wanted[cp.key] = on and self.cell(cp.key, level) != ACT_LEAVE
        return wanted

    def profile_forced(self, on: bool) -> list[CustomPart]:
        """0.1.0b21: Adaptive Lighting rows (switch off) in a room with a light profile: always off while on."""
        if not on:
            return []
        try:
            pal = self.profile_al_entities()
        except Exception:  # noqa: BLE001
            return []
        return [cp for cp in self.custom_parts() if cp.entity in pal and str(cp.cfg.get("value", "off")) == "off"]

    # ------------------------------------------------------------------ user actions (entities/services)
    async def set_on(self, on: bool, source: str = SOURCE_MANUAL) -> None:
        d = self.data
        if bool(d["on"]) == on:
            return
        if source == SOURCE_MANUAL and on and isinstance(d.get("pause"), dict):
            d["pause"] = None  # 0.1.0b21: switched on by hand: the pause is over
            d["pause_until"] = 0.0
            self.log("Slået til i hånden – pausen er stoppet")
        if source == SOURCE_MANUAL and not on:
            d["until_cheap"] = False  # 0.1.0b21: switched off by hand – "til strømmen er billig" is over
        if source == SOURCE_MANUAL:
            if on and self.current_block() is not None:
                # Switched on again inside a planned period (after pausing it): it follows the plan again, so it
                # also ends by itself when the period ends.
                d["source"] = SOURCE_PLAN
                d["pause_until"] = 0.0
            elif on:
                d["source"] = SOURCE_MANUAL
            else:
                if d.get("source") == SOURCE_AWAY and d.get("away_since"):
                    d["away_skip"] = float(d["away_since"])
                elif d.get("source") == SOURCE_NIGHT:
                    d["night_skip"] = self._night_key()
                d["source"] = SOURCE_MANUAL_OFF
                if self.current_block() is not None:
                    end = self.period_end_now()
                    if end:
                        d["pause_until"] = P.ts(end)
        else:
            d["source"] = source
        if on and d.get("source") != SOURCE_PLAN or on and not d.get("session"):
            d["session"] = time.time()  # 0.1.0b13: a new period (a switch-on inside a planned period keeps its id)
        d["on"] = on
        if on:
            d["light_since"] = time.time()
        self.save()
        self.request_run("on")

    async def set_option(self, key: str, value: Any) -> None:
        d = self.data
        if key == "level" and (value in LEVELS or value == LEVEL_AUTO):
            if value in LEVELS and value not in self.levels():
                value = self.top_level()  # 0.1.0b10: a level above the number of levels: the highest one
            d["level"] = value
            # The level sets the default light choice (it can be changed afterwards).
            # 0.1.0b9: "Automatisk efter pris" has one light choice on all its levels (level 2's row, or level 1's
            # with one level), so the light never jumps between normal lighting and the presets when the price moves.
            lvl = value if value in LEVELS else self.auto_light_level()
            d["light"] = self.matrix_row(lvl).get("l", LIGHT_NORMAL)
            d["light_since"] = time.time()
            self._level_now = True  # a new choice is applied at once, never held back by the hold time
        elif key == "light" and value in LIGHT_OPTIONS:
            d["light"] = value
            d["light_since"] = time.time()
        elif key == "when" and value in WHEN_OPTIONS:
            d["when"] = value
        elif key in ("auto", "varsel", "profiles_on", "report", "away_full", "machines_on", "preheat_on", "check_on",
                     "end_report", "start_msg", "month_report", "away_save", "night_save"):
            d[key] = bool(value)
        elif key == "dry_run":
            await self.set_dry_run(bool(value))
            return
        else:
            return
        self.save()
        self.request_run(key)

    async def set_number(self, key: str, value: float) -> None:
        self.data["numbers"][key] = float(value)
        if key.startswith("auto_"):
            self._level_now = True  # new limits: work the level out again at once
        self.save()
        self.request_run(key)

    async def set_matrix(self, raw: Any) -> None:
        """From the text entity: rows of levels 1-3 missing in raw get the default (as before); rows of levels 4/5
        missing in raw are kept (the text entity does not show them)."""
        if isinstance(raw, str):
            try:
                raw = json.loads(raw) if raw.strip() else {}
            except ValueError:
                raw = {}
        keep = {lv: r for lv, r in self.data["matrix"].items() if lv not in MATRIX_TEXT_ROWS}
        self.data["matrix"] = normalise_matrix(raw, keep=keep)
        self.save()
        self.request_run("matrix")

    @staticmethod
    def _by_level(value: Any, cast: Any) -> dict[str, Any]:
        """{id: value} from a dict by id (or by default name) or a list in level order (index 0 = level 1)."""
        out: dict[str, Any] = {}
        if isinstance(value, (list, tuple)):
            for lv, v in zip(LEVELS, value, strict=False):
                if v is not None and v != "":
                    out[lv] = cast(v)
        elif isinstance(value, dict):
            names = {n.lower(): lv for lv, n in LEVEL_NAMES.items() if lv in LEVELS}
            for k, v in value.items():
                lv = k if k in LEVELS else names.get(str(k).lower())
                if lv is not None and v is not None:
                    out[lv] = cast(v)
        return out

    def _copy_level(self, src: str, dst: str) -> None:
        d = self.data
        row = dict(d["matrix"].get(src) or DEFAULT_MATRIX[src])
        if row.get("l") == LIGHT_OFF:
            row["l"] = LIGHT_DIM
        d["matrix"][dst] = row
        prof = self.profiles()
        cells = {}
        for rid, col in self.cells().items():
            col = dict(col) if isinstance(col, dict) else {}
            v = col.get(src)
            if isinstance(v, str):
                if rid.startswith("rum:") and v == ACT_BLOCK:
                    v = ACT_PRESET if (prof.get(rid[4:]) or {}).get("lys") else ACT_DIM
                col[dst] = v
            else:
                col.pop(dst, None)
            cells[rid] = col
        d["cells"] = {k: v for k, v in cells.items() if v}
        self.log(f"{self.level_name(dst)} starter som en kopi af {self.level_name(src)}")

    def check_levels(self, count: int, limits: dict[str, float]) -> str | None:
        """None when the limits of the levels in use rise (equal is allowed: the higher level wins), else a text."""
        lv = active_levels(count)
        vals = [(x, float(limits.get(x, self.level_limit(x)))) for x in lv]
        for (a, x), (b, y) in pairwise(vals):
            if x > y:
                names = self.level_names()
                return (f"Grænserne skal stige: {names[a]} fra {P.kr(x)} kr er over {names[b]} fra {P.kr(y)} kr")
        return None

    async def set_levels(self, count: Any = None, names: Any = None, limits: Any = None, parts: Any = None,
                         check: bool = True) -> None:
        """0.1.0b10: number of levels, names, price limits ("fra X kr") and parts per level (merged per row).
        names/limits/parts: {id: value} or a list in level order. Raises ValueError (nothing changed) when the limits
        of the levels in use do not rise."""
        d = self.data
        n = len(active_levels(count)) if count is not None else self.level_count()
        lim = self._by_level(limits, float) if limits is not None else {}
        if check:
            err = self.check_levels(n, lim)
            if err:
                raise ValueError(err)
        if names is not None:
            own = dict(d.get("level_names") or {})
            for lv, nm in self._by_level(names, lambda v: str(v).strip()[:40]).items():
                if nm and nm != LEVEL_NAMES[lv]:
                    own[lv] = nm
                else:
                    own.pop(lv, None)
            d["level_names"] = own
        for lv, v in lim.items():
            d["numbers"][LEVEL_LIMIT_KEYS[lv]] = v
        old_n = self.level_count()
        if n > old_n:
            # 0.1.0b13: a level that was never used before starts as a copy of the level below it (not "everything
            # off"); the light of a copied level is never "Slukket" (Svagt / the room's preset instead).
            seen = max(int(d.get("levels_seen") or old_n), old_n)
            for i in range(seen, n):
                self._copy_level(LEVELS[i - 1], LEVELS[i])
            d["levels_seen"] = max(seen, n)
        if parts is not None:
            rows = self._by_level(parts, lambda v: v if isinstance(v, dict) else {})
            d["matrix"] = normalise_matrix({**d["matrix"], **{lv: {**d["matrix"].get(lv, {}), **r}
                                                               for lv, r in rows.items()}})
        if n != self.level_count():
            d["level_count"] = n
            self.log(f"Antal niveauer: {n}")
            if d.get("level") in LEVELS and d["level"] not in self.levels():
                # A manual level that no longer exists: the highest level in use, with its light choice.
                d["level"] = self.top_level()
                d["light"] = self.matrix_row(d["level"]).get("l", LIGHT_NORMAL)
                d["light_since"] = time.time()
        self._fix_levels()
        self._level_now = True  # new levels/limits: work the level out again at once
        self.save()
        self.request_run("levels")

    async def set_dry_run(self, dry: bool) -> None:
        async with self._lock:
            d = self.data
            if dry == self.dry_run:
                return
            if dry:
                # Going to dry run: what was really changed is put back (for real) by the next run.
                d["dry_run"] = True
                self.log("Prøvekørsel slået til")
            else:
                # Leaving dry run: forget the pretend saves; the next run applies for real.
                d["saved"] = {k: v for k, v in d["saved"].items() if not v.get("_dry")}
                d["dry_run"] = False
                self.log("Prøvekørsel slået fra – sparetilstanden styrer nu for alvor")
            self.save()
        self.request_run("dry_run")

    async def answer(self, action: str, day: str | None) -> None:
        """Answer from the notification (or the service): JA / NEJ / SPRING / TVING / OK."""
        d = self.data
        action = action.upper()
        if action not in ANSWERS:
            raise ValueError(f"Ukendt svar: {action}")
        day = day or (dt_util.now().date() + timedelta(days=1)).isoformat()
        if action == "JA":
            d["auto"] = True
            if d["skip_day"] == day:
                d["skip_day"] = NO_DAY
        elif action == "SPRING":
            d["skip_day"] = day
        elif action == "TVING":
            d["force_day"] = day
        d["notified_for"] = max(d.get("notified_for") or NO_DAY, day)
        self.log(f"Svar: {action} for {day}")
        self.save()
        self.request_run("answer")

    @callback
    def _on_action(self, event: Event) -> None:
        a = str(event.data.get("action") or "")
        if not a.startswith(ACTION_PREFIX):
            return
        rest = a[len(ACTION_PREFIX):]
        act, _, day = rest.partition("_")
        # 0.1.0b13: only our own answers with a real date (another app's action with the same prefix is ignored).
        if act.upper() not in ANSWERS or (day and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)):
            _LOGGER.debug("Sparetilstand: ignored notification action %s", a)
            return
        self.task(self.answer(act, day or None), "sparetilstand_answer")

    # ------------------------------------------------------------------ parts
    def part_order(self) -> list[str]:
        """Built-in parts, then the custom parts, then anything still saved whose part is gone (it is put back)."""
        keys = [*PART_ORDER, *(k for k in self.parts if k.startswith(CUSTOM_PREFIX))]
        return keys + [k for k in self.data["saved"] if k not in keys]

    def restore_order(self, on: bool) -> list[str]:
        """0.1.0b33: while off, the Adaptive Lighting rows are put back last (after the lights and the rest)."""
        keys = self.part_order()
        if on:
            return keys
        al = [k for k in keys if self.is_al(getattr(self.parts.get(k), "entity", "") or "")]
        return [k for k in keys if k not in al] + al

    def _has_put_back(self) -> bool:
        """0.1.0b33: something real is saved (and so is put back now)."""
        return any(isinstance(v, dict) and not v.get("_dry") for v in (self.data.get("saved") or {}).values())

    async def publish_wait(self, seconds: float) -> None:
        if seconds > 0 and not self.simulating:
            await asyncio.sleep(seconds)

    def part(self, key: str) -> Part | None:
        if key in self.parts:
            return self.parts[key]
        saved = self.data["saved"].get(key) or {}
        if key.startswith(CUSTOM_PREFIX) and isinstance(saved.get("cfg"), dict):
            return CustomPart(self, saved["cfg"])  # deleted while on: still put back from what was saved
        return None

    def custom_parts(self) -> list[CustomPart]:
        return [p for p in self.parts.values() if isinstance(p, CustomPart)]

    def _move_changed_custom(self) -> None:
        """0.1.0b13: an own part whose entity was changed while it saved: the old entity is put back from what was
        saved with it (its own key, so the new entity is handled as a new part)."""
        saved = self.data["saved"]
        for cp in self.custom_parts():
            s = saved.get(cp.key)
            old = ((s or {}).get("cfg") or {}).get("entity")
            if s is None or not old or old == cp.entity:
                continue
            saved[f"{cp.key}~{old}"] = s
            saved.pop(cp.key)
            self.log(f"{old} er skiftet ud med {cp.entity} – {old} sættes tilbage")

    # ------------------------------------------------------------------ main run
    def _ctx(self, periodic: bool = False) -> dict[str, Any]:
        return {"light": self.data["light"], "periodic": periodic, "level": self.data.get("active_level"),
                "now": self._restore_now, "sel": self._sel, "force": self._force, "haste": self._haste}

    async def async_run(self, reason: str = "", periodic: bool = False) -> None:
        if self._stopping:
            return
        if self._lock.locked():
            self._dirty = True
            return
        async with self._lock:
            try:
                await self._run(periodic)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Sparetilstand: run failed (%s)", reason)
        self.notify_entities()
        if self._dirty and not self._stopping:
            self._dirty = False
            self.task(self.async_run(reason="again"), "sparetilstand_run")

    async def _run(self, periodic: bool) -> None:
        d = self.data
        # 0.1.0b24: nothing before the parts loop may stop it – an error in a nicety (the forecast, tomorrow's text,
        # a pause/away tick) or even in the plan/level decision must never keep things from being put back.
        for name, fn in (("pause", self.pause_tick), ("away", self.away_tick), ("plan", self.compute_plan),
                         ("forecast", self.compute_forecast), ("tomorrow", self.compute_tomorrow)):
            try:
                fn()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Sparetilstand: %s step failed (the run goes on)", name)
        was_on = bool(d["on"])
        try:
            on, level, wanted = await self._decide(periodic, was_on)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Sparetilstand: working out the level failed – keeping what is saved, putting back the rest")
            on = bool(d["on"])
            level = d.get("active_level") or self.levels()[0]
            wanted = {k: on and k in d["saved"] and not (d["saved"][k] or {}).get("_restoring") for k in self.part_order()}
            self._force = set()

        # 4. Apply / keep / restore. Going down a level only restores the parts that level leaves out.
        if not on and self._published_on is not False and self._has_put_back():
            # 0.1.0b33: "off" is shown first (switch, light profile, light block, ...) and HA gets a moment to pass it
            # on, so the room automations no longer see the period as running when the parts come back – before
            # this they switched Adaptive Lighting off again right after it was put back.
            self.notify_entities()
            await self.publish_wait(OFF_PUBLISH_S)
        self._move_changed_custom()
        ctx = self._ctx(periodic)
        put_back = 0
        for key in self.restore_order(on):
            part = self.part(key)
            saved = d["saved"].get(key)
            if part is not None and saved is not None and not (wanted.get(key, False) and part.configured()):
                if put_back and ctx.get("periodic") and not ctx.get("haste") and not saved.get("_restoring"):
                    await self.sleep(STAGGER_S)  # 0.1.0b29: at the end of a period, parts put back a few seconds apart
                put_back += 1
            if part is None:
                if saved is not None:
                    _LOGGER.warning("Sparetilstand: cannot put back %s (unknown part)", key)
                    d["saved"].pop(key, None)
                continue
            want = wanted.get(key, False) and part.configured()
            if saved is not None and self.dry_run and not saved.get("_dry"):
                want = False  # a real change is never kept in dry run: it is put back (for real) first
            try:
                await self._step(key, part, saved, want, ctx)
            except Exception:  # noqa: BLE001 - one part must never stop the others
                _LOGGER.exception("Sparetilstand: part %s failed", key)
            self.save()

        if ctx.get("haste") and not d["on"]:
            self._haste = False  # 0.1.0b24: the hasty put-back has run
        # 5. Light profiles, dimming, pre-heating, day report, notification, repairs.
        if d.get("al_manual"):
            await self.release_unused_profiles()  # 0.1.0b21: per room, also when only the level changed
        try:
            self.al_note()
            await self.al_guard()  # 0.1.0b21: Adaptive Lighting back as before, retried while Sparetilstand is off
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Sparetilstand: Adaptive Lighting guard failed")
        try:
            cur_prof_rooms = set(self.profile_rooms())
            if self._prev_prof_rooms is None:
                self._prev_prof_rooms = cur_prof_rooms
                if cur_prof_rooms:
                    await self.sync_profile_rooms(set(), cur_prof_rooms, startup=True)
                    # Re-check 45s later for Zigbee/MQTT bulbs that wake up late from unavailable after HA restart
                    self._unsubs.append(async_call_later(
                        self.hass, 45,
                        lambda _now: None if self._stopping else self.task(self.sync_profile_rooms(set(), set(self.profile_rooms()), startup=True), "sparetilstand_startup_sync"),
                    ))
            elif cur_prof_rooms != self._prev_prof_rooms:
                prev = self._prev_prof_rooms
                self._prev_prof_rooms = cur_prof_rooms
                await self.sync_profile_rooms(prev, cur_prof_rooms, startup=False)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Sparetilstand: sync_profile_rooms failed")
        if on and (d["light"] == LIGHT_DIM or self.profile_rooms() or self.room_actions(level)):
            await self._dim()
        await self.handle_preheat()
        try:
            await self.handle_prepare()  # 0.1.0b27: Forbered før perioden (after the parts took what they take)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Sparetilstand: preparing before the period failed")
        if was_on and not d["on"]:
            self.est()["report_due"] = True
        await self._maybe_notify()
        try:
            await self.maybe_start_message()  # 0.1.0b21: "Sparetilstand er i gang" with pause buttons
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Sparetilstand: start message failed")
        try:
            await self.verify.check_report()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Sparetilstand: end report failed")
        self._check_repairs()
        self.save()

    def _night_key(self) -> str:
        """Stable key for the current night window (start date of the night)."""
        now = dt_util.now()
        fra = int(self.number("nat_fra")) % 24
        til = int(self.number("nat_til")) % 24
        if fra > til and now.hour < til:
            return (now.date() - timedelta(days=1)).isoformat()
        return now.date().isoformat()

    def night_window_now(self) -> bool:
        fra = int(self.number("nat_fra")) % 24
        til = int(self.number("nat_til")) % 24
        if fra == til:
            return False
        h = dt_util.now().hour
        return (h >= fra or h < til) if fra > til else (fra <= h < til)

    def _price_meets(self, lim: float) -> bool:
        if lim <= 0:
            return True
        return self._prices_live and self.real_price_now() and self.price_now() >= lim

    def away_save_active(self) -> bool:
        """0.1.0b36: save automatically when nobody has been home long enough (also outside expensive periods)."""
        d = self.data
        if not d.get("away_save") or not self.away_now():
            return False
        if time.time() < float(d.get("pause_until") or 0):
            return False
        since = float(d.get("away_since") or 0)
        if since and since == float(d.get("away_skip") or 0):
            return False
        return self._price_meets(self.number("vaek_pris_graense"))

    def night_save_active(self) -> bool:
        """0.1.0b36: save automatically during night hours (lowest level, also outside expensive periods)."""
        d = self.data
        if not d.get("night_save") or not self.night_window_now():
            return False
        if time.time() < float(d.get("pause_until") or 0):
            return False
        if d.get("night_skip") == self._night_key():
            return False
        return self._price_meets(self.number("nat_pris_graense"))

    async def _decide(self, periodic: bool, was_on: bool) -> tuple[bool, str, dict[str, bool]]:
        """Steps 1-3 of a run: plan control, the active level and which parts are wanted now."""
        d = self.data

        # 1. Plan control (manual has priority: a manual off inside a period pauses the rest of it).
        active = self.plan_active()
        if not active and self.frozen_period_active():
            active = True  # 0.1.0b13: no live prices – the running period keeps its start/end
        if active and d["on"] and d.get("source") in (SOURCE_AWAY, SOURCE_NIGHT) and self._prices_live and self.real_price_now():
            d["source"] = SOURCE_PLAN
            self.log("Planen overtog sparetilstand")
        if active and not d["on"] and (not self._prices_live or not self.real_price_now()):
            # Never start from remembered prices or forecast guesses: only a running period may continue on them.
            if not self._no_start_logged:
                self.log("Ingen elpriser fra prissensoren lige nu – planen starter ikke")
                self._no_start_logged = True
        elif active and not d["on"]:
            self._no_start_logged = False
            d["source"] = SOURCE_PLAN
            d["on"] = True
            d["session"] = time.time()
            d["light_since"] = time.time()
            self.log("Planen slog sparetilstand til")
        elif not active and d["on"] and d["source"] == SOURCE_PLAN:
            d["source"] = SOURCE_PLAN_END
            d["on"] = False
            d.pop("run_period", None)
            self.log("Planen slog sparetilstand fra")
        # 0.1.0b36: automatic away/night saving when the price plan is not active
        if not active:
            away_ok = self.away_save_active()
            night_ok = self.night_save_active()
            if d["on"] and d.get("source") == SOURCE_AWAY and not away_ok:
                d["on"] = False
                d["source"] = SOURCE_PLAN_END
                if not self.is_away():
                    self._haste = True  # someone came home: put everything back at once
                    self.log("Nogen kom hjem – sparetilstand slået fra")
                else:
                    self.log("Tomt hus-sparing slut – sparetilstand slået fra")
            elif d["on"] and d.get("source") == SOURCE_NIGHT and not night_ok:
                d["on"] = False
                d["source"] = SOURCE_PLAN_END
                self._haste = True  # morning: put everything back at once
                self.log("Nat-sparing slut – sparetilstand slået fra")
            if not d["on"] and away_ok:
                d["source"] = SOURCE_AWAY
                d["on"] = True
                d["session"] = time.time()
                d["light_since"] = time.time()
                self.log("Ingen hjemme – sparetilstand slået til")
            elif not d["on"] and night_ok:
                d["source"] = SOURCE_NIGHT
                d["on"] = True
                d["session"] = time.time()
                d["light_since"] = time.time()
                self.log("Nat-sparing slået til")
        if (d["on"] and d.get("until_cheap") and d["source"] == SOURCE_MANUAL and not active
                and self._prices_live and self.real_price_now() and self.price_now() < self.number("pris_graense")):
            # 0.1.0b21: "til strømmen er billig" – the price is under the limit and no plan period runs
            d["on"] = False
            d["until_cheap"] = False
            d["source"] = SOURCE_CHEAP
            self.log("Strømmen er billig nu – sparetilstand slået fra")
        if d.get("until_cheap") and d["on"] and d["source"] == SOURCE_PLAN:
            d["until_cheap"] = False  # the plan took over (it ends it at the end of the period)
        if was_on and not d["on"] and any(not v.get("_dry") for v in d["saved"].values()):
            self.verify.start_report()  # 0.1.0b20: what is put back from now on is checked when it is all back
        if d["on"] and d["source"] == SOURCE_PLAN and self._prices_live:
            blk = self.current_block()
            if blk is not None:
                d["run_period"] = {"start": blk["start"], "slut": blk["slut"]}

        try:
            self._ov_watch = self.override_entities()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Sparetilstand: override watch list failed", exc_info=True)
        if not d["on"] and d.get("overstyret"):
            d.pop("overstyret", None)  # 0.1.0b15: a device switched on by hand is free until the period ends

        # 2. Active level (Automatisk: by the price). 0.1.0b9: the hold time only delays a step DOWN; a step up, a
        # new choice and new limits apply at once. The light choice stays the same on every auto level.
        target = self.target_level()
        cur = d.get("active_level")
        held = (time.time() - float(d.get("active_since") or 0)) / 60
        now_flag, self._level_now = self._level_now, False
        if self.level_moves(cur, target, bool(d["on"]), held, now_flag):
            d["active_level"] = target
            d["active_since"] = time.time()
            if d["level"] == LEVEL_AUTO and cur in LEVELS:
                self.log(f"Niveau skiftet automatisk til {self.level_name(target)}")
        level = d["active_level"]

        # 3. Which parts are wanted now.
        # 0.1.0b10: per part from the level table; without own cells exactly the rules from before.
        on = bool(d["on"])
        self._sel = self.selection(level)
        wanted = self.wanted_for(level, on, self.expensive_now(), self._sel)
        vent = self.parts[PART_VENT]
        vact = self.cell("ventilation", level)
        vent.mode_override = (vact == ACT_LOWEST) if self.cells().get("ventilation") else None
        ov = self.overridden()
        try:
            ov -= self.profile_al_entities()  # 0.1.0b24: the profile wins over "switched on from outside"
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Sparetilstand: profile_al_entities failed", exc_info=True)
        for cp in self.custom_parts():
            act = self.cell(cp.key, level)
            cp.target = {ACT_OFF: "off", ACT_CONFIRM: "off", ACT_ON: "on"}.get(act)
            if wanted[cp.key] and cp.entity in ov and str(cp.value()) == "off":
                # 0.1.0b15: switched on by hand – not switched off again this period, also not on another level. What
                # was saved is forgotten (it is on, as the person wants), not put back.
                wanted[cp.key] = False
                if cp.key in d["saved"] and not d["saved"][cp.key].get("_restoring"):
                    d["saved"].pop(cp.key, None)
                    self.log(f"{cp.entity} er tændt i hånden – lades være resten af perioden")

        # 0.1.0b25: "Tænd igen" from the card – left alone for the rest of the period
        try:
            self.overview.apply(wanted)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Sparetilstand: released devices failed")

        # 3a. 0.1.0b22: "Når ingen er hjemme" (away.py) and "Start når det er billigst" (machines.py)
        self.away_apply(level, on, wanted)
        try:
            await self.machines_step()
        except Exception:  # noqa: BLE001 - never stop the run
            _LOGGER.exception("Sparetilstand: Start når det er billigst failed")
        self.machines_filter(on, wanted)

        # 3b. 0.1.0b11: "Sluk med bekræft" – devices in use are held (left out) until they are free or confirmed.
        try:
            self._force = await self.adv_filter(level, on, wanted)
        except Exception:  # noqa: BLE001 - never stop the run; hold nothing new
            _LOGGER.exception("Sparetilstand: Sluk med bekræft failed")
            self._force = set()

        # 3c. 0.1.0b21: a room's light profile wins over its Adaptive Lighting row: that switch stays off (also when
        # the row says "leave" or is "in use" on this level), so the two never switch it on and off in turn.
        for cp in self.profile_forced(on):
            wanted[cp.key] = True
            cp.target = "off"
            self._force.add(cp.entity)

        return on, level, wanted

    async def flush(self) -> None:
        """0.1.0b29: write the data to disk now (before something is changed), not one second later."""
        if self._stopping or self.simulating:
            return
        try:
            await self.store.async_save(self.data)
        except Exception:  # noqa: BLE001 - a full disk must not stop the run; the delayed save tries again
            _LOGGER.warning("Sparetilstand: could not save now", exc_info=True)

    async def pre_save(self, key: str, saved: dict[str, Any]) -> None:
        """0.1.0b18: write what must be put back to disk BEFORE a part switches anything, so a crash or power cut in
        the middle never leaves a device switched off without its original state. The entry is marked "_pending"
        until the part's apply returns; a pending entry found after a restart is simply put back."""
        if self.simulating:
            return
        old = self.data["saved"].get(key) or {}
        self.data["saved"][key] = {**saved, "_dry": self.dry_run, "_t": old.get("_t", time.time()),
                                   **({"_pending": True} if not old or old.get("_pending") else {})}
        try:
            await self.store.async_save(self.data)
        except Exception:  # noqa: BLE001 - a full disk must not stop the switching; the delayed save tries again
            _LOGGER.warning("Sparetilstand: could not save before switching %s", key, exc_info=True)

    async def _step(self, key: str, part: Part, saved: dict[str, Any] | None, want: bool, ctx: dict[str, Any]) -> None:
        d = self.data
        if want and saved is None:
            new = await part.apply(ctx)
            if new is None and (d["saved"].get(key) or {}).get("_pending"):
                d["saved"].pop(key, None)
            if new is not None:
                new["_dry"] = self.dry_run
                new["_t"] = time.time()
                d["saved"][key] = new
                self.log(f"Del slået til: {key}")
        elif want and saved is not None:
            if saved.get("_restoring"):
                saved = {k: v for k, v in saved.items() if k != "_restoring"}
                d["saved"][key] = saved
                self.log(f"Del slået til igen: {key}")
            new = await part.keep(ctx, saved)
            if new is not saved:
                d["saved"][key] = new
        elif not want and saved is not None:
            if saved.get("_dry") and not self.dry_run:
                d["saved"].pop(key, None)
                return
            rep = d.get("slut")
            if not d["on"] and not saved.get("_dry") and not (isinstance(rep, dict) and rep.get("sid") == d.get("session")):
                # 0.1.0b21: also a period switched off by hand gets the end report (once per period)
                self.verify.start_report()
            prev = self._real_task
            self._real_task = None if saved.get("_dry") else asyncio.current_task()
            self._back_task = asyncio.current_task()
            try:
                left = await part.restore(ctx, saved)
            finally:
                self._real_task = prev
                self._back_task = None
            if left:
                d["saved"][key] = {**left, "_restoring": True, "_dry": saved.get("_dry", False), "_t": saved.get("_t")}
            else:
                d["saved"].pop(key, None)
                self.log(f"Del sat tilbage: {key}")
        orig_sweep(self)  # 0.1.0b21: what is back / still held / taken over by a person (the state from before)

    # ------------------------------------------------------------------ 0.1.0b20: the downtime brake (forslag 3)
    def brake_reason(self, now: float | None = None) -> str | None:
        """Why everything must be put back at once after a start: the period ended while HA was down, or HA was
        down longer than the limit (nedetid_timer, 0 = only the period end). None: carry on as before."""
        d = self.data
        if not d.get("on"):
            return None
        now = time.time() if now is None else now
        limit = self.number("nedetid_timer") * 3600
        if limit > 0 and self.down_s >= limit:
            return "down"
        rp = d.get("run_period")
        if d.get("source") == SOURCE_PLAN and isinstance(rp, dict) and rp.get("slut"):
            try:
                if now >= P.ts(rp["slut"]):
                    return "ended"
            except (TypeError, ValueError):
                pass
        return None

    async def emergency_brake(self) -> None:
        """Run once at start. A period that ended while HA was down, or a downtime over the limit: everything is put
        back at once (no waiting for the cheapest hour), and a period that is still running is paused until its end.
        Otherwise own devices with "Højst slukket" that were off longer than that (the downtime counts) are switched on
        at once instead of a minute later."""
        if self._stopping or self.dry_run:
            return
        d = self.data
        reason = self.brake_reason()
        hours = round(self.down_s / 3600, 1)
        if reason is not None:
            async with self._lock:
                rp = d.get("run_period") or {}
                if reason == "down":
                    self.log(f"Home Assistant var nede i {str(hours).replace('.', ',')} t – alt sættes tilbage nu")
                    try:
                        end = P.ts(rp["slut"]) if rp.get("slut") else 0.0
                    except (TypeError, ValueError):
                        end = 0.0
                    if end > time.time():
                        d["pause_until"] = end  # the rest of this period is skipped; the plan goes on after it
                    d["source"] = SOURCE_DOWNTIME
                else:
                    self.log("Perioden sluttede, mens Home Assistant var nede – alt sættes tilbage nu")
                    d["source"] = SOURCE_PLAN_END
                d["on"] = False
                d.pop("run_period", None)
                if any(not v.get("_dry") for v in d["saved"].values()):
                    self.verify.start_report()
                self.save()
            self._haste = True  # 0.1.0b24: kept until a run with Sparetilstand off has put things back
            await self.async_run(reason="nødbremse")
            return
        if not d.get("on"):
            return
        now = time.time()
        async with self._lock:
            for cp in self.custom_parts():
                saved = d["saved"].get(cp.key)
                if not saved or saved.get("_dry") or saved.get("_restoring") or saved.get("cyc") or not cp.max_off_s():
                    continue
                ot = float(saved.get("ot") or saved.get("_t") or now)
                if now - ot >= cp.max_off_s():
                    new = await cp._cycle(saved, now)  # noqa: SLF001
                    if new is not None:
                        d["saved"][cp.key] = new
            self.save()

    def row_name(self, key: str) -> str:
        """A part key in plain words (for the end report)."""
        if key.startswith("custom_"):
            cp = self.parts.get(key)
            if isinstance(cp, CustomPart):
                return str(cp.cfg.get("name") or cp.entity)
            saved = self.data["saved"].get(key) or {}
            return str((saved.get("cfg") or {}).get("name") or key)
        from .extras import GROUP_NAMES  # noqa: PLC0415

        return GROUP_NAMES.get(key, key).capitalize()

    def restoring(self) -> bool:
        return any(v.get("_restoring") for v in self.data["saved"].values())

    # ------------------------------------------------------------------ dimming (lights "Svagt")
    @callback
    # ------------------------------------------------------------------ switched on by a person (0.1.0b15)
    def override_entities(self) -> set[str]:
        """The single devices the rule covers: own parts and standby plugs."""
        return {cp.entity for cp in self.custom_parts() if cp.entity} | set(self.plug_candidates())

    def overridden(self) -> set[str]:
        """Devices a person (or anything but Sparetilstand) switched on while saving: left alone until the period
        ends ("hvis vi selv tænder den igen, skal den ikke slukkes")."""
        ov = self.data.get("overstyret")
        if not isinstance(ov, dict) or not ov:
            return set()
        # 0.1.0b18: not for a row set to "Sluk med bekræft" on the level now – that one asks again instead.
        return set(ov) - self.confirm_entities()

    def confirm_entities(self) -> set[str]:
        """Devices whose row is "Sluk med bekræft" (sluk_bekraeft) on the active level."""
        level = self.data.get("active_level") or self.data.get("level")
        try:
            return {t["entity"] for rid, t in self.adv_rows().items() if self.cell(rid, level) == ACT_CONFIRM}
        except Exception:  # noqa: BLE001 - the rule is a nicety; never break the run
            _LOGGER.debug("Sparetilstand: confirm rows failed", exc_info=True)
            return set()

    @callback
    def _override_filter(self, event_data: Any) -> bool:
        if self._stopping or not self.data.get("on"):
            return False
        new, old = event_data.get("new_state"), event_data.get("old_state")
        if new is None or old is None or old.state != "off" or new.state in ("off", "unavailable", "unknown"):
            return False
        if event_data.get("entity_id") not in self._ov_watch:  # updated every run (cheap for every state change)
            return False
        ov = self.data.get("overstyret")
        return not (isinstance(ov, dict) and event_data.get("entity_id") in ov)

    @callback
    def _on_override(self, event: Event) -> None:
        ctx = event.context
        if ctx.id in self._own_ctx or (ctx.parent_id and ctx.parent_id in self._own_ctx):
            return  # Sparetilstand put it back itself
        e = event.data["entity_id"]
        try:
            pal = self.profile_al_entities()
        except Exception:  # noqa: BLE001
            pal = set()
        if e in pal:
            # 0.1.0b24: an Adaptive Lighting switch of a room whose light profile is in use: the profile wins (it stays
            # held, nothing is forgotten), so it is never "switched on from outside" – no on/off ping-pong.
            return
        if e in self.confirm_entities():
            self.request_run("override")  # 0.1.0b18: "Sluk med bekræft" asks again (warn.py) – no hand rule
            return
        ov = dict(self.data.get("overstyret") or {})
        ov[e] = {"t": time.time(), "person": bool(ctx.user_id)}
        self.data["overstyret"] = ov
        self.log(f"{e} er tændt {'i hånden' if ctx.user_id else 'udefra'} – den slukkes ikke igen i denne periode")
        self.logbook.on_override(e, ctx)  # 0.1.0b23
        self.save()
        self.request_run("override")

    @callback
    def _on_automation(self, event: Event) -> None:
        """Remember the runs of the "manual" automations (wall switches in HA): their lights count as by hand."""
        ent = str(event.data.get("entity_id") or "")
        if ent.startswith("automation.sparetilstand_"):
            now = time.time()
            if len(self._spar_ctx) > 300:
                self._spar_ctx = {k: t for k, t in self._spar_ctx.items() if now - t < 3600}
            self._spar_ctx[event.context.id] = now  # 0.1.0b24: our own YAML helpers are not "someone else"
        if "ambient" in ent:
            now = time.time()
            if len(self._ambient_ctx) > 300:
                self._ambient_ctx = {k: t for k, t in self._ambient_ctx.items() if now - t < 3600}
            self._ambient_ctx[event.context.id] = now  # 0.1.0b24: ambient lamps are never switched off by _dim
        if event.data.get("entity_id") not in (self.options.get(CONF_MANUAL_AUTOMATIONS) or []):
            return
        now = time.time()
        self._manual_ctx = {k: t for k, t in self._manual_ctx.items() if now - t < 900}
        self._manual_ctx[event.context.id] = now

    def manual_context(self, ctx: Any) -> bool:
        return bool(self._manual_ctx) and (ctx.id in self._manual_ctx or (ctx.parent_id or "") in self._manual_ctx)

    @callback
    def _on_service_call(self, event: Event) -> None:
        dom, srv = event.data.get("domain"), event.data.get("service")
        if (dom, srv) not in (("light", "turn_on"), ("scene", "turn_on"), ("adaptive_lighting", "apply")):
            return
        if not self.data["on"] or not (
            (self.data["light"] == LIGHT_DIM and self.options.get(CONF_DIM_AREAS)) or self.profile_rooms()
            or self.room_actions(self.data.get("active_level"))
        ):
            return
        if self._dim_timer:
            self._dim_timer()

        async def _later(_now: Any) -> None:
            self._dim_timer = None
            await self._dim()

        self._dim_timer = async_call_later(self.hass, 2, _later)

    def ambient_rooms(self) -> set[str]:
        """0.1.0b13: rooms whose ambient helpers the light part may switch off."""
        own = self.options.get(CONF_LIGHT_AMBIENT_ROOMS)
        if isinstance(own, list) and own:
            return set(own)
        return set(self.options.get(CONF_DIM_AREAS) or []) | set(self.profiles())

    def entity_area(self, entity_id: str) -> str | None:
        """The room of an entity: its own area, its device's area, else a room whose id or name is part of the
        entity id/name (helpers seldom have an area, e.g. input_boolean.ambient_kid1 -> kid1)."""
        ent = er.async_get(self.hass).async_get(entity_id)
        if ent is not None and ent.area_id:
            return ent.area_id
        if ent is not None and ent.device_id:
            dev = dr.async_get(self.hass).async_get(ent.device_id)
            if dev is not None and dev.area_id:
                return dev.area_id
        st = self.hass.states.get(entity_id)
        text = f"{entity_id.split('.', 1)[-1]} {(st.name if st else '') or ''}".lower()
        words = set(re.split(r"[^a-z0-9æøå]+", text))
        for area in ar.async_get(self.hass).async_list_areas():
            names = {area.id.lower(), (area.name or "").lower()}
            if any(n and (n in words or ("_" in n and n in text)) for n in names):
                return area.id
        return None

    def ambient_may_off(self, entity_id: str) -> bool:
        """0.1.0b13: an ambient helper in a room outside ambient_rooms() (bedroom, children's room) stays on; a helper
        without a room is global and is switched off as before."""
        area = self.entity_area(entity_id)
        return area is None or area in self.ambient_rooms()

    def dim_targets(self) -> list[str]:
        """Lights capped at svagt_procent now: with the light choice Svagt every lamp in the dim rooms (as before);
        0.1.0b10 room cells take a room out (normalt/preset/slukket) or put it in (svagt)."""
        base = self.dim_lights() if self.data["light"] == LIGHT_DIM else []
        ra = self.room_actions(self.data.get("active_level"))
        if not ra:
            return base
        rooms_dim = {a for a, act in ra.items() if act == ACT_DIM}
        others = set(ra) - rooms_dim
        drop = set(self.dim_lights(others)) if others else set()
        add = self.dim_lights(rooms_dim) if rooms_dim else []
        return [e for e in base if e not in drop] + [e for e in add if e not in base]

    def dim_lights(self, areas: set[str] | None = None) -> list[str]:
        o = self.options
        areas = set(o.get(CONF_DIM_AREAS, [])) if areas is None else areas
        if not areas:
            return []
        exclude = set(o.get(CONF_DIM_EXCLUDE, []))
        pat = o.get(CONF_DIM_EXCLUDE_PATTERN) or ""
        try:
            rx = re.compile(pat) if pat else None
        except re.error:
            rx = None
        ereg = er.async_get(self.hass)
        dreg = dr.async_get(self.hass)
        out = []
        for ent in ereg.entities.values():
            if ent.domain != "light" or ent.entity_id in exclude or (rx and rx.search(ent.entity_id)):
                continue
            area = ent.area_id
            if not area and ent.device_id:
                dev = dreg.async_get(ent.device_id)
                area = dev.area_id if dev else None
            if area in areas:
                out.append(ent.entity_id)
        return out

    async def _dim(self) -> None:
        """Lights an automation/script switched on or up after the mode started (never a person): in a room with
        a light profile only the profile's lamps may be on, at the profile's level; elsewhere (Svagt) every lamp is
        capped at svagt_procent."""
        d = self.data
        if not d["on"]:
            return
        since = float(d.get("light_since") or 0)
        # Claude AI 2026-12-08: a room switched on at the wall (input_boolean.spare_kontakt_<area>) keeps its
        # normal light - no capping and no switching off until the override ends.
        held = self.held_rooms()
        held_lights = set(self.lights_in_areas(held)) if held else set()
        rooms = set(self.profile_rooms()) - held
        prof = self.profiles()
        caps: dict[int, list[str]] = {}
        bcaps: dict[int, list[str]] = {}  # 0.1.0b24: capped at the scene's own brightness for that lamp (0-255)
        off: list[str] = []

        def _auto(st: Any) -> bool:
            return (st.context.parent_id is not None and st.context.user_id is None
                    and st.last_updated.timestamp() > since and not self.manual_context(st.context))

        targets = self.dim_targets()
        if targets:
            pct = int(self.number("svagt_procent"))
            room_lights = self._room_lights_cache(rooms)
            for e in targets:
                if e in room_lights or e in held_lights:
                    continue
                st = self.hass.states.get(e)
                if st is None or st.state != STATE_ON:
                    continue
                b = st.attributes.get("brightness")
                if isinstance(b, (int, float)) and b > round(pct * 255 / 100) + 3 and _auto(st):
                    caps.setdefault(pct, []).append(e)
        if rooms:
            exclude = set(self.options.get(CONF_DIM_EXCLUDE, []))
            pat = self.options.get(CONF_DIM_EXCLUDE_PATTERN) or ""
            try:
                rx = re.compile(pat) if pat else None
            except re.error:
                rx = None
            targets_by_room: dict[str, dict[str, dict[str, Any]]] = {}
            for e, area in self.lights_in_areas(rooms).items():
                if e in exclude or (rx and rx.search(e)):
                    continue
                st = self.hass.states.get(e)
                if st is None or st.state != STATE_ON or not _auto(st):
                    continue
                p = prof[area]
                if area not in targets_by_room:
                    targets_by_room[area] = self._scene_targets_for(area, p)
                tg = targets_by_room[area]
                allowed = self._expand(p["lys"]) | set(tg)
                if e in allowed:
                    b = st.attributes.get("brightness")
                    want = (tg.get(e) or {}).get("brightness")
                    lamp = (p.get("lamper") or {}).get(e) or {}
                    if isinstance(want, (int, float)) and want > 0:
                        # 0.1.0b24: the scene's own level for this lamp (as the light guard uses), not the room's %
                        if isinstance(b, (int, float)) and b > int(want) + 3:
                            bcaps.setdefault(int(want), []).append(e)
                    else:
                        pct = int(lamp["pct"]) if isinstance(lamp.get("pct"), (int, float)) else int(p["pct"])
                        if isinstance(b, (int, float)) and b > round(pct * 255 / 100) + 3:
                            caps.setdefault(pct, []).append(e)
                elif self.ambient_context(st.context):
                    continue  # 0.1.0b24: an ambient lamp the ambient automation switched on (e.g. night light)
                elif not isinstance(st.attributes.get("entity_id"), (list, tuple)) and not (self._expand([e]) & allowed):
                    off.append(e)  # a single lamp outside the profile (groups are never switched off)
        for pct, ids in caps.items():
            await self.call("light", "turn_on", {"entity_id": sorted(set(ids)), "brightness_pct": pct, "transition": 0},
                            check=False)
        for bri, ids in bcaps.items():
            await self.call("light", "turn_on", {"entity_id": sorted(set(ids)), "brightness": bri, "transition": 0},
                            check=False)
        if off:
            await self.call("light", "turn_off", {"entity_id": sorted(set(off)), "transition": 1}, check=False)

    def _scene_targets_for(self, area: str, p: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """0.1.0b24: the per-lamp targets of the room's preset scene ({} without a scene or targets)."""
        try:
            scene = self._room_scene(area, p)
            return (self.light_guard.scene_targets(scene) or {}) if scene else {}
        except Exception:  # noqa: BLE001 - a nicety: fall back to the profile's level
            _LOGGER.debug("Sparetilstand: scene targets for %s failed", area, exc_info=True)
            return {}

    def ambient_context(self, ctx: Any) -> bool:
        """0.1.0b24: the change came from an ambient light automation (an automation whose id has "ambient")."""
        if ctx is None or not self._ambient_ctx:
            return False
        return ctx.id in self._ambient_ctx or (ctx.parent_id or "") in self._ambient_ctx

    def _room_lights_cache(self, rooms: set[str]) -> set[str]:
        return set(self.lights_in_areas(rooms)) if rooms else set()

    # ------------------------------------------------------------------ savings
    def saved_watts(self) -> tuple[float, float]:
        """0.1.0b26: W saved now = per row that saves, its usual use minus what its meter shows (the same counting
        that gives the kr). Second value: the part of it from heat pumps whose heat is replaced by the other source."""
        w = wd = 0.0
        for v in self.row_watts().values():
            w += v["sparet_w"]
            if v.get("heat"):
                wd += v["sparet_w"]
        return round(w, 1), round(wd, 1)

    def kr_per_hour(self) -> float:
        w, wd = self.saved_watts()
        price = self.price_now()
        cop, dh = self.heat_costs()
        # Heat pumps count in full unless "the heat is replaced" is chosen (then that heat's cost is subtracted).
        return round(((w - wd) * E.effective_price(price, False, cop, dh) + wd * E.effective_price(price, True, cop, dh)) / 1000, 3)

    # ------------------------------------------------------------------ notification the day before
    def tomorrow_has_prices(self) -> bool:
        """Real prices for tomorrow (0.1.0b13: forecast guesses do not count)."""
        tomorrow = dt_util.now().date() + timedelta(days=1)
        tz = dt_util.get_default_time_zone()
        end = float(getattr(self, "real_end", 0.0) or 0.0)
        return any(datetime.fromtimestamp(x.s, tz).date() == tomorrow and x.e <= end for x in self.slots)

    def message_colour(self, day: str) -> str:
        """0.1.0b10: the colour of the highest level planned that day (the chosen level when picked by hand)."""
        colours = self.level_colours()
        lv = self.locked_level(day) or self.selected_level()
        if lv == LEVEL_AUTO:
            planned = [x["niveau"] for p in self.plan["perioder"] if p["dag"] == day for x in p.get("niveauer") or []]
            planned = [x for x in planned if x in colours]
            lv = max(planned, key=LEVELS.index) if planned else None
        return colours.get(lv or "", NOTIFY_COLOR)

    def build_message(self, day: str) -> tuple[str, str, list[dict[str, str]]] | None:
        pp = [p for p in self.plan["perioder"] if p["dag"] == day]
        if not pp:
            return None
        dyre = [p for p in self.plan["dyre"] if p["dag"] == day]
        limit = P.kr(self.number("pris_graense")).replace(",00", "")
        maks = P.kr(max([p["dag_maks"] for p in dyre] + [pp[0]["dag_maks"]]))
        kor = [p for p in pp if p["kor"]]
        auto = bool(self.data["auto"])
        times = []
        for p in pp:
            span = P.time_span(p["start"], p["slut"])
            times.append(span if span.startswith("hele dagen") else f"fra kl. {P.hhmm(p['start'])} til {P.hhmm(p['slut'])}")
        tider = " og ".join(times)
        dyr_tid = " og ".join(f"kl. {P.hhmm(p['start'])}–{P.hhmm(p['slut'])}" for p in dyre)
        lvl = self.locked_level(day) or self.selected_level()
        names = self.level_names()
        # 0.1.0b21: what each level does comes from the level table (the devices really chosen), not fixed words.
        dev = self.level_devices([x for x in self.levels()])
        if lvl == LEVEL_AUTO:
            parts = " · ".join(P.level_text(p["niveauer"], names) for p in kor or pp)
            used = [lv for lv in self.levels() if any(x["niveau"] == lv for p in (kor or pp) for x in p["niveauer"])]
            what = self.levels_diff_text(used, dev)
            niveau = f"automatisk efter prisen ({parts}){f'. {what}' if what else ''}"
        else:
            short = self._short_names(dev.get(lvl) or [])
            niveau = f"{names.get(lvl, lvl)}{f' ({short})' if short else ''}"
            if self.locked_level(day):
                niveau += " – låst for dagen"
        m = pp[0]["dag_min"]
        timer = (f"{m // 60} timer" + (f" og {m % 60} min" if m % 60 else "")) if m >= 60 else f"{m} min"
        head = f"I morgen bliver strømmen dyr: over {limit} kr {dyr_tid} (op til {maks} kr)."
        if kor and auto:
            msg = f"{head} Sparetilstand kører automatisk {tider}, niveau {niveau}."
            actions = [{"action": f"{ACTION_PREFIX}OK_{day}", "title": "OK"},
                       {"action": f"{ACTION_PREFIX}SPRING_{day}", "title": "Nej, ikke i morgen"}]
        elif kor:
            msg = f"{head} Sparetilstand kører {tider}, hvis du siger ja – niveau {niveau}."
            actions = [{"action": f"{ACTION_PREFIX}JA_{day}", "title": "Ja, følg planen"},
                       {"action": f"{ACTION_PREFIX}NEJ_{day}", "title": "Nej tak"}]
        else:
            if self.data["when"] == WHEN_TOP:
                msg = (f"Strømmen er over {limit} kr i morgen {dyr_tid} (op til {maks} kr), men ikke over "
                       f"{P.kr(self.number('altid_over'))} kr, så sparetilstand er ikke nødvendig.")
            else:
                msg = (f"Strømmen er over {limit} kr i morgen {dyr_tid} (op til {maks} kr). Det er kun {timer}, "
                       "så sparetilstand er ikke nødvendig.")
            actions = [{"action": f"{ACTION_PREFIX}TVING_{day}", "title": "Kør alligevel"},
                       {"action": f"{ACTION_PREFIX}OK_{day}", "title": "OK"}]
        if kor:
            msg += self.forecast_text() if self.forecast.get("dag") == day else ""
            tips = self.machine_suggestions()
            if tips:
                msg += f" Tip: {tips[0]['navn']} – {tips[0]['tekst'][0].lower()}{tips[0]['tekst'][1:]}."
        title = "Dyr strøm i morgen" if kor else "Strømpris i morgen"
        return title, msg, actions

    async def _maybe_notify(self, force: bool = False) -> None:
        d = self.data
        targets = self.options.get(CONF_NOTIFY) or []
        if not targets or not d.get("varsel"):
            return
        now = dt_util.now()
        day = (now.date() + timedelta(days=1)).isoformat()
        if not force and (d.get("notified_for") or NO_DAY) >= day:
            return
        if not force and self.simulating and (d.get("dry_notified_for") or NO_DAY) >= day:
            return  # 0.1.0b13: in dry run it is only written down once a day (and the real message is still sent later)
        if not force and now.hour < int(self.options.get(CONF_NOTIFY_AFTER, 13)):
            return
        if not self.tomorrow_has_prices():
            return
        built = self.build_message(day)
        if built is None:
            return
        title, msg, actions = built
        data = {
            "tag": "sparetilstand_i_morgen",
            "group": "sparetilstand",
            "notification_icon": NOTIFY_ICON,
            "notification_icon_color": "white",
            "color": self.message_colour(day),
            "actions": actions,
        }
        if self.options.get(CONF_NOTIFY_URL):
            data["url"] = self.options[CONF_NOTIFY_URL]
            data["clickAction"] = self.options[CONF_NOTIFY_URL]
        sent = False
        for target in targets:
            svc = target.split(".", 1)[1] if target.startswith("notify.") else target
            sent |= await self.call("notify", svc, {"title": title, "message": msg, "data": data}, check=False)
        if self.simulating:
            d["dry_notified_for"] = day
            self.log(f"(prøvekørsel) besked for {day}: {msg}")
            return
        if not sent:
            self.log(f"Beskeden for {day} kunne ikke sendes – prøver igen")
            return
        # 0.1.0b13: only a message that was really sent counts as sent.
        d["notified_for"] = day
        self.log(f"Besked for {day}: {msg}")

    # ------------------------------------------------------------------ repairs
    def configured_entities(self) -> list[str]:
        o = self.options
        out = [o.get(CONF_PRICE_ENTITY)]
        for part in self.parts.values():
            out += part.entities()
        out += self.extra_entities()
        return [e for e in dict.fromkeys(out) if e]

    def missing_entities(self) -> list[str]:
        reg = er.async_get(self.hass)
        return [e for e in self.configured_entities() if self.hass.states.get(e) is None and reg.async_get(e) is None]

    def _check_repairs(self) -> None:
        now = time.time()
        # Entities that are gone (deleted or renamed outside HA's registry). Only after a grace time: after a
        # restart some integrations load later than this one.
        missing = self.missing_entities() if now - self._start_t >= MISSING_GRACE_S else []
        issue = f"missing_entities_{self.entry.entry_id}"
        if missing:
            ir.async_create_issue(
                self.hass, DOMAIN, issue, is_fixable=True, is_persistent=False, severity=ir.IssueSeverity.WARNING,
                translation_key="missing_entities", translation_placeholders={"entities": ", ".join(missing)},
                data={"entry_id": self.entry.entry_id, "entities": missing},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue)
        # No prices for a while: the plan cannot start (and a running period ends at its planned end).
        since = float(self.data.get("no_price_since") or 0)
        issue = f"no_prices_{self.entry.entry_id}"
        if since and now - since >= PRICE_MISSING_ISSUE_S:
            ir.async_create_issue(
                self.hass, DOMAIN, issue, is_fixable=False, severity=ir.IssueSeverity.WARNING,
                translation_key="no_prices",
                translation_placeholders={"entity": str(self.options.get(CONF_PRICE_ENTITY) or "-")},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue)

    # ------------------------------------------------------------------ renamed entities
    @callback
    def _on_registry(self, event: Event) -> None:
        """An entity that is renamed in HA (new entity id) is followed: the settings, the light profiles and what
        is saved to put back are updated, so nothing is lost and nothing has to be set up again."""
        data = event.data
        old = data.get("old_entity_id")
        new = data.get("entity_id")
        if data.get("action") != "update" or not old or not new or old == new:
            return
        if old not in json.dumps({"o": self.options, "p": self.data.get("profiles"), "s": self.data["saved"]}):
            return
        self.task(self._follow_rename(old, new), "sparetilstand_rename")

    async def _follow_rename(self, old: str, new: str) -> None:
        async with self._lock:
            self.data["saved"] = replace_entity(self.data["saved"], old, new)
            self.data["profiles"] = replace_entity(self.data.get("profiles") or {}, old, new)
            self.log(f"{old} er omdøbt til {new} – opsætningen er rettet")
            await self.async_save_now()
        opts = replace_entity(dict(self.entry.options), old, new)
        if opts != dict(self.entry.options):
            # Reloads the integration with the new settings (the saved state above survives it).
            self.hass.config_entries.async_update_entry(self.entry, options=opts)
        else:
            self.options = {**self.entry.data, **self.entry.options}

    # ------------------------------------------------------------------ for the entities
    @callback
    def notify_entities(self) -> None:
        self._published_on = bool(self.data.get("on"))
        async_dispatcher_send(self.hass, f"{SIGNAL_UPDATE}_{self.entry.entry_id}")

    def light_blocked(self) -> bool:
        return not self.dry_run and bool(self.data["on"]) and self.data["light"] == LIGHT_OFF

    def screen_blocked(self) -> bool:
        return not self.dry_run and bool(self.data["on"]) and bool(self.matrix_row(self.data.get("active_level")).get("s"))

    def status_text(self) -> str:
        d = self.data
        now = time.time()
        kr = float(d.get("saved_today") or 0) if d.get("saved_today_date") == dt_util.now().date().isoformat() else 0.0
        sparet = f" · sparet ca. {P.kr(kr)} kr" if kr >= 0.01 else ""
        cur = nxt = None
        for p in self.plan["perioder"]:
            if not self.runs(p):
                continue
            if cur is None and P.ts(p["start"]) <= now < P.ts(p["slut"]):
                cur = p
            if nxt is None and P.ts(p["start"]) > now:
                nxt = p
        today = dt_util.now().date()
        tz = dt_util.get_default_time_zone()

        def _tomorrow(p: dict[str, Any]) -> str:
            return "i morgen " if datetime.fromisoformat(p["start"]).astimezone(tz).date() != today else ""

        if d["on"]:
            what = (f"sparer {P.time_span(cur['start'], cur['slut'])}" if cur
                    else "kører til strømmen er billig" if d.get("until_cheap") else "slået til")
            text = f"{self.level_name(d.get('active_level') or d['level'], d['level'] == LEVEL_AUTO)} · {what}{sparet}"
        elif nxt:
            text = f"Næste sparing {_tomorrow(nxt)}{P.time_span(nxt['start'], nxt['slut'])}{sparet}"
        else:
            coming = [p for p in self.plan["perioder"] if P.ts(p["slut"]) > now]
            if coming:
                p = coming[0]
                state = "ikke slået til" if p["kor"] else "ikke nødvendig"
                text = f"Dyrt {_tomorrow(p)}{P.time_span(p['start'], p['slut'])} · {state}{sparet}"
            else:
                text = f"Ingen dyre perioder{sparet}"
        pause = self.pause_text()
        if pause and not d["on"]:
            text = f"{pause}{sparet}"  # 0.1.0b21
        if self.dry_run:
            text = f"Prøvekørsel · {text}"
        return text[:255]

    def parts_list(self, estimates: bool = True) -> list[dict[str, Any]]:
        """Same shape as the YAML sensor.sparetilstand_dele 'dele' attribute (read by ha-power-save-card).
        0.1.0b3 adds the savings numbers per row (forventet_*/sparet_*/kilde/metode/aktiv)."""
        out = self._parts_rows()
        if estimates:
            for r in out:
                r.update(self.row_numbers(r["id"]))
        return out

    def _parts_rows(self) -> list[dict[str, Any]]:
        d = self.data
        on = bool(d["on"])
        saved = d["saved"]
        light = d["light"]
        pct = int(self.number("svagt_procent"))
        standby = int(self.number("standby_watt"))
        out: list[dict[str, Any]] = []
        st = ("Svagt nu" if light == LIGHT_DIM else "Tænder ikke selv nu") if on and light != LIGHT_NORMAL else ""
        out.append({
            "id": "lys", "navn": self.options.get("light_name") or "Lys i rummene", "ikon": "mdi:lightbulb-outline",
            "del": "l",
            "gor_lys": {"Normalt": "Kører normalt", "Svagt": f"Tænder svagt {pct} %", "Slukket": "Tænder ikke selv"},
            "info_lys": {"Normalt": "Lyset tænder og slukker som det plejer",
                         "Svagt": f"Lyset tænder højst {pct} %. Kontakter og appen virker som altid",
                         "Slukket": "Lyset tænder ikke af sig selv. Kontakter og appen virker som altid"},
            "status": st, "tone": "ok" if st else "",
        })
        if self.parts["pynt"].configured():
            st = "Slukket nu" if "pynt" in saved else ""
            out.append({"id": "pynt", "navn": self.options.get("decor_name") or "Pynt og udendørslys",
                        "ikon": "mdi:string-lights", "del": "p", "gor": "Slukkes",
                        "info": "Pyntens automatik holder pause", "status": st, "tone": "ok" if st else ""})
        if self.parts[PART_SCREEN].configured():
            st = ""
            if PART_SCREEN in saved:
                scr = self.options.get("screen_entities", [])
                st = "Slukket nu" if all((self.hass.states.get(e) and self.hass.states.get(e).state) != STATE_ON for e in scr) else "Tændt – er i brug"
            out.append({"id": "skaerm", "navn": self.options.get("screen_name") or "Skærm", "ikon": "mdi:monitor",
                        "del": "s", "gor": "Tænder ikke selv",
                        "info": "Slukkes, når ingen er der. Tryk på skærmen virker stadig",
                        "status": st, "tone": "ok" if st == "Slukket nu" else ""})
        hv = saved.get(PART_HEAT)
        for i, u in enumerate(self.options.get(CONF_HEAT_PUMPS, [])):
            st = ""
            rows = {r.get("id"): r for r in self.parts[PART_HEAT]._rows(hv)} if hv else {}  # noqa: SLF001
            row = rows.get(u[HP_CLIMATE])
            if row and hv.get("rs"):
                st = "Tænder igen – venter på at den svarer" if u[HP_CLIMATE] in hv["rs"].get("todo", []) else ""
            elif row:
                was_on = row.get("q") == STATE_ON if u.get("supply") else row.get("c") not in ("off", None)
                st = "Slukket nu" if was_on else "Var slukket i forvejen"
            name = u.get(HP_NAME) or (self.hass.states.get(u[HP_CLIMATE]).name if self.hass.states.get(u[HP_CLIMATE]) else u[HP_CLIMATE])
            out.append({"id": f"varme{i}", "navn": name, "ikon": "mdi:heat-pump-outline", "del": "v",
                        "gor": "Slukkes", "info": "Den anden varmekilde varmer i stedet", "status": st,
                        "tone": "ok" if st == "Slukket nu" else ""})
        if self.parts[PART_VENT].configured():
            row = self.matrix_row(d.get("active_level"))
            if PART_VENT in saved:
                st = self.parts[PART_VENT].status(saved[PART_VENT])
            elif on and row.get("e"):
                st = "Venter på en dyr time"
            else:
                st = ""
            vp = self.parts[PART_VENT]
            if vp.lowest_mode:
                lo = int(self.options.get(CONF_VENT_LOWEST, 1))
                gor = f"Laveste trin ({lo}) – går op ved høj CO2/fugt"
                info = "Kører normalt, når ventilationens egen boost/køl er i gang. Slukker aldrig"
            else:
                gor = "Ét trin ned i dyre timer"
                info = "Aldrig under det laveste trin. Kører normalt ved høj CO2/fugt"
            esc = int((saved.get(PART_VENT) or {}).get("esc", 0))
            out.append({"id": "ventilation", "navn": "Ventilation", "ikon": "mdi:fan", "del": "e",
                        "gor": gor, "info": info, "status": st,
                        "tone": "ok" if PART_VENT in saved and esc < 2 else ("wait" if st else "")})
        ex = saved.get(PART_EXHAUST)
        if self.parts[PART_EXHAUST].configured():
            if ex and ex.get("gp"):
                st = "På pause nu"
            elif ex:
                st = "Kører – sikkerheden kræver det"
            else:
                st = ""
            out.append({"id": "udsugning", "navn": self.options.get("exhaust_name") or "Udsugning",
                        "ikon": "mdi:fan-off", "del": "u", "gor": "Holder pause",
                        "info": "Kører alligevel, når sikkerheden kræver det", "status": st,
                        "tone": "ok" if ex and ex.get("gp") else ("wait" if st else "")})
        pl = saved.get(PART_PLUGS)
        waiting = [x.rstrip("*") for x in (pl or {}).get("wait", [])]
        printers = set(self.options.get(CONF_PRINTER_PLUGS, []))
        for e in self.plug_candidates():
            s = self.hass.states.get(e)
            p_ent = self.power_entity(e)
            pw = self.hass.states.get(p_ent).state if p_ent and self.hass.states.get(p_ent) else None
            if pl and e in pl.get("off", []):
                st = "Slukket nu"
            elif on and e in waiting:
                try:
                    st = f"Venter – i brug {round(float(pw))} W"
                except (TypeError, ValueError):
                    st = "Venter – i brug"
            elif pl and not (s and s.state == STATE_ON):
                st = "Var slukket i forvejen"
            elif pl:
                st = "Tændt"
            else:
                st = ""
            printer = e in printers
            out.append({"id": e, "navn": (s.name if s else e), "ikon": "mdi:printer-3d" if printer else
                        ((s.attributes.get("icon") if s else None) or "mdi:power-plug-outline"),
                        "del": "k", "gor": "Slukkes",
                        "info": "Kun når printeren ikke printer" if printer else f"Kun når det ikke er i brug (under {standby} W)",
                        "status": st, "tone": "ok" if st == "Slukket nu" else ("wait" if st.startswith("Venter") else "")})
        out += self.custom_rows()
        return out

    def custom_rows(self) -> list[dict[str, Any]]:
        """One row per custom part. "del" is "c" (not in the level matrix); "med" says on which levels it saves."""
        out = []
        on = bool(self.data["on"])
        for cp in self.custom_parts():
            st_obj = self.hass.states.get(cp.entity)
            unit = st_obj.attributes.get("unit_of_measurement") if st_obj else None
            status, tone = cp.status(self.data["saved"].get(cp.key), on)
            info = "Sættes tilbage, som den var, bagefter"
            if cp.cfg.get("restore_cheap"):
                h = float(cp.cfg.get("restore_max_h") or 6)
                info += f" – i den billigste time inden for {h:g} t".replace(".", ",")
                if cp.cfg.get("restore_by"):
                    info += f", senest kl. {str(cp.cfg['restore_by'])[:5]}"
            if cp.only_if_unchanged():
                info += ". Kun hvis ingen har ændret den imens"
            if cp.cfg.get("busy_entity"):
                info += ". Venter, mens den er i brug"
            if cp.cfg.get("auto_all"):
                info += ". I Automatisk på alle niveauer"
            if cp.cfg.get("no_power"):
                info += ". Bruger ingen strøm selv"
            out.append({
                "ingen_maaler_noedvendig": bool(cp.cfg.get("no_power")),
                "id": cp.key, "navn": cp.cfg.get("name") or (st_obj.name if st_obj else cp.entity),
                "ikon": cp.cfg.get("icon") or (st_obj.attributes.get("icon") if st_obj else None) or "mdi:tune-variant",
                "del": "c", "med": {lv: lv in cp.levels() for lv in self.levels()},
                "auto_alle": bool(cp.cfg.get("auto_all")),
                "entity_id": cp.entity, "vaerdi": cp.cfg.get("value"),
                "gor": custom_value_text(cp.domain, cp.cfg.get("value"), unit), "info": info,
                "status": status, "tone": tone,
            })
        return out

    def level_preview(self) -> dict[str, list[str]]:
        """What each level does, in plain words (for the options flow and the card)."""
        rows = self.parts_list(estimates=False)
        pct = int(self.number("svagt_procent"))
        out: dict[str, list[str]] = {}
        auto_row = self.auto_light_level()
        for lvl in self.levels():
            m = self.matrix_row(lvl)
            lines = []
            light = m.get("l", LIGHT_NORMAL)
            if light == LIGHT_DIM:
                lines.append(f"Lys: tænder højst {pct} %")
            elif light == LIGHT_OFF:
                lines.append("Lys: tænder ikke af sig selv")
            for r in rows:
                if r["del"] == "l":
                    continue
                inc = bool(r["med"].get(lvl)) if isinstance(r.get("med"), dict) else bool(m.get(r["del"]))
                if inc:
                    extra = " (kun i de dyreste timer)" if r["del"] == "e" else ""
                    lines.append(f"{r['navn']}: {str(r.get('gor') or 'Slukkes').lower()}{extra}")
            if self.data.get("level") == LEVEL_AUTO and lvl != auto_row:
                # 0.1.0b9: in Automatisk the light is the same on every level.
                lines = [x for x in lines if not x.startswith("Lys:")]
                auto_light = self.matrix_row(auto_row).get("l", LIGHT_NORMAL)
                if auto_light == LIGHT_DIM:
                    lines.insert(0, f"Lys: tænder højst {pct} % (samme i hele Automatisk)")
            out[lvl] = lines
        return out


def replace_entity(value: Any, old: str, new: str) -> Any:
    """A copy of value with the entity id old replaced by new (in strings, lists and dict keys/values)."""
    if isinstance(value, str):
        return new if value == old else value
    if isinstance(value, list):
        return [replace_entity(v, old, new) for v in value]
    if isinstance(value, dict):
        return {(new if k == old else k): replace_entity(v, old, new) for k, v in value.items()}
    return value


def area_names(hass: HomeAssistant, ids: list[str]) -> list[str]:
    reg = ar.async_get(hass)
    return [(reg.async_get_area(a).name if reg.async_get_area(a) else a) for a in ids]
