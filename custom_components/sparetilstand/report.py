"""0.1.0b23: the month report – what Sparetilstand saved per month (kr + kWh), the devices that saved the most, and
what is measured vs. not counted. Shown in the card and sent as a phone message on the 1st of the month (can be
switched off: switch.sparetilstand_maanedsrapport).

It uses 0.1.0b18's real savings: each device's running total (estimate.total = finished sessions + the open session +
the window after it, with what a fridge catches up afterwards subtracted and moved machines counted only by the price
difference). At the start of a month the totals are written down ("open"); the month's saving of a device is its total
now minus that. A total can go down, so a month can show a device with a small minus (shown as it is, not hidden).
"""

from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from . import estimate as E
from .const import CONF_NOTIFY, CONF_NOTIFY_URL, NOTIFY_COLOR
from .plan import kr

if TYPE_CHECKING:
    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

MONTHS = ("januar", "februar", "marts", "april", "maj", "juni", "juli", "august", "september", "oktober", "november",
          "december")
KEEP_MONTHS = 13
TOP = 5
RETRY_S = 3600.0  # 0.1.0b24: a month report that did not go out is tried again after this
SEND_FROM_HOUR = 9  # the message on the 1st is sent from 9 o'clock (not at midnight)
REPORT_ICON = "mdi:calendar-month-outline"
REPORT_TAG = "sparetilstand_maanedsrapport"
_ONE_DAY = timedelta(days=1)


def month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def month_name(key: str) -> str:
    """"december 2026" for "2026-12"."""
    try:
        y, m = key.split("-")
        return f"{MONTHS[int(m) - 1]} {int(y)}"
    except (ValueError, IndexError):
        return key


def day_text(d: date) -> str:
    return f"{d.day}. {MONTHS[d.month - 1]} {d.year}"


def _kwh(v: float) -> str:
    return kr(v).replace(",00", "")


def _join(names: list[str]) -> str:
    names = [n for n in names if n]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " og " + names[-1]


def build(key: str, rows: dict[str, dict[str, Any]], not_counted: list[str], since: str | None,
          until: str | None = None, done: bool = False) -> dict[str, Any]:
    """The report of one month from the per-device numbers {row: {navn, kwh, kr, maalt, beregnet}}."""
    lst = [{"id": r, **v} for r, v in rows.items() if abs(v["kr"]) >= 0.005 or abs(v["kwh"]) >= 0.0005]
    lst.sort(key=lambda x: (-x["kr"], -x["kwh"], x["navn"].lower()))
    total_kr = round(sum(x["kr"] for x in lst), 2)
    total_kwh = round(sum(x["kwh"] for x in lst), 3)
    meter_kr = round(sum(x["kr"] for x in lst if not x.get("beregnet")), 2)
    calc_kr = round(sum(x["kr"] for x in lst if x.get("beregnet")), 2)
    name = month_name(key)
    lines: list[str] = []
    if since:
        head = f"Fra {since} til {'slutningen af måneden' if done else 'nu'}"
    else:
        head = f"I {name}" if done else f"Indtil nu i {name}"
    if total_kr >= 0.005 or total_kwh >= 0.0005:
        lines.append(f"{head} har Sparetilstand sparet ca. {kr(total_kr)} kr ({_kwh(total_kwh)} kWh).")
    else:
        lines.append(f"{head} er der ikke sparet noget, der kan måles.")
    top = [x for x in lst if x["kr"] >= 0.005][:TOP]
    if top:
        lines.append("Mest sparet: " + _join([f"{x['navn']} {kr(x['kr'])} kr" for x in top]) + ".")
    if meter_kr >= 0.005 and calc_kr >= 0.005:
        lines.append(f"Målt med en rigtig måler: {kr(meter_kr)} kr. Regnet ud fra hvor kraftigt lamperne lyser: "
                     f"{kr(calc_kr)} kr.")
    elif calc_kr >= 0.005:
        lines.append("Alt er regnet ud fra hvor kraftigt lamperne lyser (ingen rigtig måler).")
    elif meter_kr >= 0.005:
        lines.append("Alt er målt med rigtige målere.")
    if not_counted:
        lines.append(f"Ikke talt med (ingen måler): {_join(not_counted)}.")
    return {
        "maaned": key, "navn": name, "fra": since, "til": until, "faerdig": done,
        "kr": total_kr, "kwh": total_kwh, "maalt_kr": meter_kr, "beregnet_kr": calc_kr,
        "enheder": [{"id": x["id"], "navn": x["navn"], "kr": round(x["kr"], 2), "kwh": round(x["kwh"], 3),
                     "maalt": bool(x.get("maalt")), "beregnet": bool(x.get("beregnet"))} for x in lst],
        "top": [{"navn": x["navn"], "kr": round(x["kr"], 2), "kwh": round(x["kwh"], 3)} for x in top],
        "ikke_maalt": list(not_counted), "linjer": lines,
    }


class MonthReport:
    """One per engine (engine.month)."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    # ------------------------------------------------------------------ storage
    @property
    def store(self) -> dict[str, Any]:
        m = self.engine.data.get("maaned")
        if not isinstance(m, dict):
            m = self.engine.data["maaned"] = {}
        m.setdefault("hist", [])
        return m

    def totals(self) -> dict[str, list[float]]:
        """Every device's running total [kWh, kr] (b18's real saving)."""
        return {r: list(E.total(a)) for r, a in (self.engine.est().get("acc") or {}).items()}

    def _names(self) -> dict[str, str]:
        try:
            rows = self.engine.parts_list(estimates=False)
        except Exception:  # noqa: BLE001
            rows = []
        return {r["id"]: re.sub(r"\s*\([^)]*\)\s*$", "", str(r.get("navn") or r["id"])).strip() or r["id"] for r in rows}

    def _rows(self, open_: dict[str, Any], now_tot: dict[str, list[float]]) -> tuple[dict[str, dict[str, Any]], list[str]]:
        e = self.engine
        names = self._names()
        try:
            srcs = e.row_sources()
        except Exception:  # noqa: BLE001
            srcs = {}
        rows: dict[str, dict[str, Any]] = {}
        for r, (k, x) in now_tot.items():
            o = open_.get(r) or [0.0, 0.0]
            src = srcs.get(r) or {}
            has = bool(src.get("ids"))
            try:
                calc = has and bool(e.calculated(src))
            except Exception:  # noqa: BLE001
                calc = False
            rows[r] = {"navn": names.get(r) or e.row_name(r), "kwh": round(k - float(o[0]), 4),
                       "kr": round(x - float(o[1]), 4), "maalt": has, "beregnet": calc}
        not_counted = []
        for r, v in srcs.items():
            if not v.get("ids") and v.get("fixed_w") is None and not e.no_power(r) and (r in names or r == "lys"):
                not_counted.append(names.get(r, r))
        return rows, not_counted

    # ------------------------------------------------------------------ every minute
    def tick(self, now: datetime | None = None) -> None:
        try:
            self._tick(now or dt_util.now())
        except Exception:  # noqa: BLE001 - the report must never break the run
            _LOGGER.exception("Sparetilstand: month report failed")

    def _tick(self, now: datetime) -> None:
        m = self.store
        key = month_key(now.date())
        if not m.get("cur"):
            # First time: count from today (the month so far was before the report existed).
            m.update(cur=key, open=self.totals(), fra=now.date().isoformat())
            self.engine.save()
            return
        if m["cur"] != key:
            self.close(key, now)
        self.maybe_send(now)

    def close(self, new_key: str, now: datetime) -> dict[str, Any]:
        """The month is over: keep its report and start the new month from the totals now."""
        m = self.store
        tot = self.totals()
        rows, nc = self._rows(m.get("open") or {}, tot)
        since = m.get("fra")
        rep = build(m["cur"], rows, nc, day_text(date.fromisoformat(since)) if since else None, done=True)
        hist = [h for h in m["hist"] if h.get("maaned") != rep["maaned"]] + [rep]
        m["hist"] = hist[-KEEP_MONTHS:]
        m.update(cur=new_key, open=tot, fra=None)
        self.engine.save()
        self.engine.log(f"Månedsrapport for {rep['navn']}: {kr(rep['kr'])} kr")
        return rep

    def current(self) -> dict[str, Any]:
        m = self.store
        key = m.get("cur") or month_key(dt_util.now().date())
        rows, nc = self._rows(m.get("open") or {}, self.totals())
        since = m.get("fra")
        first = since and date.fromisoformat(since).day != 1
        return build(key, rows, nc, day_text(date.fromisoformat(since)) if first else None)

    # ------------------------------------------------------------------ the message on the 1st
    @property
    def push_on(self) -> bool:
        return bool(self.engine.data.get("month_report", True))

    def maybe_send(self, now: datetime) -> None:
        """0.1.0b24: sent on the 1st from SEND_FROM_HOUR, or caught up on a later day of the month (Home Assistant was
        down on the 1st). Marked as sent only when it went out; a failed try is repeated after an hour."""
        m = self.store
        if not m["hist"] or not self.push_on or (now.day == 1 and now.hour < SEND_FROM_HOUR):
            return
        last = m["hist"][-1]
        if m.get("sendt") == last["maaned"] or last["maaned"] != month_key((now.replace(day=1) - _ONE_DAY).date()):
            return
        if self.engine.simulating or getattr(self, "_sending", False):
            return
        if time.time() - float(m.get("forsoegt") or 0) < RETRY_S:
            return
        m["forsoegt"] = time.time()
        self._sending = True
        self.engine.save()
        self.engine.task(self._send_once(last), "sparetilstand_month_report")

    async def _send_once(self, rep: dict[str, Any]) -> None:
        try:
            if await self.send(rep, ok_only=True):
                self.store["sendt"] = rep["maaned"]
                self.store.pop("forsoegt", None)
                self.engine.save()
        finally:
            self._sending = False

    def message(self, rep: dict[str, Any]) -> str:
        return " ".join(rep["linjer"][:3])

    async def send(self, rep: dict[str, Any] | None = None, ok_only: bool = False) -> Any:
        e = self.engine
        rep = rep or (self.store["hist"][-1] if self.store["hist"] else self.current())
        msg = self.message(rep)
        data = {"tag": REPORT_TAG, "group": "sparetilstand", "notification_icon": REPORT_ICON,
                "notification_icon_color": "white", "color": NOTIFY_COLOR}
        if e.options.get(CONF_NOTIFY_URL):
            data["url"] = data["clickAction"] = e.options[CONF_NOTIFY_URL]
        title = f"Sparetilstand i {rep['navn']}"
        ok = False
        for target in e.options.get(CONF_NOTIFY) or []:
            svc = target.split(".", 1)[1] if target.startswith("notify.") else target
            ok = await e.call("notify", svc, {"title": title, "message": msg, "data": data}, check=False) or ok
        e.log(("(prøvekørsel) " if e.simulating else "") + f"Månedsrapport: {msg}")
        if ok_only:
            return ok or not (e.options.get(CONF_NOTIFY) or [])  # no phones set up: nothing to send, counts as done
        return msg

    # ------------------------------------------------------------------ view
    def state(self) -> float:
        return self.current()["kr"]

    def view(self) -> dict[str, Any]:
        hist = list(reversed(self.store["hist"]))
        return {"denne_maaned": self.current(), "tidligere": hist, "push": self.push_on,
                "forklaring": "Det samme tal som Sparet i dag, lagt sammen for hele måneden. Enheder uden måler er "
                              "ikke talt med. Beskeden kommer den 1. i måneden og kan slås fra."}

