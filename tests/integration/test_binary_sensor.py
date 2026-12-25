"""The connectivity sensor against the simulated unit."""

from unittest.mock import MagicMock, patch

from homeassistant.const import STATE_OFF, STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.compat import BinarySensorDeviceClass
from custom_components.bonaire_myclimate.coordinator import BonaireCoordinator
from custom_components.bonaire_myclimate.myclimate import MyClimateState
from tests.integration.common import UNIQUE_ID, until
from tests.sim.unit import SimulatedUnit

ENTITY_ID = "binary_sensor.bonaire_myclimate_connectivity"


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
