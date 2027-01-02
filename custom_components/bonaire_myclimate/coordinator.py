"""Coordinator: the MyClimate client's state, as Home Assistant data."""

import asyncio
import ipaddress
import logging
import time
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components import network
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .compat import COORDINATOR_TAKES_ENTRY, UPDATE_FAILED_TRANSLATES
from .const import (
    BASE_ID,
    DOMAIN,
    ISSUE_PORT_IN_USE,
    ISSUE_POWER_CYCLE,
    PORT_RETRY_INTERVAL,
)
from .myclimate import (
    ApplianceType,
    DiscoveryTarget,
    Entry,
    Installation,
    MyClimateClient,
    MyClimateError,
    MyClimateState,
    Schedule,
    Timings,
    ZoneInfo,
    build_periods,
    in_program,
    is_overridden,
)
from .myclimate.const import BROADCAST_ADDRESS, PORT_LOCAL
from .myclimate.discovery import local_ip_for

_LOGGER = logging.getLogger(__name__)

# ConfigEntry is generic from Home Assistant 2024.6 only; a `type` alias is
# evaluated lazily, so older releases never subscript it.
# compat(2024.6): drop this comment
type BonaireConfigEntry = ConfigEntry[BonaireCoordinator]
type ClientFactory = Callable[..., MyClimateClient]


@dataclass(frozen=True)
class Thresholds:
    """When Home Assistant treats the unit as lost; tests scale these down."""

    # Entities become unavailable after this many failed reconnects in a
    # row, not on one lost session.
    unavailable_after_attempts: int = 3
    # Reconnecting failing this long suggests power-cycling the Wi-Fi module.
    repair_after: float = 300.0
    # In program, the schedule is read again once it is this old: it may
    # have been edited at the wall. Sooner if it could not be read.
    schedule_max_age: float = 3600.0
    schedule_retry: float = 300.0


def parse_host(value: str | None) -> str | None:
    """The unit's IPv4 address, trimmed; None if empty, for automatic.

    Raises ValueError for anything that cannot be the unit: a name, an
    IPv6 address, or an unspecified, multicast or loopback address.
    """
    host = (value or "").strip()
    if not host:
        return None
    address = ipaddress.IPv4Address(host)
    if address.is_unspecified or address.is_multicast or address.is_loopback:
        raise ValueError(f"{host} cannot be the unit's address")
    return host


async def async_get_discovery_targets(
    hass: HomeAssistant, host: str | None = None
) -> list[DiscoveryTarget]:
    """Where to send discovery: the unit's address if given, else broadcasts.

    With `host`, only the unit, from the address that reaches it: never a
    broadcast besides. Without, each enabled IPv4 address of HA sends to
    its subnet's broadcast address. Looked up on every discovery attempt,
    so a changed address or network setting is used without a reload.
    """
    if host is not None:
        # Not network.async_get_source_ip: on a network not enabled in Home
        # Assistant it gives an address the unit may not reach. Enabled is
        # for finding devices; this one was named by the user.
        try:
            return [DiscoveryTarget(local_ip_for(host), host)]
        except OSError:
            _LOGGER.debug("No route to the MyClimate unit", exc_info=True)
            return []
    targets: list[DiscoveryTarget] = []
    for adapter in await network.async_get_adapters(hass):
        if not adapter["enabled"]:
            continue
        for address in adapter["ipv4"]:
            ip = address["address"]
            prefix = address["network_prefix"]
            subnet = ipaddress.IPv4Network(f"{ip}/{prefix}", strict=False)
            targets.append(DiscoveryTarget(ip, str(subnet.broadcast_address)))
    if not targets:
        source_ip = await network.async_get_source_ip(hass)
        targets.append(DiscoveryTarget(source_ip, BROADCAST_ADDRESS))
    return targets


def zone_ids(installation: Installation | None) -> list[str]:
    """Every zone with a switch, in the unit's order."""
    ids: list[str] = []
    if installation is not None:
        for appliance in ApplianceType:
            for zone_id in installation.zones_for(appliance):
                if zone_id not in ids:
                    ids.append(zone_id)
    return ids


@dataclass(frozen=True)
class BonaireData:
    """What the entities show, computed once per report from the unit.

    `zone` is the last reported zone info with the pending fields applied,
    so controls show a request at once; None until the unit has reported.
    """

    state: MyClimateState
    zone: ZoneInfo | None

    @classmethod
    def of(cls, state: MyClimateState) -> "BonaireData":
        zone = state.zone_info
        if zone is None:
            return cls(state, None)
        return cls(state, zone.with_fields(state.pending, state.installation))


class BonaireCoordinator(DataUpdateCoordinator[BonaireData]):
    """Owns the client; every report from the unit updates the entities.

    It does not poll: the unit reports changes by itself, and the session's
    keep-alive checks the connection. A refresh asks the unit for zone info;
    the answer arrives as a report, which updates the entities, and the
    refresh then returns that same view, so
    (`always_update=False`) the entities are not updated a second time
    unless the data changed meanwhile. Entities become unavailable only
    once reconnecting has failed `Thresholds.unavailable_after_attempts` times,
    not on one lost session; one line is logged when the unit is reachable
    again. The power-cycle Repairs issue is raised once reconnecting has
    failed for `Thresholds.repair_after` (checked at each report), and cleared
    once a session has lasted `Timings.stable_after`.

    It starts and stops the client, retrying the local port in the
    background while it is taken.

    It keeps the last schedule read, and in program compares the unit with
    it at each report and each minute. Before it says the schedule is
    overridden it reads it again, as an edit at the wall looks the same.
    """

    config_entry: BonaireConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: BonaireConfigEntry,
        client_factory: ClientFactory = MyClimateClient,
        timings: Timings | None = None,
        thresholds: Thresholds | None = None,
    ) -> None:
        if COORDINATOR_TAKES_ENTRY:
            super().__init__(
                hass,
                _LOGGER,
                config_entry=entry,
                name=DOMAIN,
                update_interval=None,
                always_update=False,
            )
        else:  # compat(2024.11): always pass config_entry
            super().__init__(
                hass,
                _LOGGER,
                name=DOMAIN,
                update_interval=None,
                always_update=False,
            )
            self.config_entry = entry
        self._timings = timings or Timings()
        self._thresholds = thresholds or Thresholds()
        self._was_unreachable = False
        self._has_connected = False
        self._warned_host: str | None = None
        self._device_shown: tuple[str | None, str | None] | None = None
        self._port_task: asyncio.Task[None] | None = None
        self._schedule: Schedule | None = None
        self._schedule_due = 0.0  # time.monotonic()
        self._schedule_task: asyncio.Task[None] | None = None
        self._schedule_overridden: bool | None = None
        self._stop_minutes: CALLBACK_TYPE | None = None
        self._client = client_factory(
            targets=self.async_discovery_targets,
            on_state=self._on_state,
            create_task=self._create_task,
            timings=self._timings,
        )

    @property
    def client(self) -> MyClimateClient:
        return self._client

    @property
    def listening(self) -> bool:
        """Whether the client holds the local port."""
        return self._client.started

    @property
    def schedule_overridden(self) -> bool | None:
        """Whether the unit departs from its schedule; None if not known."""
        return self._schedule_overridden

    async def async_discovery_targets(self) -> list[DiscoveryTarget]:
        return await async_get_discovery_targets(self.hass, self._host())

    async def async_start(self) -> None:
        """Start the client; if the port is taken, retry in the background.

        Retrying setup instead would remove the entities each time.
        """
        self._stop_minutes = async_track_time_interval(
            self.hass, self._each_minute, timedelta(minutes=1)
        )
        if await self._async_start_client():
            return
        _LOGGER.warning(
            "TCP port %s is in use, so the MyClimate unit cannot connect back; "
            "trying again every %.0f s",
            PORT_LOCAL,
            PORT_RETRY_INTERVAL,
        )
        self._port_task = self.config_entry.async_create_background_task(
            self.hass, self._async_start_when_free(), "bonaire_myclimate port"
        )

    async def async_stop(self, *, wait_for_close: bool = False) -> None:
        """Stop the port retry, then the client, then clear the port issue.

        In that order, so a retry cannot raise the issue again.
        `wait_for_close` waits for the unit to end the session.
        """
        if self._stop_minutes is not None:
            self._stop_minutes()
            self._stop_minutes = None
        task, self._port_task = self._port_task, None
        try:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await self._client.stop(wait_for_close=wait_for_close)
        finally:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_PORT_IN_USE)

    async def _async_start_client(self) -> bool:
        """Start the client; False, with a Repairs issue, while the port is taken."""
        try:
            await self._client.start()
        except OSError:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                ISSUE_PORT_IN_USE,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key=ISSUE_PORT_IN_USE,
                translation_placeholders={"port": str(PORT_LOCAL)},
            )
            return False
        ir.async_delete_issue(self.hass, DOMAIN, ISSUE_PORT_IN_USE)
        return True

    async def _async_start_when_free(self) -> None:
        while True:
            await asyncio.sleep(PORT_RETRY_INTERVAL)
            if await self._async_start_client():
                _LOGGER.info(
                    "TCP port %s is free; looking for the MyClimate unit", PORT_LOCAL
                )
                return

    async def async_get_schedule(self) -> Schedule:
        """Read the schedule from the unit, and keep it."""
        self._schedule = await self._client.get_schedule()
        self._schedule_read(self._thresholds.schedule_max_age)
        return self._schedule

    async def async_set_schedule(
        self, installation: Installation, days: str, entries: Iterable[Entry]
    ) -> Schedule:
        """Replace one range's periods, and keep the schedule read after."""
        periods = build_periods(installation, entries)
        self._schedule = await self._client.set_schedule(days, periods)
        self._schedule_due = time.monotonic() + self._thresholds.schedule_max_age
        # Not judged at once: the unit takes a moment to follow it.
        if self._check_schedule(self._client.state):
            self.async_update_listeners()
        return self._schedule

    async def _async_refresh_schedule(self) -> None:
        try:
            await self.async_get_schedule()
        except MyClimateError as error:
            _LOGGER.debug("Schedule not read: %s", error)
            self._schedule_read(self._thresholds.schedule_retry)

    @callback
    def _schedule_read(self, next_read: float) -> None:
        """The schedule was read, or could not be: decide with what there is."""
        self._schedule_due = time.monotonic() + next_read
        if self._check_schedule(self._client.state, just_read=True):
            self.async_update_listeners()

    @callback
    def _each_minute(self, _now: datetime) -> None:
        """The schedule moves on without a report from the unit."""
        if self._check_schedule(self._client.state):
            self.async_update_listeners()

    def _check_schedule(
        self, state: MyClimateState, *, just_read: bool = False
    ) -> bool:
        """Update `schedule_overridden`; whether it changed."""
        before = self._schedule_overridden
        zone = state.zone_info
        if zone is None or not in_program(zone):
            self._schedule_overridden = None if zone is None else False
            return self._schedule_overridden != before
        overridden = (
            is_overridden(self._schedule, zone, dt_util.now())
            if self._schedule is not None
            else None
        )
        unconfirmed = overridden is True and before is not True and not just_read
        if unconfirmed or time.monotonic() >= self._schedule_due:
            self._read_schedule_soon(state)
        if not unconfirmed:
            self._schedule_overridden = overridden
        return self._schedule_overridden != before

    def _read_schedule_soon(self, state: MyClimateState) -> None:
        running = self._schedule_task is not None and not self._schedule_task.done()
        if state.connected and not running:
            self._schedule_task = self._create_task(
                self._async_refresh_schedule(), "bonaire_myclimate schedule"
            )

    def _host(self) -> str | None:
        """The stored address, checked as the form checks it.

        Data the form did not write (another release, an edit by hand) may
        hold an empty or invalid value: that means automatic, with one
        warning, rather than sending discovery nowhere.
        """
        stored = self.config_entry.data.get(CONF_HOST)
        try:
            return parse_host(stored)
        except ValueError:
            if stored != self._warned_host:
                self._warned_host = stored
                _LOGGER.warning(
                    "The stored MyClimate address %r is not an IPv4 address the "
                    "unit could have; finding the unit automatically. Correct "
                    "or clear it with Reconfigure",
                    stored,
                )
            return None

    def _create_task(
        self,
        coro: Coroutine[Any, Any, None],
        name: str,
    ) -> asyncio.Task[None]:
        # Not eager: started as by asyncio's create_task, which the protocol
        # package is tested with.
        return self.config_entry.async_create_background_task(
            self.hass,
            coro,
            name,
            eager_start=False,
        )

    def _unreachable(self, state: MyClimateState) -> bool:
        return state.reconnect_failures >= self._thresholds.unavailable_after_attempts

    def reachable(self, state: MyClimateState) -> bool:
        """Reached, and not within the failures that mark the unit lost.

        A unit that has had a session stays reachable through a lost one,
        as the other entities stay available: it ignores a few requests
        now and then and connects back within seconds. A session that is
        up but young after an outage still counts the earlier failures
        until it has lasted `Timings.stable_after`.
        """
        reached = state.connected or self._has_connected
        return reached and not self._unreachable(state)

    def _repair_due(self, state: MyClimateState) -> bool:
        since = state.failing_since
        return (
            since is not None
            and time.monotonic() - since >= self._thresholds.repair_after
        )

    @callback
    def _on_state(self, state: MyClimateState) -> None:
        # Not the installation: a handshake that fails after it leaves one
        # behind with no session.
        self._has_connected = self._has_connected or state.connected
        self._update_device(state)
        self._update_power_cycle_issue(state)
        self._check_schedule(state)
        unreachable = self._unreachable(state)
        if unreachable:
            # Kept current for the connectivity sensor.
            self.data = BonaireData.of(state)
            self.async_set_update_error(_unreachable_error())
        else:
            # Home Assistant logs only the failure; a manual update logs no
            # recovery.
            if self._was_unreachable:
                _LOGGER.info("The Bonaire MyClimate unit is reachable again")
            self.async_set_updated_data(BonaireData.of(state))
        self._was_unreachable = unreachable

    def _update_device(self, state: MyClimateState) -> None:
        """Set the unit's firmware version and serial on the device.

        The entities are added before the unit reports them.
        """
        if (discovery := state.discovery) is None:
            return
        shown = (discovery.version or None, discovery.serial or None)
        if shown == self._device_shown:
            return
        registry = dr.async_get(self.hass)
        devices = dr.async_entries_for_config_entry(
            registry, self.config_entry.entry_id
        )
        device = next((d for d in devices if (DOMAIN, BASE_ID) in d.identifiers), None)
        if device is None:
            return
        self._device_shown = shown
        registry.async_update_device(
            device.id, sw_version=shown[0], serial_number=shown[1]
        )

    def _update_power_cycle_issue(self, state: MyClimateState) -> None:
        """Suggest a power cycle while reconnecting keeps failing.

        A session clears the issue only once it has lasted, and a new
        coordinator's first failures leave it alone: it may be from before
        a reload.
        """
        if state.connected:
            if state.failing_since is None:
                ir.async_delete_issue(self.hass, DOMAIN, ISSUE_POWER_CYCLE)
        elif self._repair_due(state):
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                ISSUE_POWER_CYCLE,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key=ISSUE_POWER_CYCLE,
            )

    async def _async_update_data(self) -> BonaireData:
        if self._unreachable(self._client.state):
            raise _unreachable_error()
        try:
            await self._client.refresh()
        except MyClimateError as error:
            # Availability follows reconnect failures only; a refresh that
            # did not finish changes nothing. One that got no reply has
            # ended the session, and was retried on the next one until its
            # deadline.
            _LOGGER.debug("Zone info refresh did not complete: %s", error)
        # The unit may have become unreachable while the refresh waited; a
        # normal return would mark the entities available again.
        if self._unreachable(self._client.state):
            raise _unreachable_error()
        return self.data


def _unreachable_error() -> UpdateFailed:
    if UPDATE_FAILED_TRANSLATES:
        return UpdateFailed(translation_domain=DOMAIN, translation_key="unreachable")
    # compat(2024.12): always raise the translated error above
    return UpdateFailed("The Bonaire MyClimate unit cannot be reached")
