"""0.1.0b22 (forslag 8): "Start når det er billigst" for a dishwasher, washer or dryer row.

The user fills the machine and presses its start button, then presses "Start når det er billigst" in the card. The
plug is switched off, the cheapest unbroken stretch of the program length (default 2 hours) that ends before the
latest finish time (default 07.00) is found, and the plug is switched on again when that stretch starts. The machine
must stand ready, so it starts by itself when the power comes back.

Kept in the Store (data["machine_jobs"] = {row id: job}), so it survives a restart. Each run (every minute):
  * "ny"     the plug is switched off -> "venter"
  * "venter" the plug is switched on when the start time has come (also late, after a restart) -> "koerer". When the
             prices for tomorrow arrive, a cheaper start is looked for again. Switched on by a person while waiting:
             the plan is dropped (they started it themselves).
  * "koerer" the job is shown until the program should be done, then it is forgotten.
While a job exists, Sparetilstand itself never switches that plug (it is left out of the level table and anything
saved for it is forgotten, so the end of a period does not switch it on too early).
The last chosen program length and latest finish are kept per row (data["machine_cfg"]).
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util

from . import estimate as E
from . import plan as P
from .const import PART_PLUGS

_LOGGER = logging.getLogger(__name__)

DEFAULT_MINUTES = 120
DEFAULT_LATEST = "07:00"
MIN_MINUTES = 15
MAX_MINUTES = 12 * 60
HAND_GRACE_S = 120.0  # a plug that still reads "on" right after we switched it off is not a person
SWITCH_DOMAINS = ("switch", "input_boolean")
MACHINE_WORDS = ("opvask", "vaskemaskine", "vasker", "torretumbler", "tørretumbler", "tumbler", "torreskab",
                 "tørreskab", "dishwasher", "washer", "washing", "dryer")
NOT_MACHINE = ("koleskab", "køleskab", "fryser", "freezer", "fridge", "kaffe", "coffee", "kompressor")
ST_NEW, ST_WAIT, ST_RUN = "ny", "venter", "koerer"


def machine_icon(text: str) -> str:
    t = text.lower()
    if "opvask" in t or "dish" in t:
        return "mdi:dishwasher"
    if "tumbler" in t or "torre" in t or "tørre" in t or "dryer" in t:
        return "mdi:tumble-dryer"
    return "mdi:washing-machine"


def plan_icon(mdi: str) -> str:
    """The price graph's own small icon for the job."""
    return {"mdi:dishwasher": "dish", "mdi:tumble-dryer": "dry"}.get(mdi, "wash")


def latest_ts(hhmm: str, now: float, minutes: float, tz: Any) -> float:
    """The next time the clock shows `hhmm` that leaves room for the program (today, else tomorrow)."""
    try:
        h, m = (int(x) for x in str(hhmm).replace(".", ":").split(":")[:2])
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError
    except (TypeError, ValueError) as err:
        raise ValueError(f"Ukendt klokkeslæt: {hhmm}") from err
    base = datetime.fromtimestamp(now, tz).replace(hour=h, minute=m, second=0, microsecond=0)
    t = base.timestamp()
    if t < now + minutes * 60:
        t = (base + timedelta(days=1)).timestamp()
    return t


def clock(ts: float, tz: Any, now: float | None = None) -> str:
    """"kl. 02.15" (+ " i morgen" when it is another day)."""
    d = datetime.fromtimestamp(ts, tz)
    n = datetime.fromtimestamp(now if now is not None else time.time(), tz)
    day = "" if d.date() == n.date() else " i morgen" if d.date() == n.date() + timedelta(days=1) else f" den {d.day}/{d.month}"
    return f"kl. {d.strftime('%H.%M')}{day}"


class MachinesMixin:
    """Mixed into Engine (uses data, slots, cell_rows(), row_category(), custom_parts(), parts, call(), log())."""

    # ------------------------------------------------------------------ which rows
    def machine_jobs(self) -> dict[str, dict[str, Any]]:
        j = self.data.get("machine_jobs")
        if not isinstance(j, dict):
            j = self.data["machine_jobs"] = {}
        return j

    def _switch_rows(self) -> list[dict[str, Any]]:
        """Rows with one on/off device: own parts on a switch, and standby plugs."""
        out = []
        for r in self.cell_rows():
            ent = r.get("entity_id") if r["id"].startswith("custom_") else r["id"][5:] if r["id"].startswith("stik:") else None
            if ent and ent.split(".", 1)[0] in SWITCH_DOMAINS:
                out.append({**r, "entity_id": ent})
        return out

    def machine_row_ok(self, r: dict[str, Any]) -> bool:
        """A row that gets the button: in "Hvidevarer" or named like a machine – never a fridge, freezer or coffee maker."""
        text = f"{r.get('navn') or ''} {r.get('entity_id') or ''}".lower()
        if any(w in text for w in NOT_MACHINE):
            return False
        if any(w in text for w in MACHINE_WORDS):
            return True
        try:
            return self.row_category(r)[0] == "hvidevarer"
        except Exception:  # noqa: BLE001 - categories are a nicety
            return False

    def machine_rows(self) -> list[dict[str, Any]]:
        return [r for r in self._switch_rows() if self.machine_row_ok(r)]

    def machine_cfg(self, row: str) -> dict[str, Any]:
        c = (self.data.get("machine_cfg") or {}).get(row) or {}
        return {"varighed_min": int(c.get("varighed_min") or DEFAULT_MINUTES), "senest": str(c.get("senest") or DEFAULT_LATEST)}

    # ------------------------------------------------------------------ the cheapest stretch
    def _horizon(self) -> float:
        return max((float(s.e) for s in self.slots), default=0.0)

    def _other_machine_windows(self, exclude_row: str | None = None) -> list[tuple[float, float]]:
        return [
            (float(j["start"]), float(j["slut"]))
            for r, j in self.machine_jobs().items()
            if r != exclude_row and j.get("status") in (ST_NEW, ST_WAIT, ST_RUN) and j.get("start") and j.get("slut")
        ]

    def _best(self, now: float, latest: float, dur: float, exclude_row: str | None = None) -> tuple[float, float] | None:
        end = min(latest, self._horizon())
        if end - now < dur:
            return None
        avoid = self._other_machine_windows(exclude_row)
        return E.best_start(self.slots, now, end, dur, step=900.0, avoid=avoid or None)

    def _price_now_for(self, now: float, dur: float) -> float | None:
        return E.average_price(self.slots, now, now + dur)

    # ------------------------------------------------------------------ start / cancel (services, card)
    async def start_cheapest(self, row: str, minutes: float | None = None, latest: str | None = None) -> dict[str, Any]:
        r = next((x for x in self._switch_rows() if x["id"] == row), None)
        if r is None:
            raise ValueError("Den række kan ikke startes senere (den skal have ét stik, der kan tændes og slukkes)")
        old = self.machine_jobs().get(row)
        if isinstance(old, dict) and old.get("status") == ST_RUN:
            # 0.1.0b24: a second press while the program runs changes nothing (it must never cut the plug)
            self.log(f"{old.get('navn') or row}: programmet kører allerede – intet ændret")
            return self.machine_job_view(row, old)
        cfg = self.machine_cfg(row)
        minutes = float(minutes) if minutes else float(cfg["varighed_min"])
        if not MIN_MINUTES <= minutes <= MAX_MINUTES:
            raise ValueError("Programmet skal vare mellem 15 minutter og 12 timer")
        latest = latest or cfg["senest"]
        tz = dt_util.get_default_time_zone()
        now = time.time()
        dur = minutes * 60
        last = latest_ts(latest, now, minutes, tz)
        best = self._best(now, last, dur, exclude_row=row)
        if best is None:
            if self._horizon() < now + dur:
                raise ValueError("Der er ingen elpriser for den tid endnu – prøv igen senere")
            raise ValueError(f"Der er ikke tid nok til programmet før {clock(last, tz, now)}")
        start = best[0]
        cur = self._price_now_for(now, dur)
        job = {"entity": r["entity_id"], "navn": r.get("navn") or r["entity_id"],
               "ikon": machine_icon(f"{r.get('navn')} {r['entity_id']}"), "start": start, "slut": start + dur,
               "senest": last, "varighed": dur, "pris": round(best[1], 3),
               "pris_nu": round(cur, 3) if cur is not None else None, "status": ST_NEW, "lavet": now,
               "horisont": self._horizon()}
        self.machine_jobs()[row] = job
        mc = dict(self.data.get("machine_cfg") or {})
        mc[row] = {"varighed_min": int(minutes), "senest": latest}
        self.data["machine_cfg"] = mc
        self.log(f"{job['navn']}: starter når strømmen er billigst – {clock(start, tz, now)} "
                 f"(færdig senest {clock(last, tz, now)})")
        self.save()
        self.request_run("billigst")
        return self.machine_job_view(row, job)

    async def cancel_cheapest(self, row: str, start_now: bool = False, by: str = "kort") -> None:
        job = self.machine_jobs().pop(row, None)
        if job is None:
            raise ValueError("Der er ingen planlagt start for den række")
        self.log(f"{job['navn']}: planlagt start annulleret ({by})" + (" – tændt nu" if start_now else ""))
        self.save()
        if start_now:
            await self.call("homeassistant", "turn_on", {"entity_id": job["entity"]})
        self.request_run("billigst annulleret")

    # ------------------------------------------------------------------ every run
    async def machines_step(self) -> None:
        jobs = self.machine_jobs()
        if not jobs:
            return
        now = time.time()
        tz = dt_util.get_default_time_zone()
        for row, j in list(jobs.items()):
            ent = j.get("entity")
            st = self.hass.states.get(ent) if ent else None
            state = st.state if st else None
            status = j.get("status")
            if status == ST_NEW and now >= float(j["start"]) - 60:
                j["status"] = status = ST_WAIT  # the cheapest time is now: no need to switch it off first
            elif status == ST_NEW:
                real = not self.simulating
                if await self.call("homeassistant", "turn_off", {"entity_id": ent}):
                    j["status"] = status = ST_WAIT
                    j["slukket_t"] = now
                    j["real_off"] = real  # 0.1.0b24: switched off for real -> it is switched on for real
            if status == ST_WAIT:
                if state == "off":
                    j["set_slukket"] = True
                elif (state == "on" and j.get("set_slukket") and not self.dry_run
                      and now - float(j.get("slukket_t") or 0) > HAND_GRACE_S):
                    jobs.pop(row, None)
                    self.log(f"{j['navn']} er tændt i hånden – den planlagte start er droppet")
                    continue
                self._machine_replan(row, j, now, tz)
                if now >= float(j["start"]):
                    if await self._machine_on(j, ent):
                        j["status"] = ST_RUN
                        j["startet"] = now
                        late = now > float(j["start"]) + 600
                        j["slut"] = max(float(j["slut"]), now + float(j["varighed"])) if late else float(j["slut"])
                        self.log(f"{j['navn']} er tændt – programmet kan køre" + (" (senere end planlagt)" if late else ""))
            elif status == ST_RUN and now >= float(j["slut"]):
                jobs.pop(row, None)
                self.log(f"{j['navn']}: programmet skulle være færdigt nu")
        self.save()

    async def _machine_on(self, j: dict[str, Any], ent: str) -> bool:
        """0.1.0b24: switch the plug on. A plug that was switched off for real is switched on for real, also when a
        dry run was started meanwhile (else the job says "running" while the plug stays off). The call is read back
        (verify.py) and repeated if the plug does not follow."""
        if j.get("real_off") and self.dry_run:
            prev, self._real_task = self._real_task, asyncio.current_task()
            try:
                return await self.call("homeassistant", "turn_on", {"entity_id": ent})
            finally:
                self._real_task = prev
        return await self.call("homeassistant", "turn_on", {"entity_id": ent})

    def _machine_replan(self, row: str, j: dict[str, Any], now: float, tz: Any) -> None:
        """New prices (tomorrow's arrive in the afternoon): look again for a cheaper start, unless it is about to start."""
        hz = self._horizon()
        if hz <= float(j.get("horisont") or 0) + 1 or float(j["start"]) - now < 900:
            return
        j["horisont"] = hz
        best = self._best(now, float(j["senest"]), float(j["varighed"]), exclude_row=row)
        if best is None or best[1] >= float(j.get("pris") or 1e9) - 0.005 or abs(best[0] - float(j["start"])) < 60:
            return
        j.update(start=best[0], slut=best[0] + float(j["varighed"]), pris=round(best[1], 3))
        self.log(f"{j['navn']}: nye priser – starter nu {clock(best[0], tz, now)} i stedet")

    def machines_filter(self, on: bool, wanted: dict[str, bool]) -> None:
        """Leave the plugs of planned machines alone: never switched by the level table, nothing put back later."""
        jobs = self.machine_jobs()
        if not jobs:
            return
        d = self.data
        ents = {j.get("entity") for j in jobs.values()}
        for cp in self.custom_parts():
            if cp.entity in ents:
                wanted[cp.key] = False
                saved = d["saved"].get(cp.key)
                if saved is not None and not saved.get("_restoring"):
                    d["saved"].pop(cp.key, None)
        plugs = [e for e in ents if e in set(self.plug_candidates())]
        if plugs:
            sel = self._sel.get(PART_PLUGS)
            if wanted.get(PART_PLUGS):
                left = (set(self.plug_candidates()) if sel is None else set(sel)) - set(plugs)
                self._sel[PART_PLUGS] = left
                wanted[PART_PLUGS] = on and bool(left)
            part = self.parts.get(PART_PLUGS)
            saved = d["saved"].get(PART_PLUGS)
            if part is not None and saved is not None:
                for e in plugs:
                    if part.saved_state(saved, e) is not None:
                        saved = part.forget(saved, e)
                d["saved"][PART_PLUGS] = saved

    # ------------------------------------------------------------------ for the card and the price graph
    def machine_job_view(self, row: str, j: dict[str, Any]) -> dict[str, Any]:
        tz = dt_util.get_default_time_zone()
        now = time.time()
        start, end = float(j["start"]), float(j["slut"])
        iso = lambda t: datetime.fromtimestamp(t, tz).isoformat()
        if j.get("status") == ST_RUN:
            text = f"Tændt – færdig ca. {clock(end, tz, now)}"
        else:
            text = f"Starter {clock(start, tz, now)} og er færdig ca. {clock(end, tz, now)}"
            pn, pb = j.get("pris_nu"), j.get("pris")
            if pn is not None and pb is not None and pn - pb >= 0.05:
                text += f". Strømmen koster da {P.kr(pb)} kr pr. kWh mod {P.kr(pn)} kr nu"
        return {"del": row, "navn": j.get("navn"), "ikon": j.get("ikon"), "plan_ikon": plan_icon(j.get("ikon") or ""),
                "entity_id": j.get("entity"), "status": j.get("status"), "start": iso(start), "slut": iso(end),
                "senest": iso(float(j["senest"])), "varighed_min": round(float(j["varighed"]) / 60),
                "pris": j.get("pris"), "pris_nu": j.get("pris_nu"), "tekst": text}

    def machine_jobs_view(self) -> list[dict[str, Any]]:
        out = [self.machine_job_view(r, j) for r, j in self.machine_jobs().items()]
        return sorted(out, key=lambda x: x["start"])

    def machines_card(self) -> dict[str, Any]:
        """{row id: {kan, job, varighed_min, senest}} for the rows that get the button."""
        jobs = self.machine_jobs()
        out = {}
        for r in self.machine_rows():
            j = jobs.get(r["id"])
            out[r["id"]] = {**self.machine_cfg(r["id"]), "job": self.machine_job_view(r["id"], j) if j else None}
        return out
