"""MyClimate device protocol: no Home Assistant imports allowed here."""

from .client import MyClimateClient, MyClimateState
from .discovery import DiscoveryTarget
from .errors import (
    CommandError,
    CommandFailure,
    InvalidCommandError,
    InvalidCommandReason,
    MyClimateError,
)
from .models import ApplianceType, Installation, Period, Schedule, ZoneInfo
from .schedule import Entry, build_periods, in_program, is_overridden
from .timings import Timings

__all__ = [
    "ApplianceType",
    "CommandError",
    "CommandFailure",
    "DiscoveryTarget",
    "Entry",
    "Installation",
    "InvalidCommandError",
    "InvalidCommandReason",
    "MyClimateClient",
    "MyClimateError",
    "MyClimateState",
    "Period",
    "Schedule",
    "Timings",
    "ZoneInfo",
    "build_periods",
    "in_program",
    "is_overridden",
]
