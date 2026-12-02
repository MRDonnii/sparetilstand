"""Config flow and options flow (a menu with one page per part)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector as sel

from . import lightprofiles as LP
from .const import (
    CONF_AWAY_ENTITY,
    CONF_LIGHT_ENERGY,
    CONF_LUX_MAX_DEFAULT,
    CONF_MACHINES,
    CONF_PREHEAT_CLIMATES,
    CONF_PREHEAT_DEGREES,
    CONF_PREHEAT_HOURS,
    CONF_PREHEAT_MAX,
    CONF_SAME_WEEKDAY,
    CONF_SOURCES,
    CONF_VENT_BOOST,
    CONF_VENT_CO2,
    CONF_VENT_CO2_LIMIT,
    CONF_VENT_HUM,
    CONF_VENT_HUM_LIMIT,
    CONF_VENT_LOWEST,
    CONF_VENT_SAVE_MODE,
    LEVELS,
    PROFILE_LEVELS_DEFAULT,
    VENT_LOWEST,
    VENT_STEP,
    CONF_COP,
    CONF_COP_VALUE,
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
    CONF_LIGHT_AUTOMATIONS,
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
    CONF_SCREEN_AUTOMATIONS,
    CONF_SCREEN_BUSY,
    CONF_SCREEN_ENTITIES,
    CONF_SCREEN_PRESENCE,
    CONF_TOMORROW_ENTITY,
    CONF_VENT_AUTO_MODES,
    CONF_VENT_LEVEL,
    CONF_VENT_MANUAL_MODES,
    CONF_VENT_MAX,
    CONF_VENT_MIN,
    CONF_VENT_MIN_VALUE,
    CONF_VENT_MODE,
    CONF_VENT_NORMAL,
    CONF_VENT_POWER,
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
    RES_ENTITY,
    RES_HOUR,
    RES_QUARTER,
)

SWITCHABLE = ["switch", "light", "input_boolean", "automation", "fan", "media_player"]
HELPERS = ["input_boolean", "automation", "switch"]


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


class SparetilstandConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        errors: dict[str, str] = {}
        if user_input is not None:
            if self.hass.states.get(user_input[CONF_PRICE_ENTITY]) is None:
                errors[CONF_PRICE_ENTITY] = "entity_not_found"
            else:
                return self.async_create_entry(title="Sparetilstand", data={}, options=user_input)
        return self.async_show_form(step_id="user", data_schema=_price_schema(user_input or {}), errors=errors)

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
            menu_options=["price", "lights", "lightprofiles", "decor", "screen", "plugs", "exhaust", "heat",
                          "ventilation", "notify", "savings", "estimate", "extras", "save"],
        )

    def _store(self, user_input: dict[str, Any], keys: list[str]) -> None:
        for k in keys:
            if k in user_input and user_input[k] not in (None, ""):
                self.o[k] = user_input[k]
            else:
                self.o.pop(k, None)

    async def _page(self, step: str, schema: vol.Schema, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        if user_input is not None:
            if _forbidden(user_input):
                return self.async_show_form(step_id=step, data_schema=schema, errors={"base": "forbidden_domain"})
            self._store(user_input, [str(k) for k in schema.schema])
            return await self.async_step_init()
        return self.async_show_form(step_id=step, data_schema=schema)

    async def async_step_price(self, user_input=None) -> ConfigFlowResult:
        return await self._page("price", _price_schema(self.o), user_input)

    async def async_step_lights(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        schema = vol.Schema(
            {
                _opt(CONF_LIGHT_AMBIENT, o): _ent(HELPERS, True),
                _opt(CONF_DIM_AREAS, o): sel.AreaSelector(sel.AreaSelectorConfig(multiple=True)),
                _opt(CONF_DIM_EXCLUDE, o): _ent(["light"], True),
                _opt(CONF_DIM_EXCLUDE_PATTERN, o): sel.TextSelector(),
                _opt(CONF_LIGHT_AUTOMATIONS, o): _ent(["automation"], True),
            }
        )
        return await self._page("lights", schema, user_input)

    async def async_step_decor(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        schema = vol.Schema(
            {
                _opt(CONF_DECOR_CONTROLLERS, o): _ent(HELPERS, True),
                _opt(CONF_DECOR_ENTITIES, o): _ent(["light", "switch"], True),
                _opt("decor_name", o): sel.TextSelector(),
            }
        )
        return await self._page("decor", schema, user_input)

    async def async_step_screen(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        schema = vol.Schema(
            {
                _opt(CONF_SCREEN_ENTITIES, o): _ent(["light", "switch", "media_player"], True),
                _opt(CONF_SCREEN_PRESENCE, o): _ent(["binary_sensor", "input_boolean"]),
                _opt(CONF_SCREEN_BUSY, o): _ent(["binary_sensor", "input_boolean", "switch"], True),
                _opt(CONF_SCREEN_AUTOMATIONS, o): _ent(["automation"], True),
                _opt("screen_name", o): sel.TextSelector(),
            }
        )
        return await self._page("screen", schema, user_input)

    async def async_step_plugs(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        schema = vol.Schema(
            {
                _opt(CONF_PLUGS, o): _ent(["switch", "light"], True),
                _opt(CONF_PLUG_LABEL, o, DEFAULT_PLUG_LABEL): sel.LabelSelector(),
                _opt(CONF_PRINTER_PLUGS, o): _ent(["switch"], True),
                _opt(CONF_PRINTER_STATUS, o): _ent(["sensor", "binary_sensor"], True),
                _opt(CONF_PRINTER_IDLE_STATES, o, DEFAULT_PRINTER_IDLE): _text_list(),
                _opt(CONF_PRINTER_POWER, o): _ent(["sensor"]),
                _opt(CONF_PRINTER_POWER_MAX, o, 30): _num(0, 2000, 1, "W"),
            }
        )
        return await self._page("plugs", schema, user_input)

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
        return await self._page("exhaust", schema, user_input)

    async def async_step_heat(self, user_input=None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="heat", menu_options=["heat_add", "heat_remove", "heat_extra", "init"])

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
        return await self._page("ventilation", schema, user_input)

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
            new = {rid: user_input[label] for label, rid in rows.items() if user_input.get(label)}
            # Keep overrides for parts that are not listed right now (e.g. a plug that is unavailable).
            keep = {k: v for k, v in over.items() if k not in rows.values()}
            if new or keep:
                o[CONF_SOURCES] = {**keep, **new}
            else:
                o.pop(CONF_SOURCES, None)
            return await self.async_step_init()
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
                        "niveauer": user_input.get("niveauer") or list(PROFILE_LEVELS_DEFAULT),
                        "lux": user_input.get("lux"), "lux_max": user_input.get("lux_max", CONF_LUX_MAX_DEFAULT),
                    })
            return await self.async_step_init()
        if not cur and eng is not None:
            cur = eng.suggest_profiles().get(area) or {}
        cur = LP.normalise({area: cur}).get(area, {}) if cur else {}
        schema = vol.Schema(
            {
                vol.Optional("lys", description={"suggested_value": cur.get("lys", [])}): _ent(["light"], True),
                vol.Optional("pct", default=cur.get("pct", 25)): _num(1, 100, 1, "%"),
                vol.Optional("mork", default=cur.get("mork", True)): sel.BooleanSelector(),
                vol.Optional("altid", default=cur.get("altid", False)): sel.BooleanSelector(),
                vol.Optional("niveauer", default=cur.get("niveauer", list(PROFILE_LEVELS_DEFAULT))): sel.SelectSelector(
                    sel.SelectSelectorConfig(options=list(LEVELS), multiple=True)
                ),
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
        return await self._page("notify", schema, user_input)

    async def async_step_savings(self, user_input=None) -> ConfigFlowResult:
        o = self.o
        schema = vol.Schema(
            {
                _opt(CONF_DH_PRICE, o): _ent(["sensor", "input_number", "number"]),
                _opt(CONF_DH_PRICE_VALUE, o, 0.6): _num(0, 10, 0.01, "kr/kWh"),
                _opt(CONF_COP, o): _ent(["sensor", "input_number", "number"]),
                _opt(CONF_COP_VALUE, o, 3.0): _num(1, 8, 0.1),
            }
        )
        return await self._page("savings", schema, user_input)

    async def async_step_save(self, user_input=None) -> ConfigFlowResult:
        return self.async_create_entry(title="", data=self.o)
