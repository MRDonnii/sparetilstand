"""0.1.0b15: categories and order in the device table – only for showing it, never for control.

Every row of the device table (cells.py) lies in one category. A row the user never placed gets a suggestion from its
kind (room light, heat pump, ventilation …), its name, its entity id and its area: a dishwasher goes under
"Hvidevarer", a PlayStation under "Underholdning", a 3D printer under "PC/IT" and so on. The user can make, rename,
delete and move categories, put a row in another category and move rows up and down. The choices per level stay per
row: a category never switches anything.

Storage (the engine's Store):
  data["kategorier"]   [{"id", "navn"}] in the order shown; absent until the user changes something (then the
                       defaults are written first)
  data["kat_valg"]     {row id: category id} – rows the user placed himself
  data["orden"]        [row id] – the order the user chose; rows not in it follow in their normal order
A row whose category is deleted gets its suggestion again (or "Andet"); a row that disappears keeps its place and
category for when it comes back.
"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING, Any

from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

OTHER = "andet"
DEFAULT_CATEGORIES: list[dict[str, str]] = [
    {"id": "lys", "navn": "Lys"},
    {"id": "udelys", "navn": "Udelys og pynt"},
    {"id": "varme", "navn": "Varme og klima"},
    {"id": "ventilation", "navn": "Ventilation"},
    {"id": "hvidevarer", "navn": "Hvidevarer"},
    {"id": "underholdning", "navn": "Underholdning"},
    {"id": "it", "navn": "PC og IT"},
    {"id": "garage", "navn": "Garage og værksted"},
    {"id": OTHER, "navn": "Andet"},
]

# Words (lower case, æøå folded to ae/o/a) -> category. Checked in this order; the first hit wins.
KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("hvidevarer", ("opvask", "vaskemaskine", "vasker", "torretumbler", "tumbler", "torreskab", "koleskab", "fryser",
                    "frys", "ovn", "komfur", "mikro", "kaffe", "elkedel", "dishwasher", "washer", "washing",
                    "dryer", "fridge", "freezer", "oven", "kogeplade", "induktion", "emhaette")),
    ("underholdning", ("playstation", "ps5", "ps4", "xbox", "nintendo", "konsol", "console", "spil", "tv", "fjernsyn",
                       "sonos", "hojttaler", "speaker", "forstaerker", "receiver", "soundbar", "chromecast", "apple_tv",
                       "appletv", "musik", "stereo", "projektor", "projector")),
    ("it", ("pc", "computer", "server", "nas", "printer", "bambu", "3d", "monitor", "skaerm", "screen", "kiosk",
            "router", "switch_netvaerk", "netvaerk", "laptop", "imac", "mac", "unraid", "raspberry", "pi")),
    ("varme", ("varmepumpe", "heat", "klima", "climate", "radiator", "gulvvarme", "qlima", "aircon", "airco",
               "varme", "affugter", "dehumid", "elvarme", "panelovn")),
    ("ventilation", ("ventilation", "udsugning", "exhaust", "blaeser", "fan", "dantherm")),
    ("garage", ("garage", "kompressor", "compressor", "vaerksted", "carport", "skur")),
    ("udelys", ("udelys", "terrasse", "facade", "have", "jul", "pynt", "lyskaede", "string")),
    ("lys", ("lys", "lampe", "light", "paere", "spot", "led")),
]
GROUP_DEFAULT = {"rum": "lys", "udelys": "udelys", "pynt": "udelys", "varme": "varme", "ventilation": "ventilation",
                 "udsugning": "ventilation", "skaerm": "it"}
DOMAIN_DEFAULT = {"light": "lys", "climate": "varme", "fan": "ventilation", "media_player": "underholdning",
                  "water_heater": "varme", "humidifier": "varme"}


def fold(text: str) -> str:
    """Lower case with æ/ø/å as ae/o/a like Home Assistant's entity ids (so 'Tørretumbler' matches 'torretumbler')."""
    t = str(text or "").lower().replace("æ", "ae").replace("ø", "o").replace("å", "a")
    t = unicodedata.normalize("NFKD", t)
    return "".join(c for c in t if not unicodedata.combining(c))


def _words(text: str) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", fold(text)).strip() + " "


def suggest(group: str, name: str, entity_id: str | None = None, area: str | None = None) -> str:
    """The category a row gets by itself (pure, so it can be tested without Home Assistant)."""
    if group == "rum":
        return "lys"
    if group in ("udelys", "pynt"):
        return "udelys"
    if group in ("varme", "ventilation"):
        return group
    obj = (entity_id or "").split(".", 1)[-1]
    text = _words(f"{name} {obj.replace('_', ' ')}")
    joined = text.replace(" ", "")
    for cat, words in KEYWORDS:
        for w in words:
            # Short words must stand alone ("pc", "tv", "pi"); longer ones may be part of a word ("opvaskemaskine").
            if (len(w) <= 3 and f" {w} " in text) or (len(w) > 3 and (w in joined or f" {w} " in text)):
                if cat == "udelys" and group not in ("stik", "egne"):
                    continue
                return cat
    if area and "garage" in fold(area):
        return "garage"
    if group == "udsugning":
        return "ventilation"
    if group == "skaerm":
        return "it"
    domain = (entity_id or "").split(".", 1)[0]
    return DOMAIN_DEFAULT.get(domain) or GROUP_DEFAULT.get(group) or OTHER


def slug(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", fold(name)).strip("_")[:30] or "kategori"
    out, n = base, 2
    while out in taken:
        out, n = f"{base}_{n}", n + 1
    return out


def area_name(hass: HomeAssistant, entity_id: str | None) -> str | None:
    if not entity_id or "." not in entity_id:
        return None
    ent = er.async_get(hass).async_get(entity_id)
    if ent is None:
        return None
    aid = ent.area_id
    if aid is None and ent.device_id:
        dev = dr.async_get(hass).async_get(ent.device_id)
        aid = dev.area_id if dev else None
    area = ar.async_get(hass).async_get_area(aid) if aid else None
    return area.name if area else None


def row_entity(row: dict[str, Any]) -> str | None:
    if row.get("entity_id"):
        return row["entity_id"]
    rid = str(row.get("id", ""))
    if ":" in rid:
        tail = rid.split(":", 1)[1]
        return tail if "." in tail else None
    return None


class CategoriesMixin:
    """Mixed into the Engine (needs data, save, notify_entities, cell_rows, hass)."""

    def categories(self) -> list[dict[str, str]]:
        cats = self.data.get("kategorier")
        if isinstance(cats, list) and all(isinstance(c, dict) and c.get("id") for c in cats):
            return [{"id": str(c["id"]), "navn": str(c.get("navn") or c["id"])} for c in cats]
        return [dict(c) for c in DEFAULT_CATEGORIES]

    def _cat_ids(self) -> list[str]:
        return [c["id"] for c in self.categories()]

    def row_suggestion(self, row: dict[str, Any]) -> str:
        ent = row_entity(row)
        area = row.get("navn") if row.get("gruppe") == "rum" else area_name(self.hass, ent)
        return suggest(str(row.get("gruppe") or "egne"), str(row.get("navn") or ""), ent, area)

    def row_category(self, row: dict[str, Any], ids: list[str] | None = None) -> tuple[str, bool, str]:
        """(category id, own choice?, suggestion). A choice or suggestion whose category is gone falls back to
        "andet" (shown even when the user deleted "Andet")."""
        ids = self._cat_ids() if ids is None else ids
        own = (self.data.get("kat_valg") or {}).get(row["id"])
        sug = self.row_suggestion(row)
        if own in ids:
            return own, True, sug
        return (sug if sug in ids else OTHER), False, sug

    def arrange_rows(self, rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Rows in the order shown (category by category, then the user's order) with kategori/kategori_egen/
        kategori_forslag set, and the categories to show (with "Andet" added at the end when a row needs it)."""
        cats = self.categories()
        ids = [c["id"] for c in cats]
        order = [x for x in self.data.get("orden") or [] if isinstance(x, str)]
        pos = {rid: i for i, rid in enumerate(order)}
        out = []
        for n, r in enumerate(rows):
            cat, own, sug = self.row_category(r, ids)
            out.append(({**r, "kategori": cat, "kategori_egen": own, "kategori_forslag": sug}, n))
        if any(r["kategori"] not in ids for r, _ in out):
            cats = [*cats, {"id": OTHER, "navn": "Andet"}]
            ids = [*ids, OTHER]
        big = len(order)
        out.sort(key=lambda x: (ids.index(x[0]["kategori"]), pos.get(x[0]["id"], big), x[1]))
        return [r for r, _ in out], cats

    # ------------------------------------------------------------------ changes (services)
    def _cats_for_edit(self) -> list[dict[str, str]]:
        return self.categories()

    def _cats_done(self, cats: list[dict[str, str]]) -> None:
        self.data["kategorier"] = cats
        self.save()
        self.notify_entities()

    def add_category(self, name: str) -> str:
        name = str(name or "").strip()[:40]
        if not name:
            raise ValueError("Kategorien skal have et navn")
        cats = self._cats_for_edit()
        if any(fold(c["navn"]) == fold(name) for c in cats):
            raise ValueError(f"Der er allerede en kategori, der hedder {name}")
        cid = slug(name, {c["id"] for c in cats})
        cats.append({"id": cid, "navn": name})
        self._cats_done(cats)
        return cid

    def rename_category(self, cid: str, name: str) -> None:
        name = str(name or "").strip()[:40]
        if not name:
            raise ValueError("Kategorien skal have et navn")
        cats = self._cats_for_edit()
        hit = next((c for c in cats if c["id"] == cid), None)
        if hit is None:
            if cid != OTHER:
                raise ValueError(f"Ukendt kategori: {cid}")
            cats.append(hit := {"id": OTHER, "navn": name})
        if any(c is not hit and fold(c["navn"]) == fold(name) for c in cats):
            raise ValueError(f"Der er allerede en kategori, der hedder {name}")
        hit["navn"] = name
        self._cats_done(cats)

    def delete_category(self, cid: str) -> None:
        cats = self._cats_for_edit()
        if not any(c["id"] == cid for c in cats):
            raise ValueError(f"Ukendt kategori: {cid}")
        cats = [c for c in cats if c["id"] != cid]
        self.data["kat_valg"] = {k: v for k, v in (self.data.get("kat_valg") or {}).items() if v != cid}
        self._cats_done(cats)

    def move_category(self, cid: str, direction: str) -> None:
        cats = self._cats_for_edit()
        i = next((n for n, c in enumerate(cats) if c["id"] == cid), None)
        if i is None:
            raise ValueError(f"Ukendt kategori: {cid}")
        j = i - 1 if direction == "op" else i + 1
        if 0 <= j < len(cats):
            cats[i], cats[j] = cats[j], cats[i]
            self._cats_done(cats)

    def set_category(self, row_id: str, cid: str | None) -> None:
        rows = {r["id"]: r for r in self.cell_rows()}
        if row_id not in rows:
            raise ValueError(f"Ukendt del: {row_id}")
        choice = dict(self.data.get("kat_valg") or {})
        if not cid:
            choice.pop(row_id, None)
        else:
            if cid not in self._cat_ids():
                raise ValueError(f"Ukendt kategori: {cid}")
            choice[row_id] = cid
            # Last in its new category.
            arranged, _ = self.arrange_rows(list(rows.values()))
            order = [r["id"] for r in arranged if r["id"] != row_id]
            self.data["orden"] = [*order, row_id]
        self.data["kat_valg"] = choice
        if "kategorier" not in self.data:
            self.data["kategorier"] = self.categories()  # the list the user placed it in stays as it is
        self.save()
        self.notify_entities()

    def move_row(self, row_id: str, direction: str) -> None:
        """One step up or down within its category (the order of every row is stored, so it stays)."""
        arranged, _ = self.arrange_rows(self.cell_rows())
        ids = [r["id"] for r in arranged]
        if row_id not in ids:
            raise ValueError(f"Ukendt del: {row_id}")
        i = ids.index(row_id)
        cat = arranged[i]["kategori"]
        j = i - 1 if direction == "op" else i + 1
        if not (0 <= j < len(ids)) or arranged[j]["kategori"] != cat:
            return
        ids[i], ids[j] = ids[j], ids[i]
        old = [x for x in self.data.get("orden") or [] if isinstance(x, str) and x not in ids]
        self.data["orden"] = ids + old  # rows that are gone now keep a place at the end
        self.save()
        self.notify_entities()
