"""Which period is in effect, and whether the unit follows it."""

import datetime
import unittest

from myclimate.models import Period, Schedule, ZoneInfo
from myclimate.schedule import is_overridden, period_at

MONDAY = datetime.date(2027, 1, 4)


def at(day: int, clock: str) -> datetime.datetime:
    """A time on a day of the week; 0 is Monday."""
    date = MONDAY + datetime.timedelta(days=day)
    return datetime.datetime.combine(date, datetime.time.fromisoformat(clock))


def on(clock: str, set_point: int = 20, zones: tuple[str, ...] = ("1",)) -> Period:
    return Period("1", "active", datetime.time.fromisoformat(clock), set_point, zones)


def off(clock: str) -> Period:
    return Period("2", "idle", datetime.time.fromisoformat(clock), None, ())


UNUSED = Period("3", "disabled", None, None, ())


def unit(
    set_point: int | None = 20, zones: str = "1", mode: str = "program", system="on"
) -> ZoneInfo:
    fields = {"system": system, "type": "heat", "mode": mode, "zoneList": zones}
    if set_point is not None:
        fields["setPoint"] = str(set_point)
    empty = ZoneInfo(None, None, None, None, None, None, {}, (), {})
    return empty.with_fields(fields)


class TestPeriodAt(unittest.TestCase):
    def test_the_last_to_start(self):
        morning, leave, evening = on("06:30"), off("08:30"), on("17:00", 22)
        # In any order: the time decides, not the number.
        schedule = Schedule({"weekday": (evening, morning, leave, UNUSED)})
        for clock, period in [
            ("06:30", morning),
            ("08:29", morning),
            ("08:30", leave),
            ("23:59", evening),
            ("06:29", evening),  # since Monday
        ]:
            with self.subTest(clock=clock):
                self.assertIs(period_at(schedule, at(1, clock)), period)

    def test_a_day_without_periods_goes_on_from_the_day_before(self):
        last = off("22:00")
        schedule = Schedule({"weekday": (on("06:30"), last), "weekend": (UNUSED,) * 4})
        self.assertIs(period_at(schedule, at(6, "12:00")), last)

    def test_the_range_with_the_fewest_days(self):
        ranges = {
            "all": (on("06:00", 18),),
            "Weekend": (on("06:00", 19),),
            "saturday": (on("06:00", 21),),
        }
        for day, set_point in [(0, 18), (5, 21), (6, 19)]:
            with self.subTest(day=day):
                period = period_at(Schedule(ranges), at(day, "12:00"))
                self.assertEqual(period.set_point, set_point)

    def test_every_day(self):
        for name in ("all", "weekly"):
            with self.subTest(name=name):
                period = period_at(Schedule({name: (on("06:00", 18),)}), at(6, "12:00"))
                self.assertEqual(period.set_point, 18)

    def test_nothing_in_use(self):
        for ranges in ({}, {"weekday": (UNUSED,) * 4}, {"holiday": (on("06:00"),)}):
            with self.subTest(ranges=ranges):
                self.assertIsNone(period_at(Schedule(ranges), at(0, "12:00")))


class TestIsOverridden(unittest.TestCase):
    schedule = Schedule({"all": (on("06:30", 20, ("1", "2")), off("08:30"))})

    def check(self, zone: ZoneInfo, clock: str) -> bool:
        return is_overridden(self.schedule, zone, at(0, clock))

    def test_during_a_period(self):
        self.assertFalse(self.check(unit(20, "1,2"), "07:30"))
        self.assertFalse(self.check(unit(20, "2,1"), "07:30"))
        self.assertFalse(self.check(unit(20, "Common,1,2"), "07:30"))
        self.assertTrue(self.check(unit(22, "1,2"), "07:30"))
        self.assertTrue(self.check(unit(20, "1"), "07:30"))

    def test_while_the_schedule_has_it_off(self):
        self.assertFalse(self.check(unit(236, "1"), "12:00"))
        self.assertFalse(self.check(unit(None, "1"), "12:00"))
        self.assertTrue(self.check(unit(21, "1"), "12:00"))

    def test_around_a_change_both_sides_count(self):
        before, after = unit(20, "1,2"), unit(236, "1,2")
        for clock in ("08:26", "08:30", "08:34"):
            with self.subTest(clock=clock):
                self.assertFalse(self.check(before, clock))
                self.assertFalse(self.check(after, clock))
                self.assertTrue(self.check(unit(25, "1,2"), clock))
        self.assertTrue(self.check(before, "08:36"))
        self.assertTrue(self.check(after, "08:24"))

    def test_not_in_program(self):
        self.assertFalse(self.check(unit(25, mode="thermo"), "07:30"))
        self.assertFalse(self.check(unit(25, system="off"), "07:30"))
