"""The integration's own page, kept up to date by the integration itself.

0.1.0b11 made a dashboard "Sparetilstand" once. 0.1.0b15:
- The cards come with the integration (frontend/sparetilstand-card.js, loaded on every page through
  frontend.add_extra_js_url): `custom:sparetilstand-card` (the power save card) and `custom:sparetilstand-price-card`
  (the price chart in it). They have their own tags, so they never clash with the same cards from Smart Home Cards.
- Where the page lies is an option (page_mode): "own" = its own dashboard /sparetilstand in the sidebar (default),
  "tab" = a view (tab) with the path "sparetilstand" on an existing dashboard the user picks, "none" = no page.
- The page is made or brought up to date at every start. The integration only ever changes its own card
  (`custom:sparetilstand-card`) in its own view: other views, and other cards in its view, are never touched. Keys the
  user added to the card (view_layout, title …) are kept; the entity keys are written again.
- A view or dashboard that is there already and does not hold the integration's card is not ours: it is only taken
  over when the user asks (overtag / genskab). Then the old config of that dashboard is kept in the Store
  (data["page_backup"]) and only the power save card in it is swapped for the integration's own (navigation bars and
  other cards stay); a view without one gets the card at the top.

Home Assistant keeps its dashboards collection only inside the lovelace component; a new dashboard is made through the
collection's own websocket create command object (the same one the UI uses), so it is registered as a panel exactly as
if the user had made it. Configs are read and written through the dashboards' own async_load/async_save.
"""

from __future__ import annotations

import copy
import inspect
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from homeassistant.helpers import entity_registry as er

from .const import CONF_PRICE_ENTITY, CONF_TOMORROW_ENTITY, DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

PAGE_URL = "sparetilstand"
PAGE_PATH = "sparetilstand"
PAGE_TITLE = "Sparetilstand"
PAGE_ICON = "mdi:leaf"
NOTE_ID = "sparetilstand_kortpakke"

CARD = "custom:sparetilstand-card"
PRICE_CARD = "custom:sparetilstand-price-card"
PACK_CARD = "custom:ha-power-save-card"  # the same card from Smart Home Cards (made by hand or by 0.1.0b11)

CONF_PAGE_MODE = "page_mode"
CONF_PAGE_DASHBOARD = "page_dashboard"
MODE_OWN = "own"
MODE_TAB = "tab"
MODE_NONE = "none"
PAGE_MODES = [MODE_OWN, MODE_TAB, MODE_NONE]
DEFAULT_DASHBOARD = "lovelace"  # the option value for the default dashboard ("Oversigt")

STATIC_URL = "/sparetilstand_static"
CARD_FILE = "sparetilstand-card.js"
FRONTEND_DIR = Path(__file__).parent / "frontend"

# card key -> (platform, entity key)
CARD_KEYS = {
    "entity": ("switch", "main"), "level": ("select", "niveau"), "active_level": ("sensor", "aktivt_niveau"),
    "when": ("select", "hvornaar"), "light": ("select", "lys_valg"), "parts": ("sensor", "dele"),
    "parts_setup": ("text", "niveau_dele"), "plan": ("sensor", "plan"), "plan_active": ("binary_sensor", "plan_aktiv_nu"),
    "follow_plan": ("switch", "auto"), "notify": ("switch", "varsel"), "saved_today": ("sensor", "sparet_i_dag"),
    "saved_total": ("sensor", "sparet_i_alt"), "saved_power": ("sensor", "sparet_effekt"),
    "price_limit": ("number", "pris_graense"), "auto_medium": ("number", "auto_mellem"),
    "auto_full": ("number", "auto_fuld"), "auto_hold": ("number", "auto_hold_min"),
}
SETTINGS = [
    ("pris_graense", "Prisgrænse", "Over den er strømmen dyr (og Let starter)"),
    ("prisspring", "Dagens prisspring",
     "Sænker automatisk dagens grænse til billigste time + prisspring på dage med store udsving (0 = fra)"),
    ("mindste_timer", "Mindste tid over grænsen", "Så længe skal det være dyrt på en dag"),
    ("altid_over", "Kør altid ved pris over", None),
    ("auto_mellem", "Automatisk: Mellem fra", None),
    ("auto_fuld", "Automatisk: Fuld fra", None),
    ("auto_hold_min", "Hold et niveau mindst", "Så niveauet ikke skifter frem og tilbage"),
    ("svagt_procent", "Svagt lys, højst", None),
    ("hul_minutter", "Læg korte pauser sammen op til", None),
    ("standby_watt", "Stik slukkes, når de bruger under", None),
    ("pynt_watt", "Julelysenes forbrug", "Bruges kun til udregningen"),
    ("nedetid_timer", "Sæt alt tilbage efter nedetid på",
     "Har Home Assistant været slukket så længe (fx strømsvigt), sættes alt tilbage med det samme, når den starter "
     "igen. 0 = kun når perioden er slut."),
    ("fade_sek", "Fade ved tænding (sek.)",
     "Spare-lyset tænder blødt op til sin styrke over så mange sekunder, som vi plejer. Det tænder aldrig fuldt "
     "først. 0 = med det samme."),
    ("vaek_pris_graense", "Tomt hus: spar kun over",
     "Når «Spar når huset er tomt» er til: 0 = spar altid når ingen er hjemme; ellers kun over denne pris."),
    ("nat_pris_graense", "Nat-sparing: spar kun over",
     "Når «Nat-sparing» er til: 0 = spar altid om natten; ellers kun over denne pris."),
    ("nat_fra", "Nat-sparing fra (kl.)", "Klokkeslæt hvor nat-sparing starter (fx 23)."),
    ("nat_til", "Nat-sparing til (kl.)", "Klokkeslæt hvor nat-sparing slutter igen (fx 6)."),
]


class PageError(ValueError):
    """The page could not be made where it should be (the text is shown to the user)."""


class PageExists(PageError):
    """A view/dashboard is there already and is not the integration's own."""


# --------------------------------------------------------------------------------------------- the cards (frontend)
async def async_register_cards(hass: HomeAssistant) -> bool:
    """Serve frontend/ and load the card file on every page. Nothing to install by hand."""
    if getattr(hass, "http", None) is None or "frontend" not in hass.config.components:
        return False
    if not (FRONTEND_DIR / CARD_FILE).is_file():
        _LOGGER.warning("Sparetilstand: the card file is missing (%s)", FRONTEND_DIR / CARD_FILE)
        return False
    from homeassistant.components.frontend import add_extra_js_url  # noqa: PLC0415
    from homeassistant.components.http import StaticPathConfig  # noqa: PLC0415
    from homeassistant.loader import async_get_integration  # noqa: PLC0415

    version = (await async_get_integration(hass, DOMAIN)).version or "0"
    await hass.http.async_register_static_paths([StaticPathConfig(STATIC_URL, str(FRONTEND_DIR), True)])
    add_extra_js_url(hass, f"{STATIC_URL}/{CARD_FILE}?v={version}")
    # The notice of 0.1.0b11 ("install Smart Home Cards") is not needed any more.
    from homeassistant.components import persistent_notification  # noqa: PLC0415

    persistent_notification.async_dismiss(hass, NOTE_ID)
    return True


# ------------------------------------------------------------------------------------------------ the card config
def entity_of(hass: HomeAssistant, engine: Engine, platform: str, key: str) -> str | None:
    """The entity id the registry has for this entry's entity (it may differ from the default, e.g. a _2 suffix)."""
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{engine.entry.entry_id}_{key}")


FRONT_PRICE = "custom:th-electricity-price-card"
# 0.1.0b18: keys of the house's own price chart (the front page) that the page's chart takes over, so both look and
# work the same (levels/colours, the car's charging plan, the next cheap period, the style switch).
FRONT_KEYS = ("switch_entity", "style_entity", "style", "classic", "levels", "charge", "planned", "next_cheap", "days",
              "advice", "power_save")


def find_front_price(cfgs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The house's own price chart (Smart Home Cards) on another dashboard: the one with the most settings."""
    found: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == FRONT_PRICE:
                found.append(node)
            for k, v in node.items():
                if k != "price_card":
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for cfg in cfgs:
        walk(cfg)
    if not found:
        return None
    return max(found, key=lambda c: (bool(c.get("charge")), len(c)))


def build_card(hass: HomeAssistant, engine: Engine, with_price: bool = True,
               front: dict[str, Any] | None = None) -> dict[str, Any]:
    card: dict[str, Any] = {"type": CARD}
    for ck, (platform, key) in CARD_KEYS.items():
        eid = entity_of(hass, engine, platform, key)
        if eid:
            card[ck] = eid
    card.setdefault("entity", "switch.sparetilstand")
    settings = []
    for key, name, info in SETTINGS:
        eid = entity_of(hass, engine, "number", key)
        if eid:
            settings.append({"entity": eid, "name": name, **({"info": info} if info else {})})
    card["settings"] = settings
    o = engine.options
    prices = [e for e in (o.get(CONF_PRICE_ENTITY), o.get(CONF_TOMORROW_ENTITY)) if e]
    if prices:
        card["prices"] = prices
    if with_price and o.get(CONF_PRICE_ENTITY):
        pc: dict[str, Any] = {"type": PRICE_CARD, "fill_height": False,
                              "current": o[CONF_PRICE_ENTITY], "next_cheap": True, "charge_panel": False,
                              "days": False}
        if o.get(CONF_TOMORROW_ENTITY):
            pc["tomorrow"] = o[CONF_TOMORROW_ENTITY]
        if front:
            # 0.1.0b18: the same chart as on the front page (levels, colours, the car's plan, next cheap period).
            pc.update({k: copy.deepcopy(front[k]) for k in FRONT_KEYS if k in front})
            pc["charge_panel"] = False
        else:
            if card.get("plan"):
                pc["planned"] = [{"entity": card["plan"], "name": "Sparetilstand", "icon": "leaf"}]
            if card.get("price_limit"):
                pc["levels"] = {"extreme": card["price_limit"]}
        if card.get("plan") and card["plan"] != "sensor.sparetilstand_plan":
            pc["power_save"] = card["plan"]  # the chart finds the plan sensor by this id
        card["price_card"] = pc
    return card


def build_view(card: dict[str, Any]) -> dict[str, Any]:
    return {"title": PAGE_TITLE, "path": PAGE_PATH, "icon": PAGE_ICON, "type": "panel", "cards": [card]}


def build_page(hass: HomeAssistant, engine: Engine, with_price: bool = True) -> dict[str, Any]:
    return {"title": PAGE_TITLE, "views": [build_view(build_card(hass, engine, with_price))]}


def merge_card(old: dict[str, Any], gen: dict[str, Any]) -> dict[str, Any]:
    """The card as it is (keys the user added stay) with the integration's own keys written again."""
    new = {**old, **gen}
    opc, gpc = old.get("price_card"), gen.get("price_card")
    if isinstance(opc, dict) and isinstance(gpc, dict):
        pc = {**opc, **gpc}
        if isinstance(opc.get("levels"), dict) and isinstance(gpc.get("levels"), dict):
            pc["levels"] = {**opc["levels"], **gpc["levels"]}
        if gpc.get("planned") is True and isinstance(opc.get("planned"), list):
            pc["planned"] = True  # 0.1.0b18: the chart shows the car's plan and Sparetilstand by itself
        new["price_card"] = pc
    return new


def _walk_cards(node: Any, fn) -> bool:
    """Call fn(list, index, card) for every card in a view (stacks, sections, grids …). True when fn changed one."""
    changed = False
    if isinstance(node, dict):
        for key in ("cards", "sections"):
            lst = node.get(key)
            if isinstance(lst, list):
                for i in range(len(lst)):
                    item = lst[i]
                    if isinstance(item, dict) and key == "cards" and fn(lst, i, item):
                        changed = True
                    if _walk_cards(lst[i], fn):
                        changed = True
        if isinstance(node.get("card"), dict):
            holder = [node["card"]]
            if fn(holder, 0, holder[0]):
                node["card"] = holder[0]
                changed = True
            if _walk_cards(node["card"], fn):
                changed = True
    return changed


def has_card(view: dict[str, Any], types: tuple[str, ...] = (CARD,), entity: str | None = None) -> bool:
    found: list[bool] = []

    def fn(_l: list, _i: int, c: dict) -> bool:
        found.append(c.get("type") in types and (entity is None or c.get("entity", entity) == entity))
        return False

    _walk_cards(view, fn)
    return any(found)


def update_cards(view: dict[str, Any], gen: dict[str, Any], types: tuple[str, ...] = (CARD,)) -> bool:
    def fn(lst: list, i: int, card: dict) -> bool:
        if card.get("type") not in types:
            return False
        new = merge_card(card, gen)
        if new == card:
            return False
        lst[i] = new
        return True

    return _walk_cards(view, fn)


def _insert_card(view: dict[str, Any], gen: dict[str, Any]) -> None:
    """A view taken over without a power save card gets the card at the top."""
    secs = view.get("sections")
    if isinstance(secs, list) and secs:
        first = secs[0]
        if isinstance(first, dict):
            first.setdefault("cards", []).insert(0, {**gen, "grid_options": {"columns": "full"}})
            return
    view.setdefault("cards", []).insert(0, gen)


# -------------------------------------------------------------------------------------------------- dashboards
def _lovelace(hass: HomeAssistant) -> Any:
    from homeassistant.components.lovelace.const import LOVELACE_DATA  # noqa: PLC0415

    data = hass.data.get(LOVELACE_DATA)
    if data is None:
        raise PageError("Dashboards er ikke indlæst endnu")
    return data


def _dashboard(hass: HomeAssistant, url: str | None) -> Any:
    dashes = _lovelace(hass).dashboards
    if url in (None, "", DEFAULT_DASHBOARD):
        return dashes.get(DEFAULT_DASHBOARD) or dashes.get(None)
    return dashes.get(url)


def dashboard_choices(hass: HomeAssistant) -> dict[str, str]:
    """{option value: title} of the dashboards a tab can be put on (storage mode, not the integration's own)."""
    try:
        dashes = _lovelace(hass).dashboards
    except PageError:
        return {}
    out: dict[str, str] = {}
    for url, dash in dashes.items():
        if getattr(dash, "mode", None) != "storage" or url in (PAGE_URL, "map"):
            continue
        key = url or DEFAULT_DASHBOARD
        if key in out:
            continue
        cfg = getattr(dash, "config", None) or {}
        title = cfg.get("title") or ("Oversigt" if key == DEFAULT_DASHBOARD else key)
        out[key] = f"{title} ({key})"
    return out


def _dashboards_collection(hass: HomeAssistant) -> Any:
    handlers = hass.data.get("websocket_api") or {}
    entry = handlers.get("lovelace/dashboards/create")
    if not entry:
        return None
    fn = inspect.unwrap(entry[0])
    owner = getattr(fn, "__self__", None)
    return getattr(owner, "storage_collection", None)


async def _load(dash: Any) -> dict[str, Any]:
    from homeassistant.components.lovelace.dashboard import ConfigNotFound  # noqa: PLC0415

    try:
        cfg = await dash.async_load(False)
    except ConfigNotFound:
        return {}
    return copy.deepcopy(cfg) if isinstance(cfg, dict) else {}


async def _make_own_dashboard(hass: HomeAssistant) -> Any:
    coll = _dashboards_collection(hass)
    if coll is None:
        raise PageError("Kan ikke oprette dashboards her")
    try:
        await coll.async_create_item({
            "url_path": PAGE_URL, "allow_single_word": True, "title": PAGE_TITLE, "icon": PAGE_ICON,
            "show_in_sidebar": True, "require_admin": False, "mode": "storage",
        })
    except Exception as err:  # noqa: BLE001 - vol.Invalid / HomeAssistantError from the collection
        raise PageError(f"Siden kunne ikke oprettes: {err}") from err
    return _lovelace(hass).dashboards[PAGE_URL]


async def _remove_own_dashboard(hass: HomeAssistant) -> None:
    coll = _dashboards_collection(hass)
    if coll is None:
        return
    for item in list(coll.async_items()):
        if item.get("url_path") == PAGE_URL:
            await coll.async_delete_item(item["id"])


def _existing_pack_page(cfgs: list[dict[str, Any]], entity: str) -> bool:
    for cfg in cfgs:
        for view in cfg.get("views") or []:
            if has_card(view, (CARD, PACK_CARD), entity):
                return True
    return False


async def async_sync_page(
    hass: HomeAssistant, engine: Engine, *, mode: str | None = None, dashboard: str | None = None,
    adopt: bool = False, explicit: bool = False,
) -> dict[str, Any]:
    """Make or update the page where the options say. Returns {"mode", "url", "oprettet", "opdateret", "overtaget"}.

    Raises PageExists when the place holds something that is not ours (and adopt is False), PageError when the page
    cannot be made there."""
    o = engine.options
    chosen = mode or o.get(CONF_PAGE_MODE)
    rec: dict[str, Any] = dict(engine.data.get("page") or {})
    data = _lovelace(hass)
    front = None
    try:
        front = find_front_price([await _load(d) for d in data.dashboards.values()
                                  if getattr(d, "mode", None) == "storage"])
    except Exception:  # noqa: BLE001 - only to make the chart look like the front page
        _LOGGER.debug("Sparetilstand: could not read the dashboards for the price chart", exc_info=True)
    gen = build_card(hass, engine, front=front)

    if chosen is None:
        # No choice made yet: a new install gets its own page; an older one only when no page shows the card yet
        # (a page made by hand stays the user's page; the placement can be chosen in the options).
        chosen = MODE_OWN
        if not explicit and rec.get("skipped"):
            return {"mode": MODE_NONE, "url": None, "oprettet": False, "opdateret": False, "overtaget": False}
        if not explicit and not engine.data.get("page_made") and not rec and not getattr(engine, "fresh_install", True):
            cfgs = [await _load(d) for d in data.dashboards.values() if getattr(d, "mode", None) == "storage"]
            if _existing_pack_page(cfgs, gen.get("entity", "switch.sparetilstand")):
                engine.data["page"] = {"mode": MODE_NONE, "skipped": True}
                engine.save()
                engine.log("Siden blev ikke lavet: kortet findes allerede på en side (vælg placering i indstillinger)")
                return {"mode": MODE_NONE, "url": None, "oprettet": False, "opdateret": False, "overtaget": False}
    if chosen == MODE_NONE:
        engine.data["page"] = {"mode": MODE_NONE}
        engine.save()
        return {"mode": MODE_NONE, "url": None, "oprettet": False, "opdateret": False, "overtaget": False}

    if chosen == MODE_TAB:
        key = dashboard or o.get(CONF_PAGE_DASHBOARD) or DEFAULT_DASHBOARD
        dash = _dashboard(hass, key)
        if dash is None:
            raise PageError(f"Dashboardet '{key}' findes ikke")
        made_dash = False
    else:
        key = PAGE_URL
        dash = data.dashboards.get(PAGE_URL)
        made_dash = dash is None
    if dash is not None and getattr(dash, "mode", "storage") != "storage":
        raise PageError("Dashboardet er en YAML-side og kan ikke ændres herfra")

    cfg = {} if dash is None else await _load(dash)
    old_cfg = copy.deepcopy(cfg)
    views = cfg.setdefault("views", [])
    idx = next((i for i, v in enumerate(views) if isinstance(v, dict) and v.get("path") == PAGE_PATH), None)
    ours_before = rec.get("dashboard") == key and rec.get("mode") == chosen
    legacy = chosen == MODE_OWN and engine.data.get("page_made")  # 0.1.0b11 made this dashboard with the pack card
    if chosen == MODE_OWN and not made_dash and views and not adopt and not legacy and not \
            (ours_before and rec.get("dashboard_created")) and not any(has_card(v) for v in views if isinstance(v, dict)):
        raise PageExists(f"Der er allerede et dashboard på /{PAGE_URL}, som ikke er Sparetilstands eget – vælg 'overtag'")
    created = changed = adopted = False
    if idx is None and chosen == MODE_OWN and len(views) == 1 and isinstance(views[0], dict) and \
            (legacy or has_card(views[0])) and not views[0].get("path"):
        idx = 0  # the page of 0.1.0b11 had a view without a path
        views[0]["path"] = PAGE_PATH
    if idx is None:
        views.append(build_view(gen))
        if chosen == MODE_OWN:
            cfg.setdefault("title", PAGE_TITLE)
        created = changed = True
    else:
        view = views[idx]
        if has_card(view):
            changed = update_cards(view, gen)
        elif adopt or legacy or (ours_before and rec.get("created")):
            engine.data["page_backup"] = old_cfg
            if has_card(view, (PACK_CARD,)):
                update_cards(view, {**gen}, (PACK_CARD,))
            else:
                _insert_card(view, gen)
            changed = adopted = True
        else:
            where = f"/{key}/{PAGE_PATH}"
            raise PageExists(f"Der er allerede en side på {where}, som ikke er Sparetilstands egen – vælg 'overtag'")

    if adopt and changed and old_cfg.get("views") and not adopted:
        engine.data["page_backup"] = old_cfg  # a new view on a dashboard that was not ours: keep how it was
    if made_dash:
        dash = await _make_own_dashboard(hass)
    if changed:
        await dash.async_save(cfg)

    # Moved somewhere else: clear up what the integration made itself at the old place (never what it took over).
    if rec.get("mode") in (MODE_OWN, MODE_TAB) and (rec.get("mode"), rec.get("dashboard")) != (chosen, key):
        await _clear_old(hass, rec)

    new_rec = {"mode": chosen, "dashboard": key,
               "created": bool(created or (ours_before and rec.get("created"))),
               "dashboard_created": bool(made_dash or (chosen == MODE_OWN and ours_before and rec.get("dashboard_created"))
                                         or (chosen == MODE_OWN and legacy))}
    if new_rec != rec:
        engine.data["page"] = new_rec
    engine.data["page_made"] = True
    engine.save()
    url = f"/{PAGE_URL}/{PAGE_PATH}" if chosen == MODE_OWN else f"/{key}/{PAGE_PATH}"
    if changed:
        engine.log(f"Siden {url} er {'oprettet' if created else 'overtaget' if adopted else 'opdateret'}")
    return {"mode": chosen, "url": url, "oprettet": created, "opdateret": changed and not created,
            "overtaget": adopted}


async def _clear_old(hass: HomeAssistant, rec: dict[str, Any]) -> None:
    try:
        if rec.get("mode") == MODE_OWN and rec.get("dashboard_created"):
            await _remove_own_dashboard(hass)
            return
        if rec.get("mode") == MODE_TAB and rec.get("created"):
            dash = _dashboard(hass, rec.get("dashboard"))
            if dash is None or getattr(dash, "mode", None) != "storage":
                return
            cfg = await _load(dash)
            views = cfg.get("views") or []
            keep = [v for v in views if not (isinstance(v, dict) and v.get("path") == PAGE_PATH and has_card(v))]
            if len(keep) != len(views):
                cfg["views"] = keep
                await dash.async_save(cfg)
    except Exception:  # noqa: BLE001
        _LOGGER.warning("Sparetilstand: could not clear the old page", exc_info=True)


async def async_create_page(hass: HomeAssistant, engine: Engine, replace: bool = False) -> dict[str, Any]:
    """The service sparetilstand.opret_side and the options page: make/update the page now (replace = take over)."""
    out = await async_sync_page(hass, engine, adopt=replace, explicit=True)
    return {**out, "genskabt": out["overtaget"], "kort": True}
