"""Config flow: find the unit, then add the single MyClimate system."""

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.core import HomeAssistant

from .compat import DhcpServiceInfo
from .const import CONNECT_TIMEOUT, DOMAIN, NAME
from .coordinator import async_get_discovery_targets
from .myclimate import DiscoveryTarget, MyClimateClient, MyClimateState

_LOGGER = logging.getLogger(__name__)


async def async_find_unit(hass: HomeAssistant) -> bool:
    """Run a client until the unit answers; whether it did.

    The same client as at runtime, so this tests what setup needs: the
    local port, discovery on Home Assistant's networks and the unit
    connecting back. The stop waits for the unit to close the session, so
    the entry's setup right after finds the unit free.
    """

    def create_task(coro: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        return hass.async_create_background_task(coro, name, eager_start=False)

    async def targets() -> list[DiscoveryTarget]:
        return await async_get_discovery_targets(hass)

    def ignore(_state: MyClimateState) -> None:
        pass

    client = MyClimateClient(targets=targets, on_state=ignore, create_task=create_task)
    try:
        await client.start()
        async with asyncio.timeout(CONNECT_TIMEOUT):
            await client.wait_ready()
    except (OSError, TimeoutError):
        _LOGGER.debug("No MyClimate unit found", exc_info=True)
        return False
    finally:
        await client.stop(wait_for_close=True)
    return True


class BonaireConfigFlow(ConfigFlow, domain=DOMAIN):
    """Find the unit, then create the entry; no address is stored."""

    VERSION = 1
    # Minor version 2: the notice of what changed was raised (__init__.py).
    MINOR_VERSION = 2

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        return await self._async_confirm("user", user_input)

    async def async_step_dhcp(
        self,
        discovery_info: DhcpServiceInfo,
    ) -> ConfigFlowResult:
        """The unit's Wi-Fi module joined the network.

        The flow holds the generic discovery ID: one discovery flow at a
        time, and none once the entry exists.
        """
        await self._async_handle_discovery_without_unique_id()
        self._set_confirm_only()
        return await self.async_step_dhcp_confirm()

    async def async_step_dhcp_confirm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        return await self._async_confirm("dhcp_confirm", user_input)

    async def _async_confirm(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        """Show a confirm form, then look for the unit and create the entry."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if await async_find_unit(self.hass):
                return self.async_create_entry(title=NAME, data={})
            errors["base"] = "cannot_connect"
        return self.async_show_form(step_id=step_id, errors=errors)
