"""What the schedule has in effect, whether the unit follows it, and the
periods to write to it."""

import datetime
from collections.abc import Iterable
from dataclasses import dataclass

from .commands import TEMPERATURE_MAX, TEMPERATURE_MIN, temperature
from .errors import InvalidCommandError, InvalidCommandReason
from .models import (
    COMMON_ZONE,
    PERIODS,
    ApplianceType,
    Installation,
    Period,
    Schedule,
    ZoneInfo,
)

_DAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
_RANGES = {
    **{name: (day,) for day, name in enumerate(_DAYS)},
    "weekday": range(5),
    "weekdays": range(5),
    "weekend": range(5, 7),
    "all": range(7),
    "weekly": range(7),
}
# The names that can be written, whichever the unit uses at the moment.
RANGE_NAMES = tuple(_RANGES)
# The unit's clock may differ from ours, and it reports a change a little
# after making it: this close to one, before and after both count.
_MARGIN = datetime.timedelta(minutes=5)


def in_program(zone: ZoneInfo) -> bool:
    return zone.is_on and zone.mode == "program"


def _all_periods_on(schedule: Schedule, day: int) -> tuple[Period, ...]:
    """A day's periods (0 is Monday), also those not in use.

    From the range with the fewest days, if several have it.
    """
    days = {name: _RANGES.get(name.lower(), ()) for name in schedule.ranges}
    names = [name for name in days if day in days[name]]
    if not names:
        return ()
    return schedule.ranges[min(names, key=lambda name: len(days[name]))]


def _periods_on(schedule: Schedule, day: int) -> list[tuple[datetime.time, Period]]:
    """The periods in use on a day, by time."""
    used = [
        (period.time, period)
        for period in _all_periods_on(schedule, day)
        if period.time is not None and period.state != "disabled"
    ]
    return sorted(used, key=lambda entry: entry[0])


def period_at(schedule: Schedule, when: datetime.datetime) -> Period | None:
    """The period in effect: the last one to start, maybe on an earlier day."""
    for days_ago in range(8):
        day = when - datetime.timedelta(days=days_ago)
        started = [
            period
            for start, period in _periods_on(schedule, day.weekday())
            if days_ago or start <= when.time()
        ]
        if started:
            return started[-1]
    return None


def _follows(zone: ZoneInfo, period: Period | None) -> bool:
    if period is None or period.state != "active":
        # Nothing to heat or cool to: the unit then reports no temperature,
        # or a number that cannot be one.
        return (
            zone.set_point is None
            or not TEMPERATURE_MIN <= zone.set_point <= TEMPERATURE_MAX
        )
    zones, wanted = set(zone.zone_list), set(period.zones)
    same_zones = not wanted or zones - {COMMON_ZONE} == wanted - {COMMON_ZONE}
    return zone.set_point == period.set_point and same_zones


def is_overridden(schedule: Schedule, zone: ZoneInfo, now: datetime.datetime) -> bool:
    """Whether the unit is in program with another temperature or other zones
    than the schedule's. `now` is the local time."""
    return in_program(zone) and not any(
        _follows(zone, period_at(schedule, when))
        for when in (now - _MARGIN, now, now + _MARGIN)
    )


@dataclass(frozen=True)
class Entry:
    """A period to write: on at a set point, or off without one.

    `zones` are those to have on; None is every zone.
    """

    time: datetime.time
    set_point: int | None = None
    zones: tuple[str, ...] | None = None


def build_periods(
    installation: Installation, entries: Iterable[Entry]
) -> tuple[Period, ...]:
    """All the periods of a range, in order of time; those left are not in use.

    The schedule is shared by heating and cooling, so a zone of either will do.
    """
    listed = tuple(
        dict.fromkeys(
            zone
            for appliance in (ApplianceType.HEAT, ApplianceType.COOL)
            for zone in installation.zones[appliance]
        )
    )
    if not listed:
        raise InvalidCommandError(
            InvalidCommandReason.UNSUPPORTED, "Only heating and cooling have a schedule"
        )
    ordered = sorted(entries, key=lambda entry: entry.time)
    if len(ordered) > PERIODS:
        raise InvalidCommandError(
            InvalidCommandReason.OUT_OF_RANGE, f"At most {PERIODS} periods"
        )
    if len({entry.time for entry in ordered}) < len(ordered):
        raise InvalidCommandError(
            InvalidCommandReason.SAME_TIME, "Two periods start at the same time"
        )
    periods: list[Period] = []
    for number, entry in enumerate(ordered, start=1):
        if entry.set_point is None:
            periods.append(Period(str(number), "idle", entry.time, None, ()))
            continue
        temperature(entry.set_point)  # checks the range
        wanted = listed if entry.zones is None else entry.zones
        if not wanted or not set(wanted) <= set(listed):
            raise InvalidCommandError(
                InvalidCommandReason.ZONE_UNAVAILABLE,
                f"Zones {wanted!r} are not all in {listed!r}",
            )
        zones = tuple(zone for zone in listed if zone in wanted)
        periods.append(
            Period(str(number), "active", entry.time, entry.set_point, zones)
        )
    for number in range(len(periods) + 1, PERIODS + 1):
        periods.append(Period(str(number), "disabled", None, None, ()))
    return tuple(periods)


def has_periods(schedule: Schedule, days: str, wanted: Iterable[Period]) -> bool:
    """Whether each of these days has these periods.

    Day by day, as the unit groups the days anew after a change.
    """
    wanted = tuple(wanted)
    return all(
        same_periods(_all_periods_on(schedule, day), wanted) for day in _RANGES[days]
    )


def same_periods(reported: Iterable[Period], wanted: Iterable[Period]) -> bool:
    """Whether the unit has these periods; only what each state uses counts."""
    return [_used(period) for period in reported] == [_used(p) for p in wanted]


def _used(period: Period) -> tuple[object, ...]:
    if period.state == "disabled":
        return ("disabled",)
    if period.state == "idle":
        return ("idle", period.time)
    return (period.state, period.time, period.set_point, frozenset(period.zones))
