"""The config flow: a connection test against the simulated unit."""

from collections.abc import Generator
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_DHCP, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.const import DOMAIN, NAME
from custom_components.bonaire_myclimate.myclimate import MyClimateClient
from tests.integration.common import sim_client_factory
from tests.sim.unit import SimulatedUnit

try:
    from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
except ImportError:
    # Before, DhcpServiceInfo needs the dhcp integration's requirements
    # (see compat.py), and the flow reads no field.
    # compat(2025.2): import DhcpServiceInfo directly
    DhcpServiceInfo = SimpleNamespace

DHCP = DhcpServiceInfo(
    ip="192.0.2.34",
    hostname="gs_000001",
    macaddress="20f85e000001",
)


@pytest.fixture
def no_setup() -> Generator[None]:
    """The flow is tested on its own: setup is tested in test_init.py."""
    with patch(
        "custom_components.bonaire_myclimate.async_setup_entry",
        return_value=True,
    ):
        yield


@pytest.fixture
def flow_client(unit: SimulatedUnit) -> Generator[None]:
    """The flow's connection test finds `unit` on loopback."""
    with patch(
        "custom_components.bonaire_myclimate.config_flow.MyClimateClient",
        sim_client_factory(unit),
    ):
        yield


async def test_user_flow_creates_entry(
    hass: HomeAssistant,
    unit: SimulatedUnit,
    flow_client: None,
    no_setup: None,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == NAME
    # No address is stored: the unit is found by discovery each time.
    assert result["data"] == {}
    assert unit.connections == 1


async def test_connection_test_waits_for_the_unit_to_close(
    hass: HomeAssistant,
    flow_client: None,
    no_setup: None,
) -> None:
    """The session ends with a delete and the unit's close, so setup right
    after finds the unit free."""
    with patch.object(
        MyClimateClient,
        "stop",
        autospec=True,
        side_effect=MyClimateClient.stop,
    ) as stop:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    stop.assert_awaited_once()
    assert stop.await_args.kwargs == {"wait_for_close": True}


async def test_user_flow_cannot_connect(
    hass: HomeAssistant,
    unit: SimulatedUnit,
    no_setup: None,
) -> None:
    with (
        patch(
            "custom_components.bonaire_myclimate.config_flow.MyClimateClient",
            sim_client_factory(unit, connect=False),
        ),
        patch("custom_components.bonaire_myclimate.config_flow.CONNECT_TIMEOUT", 0.2),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert unit.connections == 0


async def test_dhcp_discovery_confirm_creates_entry(
    hass: HomeAssistant,
    flow_client: None,
    no_setup: None,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "dhcp_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {}


async def test_second_dhcp_discovery_aborts(hass: HomeAssistant) -> None:
    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"


@pytest.mark.parametrize(("source", "data"), [(SOURCE_USER, None), (SOURCE_DHCP, DHCP)])
async def test_flow_after_setup_aborts(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    source: str,
    data: object,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=data
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_entry_added_during_flow_aborts(
    hass: HomeAssistant,
    flow_client: None,
    no_setup: None,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    MockConfigEntry(domain=DOMAIN, title=NAME, version=1).add_to_hass(hass)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
