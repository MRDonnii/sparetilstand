"""0.1.0b5: meter auto-detection picks the switched load's energy, never the relay's own use."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

ENERGY = {"device_class": "energy", "unit_of_measurement": "kWh", "state_class": "total_increasing"}
POWER = {"device_class": "power", "unit_of_measurement": "W", "state_class": "measurement"}


def _device(hass, name: str) -> str:
    entry = MockConfigEntry(domain="shelly", entry_id=f"cfg_{name}")
    entry.add_to_hass(hass)
    return dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={("shelly", name)}).id


def _ent(hass, dev: str, entity_id: str, uid: str, attrs: dict | None = None, *, platform: str = "shelly",
         tk: str | None = None, name: str | None = None, state: str = "1.0") -> None:
    domain, obj = entity_id.split(".", 1)
    e = er.async_get(hass).async_get_or_create(domain, platform, uid, suggested_object_id=obj, device_id=dev,
                                               translation_key=tk, original_name=name)
    assert e.entity_id == entity_id
    hass.states.async_set(entity_id, state, attrs or {})


def shelly_1pm_g3(hass, obj: str, mac: str, *, energy_obj: str | None = None, danish: bool = True,
                  powercalc: str | None = None) -> None:
    """A Shelly Gen3 1PM as the brother's HA has it: channel energy/power, returned, consumed, a monthly
    utility meter and Powercalc's "Device Energy/Power" (the relay's own use) on the same device."""
    dev = _device(hass, mac)
    ch = f"{mac}-switch:0"
    en = energy_obj or (f"{obj}_energi" if danish else f"{obj}_energy")
    _ent(hass, dev, f"switch.{obj}", ch, state="on")
    _ent(hass, dev, f"sensor.{obj}_{'effekt' if danish else 'power'}", f"{ch}-power", POWER,
         name="Elektrisk effekt" if danish else "Power", state="450")
    _ent(hass, dev, f"sensor.{en}", f"{ch}-energy", ENERGY, name="Energi" if danish else "Energy", state="812.4")
    _ent(hass, dev, f"sensor.{obj}_energy_returned", f"{ch}-ret_energy", ENERGY, tk="energy_returned",
         name="Energy returned", state="0.0")
    _ent(hass, dev, f"sensor.{obj}_energy_consumed", f"{ch}-consumed_energy_switch", ENERGY,
         tk="energy_consumed", name="Energy consumed", state="812.4")
    _ent(hass, dev, f"sensor.{obj}_energi_maned", f"um_{mac}", ENERGY, platform="utility_meter",
         name="Energi Måned", state="40.1")
    if powercalc:
        _ent(hass, dev, f"sensor.{powercalc}_device_power", f"pc_{ch}", POWER, platform="powercalc",
             name="Device Power", state="0.6")
        _ent(hass, dev, f"sensor.{powercalc}_device_energy", f"pc_{ch}_energy", ENERGY, platform="powercalc",
             name="Device Energy", state="3.2")


HEAT = {**OPTIONS, "heat_pumps": [
    {"climate": "climate.kokken_varmepumpe", "name": "Køkken", "power": "sensor.varmepumper_varmepumpe_kokken_effekt"},
    {"climate": "climate.1_sal_varmepumpe", "name": "1. sal", "power": "sensor.shelly1pmg3_aabbcc000004_effekt"},
]}


async def test_brother_shelly_gen3_picks_channel_energy_not_device_energy(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    shelly_1pm_g3(hass, "varmepumper_varmepumpe_kokken", "AABBCC000003", powercalc="varmepumpe_kokken")
    shelly_1pm_g3(hass, "shelly1pmg3_aabbcc000004", "AABBCC000004", powercalc="varmepumpe_1_sal")
    _, eng = await setup(hass, monkeypatch, calls=calls, options=HEAT)
    src = eng.row_sources(fresh=True)
    assert src["varme0"]["ids"] == ["sensor.varmepumper_varmepumpe_kokken_energi"] and src["varme0"]["how"] == "auto"
    assert src["varme1"]["ids"] == ["sensor.shelly1pmg3_aabbcc000004_energi"] and src["varme1"]["kind"] == "energy"
    # From the switch, and from the relay's own sensors (if someone picked those as the part's meter).
    assert eng.find_meter("switch.varmepumper_varmepumpe_kokken") == [
        ("sensor.varmepumper_varmepumpe_kokken_energi", "energy")]
    assert eng.find_meter("sensor.varmepumpe_kokken_device_power") == [
        ("sensor.varmepumper_varmepumpe_kokken_energi", "energy")]
    assert eng.find_meter("sensor.varmepumpe_kokken_device_energy") == [
        ("sensor.varmepumper_varmepumpe_kokken_energi", "energy")]
    assert eng.power_entity("switch.varmepumper_varmepumpe_kokken") == "sensor.varmepumper_varmepumpe_kokken_effekt"


async def test_gen3_english_energy_and_device_energy(hass, calls, monkeypatch):  # noqa: F811
    """Both end in _energy (the old rule then found nothing and fell back to a power sensor, maybe the relay's)."""
    set_world(hass)
    shelly_1pm_g3(hass, "varmtvand", "AABBCCDDEEFF", energy_obj="shelly1pmg3_aabbccddeeff_energy", danish=False,
                  powercalc="varmtvand")
    _, eng = await setup(hass, monkeypatch, calls=calls)
    assert eng.find_meter("switch.varmtvand") == [("sensor.shelly1pmg3_aabbccddeeff_energy", "energy")]
    assert eng.find_meter("sensor.varmtvand_power") == [("sensor.shelly1pmg3_aabbccddeeff_energy", "energy")]


async def test_override_always_wins(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    shelly_1pm_g3(hass, "varmepumper_varmepumpe_kokken", "AABBCC000003", powercalc="varmepumpe_kokken")
    opts = {**HEAT, "energy_sources": {"varme0": "sensor.varmepumpe_kokken_device_energy"}}
    _, eng = await setup(hass, monkeypatch, calls=calls, options=opts)
    src = eng.row_sources(fresh=True)
    assert src["varme0"]["ids"] == ["sensor.varmepumpe_kokken_device_energy"] and src["varme0"]["how"] == "valgt"


async def test_tie_settled_by_recent_use(hass, calls, monkeypatch):  # noqa: F811
    """Two equally good channel-energy sensors on one device: the one that used the most in 14 days."""
    set_world(hass)
    dev = _device(hass, "meter")
    _ent(hass, dev, "switch.boiler", "boiler-relay", state="on")
    _ent(hass, dev, "sensor.boiler_a", "meter-a-energy", ENERGY, name="Energy", state="5")
    _ent(hass, dev, "sensor.boiler_b", "meter-b-energy", ENERGY, name="Energy", state="900")
    _, eng = await setup(hass, monkeypatch, calls=calls)
    assert eng.find_meter("switch.boiler") == [("sensor.boiler_a", "energy")]  # stable choice until use is known

    asked = []

    async def fake_stats(ids, back, period, types):
        asked.append((set(ids), period))
        if period == "day":
            return {"sensor.boiler_a": [{"change": 0.1}] * 14, "sensor.boiler_b": [{"change": 2.0}] * 14}
        return {}

    monkeypatch.setattr(eng, "_stats", fake_stats)
    hass.config.components.add("recorder")
    await eng.async_refresh_baselines(force=True)
    assert ({"sensor.boiler_a", "sensor.boiler_b"}, "day") in asked
    assert eng.find_meter("switch.boiler") == [("sensor.boiler_b", "energy")]


async def test_user_parts_unchanged(hass, calls, monkeypatch):  # noqa: F811
    """The user's own meters (names as on a real install) resolve exactly as before 0.1.0b5."""
    set_world(hass)
    g = _device(hass, "AABBCC000001")  # shelly1pmg3 Qlima garagen
    _ent(hass, g, "switch.qlima_garagen", "AABBCC000001-switch:0", state="on")
    _ent(hass, g, "sensor.qlima_garagen_power", "AABBCC000001-switch:0-power", POWER, name="Power")
    _ent(hass, g, "sensor.qlima_garagen_energy", "AABBCC000001-switch:0-energy", ENERGY, name="Energy")
    _ent(hass, g, "sensor.garagen_qlima_garagen_energy_returned", "AABBCC000001-switch:0-ret_energy", ENERGY,
         tk="energy_returned")
    for i, n in enumerate(("qlima_garagen_daily_energy", "qlima_garagen_monthly_energy",
                           "qlima_garagen_hourly_energy", "garagen_qlima_garagen_daglig_forbrug")):
        _ent(hass, g, f"sensor.{n}", f"um_g{i}", ENERGY, platform="utility_meter")
    for out, room in ((0, "stuen"), (1, "kokken")):
        d = _device(hass, f"pro4pm_{out}")  # shellypro4pm-aabbcc000002 Output n
        ch = f"AABBCC000002-switch:{out}"
        _ent(hass, d, f"switch.teknikrum_qlima_{room}", ch, state="on")
        _ent(hass, d, f"sensor.teknikrum_qlima_{room}_power", f"{ch}-power", POWER, name="Power")
        _ent(hass, d, f"sensor.teknikrum_qlima_{room}_energy", f"{ch}-energy", ENERGY, name="Energy")
        _ent(hass, d, f"sensor.teknikrum_qlima_{room}_energy_returned", f"{ch}-ret_energy", ENERGY,
             tk="energy_returned")
        _ent(hass, d, f"sensor.shellypro4pm_aabbcc000002_output_{out}_energy_consumed",
             f"{ch}-consumed_energy_switch", ENERGY, tk="energy_consumed", name="Energy consumed")
        for i, n in enumerate(("daglig_forbrug", "hourly_energy", "monthly_energy")):
            _ent(hass, d, f"sensor.varmepumpe_{room}_{n}", f"um_{room}{i}", ENERGY, platform="utility_meter")
    q = _device(hass, "qlima_stuen")  # Qlima Control's own device
    _ent(hass, q, "climate.varmepumpe_stuen", "qlima-stuen-climate", state="heat")
    _ent(hass, q, "sensor.varmepumpe_stuen_energy", "qlima-stuen-energy", ENERGY, platform="qlima_control")
    _ent(hass, q, "sensor.varmepumpe_stuen_energy_this_month", "qlima-stuen-energy-month", ENERGY,
         platform="qlima_control")
    k = _device(hass, "kiosk")
    _ent(hass, k, "sensor.teknikrum_th_kiosk_energy", "AABBCC000005-switch:0-energy", ENERGY, name="Energy")
    _ent(hass, k, "sensor.shelly1pmminig3_aabbcc000005_energy_consumed", "AABBCC000005-switch:0-consumed_energy_switch",
         ENERGY, tk="energy_consumed")
    hass.states.async_set("sensor.lys_total_energy", "321.0", ENERGY)

    opts = {**OPTIONS, "light_energy": "sensor.lys_total_energy",
            "energy_sources": {"skaerm": "sensor.teknikrum_th_kiosk_energy"},
            "heat_pumps": [
                {"climate": "climate.varmepumpe_stuen", "power": "sensor.teknikrum_qlima_stuen_power"},
                {"climate": "climate.varmepumpe_kokken", "power": "sensor.teknikrum_qlima_kokken_power"},
                {"climate": "climate.varmepumpe_garagen", "power": "sensor.qlima_garagen_power"},
            ]}
    _, eng = await setup(hass, monkeypatch, calls=calls, options=opts)
    src = eng.row_sources(fresh=True)
    assert src["lys"]["ids"] == ["sensor.lys_total_energy"]
    assert src["varme0"]["ids"] == ["sensor.teknikrum_qlima_stuen_energy"]
    assert src["varme1"]["ids"] == ["sensor.teknikrum_qlima_kokken_energy"]
    assert src["varme2"]["ids"] == ["sensor.qlima_garagen_energy"]
    assert all(src[r]["kind"] == "energy" and src[r]["how"] == "auto" for r in ("varme0", "varme1", "varme2"))
    for target, meter in (
        ("switch.qlima_garagen", "sensor.qlima_garagen_energy"),
        ("switch.teknikrum_qlima_stuen", "sensor.teknikrum_qlima_stuen_energy"),
        ("switch.teknikrum_qlima_kokken", "sensor.teknikrum_qlima_kokken_energy"),
        ("climate.varmepumpe_stuen", "sensor.varmepumpe_stuen_energy"),
        ("sensor.qlima_garagen_energy", "sensor.qlima_garagen_energy"),
    ):
        assert eng.find_meter(target) == [(meter, "energy")], target
    assert eng.power_entity("switch.qlima_garagen") == "sensor.qlima_garagen_power"
