"""Sparetilstand: saves power on expensive days and puts everything back exactly afterwards."""

from __future__ import annotations

import asyncio
import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .config_flow import ensure_plug_label
from .const import (
    ACT_DEFAULT,
    ACTION_NAMES,
    CONF_PLUG_LABEL,
    DEFAULT_PLUG_LABEL,
    DOMAIN,
    LEVEL_COUNT_DEFAULT,
    LEVEL_COUNT_MAX,
    LEVEL_OPTIONS,
    LEVELS,
)
from .engine import Engine
from .warn import ADV_VERBS

PLATFORMS = [Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SELECT, Platform.SENSOR, Platform.SWITCH, Platform.TEXT]

type SparetilstandConfigEntry = ConfigEntry[Engine]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def _engines(hass: HomeAssistant) -> list[Engine]:
    return [e.runtime_data for e in hass.config_entries.async_loaded_entries(DOMAIN)] if hasattr(
        hass.config_entries, "async_loaded_entries"
    ) else [
        e.runtime_data for e in hass.config_entries.async_entries(DOMAIN) if getattr(e, "runtime_data", None)
    ]


_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    async def _start(call: ServiceCall) -> None:
        for eng in _engines(hass):
            eng.logbook.set_actor(call.context)  # 0.1.0b23
            if call.data.get("level"):
                await eng.set_option("level", call.data["level"])
            await eng.set_on(True)

    async def _stop(call: ServiceCall) -> None:
        for eng in _engines(hass):
            eng.logbook.set_actor(call.context)  # 0.1.0b23
            await eng.set_on(False)

    async def _recompute(call: ServiceCall) -> None:
        for eng in _engines(hass):
            await eng.async_run(reason="service")

    async def _answer(call: ServiceCall) -> None:
        for eng in _engines(hass):
            day = call.data.get("date")
            await eng.answer(call.data["answer"], str(day) if day else None)

    async def _notify(call: ServiceCall) -> None:
        for eng in _engines(hass):
            await eng._maybe_notify(force=True)  # noqa: SLF001

    hass.services.async_register(
        DOMAIN, "start", _start, schema=vol.Schema({vol.Optional("level"): vol.In(LEVEL_OPTIONS)})
    )
    hass.services.async_register(DOMAIN, "stop", _stop)
    hass.services.async_register(DOMAIN, "recompute_plan", _recompute)
    hass.services.async_register(
        DOMAIN,
        "answer",
        _answer,
        schema=vol.Schema(
            {
                vol.Required("answer"): vol.In(["JA", "NEJ", "SPRING", "TVING", "OK"]),
                vol.Optional("date"): cv.date,
            }
        ),
    )
    hass.services.async_register(DOMAIN, "send_notification", _notify)

    # 0.1.0b3: light profiles per room.
    async def _room_on(call: ServiceCall) -> ServiceResponse:
        out = {}
        for eng in _engines(hass):
            for area in call.data["area_id"]:
                out[area] = await eng.turn_on_room(area, test=call.data.get("test", False))
        return {"rum": out}

    async def _set_profile(call: ServiceCall) -> None:
        vals = {k: call.data.get(k) for k in ("lys", "pct", "mork", "altid", "niveauer", "lux", "lux_max", "scene", "presence")}
        for eng in _engines(hass):
            await eng.set_profile(call.data["area_id"], vals)

    async def _delete_profile(call: ServiceCall) -> None:
        for eng in _engines(hass):
            await eng.delete_profile(call.data["area_id"])

    async def _save_room(call: ServiceCall) -> ServiceResponse:
        out: dict = {}
        for eng in _engines(hass):
            out = await eng.save_room_preset(call.data["area_id"])
        return out

    async def _suggest(call: ServiceCall) -> ServiceResponse:
        out = {}
        for eng in _engines(hass):
            sug = eng.suggest_profiles()
            if call.data.get("save"):
                for area, p in sug.items():
                    if area not in eng.profiles():
                        # A suggestion is "Mellem and up": levels above Høj follow Høj (const.inherit_levels).
                        await eng.set_profile(area, {**p, "niveau_n": LEVEL_COUNT_DEFAULT})
            out.update(sug)
        return {"forslag": out}

    async def _set_levels(call: ServiceCall) -> None:
        for eng in _engines(hass):
            try:
                await eng.set_levels(count=call.data.get("antal"), names=call.data.get("navne"),
                                     limits=call.data.get("fra_kr"), parts=call.data.get("dele"))
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err

    async def _set_cell(call: ServiceCall) -> None:
        for eng in _engines(hass):
            try:
                await eng.set_cell(call.data["del"], call.data["niveau"], call.data["handling"])
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err

    async def _add_device(call: ServiceCall) -> ServiceResponse:
        out: dict = {}
        for eng in _engines(hass):
            try:
                guard = {k: call.data[k] for k in ("maaler", "under_watt", "hvile_min", "max_slukket_min", "taendt_min",
                                                    "temp_maaler", "temp_graense") if k in call.data}
                out = {"del": await eng.add_device(call.data["entity_id"], call.data.get("navn"),
                                                   call.data.get("vaerdi"), call.data.get("handlinger"), guard)}
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
        return out

    async def _remove_device(call: ServiceCall) -> None:
        for eng in _engines(hass):
            try:
                await eng.remove_device(call.data["del"])
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err

    # 0.1.0b15: categories and order in the device table (only how it is shown).
    async def _category(call: ServiceCall) -> ServiceResponse:
        out: dict = {}
        d = call.data
        for eng in _engines(hass):
            try:
                if call.service == "opret_kategori":
                    out = {"kategori": eng.add_category(d["navn"])}
                elif call.service == "omdoeb_kategori":
                    eng.rename_category(d["kategori"], d["navn"])
                elif call.service == "slet_kategori":
                    eng.delete_category(d["kategori"])
                elif call.service == "flyt_kategori":
                    eng.move_category(d["kategori"], d["retning"])
                elif call.service == "set_kategori":
                    eng.set_category(d["del"], d.get("kategori") or None)
                elif call.service == "flyt_enhed":
                    if d.get("kategori"):
                        eng.set_category(d["del"], d["kategori"])
                    if d.get("retning"):
                        eng.move_row(d["del"], d["retning"])
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
        return out

    async def _set_warning(call: ServiceCall) -> None:
        for eng in _engines(hass):
            try:
                await eng.set_advarsel(call.data.get("del") or "", {k: v for k, v in call.data.items() if k != "del"})
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err

    async def _test_warning(call: ServiceCall) -> ServiceResponse:
        out: dict = {}
        for eng in _engines(hass):
            try:
                out = await eng.adv_test(call.data["del"], call.data.get("kun_vis", False))
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
        return out

    async def _make_page(call: ServiceCall) -> ServiceResponse:
        from .page import async_create_page  # noqa: PLC0415

        out: dict = {}
        for eng in _engines(hass):
            try:
                out = await async_create_page(hass, eng, call.data.get("genskab", False))
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
        return out

    async def _report(call: ServiceCall) -> ServiceResponse:
        out = ""
        for eng in _engines(hass):
            out = eng.report_text()
            if call.data.get("send"):
                await eng.send_report()
        return {"tekst": out}

    one_area = vol.All(cv.ensure_list, [cv.string])
    hass.services.async_register(
        DOMAIN, "taend_rum", _room_on,
        schema=vol.Schema({vol.Required("area_id"): one_area, vol.Optional("test", default=False): cv.boolean}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, "set_lysprofil", _set_profile,
        schema=vol.Schema(
            {
                vol.Required("area_id"): cv.string,
                vol.Optional("presence"): cv.entity_ids,
                vol.Optional("lys"): cv.entity_ids,
                vol.Optional("pct"): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
                vol.Optional("mork"): cv.boolean,
                vol.Optional("altid"): cv.boolean,
                vol.Optional("niveauer"): [vol.In(LEVELS)],
                vol.Optional("lux"): vol.Any(None, cv.entity_id),
                vol.Optional("lux_max"): vol.Coerce(float),
                vol.Optional("scene"): vol.Any(None, cv.entity_id),
                vol.Optional("al_switches"): cv.entity_ids,
                vol.Optional("presence"): cv.entity_ids,
                vol.Optional("all_lights"): cv.entity_ids,
            }
        ),
    )
    hass.services.async_register(DOMAIN, "slet_lysprofil", _delete_profile, schema=vol.Schema({vol.Required("area_id"): cv.string}))
    hass.services.async_register(
        DOMAIN, "gem_rum_preset", _save_room, schema=vol.Schema({vol.Required("area_id"): cv.string}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, "foreslaa_lysprofiler", _suggest, schema=vol.Schema({vol.Optional("save", default=False): cv.boolean}),
        supports_response=SupportsResponse.ONLY,
    )
    by_level = vol.Any(dict, list)
    hass.services.async_register(
        DOMAIN, "set_niveauer", _set_levels,
        schema=vol.Schema(
            {
                vol.Optional("antal"): vol.All(vol.Coerce(int), vol.Range(min=1, max=LEVEL_COUNT_MAX)),
                vol.Optional("navne"): by_level,
                vol.Optional("fra_kr"): by_level,
                vol.Optional("dele"): by_level,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN, "set_del_niveau", _set_cell,
        schema=vol.Schema(
            {
                vol.Required("del"): cv.string,
                vol.Required("niveau"): vol.In(LEVELS),
                vol.Required("handling"): vol.In([*ACTION_NAMES, ACT_DEFAULT]),
            }
        ),
    )
    guard_fields = {
        vol.Optional("maaler"): vol.Any(None, "", cv.entity_id),
        vol.Optional("under_watt"): vol.Any(None, "", vol.Coerce(float)),
        vol.Optional("hvile_min"): vol.Any(None, "", vol.Coerce(float)),
        vol.Optional("max_slukket_min"): vol.Any(None, "", vol.Coerce(float)),
        vol.Optional("taendt_min"): vol.Any(None, "", vol.Coerce(float)),
        # 0.1.0b20: fridge/freezer by temperature
        vol.Optional("temp_maaler"): vol.Any(None, "", cv.entity_id),
        vol.Optional("temp_graense"): vol.Any(None, "", vol.Coerce(float)),
    }
    hass.services.async_register(
        DOMAIN, "tilfoej_enhed", _add_device,
        schema=vol.Schema(
            {
                vol.Required("entity_id"): cv.entity_id,
                vol.Optional("navn"): cv.string,
                vol.Optional("vaerdi"): vol.Any(cv.string, vol.Coerce(float)),
                vol.Optional("handlinger"): {vol.In(LEVELS): vol.In(list(ACTION_NAMES))},
                **guard_fields,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(DOMAIN, "fjern_enhed", _remove_device, schema=vol.Schema({vol.Required("del"): cv.string}))

    async def _edit_device(call: ServiceCall) -> None:
        for eng in _engines(hass):
            try:
                await eng.edit_device(call.data["del"], {k: v for k, v in call.data.items() if k != "del"})
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err

    hass.services.async_register(DOMAIN, "ret_enhed", _edit_device,
                                 schema=vol.Schema({vol.Required("del"): cv.string, **guard_fields}))

    async def _retry_checks(call: ServiceCall) -> ServiceResponse:
        """0.1.0b20: "Prøv igen" – send what did not follow (after a check or at the end of a period) again."""
        n = 0
        for eng in _engines(hass):
            n += await eng.verify.retry()
        return {"antal": n}

    hass.services.async_register(DOMAIN, "proev_igen", _retry_checks, schema=vol.Schema({}),
                                 supports_response=SupportsResponse.OPTIONAL)

    async def _restore_dev(call: ServiceCall) -> None:
        for eng in _engines(hass):
            await eng.restore_deviation(call.data["id"])

    hass.services.async_register(DOMAIN, "gendan_afvigelse", _restore_dev,
                                 schema=vol.Schema({vol.Required("id"): cv.string}))

    # 0.1.0b21: pause, skip a period, lock the level for a day, answer a question from the card
    async def _pause(call: ServiceCall) -> ServiceResponse:
        rest = bool(call.data.get("resten_af_dagen"))
        hours = call.data.get("timer")
        if not rest and not hours:
            for eng in _engines(hass):
                await eng.resume("tjeneste")
            return {"pause_til": None}
        out = None
        for eng in _engines(hass):
            eng.logbook.set_actor(call.context)
            try:
                out = await eng.pause(hours, rest, by="tjeneste")
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
        return {"pause_til": dt_util.as_local(dt_util.utc_from_timestamp(out)).isoformat() if out else None}

    async def _resume(call: ServiceCall) -> None:
        for eng in _engines(hass):
            eng.logbook.set_actor(call.context)
            await eng.resume("tjeneste")

    # 0.1.0b23: the log book (every line of one device for the card's filter) and the month report
    async def _logbook(call: ServiceCall) -> ServiceResponse:
        out: list = []
        for eng in _engines(hass):
            out = eng.logbook.query(call.data.get("entity_id"), call.data.get("slags"), call.data.get("antal"))
        return {"poster": out}

    async def _month(call: ServiceCall) -> ServiceResponse:
        out: dict = {}
        for eng in _engines(hass):
            out = eng.month.view()
            if call.data.get("send"):
                await eng.month.send()
        return out

    hass.services.async_register(
        DOMAIN, "logbog", _logbook,
        schema=vol.Schema({vol.Optional("entity_id"): cv.string, vol.Optional("slags"): cv.string,
                           vol.Optional("antal"): vol.All(vol.Coerce(int), vol.Range(min=1, max=5000))}),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, "maanedsrapport", _month, schema=vol.Schema({vol.Optional("send", default=False): cv.boolean}),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _skip(call: ServiceCall) -> None:
        for eng in _engines(hass):
            try:
                await eng.skip_period(call.data["start"], call.data.get("spring", True))
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err

    async def _lock(call: ServiceCall) -> None:
        day = call.data.get("dato")
        for eng in _engines(hass):
            try:
                await eng.lock_level(str(day) if day else None, call.data.get("niveau") or None)
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err

    async def _reply(call: ServiceCall) -> None:
        for eng in _engines(hass):
            if call.data["del"] not in eng.adv_rows():
                raise ServiceValidationError(f"{call.data['del']} kan ikke spørge først")
            await eng.adv_answer(call.data["del"], call.data["svar"])

    hass.services.async_register(
        DOMAIN, "pause", _pause,
        schema=vol.Schema({
            vol.Optional("timer"): vol.All(vol.Coerce(float), vol.Range(min=0, max=24)),
            vol.Optional("resten_af_dagen", default=False): cv.boolean,
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(DOMAIN, "genoptag", _resume, schema=vol.Schema({}))

    async def _until_cheap(call: ServiceCall) -> None:
        for eng in _engines(hass):
            await eng.start_until_cheap()

    hass.services.async_register(DOMAIN, "start_til_billig", _until_cheap, schema=vol.Schema({}))
    hass.services.async_register(
        DOMAIN, "spring_periode", _skip,
        schema=vol.Schema({vol.Required("start"): cv.string, vol.Optional("spring", default=True): cv.boolean}),
    )
    hass.services.async_register(
        DOMAIN, "laas_niveau", _lock,
        schema=vol.Schema({vol.Optional("dato"): cv.date, vol.Optional("niveau"): vol.Any(None, "", vol.In(LEVELS))}),
    )
    hass.services.async_register(
        DOMAIN, "svar_spoergsmaal", _reply,
        schema=vol.Schema({vol.Required("del"): cv.string,
                           vol.Required("svar"): vol.All(cv.string, vol.Upper, vol.In(ADV_VERBS))}),
    )
    updown = vol.In(["op", "ned"])
    for name, schema in (
        ("opret_kategori", {vol.Required("navn"): cv.string}),
        ("omdoeb_kategori", {vol.Required("kategori"): cv.string, vol.Required("navn"): cv.string}),
        ("slet_kategori", {vol.Required("kategori"): cv.string}),
        ("flyt_kategori", {vol.Required("kategori"): cv.string, vol.Required("retning"): updown}),
        ("set_kategori", {vol.Required("del"): cv.string, vol.Optional("kategori"): vol.Any(None, cv.string)}),
        ("flyt_enhed", {vol.Required("del"): cv.string, vol.Optional("retning"): updown,
                        vol.Optional("kategori"): cv.string}),
    ):
        hass.services.async_register(DOMAIN, name, _category, schema=vol.Schema(schema),
                                     supports_response=SupportsResponse.OPTIONAL)
    maybe_entity = vol.Any(None, "", cv.entity_id)
    hass.services.async_register(
        DOMAIN, "set_advarsel", _set_warning,
        schema=vol.Schema(
            {
                vol.Optional("del"): cv.string,
                vol.Optional("hoejttaler"): maybe_entity,
                vol.Optional("reserve"): maybe_entity,
                vol.Optional("tekst"): vol.Any(None, cv.string),
                vol.Optional("lydstyrke"): vol.Any(None, "", vol.All(vol.Coerce(int), vol.Range(min=1, max=100))),
                vol.Optional("notify"): vol.Any(None, "", cv.string, [cv.string]),
                vol.Optional("stille_fra"): vol.All(vol.Coerce(int), vol.Range(min=0, max=23)),
                vol.Optional("stille_til"): vol.All(vol.Coerce(int), vol.Range(min=0, max=23)),
            }
        ),
    )
    hass.services.async_register(
        DOMAIN, "proev_advarsel", _test_warning,
        schema=vol.Schema({vol.Required("del"): cv.string, vol.Optional("kun_vis", default=False): cv.boolean}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, "opret_side", _make_page, schema=vol.Schema({vol.Optional("genskab", default=False): cv.boolean}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, "dagsrapport", _report, schema=vol.Schema({vol.Optional("send", default=False): cv.boolean}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    from .services_b22 import async_register_b22  # noqa: PLC0415 - 0.1.0b22: machines + "Når ingen er hjemme"

    async_register_b22(hass, _engines)
    from .services_b26 import async_register_b26  # noqa: PLC0415 - 0.1.0b26: health, Prøv i morgen, Kopiér opsætning

    async_register_b26(hass, _engines)
    from .services_b27 import async_register_b27  # noqa: PLC0415 - 0.1.0b27: Forbered før perioden

    async_register_b27(hass, _engines)
    from .services_b36 import async_register_b36  # noqa: PLC0415 - 0.1.0b36: Hvad ville jeg have sparet?

    async_register_b36(hass, _engines)

    # 0.1.0b24: suggestions (new devices, level limits)
    from .suggest import register_services  # noqa: PLC0415

    register_services(hass, _engines)
    # 0.1.0b25: "Tænd igen" (the list of what is off right now)
    from .overview import register_services as register_b25  # noqa: PLC0415

    register_b25(hass, _engines)
    # 0.1.0b15: the cards come with the integration (no card pack needed).
    from .page import async_register_cards  # noqa: PLC0415

    try:
        await async_register_cards(hass)
    except Exception:  # the integration works without its page
        _LOGGER.exception("Sparetilstand: the cards could not be loaded")
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SparetilstandConfigEntry) -> bool:
    ensure_plug_label(hass, {**entry.data, **entry.options}.get(CONF_PLUG_LABEL, DEFAULT_PLUG_LABEL))
    engine = Engine(hass, entry)
    await engine.async_load()
    entry.runtime_data = engine
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await engine.async_start()
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def _reload(hass: HomeAssistant, entry: SparetilstandConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SparetilstandConfigEntry) -> bool:
    # 0.1.0b13: the entities go first (no entity acts on a stopping engine), then the engine saves and stops.
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        await entry.runtime_data.async_stop()
    return ok


async def async_remove_entry(hass: HomeAssistant, entry: SparetilstandConfigEntry) -> None:
    """Removing the integration puts back everything it had switched (never leaves devices off)."""
    engine = Engine(hass, entry)
    await engine.async_load()
    if any(not v.get("_dry") for v in engine.data["saved"].values()):
        engine.data.update(on=False, dry_run=False, auto=False, varsel=False, force_day="2000-01-01")
        engine._started = True  # noqa: SLF001
        engine._restore_now = True  # noqa: SLF001 – no waiting for a cheap hour when the integration goes away
        await engine.async_run(reason="remove")
        # Heat pumps are put back in steps (they must answer first): give them up to two minutes.
        for _ in range(24):
            if not engine.restoring():
                break
            await asyncio.sleep(5)
            await engine.async_run(reason="remove")
        # 0.1.0b13: wait for a run that is still busy, then nothing more (no timer, no save into the removed store).
        engine._stopping = True  # noqa: SLF001
        engine.cancel_timers()
        try:
            async with asyncio.timeout(30):
                await engine._lock.acquire()  # noqa: SLF001
            engine._lock.release()  # noqa: SLF001
        except TimeoutError:
            pass
    await engine.store.async_remove()
