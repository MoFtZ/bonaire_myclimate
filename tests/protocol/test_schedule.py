"""Which period is in effect, whether the unit follows it, and the periods
to write."""

import datetime
import unittest

from myclimate import messages
from myclimate.errors import InvalidCommandError, InvalidCommandReason
from myclimate.models import (
    ApplianceType,
    Installation,
    Period,
    Schedule,
    ZoneInfo,
)
from myclimate.schedule import (
    Entry,
    build_periods,
    has_periods,
    is_overridden,
    period_at,
    same_periods,
)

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


def installed(heat: tuple[str, ...], cool: tuple[str, ...] = ()) -> Installation:
    zones = {ApplianceType.HEAT: heat, ApplianceType.COOL: cool, ApplianceType.EVAP: ()}
    return Installation(zones=zones, zone_names={})


TWO = installed(("1", "2"), ("1", "2"))


def entry(clock: str, *settings) -> Entry:
    return Entry(datetime.time.fromisoformat(clock), *settings)


class TestBuildPeriods(unittest.TestCase):
    def test_by_time_and_always_four(self):
        entries = [entry("08:30"), entry("06:30", 21, ("2", "1")), entry("17:00", 20)]
        self.assertEqual(
            build_periods(TWO, entries),
            (
                Period("1", "active", datetime.time(6, 30), 21, ("1", "2")),
                Period("2", "idle", datetime.time(8, 30), None, ()),
                Period("3", "active", datetime.time(17), 20, ("1", "2")),
                Period("4", "disabled", None, None, ()),
            ),
        )
        self.assertEqual(
            [period.state for period in build_periods(TWO, [])], ["disabled"] * 4
        )

    def test_a_zone_of_either_type(self):
        periods = build_periods(installed(("1",), ("1", "3")), [entry("06:30", 21)])
        self.assertEqual(periods[0].zones, ("1", "3"))

    def test_a_system_without_zones(self):
        periods = build_periods(installed(("Common",)), [entry("06:30", 21)])
        self.assertEqual(periods[0].zones, ("Common",))

    def test_refused(self):
        for installation, entries, reason in [
            (TWO, [entry("06:30", 9)], InvalidCommandReason.OUT_OF_RANGE),
            (TWO, [entry("06:30", 33)], InvalidCommandReason.OUT_OF_RANGE),
            (
                TWO,
                [entry(f"0{n}:00") for n in range(5)],
                InvalidCommandReason.OUT_OF_RANGE,
            ),
            (TWO, [entry("06:30", 21, ("3",))], InvalidCommandReason.ZONE_UNAVAILABLE),
            (TWO, [entry("06:30", 21, ())], InvalidCommandReason.ZONE_UNAVAILABLE),
            (TWO, [entry("06:30", 21), entry("06:30")], InvalidCommandReason.SAME_TIME),
            (installed(()), [entry("06:30", 21)], InvalidCommandReason.UNSUPPORTED),
        ]:
            with self.subTest(entries=entries):
                with self.assertRaises(InvalidCommandError) as raised:
                    build_periods(installation, entries)
                self.assertIs(raised.exception.reason, reason)

    def test_message(self):
        periods = build_periods(TWO, [entry("06:30", 21, ("1",)), entry("08:30")])
        self.assertEqual(
            messages.build_schedule_post("weekday", periods).decode(),
            "<myclimate><post>postprogram</post><range>weekday</range>"
            '<period id="1"><time>0630</time><setPoint>21</setPoint>'
            "<zoneList>1</zoneList><state>active</state></period>"
            '<period id="2"><time>0830</time><state>idle</state></period>'
            '<period id="3"><state>disabled</state></period>'
            '<period id="4"><state>disabled</state></period></myclimate>',
        )


class TestHasPeriods(unittest.TestCase):
    def test_day_by_day(self):
        wanted, other = (on("06:30"), off("08:30")), (on("07:00"), off("08:30"))
        schedule = Schedule({"weekday": wanted, "saturday": wanted, "sunday": other})
        for days in ("monday", "weekday", "weekdays", "saturday"):
            with self.subTest(days=days):
                self.assertTrue(has_periods(schedule, days, wanted))
        for days in ("sunday", "weekend", "all"):
            with self.subTest(days=days):
                self.assertFalse(has_periods(schedule, days, wanted))

    def test_a_day_that_is_missing(self):
        schedule = Schedule({"weekday": (on("06:30"),)})
        self.assertFalse(has_periods(schedule, "all", (on("06:30"),)))


class TestSamePeriods(unittest.TestCase):
    def test_only_what_the_state_uses(self):
        wanted = (on("06:30", 20, ("1", "2")), off("08:30"), UNUSED)
        time = datetime.time(8, 30)
        reported = (
            on("06:30", 20, ("2", "1")),
            Period("2", "idle", time, 20, ("1",)),
            Period("3", "disabled", time, 20, ("1",)),
        )
        self.assertTrue(same_periods(reported, wanted))
        self.assertFalse(same_periods(reported[:2], wanted))
        for other in (
            on("06:31", 20, ("1", "2")),
            on("06:30", 21, ("1", "2")),
            off("06:30"),
        ):
            with self.subTest(other=other):
                self.assertFalse(same_periods((other, *reported[1:]), wanted))
