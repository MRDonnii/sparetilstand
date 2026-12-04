"""0.1.0b31: a heat pump that was already off saves its own use while off at the outdoor temperature (the compressor's
sump heater), from hours it stood off with the supply on; the outdoor sensor is found by itself."""

from __future__ import annotations

from datetime import UTC

from homeassistant.util import dt as dt_util

from custom_components.sparetilstand import estimate as E
from custom_components.sparetilstand import offuse as OU

from .test_engine import OPTIONS, calls, set_world, setup  # noqa: F401

T0 = 1_800_000_000.0 - (1_800_000_000.0 % 3600)


def test_off_profile_by_outdoor_temperature():
    rows, temps = {}, {}
    for i in range(48):
        ts = T0 + i * 3600
        temps[ts] = -1.0 if i < 16 else (3.0 if i < 32 else 7.0)
        rows[ts] = 0.042 if i < 16 else (0.022 if i < 32 else 0.003)
    rows[T0 + 50 * 3600] = 0.9  # running (not off): left out
    off = [[T0, T0 + 48 * 3600]]
    prof = OU.off_profile(rows, temps, off, UTC)
    assert prof["t"] == {"-2": 0.042, "2": 0.022, "6": 0.003} and prof["n"] == 48
    assert OU.lookup(prof, -0.5, 3) == 0.042 and OU.lookup(prof, 7.9, 3) == 0.003
    assert OU.lookup(prof, 0.5, 3) in (0.022, 0.042)  # the 0..2 bucket is missing: a neighbour
    assert OU.lookup(prof, None, 3) is not None  # no temperature: the hour of day / all off hours
    assert OU.intersect([[0, 10], [20, 30]], [[5, 25]]) == [[5, 10], [20, 25]]
    assert OU.off_profile(rows, temps, [], UTC) == {}


async def test_off_heat_pump_counts_its_cold_standby(hass, calls, monkeypatch):  # noqa: F811
    set_world(hass)
    hass.states.async_set("sensor.heat_pump_living_power", "0", {"unit_of_measurement": "W", "device_class": "power"})
    hass.states.async_set("sensor.heat_pump_living_udetemperatur", "1.0",
                          {"device_class": "temperature", "state_class": "measurement"})
    hass.states.async_set("sensor.house_udetemperatur_ut", "-1.0", {"device_class": "temperature", "state_class": "measurement"})
    hass.states.async_set("sensor.house_udetemperatur_max", "9", {"device_class": "temperature", "state_class": "measurement"})
    _, eng = await setup(hass, monkeypatch, calls=calls)
    assert eng.outdoor_entity() == "sensor.house_udetemperatur_ut"  # not the heat pump's own sensor, not a max
    tz = dt_util.get_default_time_zone()
    now = dt_util.utcnow().timestamp()
    src = eng.row_sources(fresh=True)["varme0"]
    eng.baselines["varme0"] = E.flat_profile(22.8)  # median incl. heating days
    eng.off_prof["varme0"] = {"t": {"-2": 0.042, "2": 0.022, "6": 0.004}, "h": {}, "all": 0.02, "n": 300}
    eng.data["saved"]["varme"] = {"u": [{"id": "climate.heat_pump_living", "c": "off", "q": "on", "pw": 1.8}], "w": 0, "wd": 0}
    assert abs(eng.count_base("varme0", src, now, tz) - 0.042) < 1e-9  # cold: above the median, not the 1.8 W reading
    hass.states.async_set("sensor.house_udetemperatur_ut", "7.0", {"device_class": "temperature", "state_class": "measurement"})
    assert abs(eng.count_base("varme0", src, now, tz) - 0.004) < 1e-9
    eng.data["saved"]["varme"]["u"][0]["c"] = "heat"  # it was running: the usual use
    assert abs(eng.count_base("varme0", src, now, tz) - 0.0228) < 1e-9
    eng.options = {**eng.options, "outdoor_temp": "sensor.heat_pump_living_udetemperatur"}
    assert eng.outdoor_entity() == "sensor.heat_pump_living_udetemperatur"
