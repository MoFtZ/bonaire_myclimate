"""The config flow: a connection test against the simulated unit."""

from collections.abc import Generator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntryState,
)
from homeassistant.const import CONF_HOST, MAJOR_VERSION, MINOR_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.config_flow import async_find_unit
from custom_components.bonaire_myclimate.const import DOMAIN, NAME
from custom_components.bonaire_myclimate.myclimate import MyClimateClient
from tests.integration.common import sim_client_factory
from tests.sim.unit import SimulatedUnit

try:
    from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
except ImportError:
    # Before, DhcpServiceInfo needs the dhcp integration's requirements
    # (see compat.py), and the flow reads only its ip.
    # compat(2025.2): import DhcpServiceInfo directly
    DhcpServiceInfo = SimpleNamespace

DHCP = DhcpServiceInfo(
    ip="192.0.2.34",
    hostname="gs_000001",
    macaddress="20f85e000001",
)


def suggested(result: Any, field: str) -> str | None:
    """The value a form suggests for `field`."""
    for key in result["data_schema"].schema:
        if key == field:
            return (key.description or {}).get("suggested_value")
    raise AssertionError(f"no field {field!r}")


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
    # Left empty: no address is stored, the unit is found automatically.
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


async def test_user_flow_cannot_connect_keeps_the_address(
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
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "192.0.2.50"}
        )

    assert result["errors"] == {"base": "cannot_connect"}
    assert suggested(result, CONF_HOST) == "192.0.2.50"


async def test_user_flow_with_host(
    hass: HomeAssistant,
    flow_client: None,
    no_setup: None,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert suggested(result, CONF_HOST) is None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: " 192.0.2.50 "}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.0.2.50"}


@pytest.mark.parametrize(
    "host",
    ["unit.local", "fe80::1", "192.0.2", "0.0.0.0", "224.0.0.1", "127.0.0.1"],
)
async def test_user_flow_invalid_host(
    hass: HomeAssistant,
    unit: SimulatedUnit,
    flow_client: None,
    no_setup: None,
    host: str,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: host}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    assert unit.connections == 0


async def test_connection_test_uses_the_given_address(hass: HomeAssistant) -> None:
    """The flow tests the mode the user chose: only the unit's address."""
    clients: list[dict[str, Any]] = []

    def fake_client(**options: Any) -> AsyncMock:
        # No sockets: the client only records how it would find the unit.
        clients.append(options)
        return AsyncMock()

    with (
        patch(
            "custom_components.bonaire_myclimate.config_flow.MyClimateClient",
            fake_client,
        ),
        patch(
            "custom_components.bonaire_myclimate.config_flow.async_get_discovery_targets",
            AsyncMock(return_value=[]),
        ) as lookup,
    ):
        assert await async_find_unit(hass, "192.0.2.50")
        await clients[0]["targets"]()

    lookup.assert_awaited_once_with(hass, "192.0.2.50")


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

    # Pre-filled with the address the unit got: kept, or cleared for automatic.
    assert suggested(result, CONF_HOST) == "192.0.2.34"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {}


async def test_dhcp_discovery_keeps_the_discovered_address(
    hass: HomeAssistant,
    flow_client: None,
    no_setup: None,
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_DHCP}, data=DHCP
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.34"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: "192.0.2.34"}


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


# Before 2024.6, Home Assistant aborts a single-entry integration's
# reconfigure before the flow runs.
# compat(2024.6): drop the skip
needs_reconfigure = pytest.mark.skipif(
    (MAJOR_VERSION, MINOR_VERSION) < (2024, 6),
    reason="reconfigure of a single-entry integration needs Home Assistant 2024.6",
)


async def start_reconfigure(hass: HomeAssistant, entry: MockConfigEntry) -> Any:
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )


@needs_reconfigure
async def test_reconfigure_sets_host(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    result = await start_reconfigure(hass, loaded_entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert suggested(result, CONF_HOST) is None

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "192.0.2.50"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert loaded_entry.data == {CONF_HOST: "192.0.2.50"}
    # Reloaded: the setup that follows is the connection test.
    assert loaded_entry.state is ConfigEntryState.LOADED


@needs_reconfigure
async def test_reconfigure_clears_host(
    hass: HomeAssistant,
    unit: SimulatedUnit,
    use_sim: None,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        version=1,
        minor_version=2,
        data={CONF_HOST: "192.0.2.50"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await start_reconfigure(hass, entry)
    assert suggested(result, CONF_HOST) == "192.0.2.50"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {}


@needs_reconfigure
async def test_reconfigure_invalid_host(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    result = await start_reconfigure(hass, loaded_entry)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "unit.local"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "invalid_host"}
    assert loaded_entry.data == {}
