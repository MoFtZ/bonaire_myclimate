"""What the schedule has in effect, and whether the unit follows it."""

import datetime

from .commands import TEMPERATURE_MAX, TEMPERATURE_MIN
from .models import COMMON_ZONE, Period, Schedule, ZoneInfo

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
# The unit's clock may differ from ours, and it reports a change a little
# after making it: this close to one, before and after both count.
_MARGIN = datetime.timedelta(minutes=5)


def in_program(zone: ZoneInfo) -> bool:
    return zone.is_on and zone.mode == "program"


def _periods_on(schedule: Schedule, day: int) -> list[tuple[datetime.time, Period]]:
    """The periods in use on a day (0 is Monday), by time.

    From the range with the fewest days, if several have it.
    """
    days = {name: _RANGES.get(name.lower(), ()) for name in schedule.ranges}
    names = [name for name in days if day in days[name]]
    if not names:
        return []
    periods = schedule.ranges[min(names, key=lambda name: len(days[name]))]
    used = [
        (period.time, period)
        for period in periods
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
