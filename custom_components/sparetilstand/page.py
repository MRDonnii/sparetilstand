"""0.1.0b11: the integration's own dashboard "Sparetilstand" (url sparetilstand, mdi:leaf, in the sidebar) with the
power save card (ha-smart-home-cards) set up for this config entry's own entities.

Made at a new install (once) and when the user asks (options menu "Opret/genskab side" or the service
sparetilstand.opret_side). An existing dashboard at the url is never overwritten unless the user chose "genskab"; then
its old config is kept in the Store first (data["page_backup"]). Without the card pack the page is still made, and a
notification says to install Smart Home Cards from HACS.

Home Assistant keeps its dashboards collection only inside the lovelace component; it is reached through the
collection's own websocket create command (the same object the UI uses), so the new dashboard is registered as a panel
exactly as if the user had made it.
"""

from __future__ import annotations

import inspect
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.helpers import entity_registry as er

from .const import CONF_PRICE_ENTITY, CONF_TOMORROW_ENTITY, DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

PAGE_URL = "sparetilstand"
PAGE_TITLE = "Sparetilstand"
PAGE_ICON = "mdi:leaf"
CARD_PACK = "ha-smart-home-cards"
NOTE_ID = "sparetilstand_kortpakke"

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
    ("mindste_timer", "Mindste tid over grænsen", "Så længe skal det være dyrt på en dag"),
    ("altid_over", "Kør altid ved pris over", None),
    ("auto_mellem", "Automatisk: Mellem fra", None),
    ("auto_fuld", "Automatisk: Fuld fra", None),
    ("auto_hold_min", "Hold et niveau mindst", "Så niveauet ikke skifter frem og tilbage"),
    ("svagt_procent", "Svagt lys, højst", None),
    ("hul_minutter", "Læg korte pauser sammen op til", None),
    ("standby_watt", "Stik slukkes, når de bruger under", None),
    ("pynt_watt", "Julelysenes forbrug", "Bruges kun til udregningen"),
]


def entity_of(hass: HomeAssistant, engine: Engine, platform: str, key: str) -> str | None:
    """The entity id the registry has for this entry's entity (it may differ from the default, e.g. a _2 suffix)."""
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{engine.entry.entry_id}_{key}")


def build_page(hass: HomeAssistant, engine: Engine, with_price: bool = True) -> dict[str, Any]:
    card: dict[str, Any] = {"type": "custom:ha-power-save-card"}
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
        pc: dict[str, Any] = {"type": "custom:th-electricity-price-card", "fill_height": False,
                              "current": o[CONF_PRICE_ENTITY], "next_cheap": False, "charge_panel": False}
        if o.get(CONF_TOMORROW_ENTITY):
            pc["tomorrow"] = o[CONF_TOMORROW_ENTITY]
        if card.get("plan"):
            pc["planned"] = [{"entity": card["plan"], "name": "Sparetilstand", "icon": "leaf"}]
        if card.get("price_limit"):
            pc["levels"] = {"extreme": card["price_limit"]}
        card["price_card"] = pc
    return {"title": PAGE_TITLE, "views": [{"title": PAGE_TITLE, "path": "sparetilstand", "icon": PAGE_ICON,
                                             "type": "panel", "cards": [card]}]}


def _dashboards_collection(hass: HomeAssistant) -> Any:
    handlers = hass.data.get("websocket_api") or {}
    entry = handlers.get("lovelace/dashboards/create")
    if not entry:
        return None
    fn = inspect.unwrap(entry[0])
    owner = getattr(fn, "__self__", None)
    return getattr(owner, "storage_collection", None)


async def cards_installed(hass: HomeAssistant) -> bool:
    from homeassistant.components.lovelace.const import LOVELACE_DATA  # noqa: PLC0415

    data = hass.data.get(LOVELACE_DATA)
    res = getattr(data, "resources", None)
    if res is None:
        return False
    try:
        await res.async_get_info()  # loads the stored resources the first time
        items = res.async_items() or []
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Sparetilstand: could not read the dashboard resources", exc_info=True)
        return False
    return any(CARD_PACK in str(i.get("url", "")) for i in items)


async def async_create_page(hass: HomeAssistant, engine: Engine, replace: bool = False) -> dict[str, Any]:
    """Make the page. Returns {"url", "oprettet", "genskabt", "kort": bool}. Raises ValueError when the page is there
    and replace is False, or when dashboards cannot be made here (YAML mode)."""
    from homeassistant.components.lovelace.const import LOVELACE_DATA  # noqa: PLC0415

    data = hass.data.get(LOVELACE_DATA)
    if data is None:
        raise ValueError("Dashboards er ikke indlæst endnu")
    have = data.dashboards.get(PAGE_URL)
    cards = await cards_installed(hass)
    config = build_page(hass, engine)
    if have is not None:
        if not replace:
            raise ValueError("Siden findes allerede – vælg 'genskab' for at lave den forfra")
        if getattr(have, "mode", "storage") != "storage":
            raise ValueError("Siden er en YAML-side og kan ikke laves om herfra")
        try:
            old = await have.async_load(False)
        except Exception:  # noqa: BLE001 - an empty dashboard has no config yet
            old = None
        if old:
            engine.data["page_backup"] = old
            engine.save()
        await have.async_save(config)
        made = False
    else:
        coll = _dashboards_collection(hass)
        if coll is None:
            raise ValueError("Kan ikke oprette dashboards her")
        try:
            await coll.async_create_item({
                "url_path": PAGE_URL, "allow_single_word": True, "title": PAGE_TITLE, "icon": PAGE_ICON,
                "show_in_sidebar": True, "require_admin": False, "mode": "storage",
            })
        except Exception as err:  # noqa: BLE001 - vol.Invalid / HomeAssistantError from the collection
            raise ValueError(f"Siden kunne ikke oprettes: {err}") from err
        await data.dashboards[PAGE_URL].async_save(config)
        made = True
    engine.data["page_made"] = True
    engine.save()
    if not cards:
        from homeassistant.components import persistent_notification  # noqa: PLC0415

        persistent_notification.async_create(
            hass,
            "Siden Sparetilstand er oprettet, men kortene mangler. Installér **Smart Home Cards** "
            "(MRDonnii/ha-smart-home-cards) fra HACS for at se kortet.",
            title="Sparetilstand: installér Smart Home Cards fra HACS",
            notification_id=NOTE_ID,
        )
    engine.log(f"Siden /{PAGE_URL} er {'oprettet' if made else 'lavet forfra'}")
    return {"url": f"/{PAGE_URL}", "oprettet": made, "genskabt": not made, "kort": cards}
