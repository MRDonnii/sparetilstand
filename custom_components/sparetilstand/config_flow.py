"""Config flow and options flow (a menu with one page per part)."""

from __future__ import annotations

import re
import uuid
from itertools import pairwise
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers import selector as sel

from . import lightprofiles as LP
from . import plan as P
from .const import (
    CONF_AWAY_ENTITY,
    CONF_COP,
    CONF_COP_VALUE,
    CONF_CUSTOM_PARTS,
    CONF_DECOR_CONTROLLERS,
    CONF_DECOR_ENTITIES,
    CONF_DH_PRICE,
    CONF_DH_PRICE_VALUE,
    CONF_DIM_AREAS,
    CONF_DIM_EXCLUDE,
    CONF_DIM_EXCLUDE_PATTERN,
    CONF_EXHAUST_AUTO,
    CONF_EXHAUST_CO2,
    CONF_EXHAUST_CO2_LIMIT,
    CONF_EXHAUST_CO2_LIMIT_VALUE,
    CONF_EXHAUST_KEEP,
    CONF_EXHAUST_PRINTER,
    CONF_EXHAUST_SWITCH,
    CONF_HEAT_EXTRA_OFF,
    CONF_HEAT_PUMPS,
    CONF_LIGHT_AMBIENT,
    CONF_LIGHT_AMBIENT_ROOMS,
    CONF_LIGHT_AUTOMATIONS,
    CONF_LIGHT_ENERGY,
    CONF_LUX_MAX_DEFAULT,
    CONF_MACHINES,
    CONF_MANUAL_AUTOMATIONS,
    CONF_NEVER_TOUCH,
    CONF_NOTIFY,
    CONF_NOTIFY_AFTER,
    CONF_NOTIFY_URL,
    CONF_OUTDOOR_AREAS,
    CONF_PLUG_LABEL,
    CONF_PLUGS,
    CONF_PREHEAT_CLIMATES,
    CONF_PREHEAT_DEGREES,
    CONF_PREHEAT_HOURS,
    CONF_PREHEAT_MAX,
    CONF_PRICE_ENTITY,
    CONF_PRINTER_IDLE_STATES,
    CONF_PRINTER_PLUGS,
    CONF_PRINTER_POWER,
    CONF_PRINTER_POWER_MAX,
    CONF_PRINTER_STATUS,
    CONF_RESOLUTION,
    CONF_RESOLUTION_ENTITY,
    CONF_HEAT_REPLACED,
    CONF_MAIN_METER,
    CONF_OUTDOOR_TEMP,
    CONF_SAME_WEEKDAY,
    CONF_SCREEN_AUTOMATIONS,
    CONF_SCREEN_BUSY,
    CONF_SCREEN_ENTITIES,
    CONF_SCREEN_MODE,
    CONF_SCREEN_PRESENCE,
    CONF_SOURCES,
    CONF_TOMORROW_ENTITY,
    CONF_VENT_AUTO_MODES,
    CONF_VENT_BOOST,
    CONF_VENT_CO2,
    CONF_VENT_CO2_LIMIT,
    CONF_VENT_HUM,
    CONF_VENT_HUM_LIMIT,
    CONF_VENT_LEVEL,
    CONF_VENT_LOWEST,
    CONF_VENT_MANUAL_MODES,
    CONF_VENT_MAX,
    CONF_VENT_MIN,
    CONF_VENT_MIN_VALUE,
    CONF_VENT_MODE,
    CONF_VENT_NORMAL,
    CONF_VENT_POWER,
    CONF_VENT_SAVE_MODE,
    DEFAULT_PLUG_LABEL,
    DEFAULT_PRINTER_IDLE,
    DEFAULT_VENT_AUTO,
    DEFAULT_VENT_MANUAL,
    DOMAIN,
    FORBIDDEN_DOMAINS,
    HP_AVAILABLE,
    HP_CLIMATE,
    HP_FLAGS,
    HP_NAME,
    HP_POWER,
    HP_SUPPLY,
    LEVEL_COUNT_DEFAULT,
    LEVEL_COUNT_MAX,
    LEVEL_LIMIT_KEYS,
    LEVEL_NAMES,
    LEVELS,
    NUMBERS,
    OUTDOOR_AREAS,
    PLUG_LABEL_COLOR,
    PLUG_LABEL_DESCRIPTION,
    PLUG_LABEL_ICON,
    PLUG_LABEL_NAME,
    PROFILE_LEVELS_DEFAULT,
    RES_ENTITY,
    RES_HOUR,
    RES_QUARTER,
    SCREEN_ABSENT,
    SCREEN_ALWAYS,
    VENT_LOWEST,
    VENT_STEP,
    active_levels,
    inherit_levels,
)
from .parts import CUSTOM_DOMAINS, SWITCH_LIKE, custom_value_error

SWITCHABLE = ["switch", "light", "input_boolean", "automation", "fan", "media_player"]
HELPERS = ["input_boolean", "automation", "switch"]


def _level_opts(eng: Any = None) -> list[sel.SelectOptionDict]:
    """The levels in use with the names people see ("Høj" for Fuld, or the user's own names); the stored values stay
    the internal ids (Let/Mellem/Fuld/Niveau4/Niveau5)."""
    if eng is None:
        return [sel.SelectOptionDict(value=lv, label=LEVEL_NAMES[lv]) for lv in active_levels(LEVEL_COUNT_DEFAULT)]
    names = eng.level_names()
    return [sel.SelectOptionDict(value=lv, label=names[lv]) for lv in eng.levels()]


def _eng_levels(eng: Any) -> list[str]:
    return eng.levels() if eng is not None else active_levels(LEVEL_COUNT_DEFAULT)


def limits_rise(count: int, limits: dict[str, float]) -> bool:
    """The limits of the levels in use must rise (equal is allowed: the higher level wins)."""
    vals = [float(limits[lv]) for lv in active_levels(count) if lv in limits]
    return all(a <= b for a, b in pairwise(vals))


def _ent(domain: list[str] | str | None = None, multiple: bool = False, device_class: str | None = None):
    cfg: dict[str, Any] = {"multiple": multiple}
    if domain:
        cfg["domain"] = domain
    if device_class:
        cfg["device_class"] = device_class
    return sel.EntitySelector(sel.EntitySelectorConfig(**cfg))


def _text_list():
    return sel.TextSelector(sel.TextSelectorConfig(multiple=True))


def _num(minv: float, maxv: float, step: float, unit: str | None = None):
    cfg: dict[str, Any] = {"min": minv, "max": maxv, "step": step, "mode": sel.NumberSelectorMode.BOX}
    if unit:
        cfg["unit_of_measurement"] = unit
    return sel.NumberSelector(sel.NumberSelectorConfig(**cfg))


def _opt(key: str, opts: dict[str, Any], default: Any = None):
    """vol.Optional that keeps the current value (and lets an entity field be cleared)."""
    if key in opts and opts[key] not in (None, "", []):
        return vol.Optional(key, description={"suggested_value": opts[key]})
    if default is not None:
        return vol.Optional(key, default=default)
    return vol.Optional(key)


def _forbidden(values: dict[str, Any]) -> bool:
    for v in values.values():
        for item in v if isinstance(v, list) else [v]:
            if isinstance(item, str) and "." in item and item.split(".")[0] in FORBIDDEN_DOMAINS:
                return True
    return False


PRICE_KEYS = ("prices", "raw_today", "today_prices", "forecast", "raw_tomorrow", "tomorrow_prices")


def price_list_found(hass, entity_id: str | None) -> bool:
    """True when the sensor has a price list Sparetilstand can read (Strømligning, Energi Data Service, Nord Pool,
    Tibber-style "prices" lists ...)."""
    st = hass.states.get(entity_id) if entity_id else None
    if st is None:
        return False
    # A known price list attribute is enough (it can be empty for a moment right after a restart).
    return any(isinstance(st.attributes.get(k), (list, tuple)) or P.parse_price_list(st.attributes.get(k))
               for k in PRICE_KEYS if k in st.attributes)


def ensure_plug_label(hass, label_id: str | None) -> None:
    """The default label "Sparetilstand sluk" is created when it is missing (a new HA does not have it, and the
    label picker would show "unknown"). Another label chosen by the user is never created or changed."""
    if label_id != DEFAULT_PLUG_LABEL:
        return
    reg = lr.async_get(hass)
    if reg.async_get_label(label_id) is not None:
        return
    try:
        reg.async_create(PLUG_LABEL_NAME, icon=PLUG_LABEL_ICON, color=PLUG_LABEL_COLOR, description=PLUG_LABEL_DESCRIPTION)
    except ValueError:  # a label with that name exists (with another id): leave it as it is
        pass


def _clean_num(value: Any) -> str:
    """18.0 -> "18", 18.5 -> "18.5"."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return ""
    return str(int(f)) if f == int(f) else str(f)


def _price_errors(hass, ui: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    if hass.states.get(ui.get(CONF_PRICE_ENTITY) or "") is None:
        errors[CONF_PRICE_ENTITY] = "entity_not_found"
    elif not price_list_found(hass, ui.get(CONF_PRICE_ENTITY)):
        errors[CONF_PRICE_ENTITY] = "no_price_list"
    if ui.get(CONF_RESOLUTION) == RES_ENTITY and not ui.get(CONF_RESOLUTION_ENTITY):
        errors[CONF_RESOLUTION_ENTITY] = "resolution_entity_missing"
    return errors


def _price_schema(o: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_PRICE_ENTITY, default=o.get(CONF_PRICE_ENTITY, vol.UNDEFINED)): _ent(["sensor"]),
            _opt(CONF_TOMORROW_ENTITY, o): _ent(["sensor", "binary_sensor"]),
            vol.Required(CONF_RESOLUTION, default=o.get(CONF_RESOLUTION, RES_QUARTER)): sel.SelectSelector(
                sel.SelectSelectorConfig(options=[RES_QUARTER, RES_HOUR, RES_ENTITY], translation_key="resolution")
            ),
            _opt(CONF_RESOLUTION_ENTITY, o): _ent(["select", "input_select", "sensor"]),
        }
    )


def _place_schema(hass, o: dict[str, Any], adopt: bool = False) -> vol.Schema:
    """Where the page lies: own dashboard (default), a tab on an existing dashboard, or no page."""
    from .page import CONF_PAGE_DASHBOARD, CONF_PAGE_MODE, PAGE_MODES, dashboard_choices  # noqa: PLC0415

    dashes = [sel.SelectOptionDict(value=k, label=v) for k, v in dashboard_choices(hass).items()]
    fields: dict[Any, Any] = {
        vol.Required(CONF_PAGE_MODE, default=o.get(CONF_PAGE_MODE) or "own"): sel.SelectSelector(
            sel.SelectSelectorConfig(options=PAGE_MODES, translation_key="page_mode", mode=sel.SelectSelectorMode.LIST)
        ),
    }
    dkey = (vol.Optional(CONF_PAGE_DASHBOARD, description={"suggested_value": o[CONF_PAGE_DASHBOARD]})
            if o.get(CONF_PAGE_DASHBOARD) else vol.Optional(CONF_PAGE_DASHBOARD))
    fields[dkey] = sel.SelectSelector(sel.SelectSelectorConfig(options=dashes, mode=sel.SelectSelectorMode.DROPDOWN)) \
        if dashes else sel.TextSelector()
    if adopt:
        fields[vol.Optional("genskab", default=False)] = bool
    return vol.Schema(fields)


class SparetilstandConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _price_errors(self.hass, user_input)
            if not errors:
                self._price = dict(user_input)
                return await self.async_step_place()
        return self.async_show_form(step_id="user", data_schema=_price_schema(user_input or {}), errors=errors)

    async def async_step_place(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """0.1.0b15: where the integration puts its page (it is made by itself after the start)."""
        from .page import CONF_PAGE_DASHBOARD, CONF_PAGE_MODE, MODE_TAB  # noqa: PLC0415

        if user_input is not None:
            mode = user_input.get(CONF_PAGE_MODE) or "own"
            dash = user_input.get(CONF_PAGE_DASHBOARD) or None
            if mode == MODE_TAB and not dash:
                return self.async_show_form(
                    step_id="place", data_schema=_place_schema(self.hass, user_input),
                    errors={CONF_PAGE_DASHBOARD: "page_no_dashboard"},
                )
            ensure_plug_label(self.hass, DEFAULT_PLUG_LABEL)
            opts = {**getattr(self, "_price", {}), CONF_PLUG_LABEL: DEFAULT_PLUG_LABEL, CONF_PAGE_MODE: mode}
            if mode == MODE_TAB:
                opts[CONF_PAGE_DASHBOARD] = dash
            return self.async_create_entry(title="Sparetilstand", data={}, options=opts)
        return self.async_show_form(step_id="place", data_schema=_place_schema(self.hass, {}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SparetilstandOptionsFlow()


class SparetilstandOptionsFlow(OptionsFlow):
    """Menu: one page per part. Changes are kept until "Gem" (save)."""

    def __init__(self) -> None:
        self._o: dict[str, Any] | None = None

    @property
    def o(self) -> dict[str, Any]:
        if self._o is None:
            self._o = {**self.config_entry.data, **self.config_entry.options}
        return self._o

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="init",
            menu_options=["price", "levels", "lights_menu", "devices", "climate_menu", "custom", "notify",
                          "savings_menu", "extras", "never", "page", "preview", "save"],
        )

    # Groups (each ends with "back")
    async def async_step_lights_menu(self, user_input=None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="lights_menu", menu_options=["lights", "lightprofiles", "init"])

    async def async_step_devices(self, user_input=None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="devices", menu_options=["decor", "screen", "plugs", "exhaust", "init"])

    async def async_step_climate_menu(self, user_input=None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="climate_menu", menu_options=["heat", "ventilation", "init"])

    async def async_step_savings_menu(self, user_input=None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="savings_menu", menu_options=["savings", "estimate", "init"])

    def _store(self, user_input: dict[str, Any], keys: list[str]) -> None:
        for k in keys:
            if k in user_input and (user_input[k] not in (None, "") or k == CONF_PLUG_LABEL):
                self.o[k] = user_input[k] or ""
            else:
                self.o.pop(k, None)

    async def _page(
        self, step: str, schema: vol.Schema, user_input: dict[str, Any] | None, back: str = "init", check=None,
    ) -> ConfigFlowResult:
        if user_input is not None:
            errors: dict[str, str] = {}
            if _forbidden(user_input):
                errors["base"] = "forbidden_domain"
            elif check is not None:
                errors = check(user_input)
            if errors:
                return self.async_show_form(
                    step_id=step, data_schema=self.add_suggested_values_to_schema(schema, user_input), errors=errors
                )
            self._store(user_input, [str(k) for k in schema.schema])
            return await getattr(self, f"async_step_{back}")()
        return self.async_show_form(step_id=step, data_schema=schema)

    async def async_step_price(self, user_input=None) -> ConfigFlowResult:
        return await self._page("price", _price_schema(self.o), user_input, check=lambda ui: _price_errors(self.hass, ui))

    # ------------------------------------------------------------------ 0.1.0b10: number of levels, names, limits
    async def async_step_levels(self, user_input=None) -> ConfigFlowResult:
        """Kept in the integration (like the light profiles), so it applies at once, also without "Gem"."""
        eng = self._engine()
        names = eng.level_names() if eng is not None else LEVEL_NAMES
        count = eng.level_count() if eng is not None else LEVEL_COUNT_DEFAULT

        def limit(lv: str) -> float:
            key = LEVEL_LIMIT_KEYS[lv]
            return eng.number(key) if eng is not None else NUMBERS[key][0]

        fields: dict[Any, Any] = {
            vol.Required("count", default=count): sel.NumberSelector(sel.NumberSelectorConfig(
                min=1, max=LEVEL_COUNT_MAX, step=1, mode=sel.NumberSelectorMode.SLIDER)),
        }
        for i, lv in enumerate(LEVELS, start=1):
            _d, lo, hi, step, _unit, _icon = NUMBERS[LEVEL_LIMIT_KEYS[lv]]
            fields[vol.Optional(f"name_{i}", default=names[lv])] = sel.TextSelector()
            fields[vol.Required(f"limit_{i}", default=limit(lv))] = _num(lo, hi, step, "kr")
        schema = vol.Schema(fields)
        if user_input is not None:
            n = int(user_input.get("count") or count)
            lims = {lv: float(user_input.get(f"limit_{i}", limit(lv))) for i, lv in enumerate(LEVELS, start=1)}
            if not limits_rise(n, lims):
                return self.async_show_form(step_id="levels", data_schema=self.add_suggested_values_to_schema(
                    schema, user_input), errors={"base": "limits_not_rising"})
            if eng is not None:
                new_names = {lv: (user_input.get(f"name_{i}") or "").strip() or LEVEL_NAMES[lv]
                             for i, lv in enumerate(LEVELS, start=1)}
                await eng.set_levels(count=n, names=new_names, limits=lims, check=False)
            return await self.async_step_init()
        return self.async_show_form(step_id="levels", data_schema=schema)

    async def async_step_lights(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        schema = vol.Schema(
            {
                _opt(CONF_LIGHT_AMBIENT, o): _ent(HELPERS, True),
                _opt("light_day_entity", o): _ent(["binary_sensor"]),
                _opt(CONF_LIGHT_AMBIENT_ROOMS, o): sel.AreaSelector(sel.AreaSelectorConfig(multiple=True)),
                _opt(CONF_DIM_AREAS, o): sel.AreaSelector(sel.AreaSelectorConfig(multiple=True)),
                _opt(CONF_DIM_EXCLUDE, o): _ent(["light"], True),
                _opt(CONF_DIM_EXCLUDE_PATTERN, o): sel.TextSelector(),
                _opt(CONF_LIGHT_AUTOMATIONS, o): _ent(["automation"], True),
                _opt(CONF_MANUAL_AUTOMATIONS, o): _ent(["automation"], True),
                _opt(CONF_OUTDOOR_AREAS, o): sel.SelectSelector(sel.SelectSelectorConfig(
                    options=[sel.SelectOptionDict(value=k, label=v[0]) for k, v in OUTDOOR_AREAS.items()],
                    multiple=True)),
            }
        )

        def check(ui: dict[str, Any]) -> dict[str, str]:
            try:
                re.compile(ui.get(CONF_DIM_EXCLUDE_PATTERN) or "")
            except re.error:
                return {CONF_DIM_EXCLUDE_PATTERN: "bad_pattern"}
            return {}

        return await self._page("lights", schema, user_input, back="lights_menu", check=check)

    async def async_step_decor(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        schema = vol.Schema(
            {
                _opt(CONF_DECOR_CONTROLLERS, o): _ent(HELPERS, True),
                _opt(CONF_DECOR_ENTITIES, o): _ent(["light", "switch"], True),
                _opt("decor_name", o): sel.TextSelector(),
            }
        )
        return await self._page("decor", schema, user_input, back="devices")

    async def async_step_screen(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        schema = vol.Schema(
            {
                _opt(CONF_SCREEN_ENTITIES, o): _ent(["light", "switch", "media_player"], True),
                vol.Required(CONF_SCREEN_MODE, default=o.get(CONF_SCREEN_MODE, SCREEN_ABSENT)): sel.SelectSelector(
                    sel.SelectSelectorConfig(options=[SCREEN_ABSENT, SCREEN_ALWAYS], translation_key="screen_mode")
                ),
                _opt(CONF_SCREEN_PRESENCE, o): _ent(["binary_sensor", "input_boolean"]),
                _opt(CONF_SCREEN_BUSY, o): _ent(["binary_sensor", "input_boolean", "switch"], True),
                _opt(CONF_SCREEN_AUTOMATIONS, o): _ent(["automation"], True),
                _opt("screen_name", o): sel.TextSelector(),
            }
        )
        return await self._page("screen", schema, user_input, back="devices")

    async def async_step_plugs(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        label = o.get(CONF_PLUG_LABEL, DEFAULT_PLUG_LABEL)
        ensure_plug_label(self.hass, label)
        if user_input is not None:
            ensure_plug_label(self.hass, user_input.get(CONF_PLUG_LABEL))
        schema = vol.Schema(
            {
                _opt(CONF_PLUGS, o): _ent(["switch", "light"], True),
                (vol.Optional(CONF_PLUG_LABEL, description={"suggested_value": label}) if label
                 else vol.Optional(CONF_PLUG_LABEL)): sel.LabelSelector(),
                _opt(CONF_PRINTER_PLUGS, o): _ent(["switch"], True),
                _opt(CONF_PRINTER_STATUS, o): _ent(["sensor", "binary_sensor"], True),
                _opt(CONF_PRINTER_IDLE_STATES, o, DEFAULT_PRINTER_IDLE): _text_list(),
                _opt(CONF_PRINTER_POWER, o): _ent(["sensor"]),
                _opt(CONF_PRINTER_POWER_MAX, o, 30): _num(0, 2000, 1, "W"),
            }
        )
        return await self._page("plugs", schema, user_input, back="devices")

    async def async_step_never(self, user_input=None) -> ConfigFlowResult:
        """0.1.0b12: entities Sparetilstand must never switch off or change (computers, servers, network, fridges)."""
        schema = vol.Schema({_opt(CONF_NEVER_TOUCH, self.o): sel.EntitySelector(sel.EntitySelectorConfig(multiple=True))})
        return await self._page("never", schema, user_input)

    async def async_step_exhaust(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        schema = vol.Schema(
            {
                _opt(CONF_EXHAUST_AUTO, o): _ent(["input_boolean", "automation"]),
                _opt(CONF_EXHAUST_SWITCH, o): _ent(["switch", "fan", "light"]),
                _opt(CONF_EXHAUST_CO2, o): _ent(["sensor"]),
                _opt(CONF_EXHAUST_CO2_LIMIT, o): _ent(["input_number", "number", "sensor"]),
                _opt(CONF_EXHAUST_CO2_LIMIT_VALUE, o, 1200): _num(0, 10000, 10, "ppm"),
                _opt(CONF_EXHAUST_PRINTER, o, False): sel.BooleanSelector(),
                _opt(CONF_EXHAUST_KEEP, o): _ent(["binary_sensor", "input_boolean"], True),
                _opt("exhaust_name", o): sel.TextSelector(),
            }
        )
        return await self._page("exhaust", schema, user_input, back="devices")

    async def async_step_heat(self, user_input=None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="heat", menu_options=["heat_add", "heat_remove", "heat_extra", "climate_menu"])

    async def async_step_heat_add(self, user_input=None) -> ConfigFlowResult:
        schema = vol.Schema(
            {
                vol.Required(HP_CLIMATE): _ent(["climate"]),
                vol.Optional(HP_NAME): sel.TextSelector(),
                vol.Optional(HP_SUPPLY): _ent(["switch"]),
                vol.Optional(HP_POWER): _ent(["sensor"]),
                vol.Optional(HP_AVAILABLE): _ent(["binary_sensor"]),
                vol.Optional(HP_FLAGS): _ent(["input_boolean", "switch"], True),
            }
        )
        if user_input is not None:
            unit = {k: v for k, v in user_input.items() if v not in (None, "", [])}
            if self.hass.states.get(unit[HP_CLIMATE]) is None:
                return self.async_show_form(step_id="heat_add", data_schema=self.add_suggested_values_to_schema(
                    schema, user_input), errors={HP_CLIMATE: "entity_not_found"})
            units = [u for u in self.o.get(CONF_HEAT_PUMPS, []) if u.get(HP_CLIMATE) != unit[HP_CLIMATE]]
            self.o[CONF_HEAT_PUMPS] = [*units, unit]
            return await self.async_step_heat()
        return self.async_show_form(step_id="heat_add", data_schema=schema)

    async def async_step_heat_remove(self, user_input=None) -> ConfigFlowResult:
        units = self.o.get(CONF_HEAT_PUMPS, [])
        options = [u[HP_CLIMATE] for u in units]
        schema = vol.Schema(
            {vol.Optional("remove", default=[]): sel.SelectSelector(sel.SelectSelectorConfig(options=options or [""], multiple=True))}
        )
        if user_input is not None:
            rm = set(user_input.get("remove", []))
            self.o[CONF_HEAT_PUMPS] = [u for u in units if u[HP_CLIMATE] not in rm]
            return await self.async_step_heat()
        return self.async_show_form(step_id="heat_remove", data_schema=schema)

    async def async_step_heat_extra(self, user_input=None) -> ConfigFlowResult:
        schema = vol.Schema({_opt(CONF_HEAT_EXTRA_OFF, self.o): _ent(HELPERS, True)})
        if user_input is not None:
            self._store(user_input, [CONF_HEAT_EXTRA_OFF])
            return await self.async_step_heat()
        return self.async_show_form(step_id="heat_extra", data_schema=schema)

    async def async_step_ventilation(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        schema = vol.Schema(
            {
                _opt(CONF_VENT_MODE, o): _ent(["select", "input_select", "sensor"]),
                _opt(CONF_VENT_AUTO_MODES, o, DEFAULT_VENT_AUTO): _text_list(),
                _opt(CONF_VENT_MANUAL_MODES, o, DEFAULT_VENT_MANUAL): _text_list(),
                _opt(CONF_VENT_NORMAL, o): _ent(["number", "input_number"]),
                _opt(CONF_VENT_MAX, o): _ent(["number", "input_number"]),
                _opt(CONF_VENT_MIN, o): _ent(["number", "input_number", "sensor"]),
                _opt(CONF_VENT_MIN_VALUE, o, 1): _num(0, 10, 1),
                _opt(CONF_VENT_LEVEL, o): _ent(["select", "input_select", "number", "input_number"]),
                _opt(CONF_VENT_POWER, o): _ent(["sensor"]),
                vol.Required(CONF_VENT_SAVE_MODE, default=o.get(CONF_VENT_SAVE_MODE, VENT_STEP)): sel.SelectSelector(
                    sel.SelectSelectorConfig(options=[VENT_STEP, VENT_LOWEST], translation_key="vent_save_mode")
                ),
                _opt(CONF_VENT_LOWEST, o, 1): _num(1, 10, 1),
                _opt(CONF_VENT_CO2, o): _ent(["sensor"], True),
                _opt(CONF_VENT_CO2_LIMIT, o, 1000): _num(400, 3000, 50, "ppm"),
                _opt(CONF_VENT_HUM, o): _ent(["sensor"], True),
                _opt(CONF_VENT_HUM_LIMIT, o, 65): _num(30, 100, 1, "%"),
                _opt(CONF_VENT_BOOST, o): _ent(["sensor", "binary_sensor", "switch", "input_boolean"], True),
            }
        )

        def check(ui: dict[str, Any]) -> dict[str, str]:
            if bool(ui.get(CONF_VENT_NORMAL)) != bool(ui.get(CONF_VENT_MAX)):
                return {"base": "vent_need_both"}
            if ui.get(CONF_VENT_MIN) and ui.get(CONF_VENT_MIN) in (ui.get(CONF_VENT_NORMAL), ui.get(CONF_VENT_MAX)):
                return {CONF_VENT_MIN: "vent_same_entity"}
            return {}

        return await self._page("ventilation", schema, user_input, back="climate_menu", check=check)

    # ------------------------------------------------------------------ 0.1.0b3
    def _engine(self):
        return getattr(self.config_entry, "runtime_data", None)

    async def async_step_estimate(self, user_input=None) -> ConfigFlowResult:
        """Savings per part: the meter for all lights, and an optional meter per part (empty = found by itself)."""
        o = self.o
        eng = self._engine()
        rows: dict[str, str] = {}
        if eng is not None:
            for r in eng.parts_list(estimates=False):
                if r["id"] == "lys":
                    continue
                label = str(r.get("navn") or r["id"])
                while label in rows:
                    label += " "
                rows[label] = r["id"]
        over = dict(o.get(CONF_SOURCES) or {})
        fields: dict[Any, Any] = {
            _opt(CONF_LIGHT_ENERGY, o): _ent(["sensor"]),
            vol.Optional(CONF_SAME_WEEKDAY, default=bool(o.get(CONF_SAME_WEEKDAY, False))): sel.BooleanSelector(),
            _opt(CONF_MAIN_METER, o): _ent(["sensor"]),
            _opt(CONF_OUTDOOR_TEMP, o): _ent(["sensor"]),
        }
        for label, rid in rows.items():
            key = vol.Optional(label, description={"suggested_value": over[rid]}) if over.get(rid) else vol.Optional(label)
            fields[key] = _ent(["sensor"])
        schema = vol.Schema(fields)
        if user_input is not None:
            if user_input.get(CONF_LIGHT_ENERGY):
                o[CONF_LIGHT_ENERGY] = user_input[CONF_LIGHT_ENERGY]
            else:
                o.pop(CONF_LIGHT_ENERGY, None)
            o[CONF_SAME_WEEKDAY] = bool(user_input.get(CONF_SAME_WEEKDAY))
            if user_input.get(CONF_MAIN_METER):
                o[CONF_MAIN_METER] = user_input[CONF_MAIN_METER]
            else:
                o.pop(CONF_MAIN_METER, None)
            if user_input.get(CONF_OUTDOOR_TEMP):
                o[CONF_OUTDOOR_TEMP] = user_input[CONF_OUTDOOR_TEMP]
            else:
                o.pop(CONF_OUTDOOR_TEMP, None)
            new = {rid: user_input[label] for label, rid in rows.items() if user_input.get(label)}
            # Keep overrides for parts that are not listed right now (e.g. a plug that is unavailable).
            keep = {k: v for k, v in over.items() if k not in rows.values()}
            if new or keep:
                o[CONF_SOURCES] = {**keep, **new}
            else:
                o.pop(CONF_SOURCES, None)
            return await self.async_step_savings_menu()
        return self.async_show_form(step_id="estimate", data_schema=schema)

    async def async_step_extras(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        schema = vol.Schema(
            {
                _opt(CONF_AWAY_ENTITY, o): _ent(["binary_sensor", "input_boolean"]),
                _opt(CONF_MACHINES, o): _ent(["sensor"], True),
                _opt(CONF_PREHEAT_CLIMATES, o): _ent(["climate"], True),
                _opt(CONF_PREHEAT_DEGREES, o, 0.5): _num(0.5, 2, 0.5, "°C"),
                _opt(CONF_PREHEAT_HOURS, o, 2): _num(0.5, 6, 0.5, "h"),
                _opt(CONF_PREHEAT_MAX, o, 23): _num(15, 26, 0.5, "°C"),
            }
        )
        return await self._page("extras", schema, user_input)

    async def async_step_lightprofiles(self, user_input=None) -> ConfigFlowResult:
        """Pick a room; the next page edits its light profile (kept in the integration, not in the options)."""
        if user_input is not None:
            self._area = user_input["area"]
            return await self.async_step_lightprofile_room()
        schema = vol.Schema({vol.Required("area"): sel.AreaSelector()})
        return self.async_show_form(step_id="lightprofiles", data_schema=schema)

    async def async_step_lightprofile_room(self, user_input=None) -> ConfigFlowResult:
        eng = self._engine()
        area = getattr(self, "_area", None)
        cur = (eng.profiles().get(area) if eng else None) or {}
        if user_input is not None:
            if eng is not None:
                if user_input.get("delete") or not user_input.get("lys"):
                    await eng.delete_profile(area)
                else:
                    await eng.set_profile(area, {
                        "lys": user_input.get("lys") or [], "pct": user_input.get("pct", 25),
                        "mork": user_input.get("mork", True), "altid": user_input.get("altid", False),
                        "niveauer": user_input.get("niveauer") or [x for x in PROFILE_LEVELS_DEFAULT
                                                                   if x in _eng_levels(eng)] or _eng_levels(eng)[-1:],
                        "lux": user_input.get("lux"), "lux_max": user_input.get("lux_max", CONF_LUX_MAX_DEFAULT),
                        "scene": user_input.get("scene") or "",
                    })
            return await self.async_step_lights_menu()
        if not cur and eng is not None:
            cur = eng.suggest_profiles().get(area) or {}
        cur = LP.normalise({area: cur}).get(area, {}) if cur else {}
        schema = vol.Schema(
            {
                vol.Optional("lys", description={"suggested_value": cur.get("lys", [])}): _ent(["light"], True),
                vol.Optional("pct", default=cur.get("pct", 25)): _num(1, 100, 1, "%"),
                vol.Optional("mork", default=cur.get("mork", True)): sel.BooleanSelector(),
                vol.Optional("altid", default=cur.get("altid", False)): sel.BooleanSelector(),
                vol.Optional("niveauer", default=[x for x in LP.profile_levels(cur) if x in _eng_levels(eng)]):
                    sel.SelectSelector(sel.SelectSelectorConfig(options=_level_opts(eng), multiple=True)),
                vol.Optional("scene", description={"suggested_value": cur.get("scene")}): _ent(["scene"]),
                vol.Optional("lux", description={"suggested_value": cur.get("lux")}): _ent(["sensor"]),
                vol.Optional("lux_max", default=cur.get("lux_max", CONF_LUX_MAX_DEFAULT)): _num(0, 1000, 1, "lx"),
                vol.Optional("delete", default=False): sel.BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="lightprofile_room", data_schema=schema,
                                    description_placeholders={"area": str(area)})

    async def async_step_notify(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        services = sorted(f"notify.{s}" for s in self.hass.services.async_services().get("notify", {}))
        schema = vol.Schema(
            {
                _opt(CONF_NOTIFY, o): sel.SelectSelector(
                    sel.SelectSelectorConfig(options=services or [""], multiple=True, custom_value=True)
                ),
                _opt(CONF_NOTIFY_URL, o): sel.TextSelector(),
                _opt(CONF_NOTIFY_AFTER, o, 13): _num(0, 23, 1, "h"),
            }
        )
        def check(ui: dict[str, Any]) -> dict[str, str]:
            known = self.hass.services.async_services().get("notify", {})
            bad = [t for t in ui.get(CONF_NOTIFY) or [] if (t.split(".", 1)[1] if t.startswith("notify.") else t) not in known]
            return {CONF_NOTIFY: "notify_unknown"} if bad else {}

        return await self._page("notify", schema, user_input, check=check)

    async def async_step_savings(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        schema = vol.Schema(
            {
                _opt(CONF_DH_PRICE, o): _ent(["sensor", "input_number", "number"]),
                _opt(CONF_DH_PRICE_VALUE, o, 0.6): _num(0, 10, 0.01, "kr/kWh"),
                _opt(CONF_COP, o): _ent(["sensor", "input_number", "number"]),
                _opt(CONF_COP_VALUE, o, 3.0): _num(1, 8, 0.1),
                vol.Optional(CONF_HEAT_REPLACED, default=bool(o.get(CONF_HEAT_REPLACED, False))): sel.BooleanSelector(),
            }
        )
        return await self._page("savings", schema, user_input, back="savings_menu")

    # ------------------------------------------------------------------ 0.1.0b7: custom parts
    def _customs(self) -> list[dict[str, Any]]:
        return [dict(c) for c in self.o.get(CONF_CUSTOM_PARTS) or [] if isinstance(c, dict)]

    async def async_step_custom(self, user_input=None) -> ConfigFlowResult:
        opts = ["custom_add"]
        if self._customs():
            opts += ["custom_edit", "custom_remove"]
        names = ", ".join(c.get("name") or c.get("entity", "") for c in self._customs()) or "-"
        return self.async_show_menu(step_id="custom", menu_options=[*opts, "init"],
                                    description_placeholders={"parts": names})

    async def async_step_custom_add(self, user_input=None) -> ConfigFlowResult:
        self._edit = None
        return await self.async_step_custom_entity()

    async def async_step_custom_edit(self, user_input=None) -> ConfigFlowResult:
        customs = self._customs()
        if user_input is not None:
            self._edit = next((c for c in customs if c["id"] == user_input["part"]), None)
            return await self.async_step_custom_entity()
        options = [sel.SelectOptionDict(value=c["id"], label=c.get("name") or c.get("entity", "")) for c in customs]
        schema = vol.Schema({vol.Required("part"): sel.SelectSelector(sel.SelectSelectorConfig(options=options))})
        return self.async_show_form(step_id="custom_edit", data_schema=schema)

    async def async_step_custom_remove(self, user_input=None) -> ConfigFlowResult:
        customs = self._customs()
        if user_input is not None:
            rm = set(user_input.get("remove") or [])
            self.o[CONF_CUSTOM_PARTS] = [c for c in customs if c["id"] not in rm]
            return await self.async_step_custom()
        options = [sel.SelectOptionDict(value=c["id"], label=c.get("name") or c.get("entity", "")) for c in customs]
        schema = vol.Schema({vol.Optional("remove", default=[]): sel.SelectSelector(
            sel.SelectSelectorConfig(options=options, multiple=True))})
        return self.async_show_form(step_id="custom_remove", data_schema=schema)

    async def async_step_custom_entity(self, user_input=None) -> ConfigFlowResult:
        """Step 1: what (entity, name) and on which levels."""
        cur = getattr(self, "_edit", None) or {}
        eng = self._engine()
        active = _eng_levels(eng)
        # 0.1.0b10: the levels it is used on now (levels added later follow its highest one, see inherit_levels).
        now = [x for x in inherit_levels(cur.get("levels"), cur.get("levels_n")) if x in active] if cur.get("levels") else list(active)
        # 0.1.0b13: a part that is only on levels no longer in use is NOT preselected on every level (that would make
        # it save on all of them by accident): the list starts empty and a warning is shown.
        hidden = bool(cur.get("levels")) and not now
        schema = vol.Schema(
            {
                vol.Required("entity", description={"suggested_value": cur.get("entity")}): _ent(CUSTOM_DOMAINS),
                vol.Optional("name", description={"suggested_value": cur.get("name")}): sel.TextSelector(),
                (vol.Required("levels", description={"suggested_value": []}) if hidden
                 else vol.Required("levels", default=now)): sel.SelectSelector(
                    sel.SelectSelectorConfig(options=_level_opts(eng), multiple=True)
                ),
            }
        )
        if user_input is not None:
            errors: dict[str, str] = {}
            ent = user_input.get("entity") or ""
            if ent.split(".")[0] not in CUSTOM_DOMAINS:
                errors["entity"] = "custom_domain"
            elif self.hass.states.get(ent) is None:
                errors["entity"] = "entity_not_found"
            elif any(c["entity"] == ent and c["id"] != cur.get("id") for c in self._customs()):
                errors["entity"] = "custom_duplicate"
            if not user_input.get("levels"):
                errors["levels"] = "levels_missing"
            if errors:
                return self.async_show_form(step_id="custom_entity", data_schema=self.add_suggested_values_to_schema(
                    schema, user_input), errors=errors)
            # A new entity starts from its own defaults on the next page; the same entity keeps its value.
            keep = cur if cur.get("entity") == ent else {k: v for k, v in cur.items() if k == "id"}
            self._edit = {**keep, "entity": ent, "name": user_input.get("name") or "",
                          "levels": [lv for lv in LEVELS if lv in user_input["levels"]]}
            # How many levels there were to choose from (missing = 3, so parts saved with 3 levels look as before).
            self._edit.pop("levels_n", None)
            if len(active) != LEVEL_COUNT_DEFAULT:
                self._edit["levels_n"] = len(active)
            return await self.async_step_custom_value()
        return self.async_show_form(step_id="custom_entity", data_schema=schema,
                                    errors={"levels": "levels_hidden"} if hidden else None)

    def _value_schema(self, cfg: dict[str, Any]) -> vol.Schema:
        ent = cfg["entity"]
        dom = ent.split(".")[0]
        st = self.hass.states.get(ent)
        attrs = st.attributes if st else {}
        cur = str(cfg.get("value")) if cfg.get("value") is not None else None
        fields: dict[Any, Any] = {}
        if dom in SWITCH_LIKE:
            fields[vol.Required("value", default=cur if cur in ("on", "off") else "off")] = sel.SelectSelector(
                sel.SelectSelectorConfig(options=["off", "on"], translation_key="custom_onoff"))
        elif dom in ("light", "fan"):
            mode = "pct" if cur not in (None, "on", "off") else (cur or "off")
            choices = ["off", "pct"] if dom == "fan" else ["off", "on", "pct"]
            fields[vol.Required("mode", default=mode)] = sel.SelectSelector(
                sel.SelectSelectorConfig(options=choices, translation_key=f"custom_{dom}"))
            pct = cur if mode == "pct" else "20" if dom == "light" else "30"
            fields[vol.Optional("pct", default=float(pct))] = _num(1, 100, 1, "%")
        elif dom in ("select", "input_select"):
            opts = [str(x) for x in attrs.get("options") or []]
            dflt = cur if cur in opts else (opts[0] if opts else vol.UNDEFINED)
            fields[vol.Required("value", default=dflt)] = sel.SelectSelector(
                sel.SelectSelectorConfig(options=opts or [""], custom_value=not opts))
        elif dom in ("number", "input_number"):
            lo = float(attrs.get("min", 0))
            hi = float(attrs.get("max", 100))
            step = float(attrs.get("step", 1) or 1)
            try:
                dflt = float(cur) if cur is not None else float(st.state)
            except (TypeError, ValueError, AttributeError):
                dflt = lo
            fields[vol.Required("value", default=dflt)] = _num(lo, hi, step, attrs.get("unit_of_measurement"))
        elif dom == "climate":
            mode = "temp" if cur not in (None, "off") else "off"
            fields[vol.Required("mode", default=mode)] = sel.SelectSelector(
                sel.SelectSelectorConfig(options=["off", "temp"], translation_key="custom_climate"))
            lo = float(attrs.get("min_temp", 7))
            hi = float(attrs.get("max_temp", 35))
            t = float(cur) if mode == "temp" else max(lo, min(hi, 18.0))
            fields[vol.Optional("temperature", default=t)] = _num(lo, hi, float(attrs.get("target_temp_step") or 0.5), "°C")
        busy = cfg.get("busy_entity")
        fields[vol.Optional("busy_entity", description={"suggested_value": busy}) if busy else vol.Optional("busy_entity")] = _ent()
        fields[_opt("busy_states", cfg)] = _text_list()
        fields[_opt("busy_above", cfg)] = _num(0, 100000, 1)
        # 0.1.0b9: put back in the cheapest hour afterwards, and/or only when nobody changed it meanwhile.
        fields[vol.Optional("restore_cheap", default=bool(cfg.get("restore_cheap")))] = sel.BooleanSelector()
        fields[vol.Optional("restore_max_h", default=float(cfg.get("restore_max_h") or 6))] = _num(0.5, 24, 0.5, "h")
        fields[_opt("restore_by", cfg)] = sel.TimeSelector()
        fields[vol.Optional("restore_tol", default=float(cfg.get("restore_tol") or 0))] = _num(0, 100, 0.01)
        reg_ent = er.async_get(self.hass).async_get(ent)
        al = reg_ent is not None and reg_ent.platform == "adaptive_lighting"  # 0.1.0b13: default on for AL switches
        fields[vol.Optional("only_if_unchanged", default=bool(cfg.get("only_if_unchanged", al)))] = sel.BooleanSelector()
        # 0.1.0b9: on every auto level in "Automatisk efter pris"; uses no power itself (needs no meter).
        fields[vol.Optional("auto_all", default=bool(cfg.get("auto_all")))] = sel.BooleanSelector()
        fields[vol.Optional("no_power", default=bool(cfg.get("no_power")))] = sel.BooleanSelector()
        # 0.1.0b26: watt while it is on, for a part without its own meter (counted as saved while it is off).
        fields[_opt("watt", cfg)] = _num(0, 10000, 1, "W")
        return vol.Schema(fields)

    async def async_step_custom_value(self, user_input=None) -> ConfigFlowResult:
        """Step 2: the value while saving (fitted to the kind of entity) and the optional "in use" guard."""
        cfg = dict(self._edit or {})
        dom = cfg["entity"].split(".")[0]
        schema = self._value_schema(cfg)
        if user_input is not None:
            ui = dict(user_input)
            if dom in ("light", "fan"):
                value = str(round(ui.get("pct") or 0)) if ui.get("mode") == "pct" else ui.get("mode")
            elif dom == "climate":
                value = "off" if ui.get("mode") == "off" else _clean_num(ui.get("temperature"))
            elif dom in ("number", "input_number"):
                value = _clean_num(ui.get("value"))
            else:
                value = str(ui.get("value") or "")
            errors: dict[str, str] = {}
            err = custom_value_error(dom, value, self.hass.states.get(cfg["entity"]))
            if err:
                errors["base"] = err
            states = [x.strip() for x in ui.get("busy_states") or [] if str(x).strip()]
            if ui.get("busy_entity") and not states and ui.get("busy_above") in (None, ""):
                errors["busy_entity"] = "busy_needs_rule"
            if errors:
                return self.async_show_form(step_id="custom_value", data_schema=self.add_suggested_values_to_schema(
                    schema, user_input), errors=errors, description_placeholders=self._custom_ph(cfg))
            cfg["value"] = value
            for k in ("busy_entity", "busy_states", "busy_above", "restore_cheap", "restore_max_h", "restore_by",
                      "restore_tol", "only_if_unchanged", "auto_all", "no_power", "watt"):
                cfg.pop(k, None)
            if ui.get("watt") not in (None, "") and float(ui["watt"]) > 0:
                cfg["watt"] = float(ui["watt"])
            for k in ("auto_all", "no_power"):
                if ui.get(k):
                    cfg[k] = True
            if ui.get("restore_cheap"):
                cfg["restore_cheap"] = True
                cfg["restore_max_h"] = float(ui.get("restore_max_h") or 6)
                if ui.get("restore_by"):
                    cfg["restore_by"] = str(ui["restore_by"])[:5]
                if ui.get("restore_tol"):
                    cfg["restore_tol"] = float(ui["restore_tol"])
            if ui.get("only_if_unchanged"):
                cfg["only_if_unchanged"] = True
            if ui.get("busy_entity"):
                cfg["busy_entity"] = ui["busy_entity"]
                if states:
                    cfg["busy_states"] = states
                if ui.get("busy_above") not in (None, ""):
                    cfg["busy_above"] = float(ui["busy_above"])
            cfg.setdefault("id", uuid.uuid4().hex[:8])
            customs = [c for c in self._customs() if c["id"] != cfg["id"]]
            self.o[CONF_CUSTOM_PARTS] = [*customs, cfg]
            self._edit = None
            return await self.async_step_custom()
        return self.async_show_form(step_id="custom_value", data_schema=schema, description_placeholders=self._custom_ph(cfg))

    def _custom_ph(self, cfg: dict[str, Any]) -> dict[str, str]:
        st = self.hass.states.get(cfg["entity"])
        return {"entity": (st.name if st else cfg["entity"]) or cfg["entity"], "now": st.state if st else "-"}

    # ------------------------------------------------------------------ 0.1.0b7: preview
    async def async_step_preview(self, user_input=None) -> ConfigFlowResult:
        """Read-only: what each level does with the saved settings."""
        if user_input is not None:
            return await self.async_step_init()
        eng = self._engine()
        text = "-"
        if eng is not None:
            prev = eng.level_preview()
            blocks = []
            names = eng.level_names()
            for lvl in eng.levels():
                lines = prev.get(lvl) or []
                body = "\n".join(f"- {x}" for x in lines) if lines else "- (intet)"
                blocks.append(f"**{names[lvl]}**\n{body}")
            text = "\n\n".join(blocks)
        return self.async_show_form(step_id="preview", data_schema=vol.Schema({}), description_placeholders={"preview": text})

    async def async_step_page(self, user_input=None) -> ConfigFlowResult:
        """0.1.0b15: where the page lies (own dashboard / tab on a dashboard / none); made or updated right away."""
        from .page import (  # noqa: PLC0415
            CONF_PAGE_DASHBOARD,
            CONF_PAGE_MODE,
            MODE_NONE,
            MODE_TAB,
            PageError,
            PageExists,
            async_sync_page,
        )

        schema = _place_schema(self.hass, self.o, adopt=True)
        if user_input is not None:
            mode = user_input.get(CONF_PAGE_MODE) or "own"
            dash = user_input.get(CONF_PAGE_DASHBOARD) or None
            errors: dict[str, str] = {}
            eng = self._engine()
            if mode == MODE_TAB and not dash:
                errors[CONF_PAGE_DASHBOARD] = "page_no_dashboard"
            elif eng is None:
                errors["base"] = "page_failed"
            elif mode != MODE_NONE:
                try:
                    await async_sync_page(self.hass, eng, mode=mode, dashboard=dash,
                                          adopt=bool(user_input.get("genskab")), explicit=True)
                except PageExists:
                    errors["base"] = "page_exists"
                except PageError:
                    errors["base"] = "page_failed"
                except Exception:  # noqa: BLE001
                    errors["base"] = "page_failed"
            if errors:
                return self.async_show_form(
                    step_id="page", data_schema=self.add_suggested_values_to_schema(schema, user_input), errors=errors
                )
            self.o[CONF_PAGE_MODE] = mode
            if dash and mode == MODE_TAB:
                self.o[CONF_PAGE_DASHBOARD] = dash
            else:
                self.o.pop(CONF_PAGE_DASHBOARD, None)
            return await self.async_step_init()
        return self.async_show_form(step_id="page", data_schema=schema)

    async def async_step_save(self, user_input=None) -> ConfigFlowResult:
        return self.async_create_entry(title="", data=self.o)
