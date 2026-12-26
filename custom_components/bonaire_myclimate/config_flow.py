"""Config flow: find the unit, then add the single MyClimate system."""

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .compat import DhcpServiceInfo
from .const import CONNECT_TIMEOUT, DOMAIN, NAME
from .coordinator import async_get_discovery_targets, parse_host
from .myclimate import DiscoveryTarget, MyClimateClient, MyClimateState
from .schema import vol

_LOGGER = logging.getLogger(__name__)


def _host_schema(default: str | None) -> vol.Schema:
    """The one field: the unit's address, empty for automatic."""
    return vol.Schema(
        {vol.Optional(CONF_HOST, description={"suggested_value": default}): str}
    )


def _parse_host(value: str | None) -> str | None:
    """The unit's address from the form; vol.Invalid if it cannot be."""
    try:
        return parse_host(value)
    except ValueError as error:
        raise vol.Invalid("invalid_host") from error


def _entry_data(host: str | None) -> dict[str, str]:
    """The entry's data: the address if one was given, else nothing."""
    return {} if host is None else {CONF_HOST: host}


async def async_find_unit(hass: HomeAssistant, host: str | None) -> bool:
    """Run a client until the unit answers; whether it did.

    The same client as at runtime, so this tests what setup needs: the
    local port, discovery in the chosen mode (the unit's address, or
    broadcasts on Home Assistant's networks) and the unit connecting back.
    The stop waits for the unit to close the session, so the entry's setup
    right after finds the unit free.
    """

    def create_task(coro: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        return hass.async_create_background_task(coro, name, eager_start=False)

    async def targets() -> list[DiscoveryTarget]:
        return await async_get_discovery_targets(hass, host)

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
    """Ask for the unit's address or automatic, find it, create the entry.

    The entry stores `host` only when an address was given.
    """

    VERSION = 1
    # Minor version 2: the notice of what changed was raised (__init__.py).
    MINOR_VERSION = 2

    _discovered_host: str | None = None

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
        self._discovered_host = discovery_info.ip
        return await self.async_step_dhcp_confirm()

    async def async_step_dhcp_confirm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        return await self._async_confirm("dhcp_confirm", user_input)

    # compat(2024.6): drop the README's note on reconfigure before 2024.6
    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Change the unit's address, or clear it for automatic.

        No connection test first: the running entry holds the local port
        and the unit's one connection. The reload after saving is the test,
        as setup checks that the unit answers.

        Before Home Assistant 2024.6 a single-entry integration's reconfigure
        aborts before this step runs; there, the entry is removed and added
        again (README).
        """
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        assert entry is not None
        errors: dict[str, str] = {}
        suggestion = entry.data.get(CONF_HOST)
        if user_input is not None:
            suggestion = user_input.get(CONF_HOST)
            try:
                host = _parse_host(suggestion)
            except vol.Invalid:
                errors[CONF_HOST] = "invalid_host"
            else:
                # The reason is given: older releases default to reauth's.
                return self.async_update_reload_and_abort(
                    entry, data=_entry_data(host), reason="reconfigure_successful"
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_host_schema(suggestion),
            errors=errors,
        )

    async def _async_confirm(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        """Ask for the address, then look for the unit and create the entry.

        The form suggests the address DHCP saw, and after a failure the one
        typed, so it need not be typed again.
        """
        errors: dict[str, str] = {}
        suggestion = self._discovered_host
        if user_input is not None:
            suggestion = user_input.get(CONF_HOST)
            try:
                host = _parse_host(suggestion)
            except vol.Invalid:
                errors[CONF_HOST] = "invalid_host"
            else:
                if await async_find_unit(self.hass, host):
                    return self.async_create_entry(title=NAME, data=_entry_data(host))
                errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id=step_id, data_schema=_host_schema(suggestion), errors=errors
        )
