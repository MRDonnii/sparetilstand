"""0.1.0b24: suggestions – new devices worth adding (b24 point 2) and price limits for the levels (b24 point 3).

Point 2: once a week every energy/power meter (real meters and Powercalc) is read from the recorder's hourly
statistics for the last DAYS_USE days and held against the price of each hour. A meter is only looked at when it
belongs to something Sparetilstand can switch (a switch/light/fan on the same device, the Powercalc source entity or
the same name), and only when that is not on the list already and not under "Rør aldrig disse". Each suggestion has
the saving per year, the recommended action, a category and a kind; the card shows "Tilføj" / "Afvis".

Safety rules (KIND_*): fridge/freezer, network, alarm and PC/console are never plain "Sluk" – at most "Sluk med
bekræft" (asks while in use, switches off only when idle; a fridge at most one hour at a time). Washing machine,
dishwasher and dryer get "Start når strømmen er billigst" (the machine start-time tips), never "Sluk". Devices that
stand and use power all the time (HIGH_STANDBY_W and more) are shown in their own section.

Point 3: from the hourly prices of the last DAYS_PRICE days the limit of each level is the price that only the top
X % most expensive hours reach (TOPS, e.g. 10/5/2 % with three levels), with "Brug forslaget".

Storage (the engine's Store): data["forslag_b24"] = {"t": last analysis (epoch s), "liste": [...], "graenser": {...},
"afvist": [entity ids], "status": text}. Everything here is read only except add/dismiss/apply (from the card).
"""

from __future__ import annotations

import logging
import math
import re
import time
from datetime import timedelta
from typing import Any

from .categories import DEFAULT_CATEGORIES, fold
from .categories import suggest as suggest_category

_LOGGER = logging.getLogger(__name__)

WEEK_S = 7 * 86400
DAYS_USE = 21  # days of meter history per analysis
DAYS_PRICE = 90  # days of prices for the limit suggestion ("de sidste måneder")
MIN_DAYS = 7  # fewer days of data: no suggestion for that meter
MIN_KR_YEAR = 20.0  # a suggestion must save at least this per year
HIGH_STANDBY_W = 10.0  # uses at least this all the time -> the "high standby" section
ON_W = 0.5  # an hour below this counts as "off"
MAX_LIST = 12  # suggestions shown per section
CTRL_DOMAINS = ("switch", "light", "fan")
FRIDGE_MAX_OFF_MIN = 60.0
# Share (%) of the most expensive hours each level is used in, per number of levels.
TOPS: dict[int, list[float]] = {1: [10], 2: [10, 4], 3: [10, 5, 2], 4: [10, 5, 2, 1], 5: [10, 6, 3, 1.5, 0.5]}

KIND_FRIDGE = "kol_frys"
KIND_NET = "netvaerk"
KIND_ALARM = "alarm"
KIND_PC = "pc"
KIND_MACHINE = "maskine"
KIND_OTHER = "andet"
KIND_NAMES = {KIND_FRIDGE: "Køl og frys", KIND_NET: "Netværk", KIND_ALARM: "Alarm", KIND_PC: "PC og spil",
              KIND_MACHINE: "Hvidevare", KIND_OTHER: "Andet"}
# Checked in this order; the first hit wins. Words of 3 letters or less must stand alone.
KIND_WORDS: list[tuple[str, tuple[str, ...]]] = [
    (KIND_FRIDGE, ("koleskab", "fryser", "frys", "fridge", "freezer", "vinkoler", "kummefryser", "kolefryse")),
    (KIND_ALARM, ("alarm", "ajax", "trueguard", "sirene", "siren", "brandalarm", "roegalarm")),
    (KIND_NET, ("router", "modem", "netvaerk", "network", "krydsfelt", "unifi", "usw", "udm", "poe", "mesh",
                "fiber", "ap", "switch_netvaerk", "accesspoint")),
    (KIND_PC, ("pc", "computer", "server", "workstation", "nas", "unraid", "imac", "mac", "laptop", "kiosk",
               "desktop", "playstation", "ps4", "ps5", "xbox", "nintendo", "konsol", "console", "gaming")),
    (KIND_MACHINE, ("opvask", "vaskemaskine", "vasker", "torretumbler", "tumbler", "torreskab", "dishwasher",
                    "washer", "washing", "dryer")),
]
# The recommended action per kind: (cell action, text shown, guard for add_device)
ACT_START_CHEAP = "start_billigst"
ACTIONS: dict[str, tuple[str, str, dict[str, Any]]] = {
    KIND_FRIDGE: ("sluk_bekraeft", "Sluk med bekræft – højst 1 time ad gangen", {"max_slukket_min": FRIDGE_MAX_OFF_MIN}),
    KIND_NET: ("sluk_bekraeft", "Sluk med bekræft", {}),
    KIND_ALARM: ("sluk_bekraeft", "Sluk med bekræft", {}),
    KIND_PC: ("sluk_bekraeft", "Sluk kun når den ikke bruges", {}),
    KIND_MACHINE: (ACT_START_CHEAP, "Start når strømmen er billigst", {}),
    KIND_OTHER: ("sluk", "Sluk i de dyre timer", {}),
}
SUFFIXES = ("_power", "_energy", "_energi", "_effekt", "_forbrug", "_consumption")
# Never suggested: meters that are not a load (returned/solar/estimates), car charging (EV Ledger's job) and heat,
# ventilation, pumps and other house technics (their own parts or simply never off).
EXCLUDE_WORDS = (
    "returned", "export", "produced", "produktion", "solar", "solcelle", "inverter", "estimated", "estimat",
    "forventet", "forecast", "prognose",
    "charger", "lader", "ladeboks", "wallbox", "charging", "zaptec", "easee", "monta", "tesla", "elbil",
    "dantherm", "ventilation", "udsugning", "calefa", "fjernvarme", "varmepumpe", "heatpump", "qlima", "aircon",
    "klima", "pool", "pumpe", "pump", "braendeovn", "kedel", "boiler", "vandvarmer", "varmtvand", "gulvvarme",
    "radiator", "termostat", "thermostat", "varmekabel", "frostsikring",
)
# A lamp is only suggested when it is decoration (room lights are the light part's job, and a lamp in use is on).
DECOR_WORDS = ("jul", "pynt", "lyskaede", "kaede", "projektor", "juletrae", "stjerne", "dekoration", "lyslenke",
               "lysslange", "string")


def _hit(words: tuple[str, ...], *texts: Any, short_alone: bool = True) -> bool:
    text = _words(" ".join(str(t or "").replace("_", " ") for t in texts))
    joined = text.replace(" ", "")
    return any((short_alone and len(w) <= 3 and f" {w} " in text) or ((len(w) > 3 or not short_alone) and w in joined)
               for w in words)


def allowed(meter_id: str, ctrl_id: str, name: str | None) -> bool:
    """False for what is never suggested (EXCLUDE_WORDS; a lamp that is not decoration) (pure)."""
    if _hit(EXCLUDE_WORDS, meter_id, ctrl_id, name):
        return False
    return not (ctrl_id.startswith("light.") and not _hit(DECOR_WORDS, ctrl_id, name, short_alone=False))


# ---------------------------------------------------------------------------------------------------- pure helpers
def _words(text: str) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", fold(text)).strip() + " "


def kind_of(*texts: Any) -> str:
    """The kind of a device from its names/ids (pure)."""
    text = _words(" ".join(str(t or "").replace("_", " ") for t in texts))
    joined = text.replace(" ", "")
    for kind, words in KIND_WORDS:
        for w in words:
            w2 = w.replace("_", "")
            if (len(w) <= 3 and f" {w} " in text) or (len(w) > 3 and (w2 in joined or f" {w} " in text)):
                return kind
    return KIND_OTHER


def action_for(kind: str, domain: str = "switch") -> tuple[str, str, dict[str, Any]]:
    """The recommended action for a kind. A light is never one of the careful kinds' devices, so it is plain off."""
    act = ACTIONS.get(kind, ACTIONS[KIND_OTHER])
    if act[0] == "sluk_bekraeft" and domain not in ("switch", "light", "fan"):
        return ACTIONS[KIND_OTHER]  # not reachable for the domains suggested; kept for safety
    return act


def percentile(values: list[float], pct: float) -> float:
    """Linear percentile (0-100) of a list; 0.0 for an empty list."""
    if not values:
        return 0.0
    v = sorted(values)
    k = (len(v) - 1) * max(0.0, min(100.0, pct)) / 100
    lo, hi = math.floor(k), math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def hourly_use(rows: list[dict[str, Any]], kind: str) -> dict[int, float]:
    """kWh per hour (key: the hour's start, epoch s) from recorder statistics rows: energy meters by the change of
    "sum" from one hour to the next (a drop = a meter reset, skipped), power meters by "mean" (W)."""
    out: dict[int, float] = {}
    prev: float | None = None
    prev_t: int | None = None
    for r in rows:
        t = _start(r.get("start"))
        if t is None:
            continue
        if kind == "energy":
            s = r.get("sum")
            if s is None:
                prev = None
                continue
            s = float(s)
            if prev is not None and prev_t is not None and t - prev_t == 3600 and s >= prev:
                out[t] = s - prev
            prev, prev_t = s, t
        else:
            m = r.get("mean")
            if m is not None and float(m) >= 0:
                out[t] = float(m) / 1000
    return out


def _start(v: Any) -> int | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v / 1000 if v > 1e11 else v)
    try:
        return int(v.timestamp())
    except AttributeError:
        return None


def hourly_prices(rows: list[dict[str, Any]]) -> dict[int, float]:
    """Price per hour from the price sensor's statistics ("mean", else "state")."""
    out: dict[int, float] = {}
    for r in rows:
        t = _start(r.get("start"))
        v = r.get("mean") if r.get("mean") is not None else r.get("state")
        if t is None or v is None:
            continue
        try:
            out[t] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def expensive_limit(prices: dict[int, float], limit: float) -> float:
    """The price from which an hour counts as expensive: the level 1 limit, unless that is reached in fewer than 3 %
    of the hours (then the top 10 %)."""
    vals = list(prices.values())
    if not vals:
        return limit
    if limit > 0 and sum(1 for v in vals if v >= limit) >= 0.03 * len(vals):
        return limit
    return percentile(vals, 90)


def analyse(use: dict[int, float], prices: dict[int, float], limit: float, kind: str,
            busy_w: float = 15.0) -> dict[str, Any] | None:
    """What a device uses and what it would save per year with the recommended action (pure).

    - standby_w: what it uses in the quiet hours (10th percentile of the hourly use) – only when it is on in at least
      90 % of the hours, else 0.
    - "sluk" / "sluk_bekraeft": in the expensive hours it is switched off when it is not in use (hourly use under the
      in-use limit, which is set above its own standby): those hours' use is saved.
    - machines and fridges move their use to a cheap hour: the saving is the moved kWh times the difference between
      the expensive hours' price and a cheap hour (25th percentile); a fridge at most one hour a day.
    """
    hours = sorted(h for h in use if h in prices)
    if len(hours) < MIN_DAYS * 24:
        return None
    days = len(hours) / 24
    year = 365 / days
    watts = [use[h] * 1000 for h in hours]
    on_share = sum(1 for w in watts if w >= ON_W) / len(watts)
    standby = percentile(watts, 10) if on_share >= 0.9 else 0.0
    exp = [h for h in hours if prices[h] >= limit]
    all_p = [prices[h] for h in hours]
    mean_p = sum(all_p) / len(all_p)
    cheap = percentile(all_p, 25)
    mean_exp = sum(prices[h] for h in exp) / len(exp) if exp else 0.0
    exp_kwh = sum(use[h] for h in exp)
    act, _txt, _g = action_for(kind)
    busy = max(busy_w, standby * 1.3 + 3)
    if act in (ACT_START_CHEAP,) or kind == KIND_FRIDGE:
        moved = exp_kwh
        if kind == KIND_FRIDGE:
            moved = min(exp_kwh, days * (sum(watts) / len(watts)) / 1000)  # at most one hour's use a day
        kwh = moved
        kr = max(0.0, moved * (mean_exp - cheap))
    else:
        idle = [h for h in exp if use[h] * 1000 < busy]
        kwh = sum(use[h] for h in idle)
        kr = sum(use[h] * prices[h] for h in idle)
    return {
        "dage": round(days, 1),
        "standby_w": round(standby, 1),
        "brug_kwh_aar": round(sum(use[h] for h in hours) * year, 1),
        "dyre_kwh_aar": round(exp_kwh * year, 1),
        "dyre_timer_aar": round(len(exp) * year),
        "kwh_aar": round(kwh * year, 1),
        "kr_aar": round(kr * year),
        "standby_kr_aar": round(standby / 1000 * 8760 * mean_p),
        "i_brug_over_w": round(busy, 1),
    }


def find_candidates(meters: list[dict[str, Any]], ctrls: dict[str, dict[str, Any]], skip: set[str]) -> dict[str, dict[str, Any]]:
    """Meters that belong to something Sparetilstand can switch (pure).

    meters: [{"entity_id", "kind": "energy"|"power", "unique_id", "device_id", "source"}] (self use already left out)
    ctrls:  {entity_id: {"device_id", "unique_id", "name"}} – switchable entities (switch/light/fan, no config/diagnostic
            entities, no groups)
    skip:   entities that must not be suggested (on the list, "Rør aldrig", dismissed)
    A meter with "used": True is measured by a row already: what it belongs to is not suggested either.
    Returns {controllable entity: {"meter", "kind"}}; an energy meter wins over a power meter."""
    by_dev: dict[str, list[str]] = {}
    for e, c in ctrls.items():
        if c.get("device_id"):
            by_dev.setdefault(c["device_id"], []).append(e)
    out: dict[str, dict[str, Any]] = {}
    blocked: set[str] = set()
    for m in meters:
        target = None
        src = m.get("source")
        if src and src in ctrls:
            target = src
        elif m.get("device_id") and by_dev.get(m["device_id"]):
            same = by_dev[m["device_id"]]
            if len(same) == 1:
                target = same[0]
            else:
                ch = _channel(m.get("unique_id"))
                hit = [e for e in same if ch and str(ctrls[e].get("unique_id") or "") == ch]
                target = hit[0] if len(hit) == 1 else None
        if target is None:
            obj = m["entity_id"].split(".", 1)[1]
            for suf in SUFFIXES:
                if obj.endswith(suf):
                    base = obj[: -len(suf)]
                    for dom in CTRL_DOMAINS:
                        if f"{dom}.{base}" in ctrls:
                            target = f"{dom}.{base}"
                            break
                    break
        if target is None:
            continue
        if m.get("used"):
            blocked.add(target)
            continue
        if target in skip or not allowed(m["entity_id"], target, ctrls[target].get("name")):
            continue
        old = out.get(target)
        if old is None or (old["kind"] == "power" and m["kind"] == "energy"):
            out[target] = {"meter": m["entity_id"], "kind": m["kind"]}
    return {k: v for k, v in out.items() if k not in blocked}


def _channel(uid: Any) -> str:
    uid = str(uid or "")
    head, sep, tail = uid.rpartition("-")
    return head if sep and head and re.search(r"power|effekt|energy|energi", tail) else ""


def build(cands: dict[str, dict[str, Any]], series: dict[str, dict[int, float]], prices: dict[int, float],
          limit: float, busy_w: float) -> list[dict[str, Any]]:
    """One suggestion per candidate worth it, most saved first (pure). cands values carry "name", "area" (name),
    "meter", "kind" (meter kind) and optionally "machine_meter" (a power meter for the start-time tips)."""
    out = []
    for ent, c in cands.items():
        use = series.get(c["meter"])
        if not use:
            continue
        dev_kind = kind_of(c.get("name"), ent, c.get("meter"))
        res = analyse(use, prices, limit, dev_kind, busy_w)
        if res is None:
            continue
        act, txt, guard = action_for(dev_kind, ent.split(".", 1)[0])
        high = res["standby_w"] >= HIGH_STANDBY_W and dev_kind != KIND_FRIDGE  # a fridge's steady use is its job
        if res["kr_aar"] < MIN_KR_YEAR and not high:
            continue
        if act == ACT_START_CHEAP and not c.get("machine_meter"):
            continue  # the start-time tips need a power meter
        cat = suggest_category("egne", c.get("name") or "", ent, c.get("area"))
        out.append({
            "entity_id": ent,
            "navn": c.get("name") or ent,
            "maaler": c["meter"],
            "maskine_maaler": c.get("machine_meter"),
            "omraade": c.get("area"),
            "type": dev_kind,
            "type_navn": KIND_NAMES[dev_kind],
            "kategori": cat,
            "kategori_navn": next((x["navn"] for x in DEFAULT_CATEGORIES if x["id"] == cat), "Andet"),
            "handling": act,
            "handling_tekst": txt,
            "vagt": guard,
            "hoej_standby": high,
            "forsigtig": dev_kind in (KIND_FRIDGE, KIND_NET, KIND_ALARM, KIND_PC),
            "tekst": explain(res, dev_kind, high),
            **res,
        })
    out.sort(key=lambda x: (-x["kr_aar"], -x["standby_w"]))
    return out


def _kr(v: float) -> str:
    return f"{v:,.0f}".replace(",", ".")


def _w(v: float) -> str:
    return (f"{v:.1f}" if v < 10 else f"{v:.0f}").replace(".", ",")


def explain(res: dict[str, Any], kind: str, high: bool) -> str:
    """One or two plain Danish sentences (no formulas)."""
    parts = []
    if high:
        parts.append(f"Bruger {_w(res['standby_w'])} W hele tiden – det koster ca. {_kr(res['standby_kr_aar'])} kr om året.")
    if kind == KIND_MACHINE:
        parts.append(f"Kører ofte, når strømmen er dyr. Startes den i de billige timer, spares ca. {_kr(res['kr_aar'])} kr om året.")
    elif kind == KIND_FRIDGE:
        parts.append(f"Kan holde en kort pause, når strømmen er dyrest. Det sparer ca. {_kr(res['kr_aar'])} kr om året.")
    else:
        parts.append(f"Slukket i de dyre timer, når den ikke bruges, spares ca. {_kr(res['kr_aar'])} kr om året.")
    return " ".join(parts)


def limit_suggestion(prices: dict[int, float], count: int, step: float = 0.05) -> dict[str, Any] | None:
    """Price limits for `count` levels from the hourly prices (pure): level i starts at the price only the top
    TOPS[count][i] % of the hours reach. Rounded to `step` kr and always rising. None without 14 days of prices."""
    vals = list(prices.values())
    if len(vals) < 14 * 24:
        return None
    tops = TOPS.get(count) or TOPS[3]
    limits: list[float] = []
    for top in tops:
        v = round(percentile(vals, 100 - top) / step) * step
        if limits and v <= limits[-1]:
            v = limits[-1] + step
        limits.append(round(v, 2))
    days = len(vals) / 24
    hours_week = [round(sum(1 for p in vals if p >= lim) / days * 7, 1) for lim in limits]
    return {"graenser": limits, "top_pct": list(tops), "timer_om_ugen": hours_week, "dage": round(days),
            "fra": min(prices), "til": max(prices)}


def _entity_ids(value: Any) -> list[str]:
    """Every entity id in a settings value (nested lists/dicts) (pure)."""
    if isinstance(value, str):
        return [value] if re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", value) else []
    if isinstance(value, dict):
        return [x for v in value.values() for x in _entity_ids(v)]
    if isinstance(value, (list, tuple)):
        return [x for v in value for x in _entity_ids(v)]
    return []


# ---------------------------------------------------------------------------------------------------- the mixin
class SuggestMixin:
    """Runs the weekly analysis and answers the card's buttons. Needs the Engine (hass, data, options, ...)."""

    def _sugg(self) -> dict[str, Any]:
        d = self.data.get("forslag_b24")
        if not isinstance(d, dict):
            d = {"t": 0.0, "liste": [], "graenser": None, "afvist": [], "status": ""}
            self.data["forslag_b24"] = d
        d.setdefault("afvist", [])
        d.setdefault("liste", [])
        return d

    def suggest_due(self, now: float | None = None) -> bool:
        return (now or time.time()) - float(self._sugg().get("t") or 0) >= WEEK_S

    async def async_suggest_weekly(self, _now: Any = None) -> None:
        """Called at start and every six hours: runs the analysis when the last one is a week old."""
        if self.suggest_due():
            await self.async_suggest(reason="uge")

    # -- the data
    def _suggest_skip(self) -> set[str]:
        from .const import CONF_DECOR_ENTITIES, CONF_DIM_AREAS, CONF_DIM_EXCLUDE, CONF_SCREEN_ENTITIES

        o = self.options
        skip = set(self.known_entities()) | self.never_touch() | set(self._sugg()["afvist"])
        skip |= set(o.get(CONF_DECOR_ENTITIES) or []) | set(o.get(CONF_SCREEN_ENTITIES) or [])
        skip |= set(o.get(CONF_DIM_EXCLUDE) or [])
        for cp in self.custom_parts():
            for key in ("busy_entity", "temp_entity"):
                if cp.cfg.get(key):
                    skip.add(cp.cfg[key])
        # Everything the settings name (exhaust fan, heat pump flags, printer plugs …) has a job already.
        skip |= set(_entity_ids(o))
        # Members of a group on the list (a decoration group, a plug group).
        for e in list(skip):
            st = self.hass.states.get(e)
            members = st.attributes.get("entity_id") if st is not None else None
            if isinstance(members, list):
                skip |= {str(m) for m in members}
        # Lights in the rooms the light part handles are already saved on (as rooms).
        rooms = set(o.get(CONF_DIM_AREAS) or [])
        if rooms:
            for st in self.hass.states.async_all("light"):
                if self.entity_area(st.entity_id) in rooms:
                    skip.add(st.entity_id)
        return skip

    def _suggest_meters(self) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], set[str]]:
        from homeassistant.helpers import entity_registry as er

        from .const import CONF_MACHINES, DOMAIN, FORBIDDEN_DOMAINS
        from .extras import _is_energy, _is_power, is_self_use

        reg = er.async_get(self.hass)
        used: set[str] = set(self.options.get(CONF_MACHINES) or [])
        try:
            for v in self.row_sources().values():
                used |= set(v.get("ids") or [])
        except Exception:
            _LOGGER.debug("Sparetilstand: no row sources for the suggestions", exc_info=True)
        meters: list[dict[str, Any]] = []
        for st in self.hass.states.async_all("sensor"):
            energy, power = _is_energy(st), _is_power(st)
            if not (energy or power):
                continue
            ent = reg.async_get(st.entity_id)
            if ent is not None and (ent.platform in (DOMAIN, "utility_meter", "integration", "statistics")
                                    or ent.entity_category is not None):
                continue
            if is_self_use(st.entity_id, ent):
                continue
            if power and st.attributes.get("state_class") != "measurement":
                continue  # no hourly statistics
            meters.append({"entity_id": st.entity_id, "kind": "energy" if energy else "power",
                           "unique_id": ent.unique_id if ent else None, "device_id": ent.device_id if ent else None,
                           "source": st.attributes.get("source_entity"), "used": st.entity_id in used})
        ctrls: dict[str, dict[str, Any]] = {}
        for dom in CTRL_DOMAINS:
            if dom in FORBIDDEN_DOMAINS:
                continue
            for st in self.hass.states.async_all(dom):
                if st.entity_id.startswith(f"{dom}.{DOMAIN}") or isinstance(st.attributes.get("entity_id"), list):
                    continue  # our own switches and groups
                ent = reg.async_get(st.entity_id)
                if ent is not None and (ent.entity_category is not None or ent.platform in (DOMAIN, "adaptive_lighting",
                                                                                         "group", "template")):
                    continue
                ctrls[st.entity_id] = {"device_id": ent.device_id if ent else None,
                                       "unique_id": ent.unique_id if ent else None, "name": st.name}
        return meters, ctrls, used

    def _area_name(self, entity_id: str) -> str | None:
        from homeassistant.helpers import area_registry as ar

        aid = self.entity_area(entity_id)
        area = ar.async_get(self.hass).async_get_area(aid) if aid else None
        return area.name if area else None

    async def _suggest_stats(self, ids: set[str], days: int, types: set[str]) -> dict[str, list[dict]]:
        if not ids or "recorder" not in self.hass.config.components:
            return {}
        return await self._stats(ids, timedelta(days=days), "hour", types)

    async def async_suggest(self, reason: str = "") -> dict[str, Any]:
        """The analysis (point 2 and 3). Read only: nothing is switched or changed except the stored suggestions."""
        from .const import CONF_PRICE_ENTITY

        d = self._sugg()
        if getattr(self, "_sugg_busy", False):
            return {"status": "kører allerede"}
        self._sugg_busy = True
        try:
            price_ent = self.options.get(CONF_PRICE_ENTITY)
            prow = await self._suggest_stats({price_ent} if price_ent else set(), DAYS_PRICE, {"mean", "state"})
            prices_all = hourly_prices(prow.get(price_ent) or [])
            if not prices_all:
                # 0.1.0b24: no history (no recorder yet, or no price statistics): keep the list as it is and look
                # again tomorrow, not in a week
                d["status"] = "ingen historik"
                d["t"] = time.time() - WEEK_S + 86400
                self.save()
                return {"status": d["status"], "antal": len(d["liste"]), "maalere": 0}
            d["graenser"] = self._limit_view(prices_all)
            cutoff = time.time() - DAYS_USE * 86400
            prices = {h: p for h, p in prices_all.items() if h >= cutoff}
            meters, ctrls, _used = self._suggest_meters()
            cands = find_candidates(meters, ctrls, self._suggest_skip())
            kinds = {m["entity_id"]: m["kind"] for m in meters}
            series: dict[str, dict[int, float]] = {}
            e_ids = {c["meter"] for c in cands.values() if c["kind"] == "energy"}
            p_ids = {c["meter"] for c in cands.values() if c["kind"] == "power"}
            for ids, types in ((e_ids, {"sum"}), (p_ids, {"mean"})):
                rows = await self._suggest_stats(ids, DAYS_USE, types)
                for k, v in rows.items():
                    series[k] = hourly_use(v, kinds.get(k, "power"))
            for ent, c in cands.items():
                c["name"] = ctrls.get(ent, {}).get("name") or ent
                c["area"] = self._area_name(ent)
                c["machine_meter"] = self.power_entity(ent)
            limit = expensive_limit(prices, self.level_limit(self.levels()[0]))
            d["liste"] = build(cands, series, prices, limit, self.number("standby_watt"))
            d["dyr_fra"] = round(limit, 2)
            d["t"] = time.time()
            d["status"] = "ok" if prices else "ingen priser"
            d["maalere"] = len(cands)
            self.save()
            self.notify_entities()
            return {"status": d["status"], "antal": len(d["liste"]), "maalere": len(cands)}
        except Exception as err:
            _LOGGER.warning("Sparetilstand: the suggestion analysis failed: %s", err, exc_info=True)
            d["status"] = "fejl"
            d["t"] = time.time() - WEEK_S + 86400  # try again tomorrow
            return {"status": "fejl", "fejl": str(err)}
        finally:
            self._sugg_busy = False

    def _limit_view(self, prices: dict[int, float]) -> dict[str, Any] | None:
        res = limit_suggestion(prices, self.level_count())
        if res is None:
            return None
        names = self.level_names()
        lv = self.levels()
        res["niveauer"] = [
            {"id": x, "navn": names[x], "nu": self.level_limit(x), "forslag": res["graenser"][i],
             "top_pct": res["top_pct"][i], "timer_om_ugen": res["timer_om_ugen"][i]}
            for i, x in enumerate(lv)
        ]
        return res

    # -- the card
    def suggestions_view(self) -> dict[str, Any]:
        d = self._sugg()
        skip = self.known_entities() | self.never_touch() | set(d["afvist"])
        live = [x for x in d.get("liste") or [] if x.get("entity_id") not in skip]
        g = d.get("graenser")
        if isinstance(g, dict) and g.get("niveauer") and len(g["niveauer"]) == self.level_count():
            for row in g["niveauer"]:
                row["nu"] = self.level_limit(row["id"])  # follows a limit changed since the analysis
        return {
            "tid": d.get("t") or None,
            "status": d.get("status") or "",
            "dyr_fra": d.get("dyr_fra"),
            "enheder": [x for x in live if not x.get("hoej_standby")][:MAX_LIST],
            "standby": [x for x in live if x.get("hoej_standby")][:MAX_LIST],
            "afviste": len(d["afvist"]),
            "graenser": g if isinstance(g, dict) and len(g.get("niveauer") or []) == self.level_count() else None,
        }

    async def add_suggestion(self, entity_id: str) -> str:
        """"Tilføj": machines go to the start-time tips, everything else becomes an own part with the recommended
        action on every level (careful kinds: "Sluk med bekræft"). Returns what was done."""
        from .const import CONF_MACHINES

        d = self._sugg()
        sug = next((x for x in d.get("liste") or [] if x.get("entity_id") == entity_id), None)
        if sug is None:
            raise ValueError(f"{entity_id} er ikke et forslag")
        if entity_id in self.never_touch():
            raise ValueError(f"{entity_id} står under Rør aldrig disse")
        if sug["handling"] == ACT_START_CHEAP:
            meter = sug.get("maskine_maaler")
            if not meter:
                raise ValueError("Der er ingen effektmåler til forslag om starttid")
            machines = list(self.options.get(CONF_MACHINES) or [])
            if meter not in machines:
                machines.append(meter)
                await self._update_options({CONF_MACHINES: machines})
            d["liste"] = [x for x in d["liste"] if x.get("entity_id") != entity_id]  # 0.1.0b24: only once it worked
            return "maskine"
        guard = dict(sug.get("vagt") or {})
        power = self.power_entity(entity_id)
        meter = sug.get("maaler")
        if not power and meter and getattr(self.hass.states.get(meter), "attributes", {}).get("device_class") == "power":
            guard["maaler"] = power = meter
        if power and sug.get("i_brug_over_w"):
            guard["under_watt"] = sug["i_brug_over_w"]  # "in use" starts above its own standby
        acts = {lv: sug["handling"] for lv in self.levels()}
        res = await self.add_device(entity_id, name=sug.get("navn"), actions=acts, guard=guard or None)
        d["liste"] = [x for x in d["liste"] if x.get("entity_id") != entity_id]  # 0.1.0b24: only once it was added
        self.save()
        return res

    def dismiss_suggestion(self, entity_id: str, undo: bool = False) -> None:
        d = self._sugg()
        if undo:
            d["afvist"] = [] if entity_id == "*" else [x for x in d["afvist"] if x != entity_id]
        elif entity_id not in d["afvist"]:
            d["afvist"].append(entity_id)
        self.save()
        self.notify_entities()

    async def apply_limit_suggestion(self) -> list[float]:
        g = self._sugg().get("graenser")
        if not isinstance(g, dict) or len(g.get("graenser") or []) != self.level_count():
            raise ValueError("Der er intet forslag til grænserne for det antal niveauer – kør analysen igen")
        await self.set_levels(limits=list(g["graenser"]))
        return list(g["graenser"])


def register_services(hass: Any, engines: Any) -> None:
    """The services of the card's buttons (called from async_setup)."""
    import voluptuous as vol
    from homeassistant.core import SupportsResponse
    from homeassistant.exceptions import ServiceValidationError
    from homeassistant.helpers import config_validation as cv

    from .const import DOMAIN

    async def _run(call: Any) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for eng in engines(hass):
            out = await eng.async_suggest(reason="service")
        return out

    async def _add(call: Any) -> dict[str, Any]:
        for eng in engines(hass):
            try:
                return {"resultat": await eng.add_suggestion(call.data["entity_id"])}
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
        return {}

    async def _dismiss(call: Any) -> None:
        for eng in engines(hass):
            eng.dismiss_suggestion(call.data["entity_id"], bool(call.data.get("fortryd")))

    async def _limits(call: Any) -> dict[str, Any]:
        for eng in engines(hass):
            try:
                return {"graenser": await eng.apply_limit_suggestion()}
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
        return {}

    hass.services.async_register(DOMAIN, "analyser_forslag", _run, schema=vol.Schema({}),
                                 supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "tilfoej_forslag", _add, schema=vol.Schema({vol.Required("entity_id"): cv.entity_id}),
                                 supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "afvis_forslag", _dismiss,
                                 schema=vol.Schema({vol.Required("entity_id"): cv.string,
                                                    vol.Optional("fortryd", default=False): cv.boolean}))
    hass.services.async_register(DOMAIN, "brug_graenseforslag", _limits, schema=vol.Schema({}),
                                 supports_response=SupportsResponse.OPTIONAL)
