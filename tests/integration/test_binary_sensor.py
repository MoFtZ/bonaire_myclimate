"""The binary sensors against the simulated unit."""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    EntityCategory,
)
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.bonaire_myclimate.compat import BinarySensorDeviceClass
from custom_components.bonaire_myclimate.const import DOMAIN
from custom_components.bonaire_myclimate.coordinator import BonaireCoordinator
from custom_components.bonaire_myclimate.myclimate import MyClimateState
from tests.integration.common import ENTITY_ID as CLIMATE_ID
from tests.integration.common import UNIQUE_ID, external, set_up, until
from tests.integration.plugin import (
    MockConfigEntry,
    async_fire_time_changed,
)
from tests.sim.unit import SimulatedUnit

ENTITY_ID = "binary_sensor.bonaire_myclimate_connectivity"
OVERRIDE_ID = "binary_sensor.bonaire_myclimate_schedule_override"
SCHEDULE_REQUEST = b"<myclimate><get>getprogram</get></myclimate>"


def climate(hass: HomeAssistant) -> State:
    state = hass.states.get(CLIMATE_ID)
    assert state is not None
    return state


def connectivity(hass: HomeAssistant) -> State:
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    return state


async def test_connectivity_attributes(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    state = connectivity(hass)

    assert state.state == STATE_ON
    assert state.attributes["device_class"] == BinarySensorDeviceClass.CONNECTIVITY
    entry = er.async_get(hass).async_get(ENTITY_ID)
    assert entry is not None
    assert entry.unique_id == f"{UNIQUE_ID}_connectivity"
    assert entry.entity_category is EntityCategory.DIAGNOSTIC


async def test_connectivity_off_while_unreachable(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    client = loaded_entry.runtime_data.client

    # The sensor reports the outage instead of going unavailable with the
    # other entities.
    with patch.object(unit, "_discovered", lambda data: None):
        unit.close_session()
        await until(lambda: client.state.reconnect_failures >= 2)
        await hass.async_block_till_done()
        assert connectivity(hass).state == STATE_OFF

    await until(lambda: connectivity(hass).state == STATE_ON)


async def test_connectivity_stays_on_through_a_lost_session(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    client = loaded_entry.runtime_data.client
    states: list[str] = []

    @callback
    def record(event: Event) -> None:
        if event.data["entity_id"] == ENTITY_ID:
            states.append(event.data["new_state"].state)

    hass.bus.async_listen(EVENT_STATE_CHANGED, record)
    connections = unit.connections

    unit.close_session()
    await until(lambda: unit.connections > connections and client.state.connected)
    await hass.async_block_till_done()

    assert STATE_OFF not in states
    assert connectivity(hass).state == STATE_ON


async def test_connectivity_off_until_a_session_is_up(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    answer = unit._answer

    async def no_zone_info(request: bytes, writer: object) -> None:
        if b"getzoneinfo" not in request:
            await answer(request, writer)

    # The unit reports its installation and then stalls: the handshake
    # fails with the installation known, and no session was ever up.
    with patch.object(unit, "_answer", no_zone_info):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        client = config_entry.runtime_data.client
        await until(
            lambda: (
                client.state.installation is not None
                and client.state.reconnect_failures >= 1
            )
        )
        await hass.async_block_till_done()
        assert connectivity(hass).state == STATE_OFF

    await until(lambda: connectivity(hass).state == STATE_ON)


async def test_reachable_once_failures_are_forgotten(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    # Default timings: unreachable from three failed reconnects.
    coordinator = BonaireCoordinator(hass, config_entry, client_factory=MagicMock())

    assert coordinator.reachable(MyClimateState(connected=True))
    assert not coordinator.reachable(MyClimateState())
    # Connected again after an outage, but the session is young: its
    # failures still count until it has lasted.
    young = MyClimateState(connected=True, reconnect_failures=3)
    assert not coordinator.reachable(young)
    assert coordinator.reachable(MyClimateState(connected=True, reconnect_failures=2))
    # An installation alone is no session: a handshake can fail after it.
    assert not coordinator.reachable(MyClimateState(installation=MagicMock()))


async def test_connection_logged_after_setup(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
) -> None:
    """Off first, then on: the logbook skips a first state, not a change."""
    changes: list[tuple[str | None, str]] = []

    @callback
    def record(event: Event) -> None:
        if event.data["entity_id"] == ENTITY_ID:
            old, new = event.data["old_state"], event.data["new_state"]
            changes.append((old and old.state, new.state))

    hass.bus.async_listen(EVENT_STATE_CHANGED, record)
    await set_up(hass, config_entry)

    assert changes == [(None, STATE_OFF), (STATE_OFF, STATE_ON)]


async def test_other_entities_wait_for_the_unit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    with patch.object(unit, "_discovered", lambda data: None):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        assert connectivity(hass).state == STATE_OFF
        # Not registered either: Home Assistant would save its HVAC modes
        # as only off, for whatever reads them before the unit reports.
        assert hass.states.get(CLIMATE_ID) is None
        assert er.async_get(hass).async_get(CLIMATE_ID) is None
        assert hass.states.async_entity_ids("switch") == []

    await until(lambda: hass.states.get(CLIMATE_ID) is not None)
    await until(lambda: connectivity(hass).state == STATE_ON)
    modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.FAN_ONLY]
    assert climate(hass).attributes["hvac_modes"] == modes
    saved = er.async_get(hass).async_get(CLIMATE_ID)
    assert saved is not None
    assert saved.capabilities is not None
    assert saved.capabilities["hvac_modes"] == modes
    assert len(hass.states.async_entity_ids("switch")) == 2


def override(hass: HomeAssistant) -> str:
    state = hass.states.get(OVERRIDE_ID)
    assert state is not None
    return state.state


def all_day(set_point: int, zones: str = "1") -> list[bytes]:
    """A schedule with the same period in effect at any time."""
    return [
        (
            "<myclimate><response>getprogram</response><range>all</range>"
            f'<period id="1"><time>0000</time><setPoint>{set_point}</setPoint>'
            f"<zoneList>{zones}</zoneList><state>active</state></period></myclimate>"
        ).encode()
    ]


async def start_program(
    hass: HomeAssistant, unit: SimulatedUnit, set_point: str = "20"
) -> None:
    await external(hass, unit, mode="program", setPoint=set_point, zoneList="1")


async def test_schedule_override(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    unit.schedule = all_day(20)
    assert override(hass) == STATE_OFF
    # Nothing is read for a user who does not use the schedule.
    assert SCHEDULE_REQUEST not in unit.received

    await start_program(hass, unit)
    await until(lambda: override(hass) == STATE_OFF)
    assert unit.received.count(SCHEDULE_REQUEST) == 1

    for changed, back in [
        ({"setPoint": "23"}, {"setPoint": "20"}),
        ({"zoneList": "1,2"}, {"zoneList": "1"}),
    ]:
        await external(hass, unit, **changed)
        await until(lambda: override(hass) == STATE_ON)
        await external(hass, unit, **back)
        await until(lambda: override(hass) == STATE_OFF)

    await external(hass, unit, setPoint="23")
    await until(lambda: override(hass) == STATE_ON)
    await external(hass, unit, mode="thermo")
    assert override(hass) == STATE_OFF


async def test_edited_schedule_is_no_override(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    unit.schedule = all_day(20)
    await start_program(hass, unit)
    await until(lambda: override(hass) == STATE_OFF)
    states: list[str] = []

    @callback
    def record(event: Event) -> None:
        if event.data["entity_id"] == OVERRIDE_ID:
            states.append(event.data["new_state"].state)

    hass.bus.async_listen(EVENT_STATE_CHANGED, record)
    unit.schedule = all_day(23)
    await external(hass, unit, setPoint="23")
    coordinator = loaded_entry.runtime_data
    await until(lambda: unit.received.count(SCHEDULE_REQUEST) == 2)
    await until(lambda: coordinator._schedule_task.done())

    assert override(hass) == STATE_OFF
    assert STATE_ON not in states


async def test_new_schedule_is_no_override_at_once(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    unit.schedule = all_day(20)
    await start_program(hass, unit)
    await until(lambda: override(hass) == STATE_OFF)

    await hass.services.async_call(
        DOMAIN,
        "set_schedule",
        {
            "days": "all",
            "periods": [{"time": "00:00", "temperature": 23, "zones": ["1"]}],
        },
        blocking=True,
    )
    assert override(hass) == STATE_OFF
    # The unit has not followed it by the time it is read again.
    await until(lambda: override(hass) == STATE_ON)


async def test_schedule_not_answered(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    unit.schedule = None
    coordinator = loaded_entry.runtime_data
    await start_program(hass, unit)
    assert override(hass) == STATE_UNKNOWN
    await until(lambda: coordinator._schedule_task.done())
    asked = unit.received.count(SCHEDULE_REQUEST)

    # Not asked again at each report, but after a while.
    unit.schedule = all_day(20)
    await external(hass, unit, setPoint="21")
    assert unit.received.count(SCHEDULE_REQUEST) == asked
    coordinator._schedule_due = 0.0
    await external(hass, unit, setPoint="20")
    await until(lambda: override(hass) == STATE_OFF)


async def test_schedule_moves_on_without_a_report(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    unit.schedule = all_day(20)
    await start_program(hass, unit)
    await until(lambda: override(hass) == STATE_OFF)

    with patch(
        "custom_components.bonaire_myclimate.coordinator.is_overridden",
        return_value=True,
    ):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=2))
        await until(lambda: override(hass) == STATE_ON)


async def test_schedule_read_again_once_old(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    unit: SimulatedUnit,
) -> None:
    coordinator = loaded_entry.runtime_data
    coordinator._thresholds = replace(coordinator._thresholds, schedule_max_age=0.0)
    unit.schedule = all_day(20)
    await start_program(hass, unit)
    await until(lambda: override(hass) == STATE_OFF)
    await until(lambda: coordinator._schedule_task.done())

    unit.push_now()
    await until(lambda: unit.received.count(SCHEDULE_REQUEST) == 2)


@pytest.mark.parametrize(
    "unit_options",
    [
        {
            "installation": "installation_evap.xml",
            "zone_info": "zoneinfo_evap_manual.xml",
        }
    ],
)
async def test_no_override_sensor_without_program(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    assert hass.states.get(ENTITY_ID) is not None
    assert hass.states.get(OVERRIDE_ID) is None
