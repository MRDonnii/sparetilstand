"""Constants for Sparetilstand."""

from __future__ import annotations

DOMAIN = "sparetilstand"
STORAGE_VERSION = 1

# Levels. "Automatisk efter pris" picks a level from the price.
# 0.1.0b10: 1 to 5 levels. The internal ids (stored values, select states, matrix rows, custom part "levels", light
# profile "niveauer") never change: levels 1-3 keep the ids they always had ("Let", "Mellem", "Fuld"), levels 4/5 are
# "Niveau4"/"Niveau5". With N levels the first N ids are used. Names shown to people are separate (renamable).
LEVEL_LET = "Let"
LEVEL_MELLEM = "Mellem"
LEVEL_FULD = "Fuld"
LEVEL_4 = "Niveau4"
LEVEL_5 = "Niveau5"
LEVEL_AUTO = "Automatisk efter pris"
LEVELS = [LEVEL_LET, LEVEL_MELLEM, LEVEL_FULD, LEVEL_4, LEVEL_5]  # every possible level, lowest first
LEVEL_OPTIONS = [*LEVELS, LEVEL_AUTO]
LEVEL_COUNT_DEFAULT = 3  # existing and new installs: Let/Mellem/Høj as before
LEVEL_COUNT_MAX = len(LEVELS)
# 0.1.0b9: names shown to people. The stored values (and the select's states) stay the same, so automations,
# the card and saved data keep working; only texts say "Høj" instead of "Fuld". 0.1.0b10: default names, renamable.
LEVEL_NAMES = {LEVEL_LET: "Let", LEVEL_MELLEM: "Mellem", LEVEL_FULD: "Høj", LEVEL_4: "Meget høj", LEVEL_5: "Maks",
               LEVEL_AUTO: "Automatisk"}
# The price limit ("fra X kr") of each level is a number setting. Level 1's limit is the plan's start limit
# (pris_graense): a period starts there, and inside a period level 1 is the floor.
LEVEL_LIMIT_KEYS = {LEVEL_LET: "pris_graense", LEVEL_MELLEM: "auto_mellem", LEVEL_FULD: "auto_fuld",
                    LEVEL_4: "auto_niveau4", LEVEL_5: "auto_niveau5"}
# The light choice "Automatisk efter pris" uses on every auto level (from this row of the level table), so the
# light does not change when the price moves the level up or down. 0.1.0b10: level 2 when there are 2+ levels,
# else level 1 (see auto_light_level()).
AUTO_LIGHT_ROW = LEVEL_MELLEM


def active_levels(count: int | None) -> list[str]:
    """The ids of the first `count` levels (1-5; anything else gives the default 3)."""
    try:
        n = int(count)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        n = LEVEL_COUNT_DEFAULT
    return LEVELS[: min(max(n, 1), LEVEL_COUNT_MAX)]


def auto_light_level(count: int | None) -> str:
    """Whose light choice "Automatisk efter pris" uses: level 2 (Mellem, as in b9) when it exists, else level 1."""
    lv = active_levels(count)
    return lv[1] if len(lv) >= 2 else lv[0]


def inherit_levels(chosen: list[str] | None, seen: int | None = None) -> list[str]:
    """The levels a custom part / light profile is used on. `seen` is how many levels there were when the list was
    saved (missing = 3, everything saved before 0.1.0b10). Levels above those follow the highest level that could be
    chosen: a part saving on Høj also saves on the new levels above it, until the user chooses otherwise."""
    lst = [x for x in LEVELS if x in (chosen or [])]
    try:
        n = min(max(int(seen), 1), LEVEL_COUNT_MAX) if seen is not None else LEVEL_COUNT_DEFAULT
    except (TypeError, ValueError):
        n = LEVEL_COUNT_DEFAULT
    if LEVELS[n - 1] in lst:
        lst += [x for x in LEVELS[n:] if x not in lst]
    return lst


# 0.1.0b10: one colour per level; the scale depends on the number of levels (lowest level first).
COLOUR_GREEN = "#16a34a"
COLOUR_YELLOW = "#eab308"
COLOUR_ORANGE = "#f97316"
COLOUR_RED = "#dc2626"
COLOUR_PURPLE = "#9333ea"
_COLOUR_SCALES = {
    1: [COLOUR_RED],
    2: [COLOUR_YELLOW, COLOUR_RED],
    3: [COLOUR_GREEN, COLOUR_YELLOW, COLOUR_RED],
    4: [COLOUR_GREEN, COLOUR_YELLOW, COLOUR_ORANGE, COLOUR_RED],
    5: [COLOUR_GREEN, COLOUR_YELLOW, COLOUR_ORANGE, COLOUR_RED, COLOUR_PURPLE],
}


def level_colours(n: int | None) -> list[str]:
    """Hex colours of level 1..n: 1 red; 2 yellow, red; 3 green, yellow, red; 4 green, yellow, orange, red;
    5 green, yellow, orange, red, purple."""
    return list(_COLOUR_SCALES[len(active_levels(n))])


# 0.1.0b10: the per-part level table ("del_matrix"). One cell per part and level holds an action. Only cells the user
# sets are stored (data["cells"] = {row id: {level id: action}}); every other cell is worked out from the settings of
# before (the grouped level table, own parts' levels/auto_all, the light choice and the light profiles).
ACT_LEAVE = "ror_ikke"  # leave it as it is
ACT_OFF = "sluk"
ACT_CONFIRM = "sluk_bekraeft"  # 0.1.0b11: switch off, but ask first when the device is in use (never cut while in use)
OFF_ACTS = ("sluk", "sluk_bekraeft")
ACT_ON = "taend"
ACT_VALUE = "vaerdi"  # own parts: the value set in the part's settings
ACT_STEP = "trin_ned"  # ventilation one step down
ACT_LOWEST = "laveste"  # ventilation lowest step
ACT_NORMAL = "normalt"  # light: as usual
ACT_DIM = "svagt"  # light: dimmed (Svagt)
ACT_PRESET = "preset"  # a room: the room's own spare-preset (light profile/scene)
ACT_BLOCK = "slukket"  # light: does not turn on by itself
ACT_MOTION = "bevaegelse"  # outdoor light: no base light, full only on a person when dark
ACT_DEFAULT = "standard"  # service only: remove the cell's own choice (back to the worked-out one)
ACTION_NAMES = {
    ACT_LEAVE: "Rør ikke", ACT_OFF: "Sluk", ACT_CONFIRM: "Sluk med bekræft", ACT_ON: "Tænd", ACT_VALUE: "Sæt værdi", ACT_STEP: "Ét trin ned",
    ACT_LOWEST: "Laveste trin", ACT_NORMAL: "Normalt", ACT_DIM: "Svagt", ACT_PRESET: "Spare-preset",
    ACT_BLOCK: "Tænder ikke selv", ACT_MOTION: "Kun ved bevægelse",
}
# 0.1.0b10: outdoor light areas. The integration does not switch them; the user's own automations read the mode from
# the attribute udelys_tilstand. Fixed keys -> (row name, icon).
CONF_OUTDOOR_AREAS = "outdoor_light_areas"
OUTDOOR_AREAS = {"indkorsel": ("Udelys – indkørsel", "mdi:outdoor-lamp"), "terrasse": ("Udelys – terrasse", "mdi:outdoor-lamp")}


def level_name(level: str | None, auto: bool = False, names: dict[str, str] | None = None) -> str:
    """"Høj" for Fuld; with auto=True "Automatisk høj" etc. `names` are the user's own names (0.1.0b10).
    Unknown values are returned as they are."""
    name = (names or {}).get(level or "") or LEVEL_NAMES.get(level or "", level or "")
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
    # 0.1.0b10: levels 4/5 start like Høj (everything off). 0.1.0b13: their light is Svagt (the room presets), not
    # Slukket, on new installs; adding a level copies the level below it (Engine._copy_level).
    LEVEL_4: {"l": LIGHT_DIM, "p": 1, "s": 1, "k": 1, "u": 1, "v": 1, "e": 1},
    LEVEL_5: {"l": LIGHT_DIM, "p": 1, "s": 1, "k": 1, "u": 1, "v": 1, "e": 1},
}
# The text entity (state max 255 characters) shows and takes the rows of levels 1-3 only, as before; rows 4/5 are
# set with the service sparetilstand.set_niveauer (or a text value that only names them).
MATRIX_TEXT_ROWS = [LEVEL_LET, LEVEL_MELLEM, LEVEL_FULD]

# Where "who switched it on" is tracked (same values as the YAML input_select.sparetilstand_kilde).
SOURCE_MANUAL = "manuel"
SOURCE_PLAN = "plan"
SOURCE_PLAN_END = "plan_slut"
SOURCE_MANUAL_OFF = "manuel_fra"
SOURCE_DOWNTIME = "nedetid"  # 0.1.0b20: switched off by the downtime brake (HA was down too long)
SOURCE_CHEAP = "billig"  # 0.1.0b21: "til strømmen er billig" ended it
SOURCE_PAUSE = "pause"  # 0.1.0b21: paused for 1-4 hours or the rest of the day
SOURCE_AWAY = "vaek"  # 0.1.0b36: started automatically because nobody is home
SOURCE_NIGHT = "nat"  # 0.1.0b36: started automatically during night hours

# Domains that may never be touched. The selectors never offer them, and validation refuses them.
FORBIDDEN_DOMAINS = {"lock", "alarm_control_panel", "camera", "siren", "lawn_mower", "vacuum", "valve", "water_heater"}

# Number settings: key -> (default, min, max, step, unit, icon)
NUMBERS: dict[str, tuple[float, float, float, float, str | None, str]] = {
    "pris_graense": (5.0, 0.0, 30.0, 0.25, "kr/kWh", "mdi:cash-lock"),
    "prisspring": (0.0, 0.0, 20.0, 0.25, "kr/kWh", "mdi:chart-bell-curve-cumulative"),
    "mindste_timer": (4.0, 0.0, 24.0, 0.5, "h", "mdi:timer-sand"),
    "altid_over": (8.0, 0.0, 50.0, 0.25, "kr/kWh", "mdi:alert-octagon"),
    "auto_mellem": (6.5, 0.0, 50.0, 0.25, "kr/kWh", "mdi:gauge"),
    "auto_fuld": (8.0, 0.0, 50.0, 0.25, "kr/kWh", "mdi:gauge-full"),
    # 0.1.0b10: limits of levels 4/5 (only used when there are that many levels)
    "auto_niveau4": (10.0, 0.0, 50.0, 0.25, "kr/kWh", "mdi:gauge-full"),
    "auto_niveau5": (12.0, 0.0, 50.0, 0.25, "kr/kWh", "mdi:alert-octagon-outline"),
    "auto_hold_min": (30.0, 0.0, 240.0, 1.0, "min", "mdi:timer-lock-outline"),
    "hul_minutter": (60.0, 0.0, 240.0, 15.0, "min", "mdi:arrow-collapse-horizontal"),
    "standby_watt": (15.0, 1.0, 200.0, 1.0, "W", "mdi:power-plug-off"),
    "pynt_watt": (0.0, 0.0, 2000.0, 5.0, "W", "mdi:string-lights"),
    "svagt_procent": (20.0, 1.0, 100.0, 1.0, "%", "mdi:brightness-4"),
    # 0.1.0b20: after a downtime this long (hours) everything is put back at once at the start (0: only when the period
    # ended meanwhile)
    "nedetid_timer": (2.0, 0.0, 24.0, 0.5, "h", "mdi:restart-alert"),
    # 0.1.0b21: the spare light (room presets) turns on softly over this many seconds (0 = at once)
    "fade_sek": (1.0, 0.0, 5.0, 0.5, "s", "mdi:transition"),
    # 0.1.0b36: automatic saving when nobody is home or during night hours
    "vaek_pris_graense": (0.0, 0.0, 30.0, 0.25, "kr/kWh", "mdi:home-export-outline"),
    "nat_pris_graense": (0.0, 0.0, 30.0, 0.25, "kr/kWh", "mdi:weather-night"),
    "nat_fra": (23.0, 0.0, 23.0, 1.0, "kl.", "mdi:weather-night"),
    "nat_til": (6.0, 0.0, 23.0, 1.0, "kl.", "mdi:weather-sunset-up"),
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
# 0.1.0b13: rooms whose ambient helpers may be switched off (missing: the dim rooms + light profile rooms, i.e. the
# common rooms; ambient helpers in bedrooms/children's rooms are left on). Helpers without a room are global.
CONF_LIGHT_AMBIENT_ROOMS = "light_ambient_rooms"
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
CONF_NEVER_TOUCH = "never_touch"  # 0.1.0b12: entities Sparetilstand must never switch off or change
SERVICE_TIMEOUT_S = 30  # 0.1.0b12: a device call that hangs longer counts as failed
HEAT_WAIT_MAX_S = 6 * 3600  # 0.1.0b12: heat pumps/ventilation are put back when reachable, waiting up to 6 hours
CONF_NOTIFY_URL = "notify_url"
CONF_NOTIFY_AFTER = "notify_after"

CONF_DH_PRICE = "district_heat_price"
CONF_DH_PRICE_VALUE = "district_heat_price_value"
CONF_COP = "cop"
CONF_COP_VALUE = "cop_value"

DEFAULT_PLUG_LABEL = "sparetilstand_sluk"
PRINTER_UNSURE = ("unknown", "unavailable", "offline")  # 0.1.0b12: busy while the plug is on
PRINTER_ENDED = ("finish", "failed")  # 0.1.0b12: a print just ended -> cool down first
PRINTER_COOL_S = 600
PRINTER_LOW_S = 300  # 0.1.0b12: the power must be low this long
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
CONF_OUTDOOR_TEMP = "outdoor_temp"  # 0.1.0b31: outdoor temperature for the heat pumps' standby (auto when empty)
CONF_HEAT_REPLACED = "heat_replaced"  # 0.1.0b18: subtract the other heat source for heat pumps (default off)
CONF_MAIN_METER = "main_meter"  # 0.1.0b18: the house meter, for a cross-check only (else the Energy dashboard's grid)
CONF_SAVINGS_KINDS = "savings_kinds"  # 0.1.0b18: {row id: spar|indhent|udskudt} overrides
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
