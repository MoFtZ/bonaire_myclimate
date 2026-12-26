"""Constants for the Bonaire MyClimate integration."""

from typing import Final

DOMAIN: Final = "bonaire_myclimate"

NAME: Final = "Bonaire MyClimate"
MANUFACTURER: Final = "Bonaire"
MODEL: Final = "MyClimate"

# The device identifier and the climate unique ID, fixed so the IDs never
# change with the unit; the other unique IDs add a suffix to it.
BASE_ID: Final = "Bonaire MyClimate"

# The wall controller's own schedule: shown, never offered.
PRESET_PROGRAM: Final = "program"

# How long setup waits for the unit, in seconds.
CONNECT_TIMEOUT: Final = 30.0

# The Repairs issue shown while the unit cannot be reached.
ISSUE_POWER_CYCLE: Final = "power_cycle_module"

SERVICE_SEND_RAW: Final = "send_raw_command"
SERVICE_SET_ZONES: Final = "set_zones"
ATTR_RAW_COMMAND: Final = "raw_command"
ATTR_ZONES: Final = "zones"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"

# Raised once for an entry made when zones were climate presets.
ISSUE_UPGRADED: Final = "upgraded"
