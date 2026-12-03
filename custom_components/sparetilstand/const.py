"""Constants for Sparetilstand."""

from __future__ import annotations

DOMAIN = "sparetilstand"
STORAGE_VERSION = 1

# Levels. "Automatisk efter pris" picks Let/Mellem/Fuld from the price.
LEVEL_LET = "Let"
LEVEL_MELLEM = "Mellem"
LEVEL_FULD = "Fuld"
LEVEL_AUTO = "Automatisk efter pris"
LEVELS = [LEVEL_LET, LEVEL_MELLEM, LEVEL_FULD]
LEVEL_OPTIONS = [*LEVELS, LEVEL_AUTO]
# 0.1.0b9: names shown to people. The stored values (and the select's states) stay the same, so automations,
# the card and saved data keep working; only texts say "Høj" instead of "Fuld".
LEVEL_NAMES = {LEVEL_LET: "Let", LEVEL_MELLEM: "Mellem", LEVEL_FULD: "Høj", LEVEL_AUTO: "Automatisk"}
# The light choice "Automatisk efter pris" uses on every auto level (from this row of the level table), so the
# light does not change when the price moves the level up or down.
AUTO_LIGHT_ROW = LEVEL_MELLEM


def level_name(level: str | None, auto: bool = False) -> str:
    """"Høj" for Fuld; with auto=True "Automatisk høj" etc. Unknown values are returned as they are."""
    name = LEVEL_NAMES.get(level or "", level or "")
    if auto and level in LEVELS:
        return f"Automatisk {name.lower()}"
    return name

LIGHT_NORMAL = "Normalt"
LIGHT_DIM = "Svagt"
LIGHT_OFF = "Slukket"
LIGHT_OPTIONS = [LIGHT_NORMAL, LIGHT_DIM, LIGHT_OFF]

WHEN_TOP = "Kun de dyreste timer"
WHEN_OVER = "Over prisgrænsen"
WHEN_DAY = "Hele dagen"
WHEN_OPTIONS = [WHEN_TOP, WHEN_OVER, WHEN_DAY]

# Parts. The short keys are the same as the YAML version (niveau_dele), so the card works unchanged.
PART_LIGHT = "lys"
PART_DECOR = "pynt"
PART_SCREEN = "skaerm"
PART_PLUGS = "stik"
PART_EXHAUST = "udsugning"
PART_HEAT = "varme"
PART_VENT = "ventilation"
PART_ORDER = [PART_LIGHT, PART_SCREEN, PART_DECOR, PART_HEAT, PART_VENT, PART_PLUGS, PART_EXHAUST]
# matrix key -> part
MATRIX_KEYS = {"p": PART_DECOR, "s": PART_SCREEN, "k": PART_PLUGS, "u": PART_EXHAUST, "v": PART_HEAT, "e": PART_VENT}
PART_TO_KEY = {v: k for k, v in MATRIX_KEYS.items()} | {PART_LIGHT: "l"}

DEFAULT_MATRIX: dict[str, dict[str, object]] = {
    LEVEL_LET: {"l": LIGHT_NORMAL, "p": 1, "s": 1, "k": 1, "u": 1, "v": 0, "e": 0},
    LEVEL_MELLEM: {"l": LIGHT_DIM, "p": 1, "s": 1, "k": 1, "u": 1, "v": 1, "e": 1},
    LEVEL_FULD: {"l": LIGHT_OFF, "p": 1, "s": 1, "k": 1, "u": 1, "v": 1, "e": 1},
}

# Where "who switched it on" is tracked (same values as the YAML input_select.sparetilstand_kilde).
SOURCE_MANUAL = "manuel"
SOURCE_PLAN = "plan"
SOURCE_PLAN_END = "plan_slut"
SOURCE_MANUAL_OFF = "manuel_fra"

# Domains that may never be touched. The selectors never offer them, and validation refuses them.
FORBIDDEN_DOMAINS = {"lock", "alarm_control_panel", "camera", "siren", "lawn_mower", "vacuum", "valve", "water_heater"}

# Number settings: key -> (default, min, max, step, unit, icon)
NUMBERS: dict[str, tuple[float, float, float, float, str | None, str]] = {
    "pris_graense": (5.0, 0.0, 30.0, 0.25, "kr/kWh", "mdi:cash-lock"),
    "mindste_timer": (4.0, 0.0, 24.0, 0.5, "h", "mdi:timer-sand"),
    "altid_over": (8.0, 0.0, 50.0, 0.25, "kr/kWh", "mdi:alert-octagon"),
    "auto_mellem": (6.5, 0.0, 50.0, 0.25, "kr/kWh", "mdi:gauge"),
    "auto_fuld": (8.0, 0.0, 50.0, 0.25, "kr/kWh", "mdi:gauge-full"),
    "auto_hold_min": (30.0, 0.0, 240.0, 1.0, "min", "mdi:timer-lock-outline"),
    "hul_minutter": (60.0, 0.0, 240.0, 15.0, "min", "mdi:arrow-collapse-horizontal"),
    "standby_watt": (15.0, 1.0, 200.0, 1.0, "W", "mdi:power-plug-off"),
    "pynt_watt": (0.0, 0.0, 2000.0, 5.0, "W", "mdi:string-lights"),
    "svagt_procent": (20.0, 1.0, 100.0, 1.0, "%", "mdi:brightness-4"),
}

# Option keys
CONF_PRICE_ENTITY = "price_entity"
CONF_TOMORROW_ENTITY = "tomorrow_entity"
CONF_RESOLUTION = "resolution"
CONF_RESOLUTION_ENTITY = "resolution_entity"
RES_QUARTER = "quarter"
RES_HOUR = "hour"
RES_ENTITY = "entity"

CONF_LIGHT_AMBIENT = "light_ambient"
CONF_DIM_AREAS = "dim_areas"
CONF_DIM_EXCLUDE = "dim_exclude"
# 0.1.0b9: automations that are a person's switch (e.g. a wall switch handled in HA): what they turn on counts as
# turned on by hand, so it is never dimmed or capped.
CONF_MANUAL_AUTOMATIONS = "manual_automations"
CONF_DIM_EXCLUDE_PATTERN = "dim_exclude_pattern"
CONF_LIGHT_AUTOMATIONS = "light_automations"

CONF_DECOR_CONTROLLERS = "decor_controllers"
CONF_DECOR_ENTITIES = "decor_entities"
CONF_DECOR_POWER = "decor_power"

CONF_SCREEN_ENTITIES = "screen_entities"
CONF_SCREEN_PRESENCE = "screen_presence"
CONF_SCREEN_BUSY = "screen_busy"
CONF_SCREEN_AUTOMATIONS = "screen_automations"
# 0.1.0b8: "absent" = off when nobody is there (default), "always" = off for the whole period
CONF_SCREEN_MODE = "screen_mode"
SCREEN_ABSENT = "absent"
SCREEN_ALWAYS = "always"
SCREEN_IDLE_S = 120  # "always": a screen woken by touch goes off again after this long

CONF_PLUGS = "plugs"
CONF_PLUG_LABEL = "plug_label"
CONF_PRINTER_PLUGS = "printer_plugs"
CONF_PRINTER_STATUS = "printer_status"
CONF_PRINTER_IDLE_STATES = "printer_idle_states"
CONF_PRINTER_POWER = "printer_power"
CONF_PRINTER_POWER_MAX = "printer_power_max"

CONF_EXHAUST_AUTO = "exhaust_auto"
CONF_EXHAUST_SWITCH = "exhaust_switch"
CONF_EXHAUST_CO2 = "exhaust_co2"
CONF_EXHAUST_CO2_LIMIT = "exhaust_co2_limit"
CONF_EXHAUST_CO2_LIMIT_VALUE = "exhaust_co2_limit_value"
CONF_EXHAUST_KEEP = "exhaust_keep"
CONF_EXHAUST_PRINTER = "exhaust_printer"

CONF_HEAT_PUMPS = "heat_pumps"
CONF_HEAT_EXTRA_OFF = "heat_extra_off"
HP_CLIMATE = "climate"
HP_SUPPLY = "supply"
HP_POWER = "power"
HP_AVAILABLE = "available"
HP_FLAGS = "flags"
HP_NAME = "name"

CONF_VENT_MODE = "vent_mode"
CONF_VENT_AUTO_MODES = "vent_auto_modes"
CONF_VENT_MANUAL_MODES = "vent_manual_modes"
CONF_VENT_NORMAL = "vent_normal"
CONF_VENT_MAX = "vent_max"
CONF_VENT_MIN = "vent_min"
CONF_VENT_MIN_VALUE = "vent_min_value"
CONF_VENT_LEVEL = "vent_level"
CONF_VENT_POWER = "vent_power"

CONF_NOTIFY = "notify"
CONF_NOTIFY_URL = "notify_url"
CONF_NOTIFY_AFTER = "notify_after"

CONF_DH_PRICE = "district_heat_price"
CONF_DH_PRICE_VALUE = "district_heat_price_value"
CONF_COP = "cop"
CONF_COP_VALUE = "cop_value"

DEFAULT_PLUG_LABEL = "sparetilstand_sluk"
DEFAULT_PRINTER_IDLE = ["finish", "idle", "failed", "offline", "unknown", "unavailable"]
DEFAULT_VENT_AUTO = ["smart_auto", "local_auto", "auto"]
DEFAULT_VENT_MANUAL = ["manual"]

NOTIFY_ICON = "mdi:leaf"
NOTIFY_COLOR = "#16a34a"
ACTION_PREFIX = "SPARETILSTAND_"

SIGNAL_UPDATE = f"{DOMAIN}_update"

# ---------------------------------------------------------------- 0.1.0b3: savings per part
CONF_LIGHT_ENERGY = "light_energy"  # energy (kWh) or power (W) sensor for all lights, e.g. "Lys Total"
CONF_SOURCES = "energy_sources"  # {row id: entity id} overrides
CONF_SAME_WEEKDAY = "same_weekday"
BASELINE_DAYS = 14

# ---------------------------------------------------------------- 0.1.0b3: ventilation lowest level + safety
CONF_VENT_SAVE_MODE = "vent_save_mode"
VENT_STEP = "step"
VENT_LOWEST = "lowest"
CONF_VENT_LOWEST = "vent_lowest"
CONF_VENT_CO2 = "vent_co2"
CONF_VENT_CO2_LIMIT = "vent_co2_limit"
CONF_VENT_HUM = "vent_hum"
CONF_VENT_HUM_LIMIT = "vent_hum_limit"
CONF_VENT_BOOST = "vent_boost"
VENT_CO2_HYST = 100.0
VENT_HUM_HYST = 5.0
VENT_HOLD_S = 600.0

# ---------------------------------------------------------------- 0.1.0b3: light profiles per room
PROFILE_LEVELS_DEFAULT = [LEVEL_MELLEM, LEVEL_FULD]
CONF_LUX_MAX_DEFAULT = 30.0

# ---------------------------------------------------------------- 0.1.0b3: extras
CONF_AWAY_ENTITY = "away_entity"  # binary_sensor "everybody away" (else zone.home = 0)
CONF_MACHINES = "machines"  # power sensors of dishwasher/washer/dryer
CONF_PREHEAT_CLIMATES = "preheat_climates"
CONF_PREHEAT_DEGREES = "preheat_degrees"
CONF_PREHEAT_HOURS = "preheat_hours"
CONF_PREHEAT_MAX = "preheat_max"
REPORT_ICON = "mdi:piggy-bank-outline"

# ---------------------------------------------------------------- 0.1.0b7: custom parts, price fail-safe, label
CONF_CUSTOM_PARTS = "custom_parts"
PART_CUSTOM = "egne"  # group key for the savings of all custom parts
CUSTOM_PREFIX = "custom_"
PLUG_LABEL_NAME = "Sparetilstand sluk"
PLUG_LABEL_ICON = "mdi:power-plug-off"
PLUG_LABEL_COLOR = "green"
PLUG_LABEL_DESCRIPTION = "Stik med dette mærke slukkes af Sparetilstand i dyre perioder, når det, der sidder i dem, ikke er i brug."
PRICE_MISSING_ISSUE_S = 30 * 60  # a repair issue when no prices have been seen this long
MISSING_GRACE_S = 10 * 60  # entities may load late after a restart: only report them as missing after this
STATE_DEBOUNCE_S = 10.0  # watched sensors (CO2, humidity, printer ...) trigger at most one run per this many seconds

# Light profiles turn lamps on warm white (Kelvin) where the lamp supports colour temperature.
PROFILE_KELVIN = 2400
