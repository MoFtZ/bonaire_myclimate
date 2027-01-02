"""The integration's actions: changing the climate and zones, reading and
setting the schedule, and sending raw commands."""

from collections.abc import Callable, Coroutine
from functools import partial
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service

from .compat import SERVICE_CALL_HAS_HASS
from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_DAYS,
    ATTR_FAN_SPEED,
    ATTR_LEVEL,
    ATTR_MODE,
    ATTR_PERIODS,
    ATTR_RAW_COMMAND,
    ATTR_SCHEDULE,
    ATTR_SYSTEM,
    ATTR_TEMPERATURE,
    ATTR_TIME,
    ATTR_ZONES,
    DOMAIN,
    SERVICE_GET_SCHEDULE,
    SERVICE_SEND_RAW,
    SERVICE_SET_CLIMATE,
    SERVICE_SET_SCHEDULE,
    SERVICE_SET_ZONES,
)
from .coordinator import BonaireConfigEntry
from .entity import current_zone, not_ready, send_command, translated_error
from .myclimate import (
    ApplianceType,
    CommandError,
    CommandFailure,
    Entry,
    MyClimateError,
    Period,
    commands,
)
from .myclimate.const import FIELD_NAME_PATTERN
from .myclimate.models import PERIODS
from .myclimate.schedule import RANGE_NAMES
from .schema import vol


def _raw_command(value: Any) -> dict[str, str]:
    """A dict of tag names to string values; the names are checked here."""
    if not isinstance(value, dict):
        raise vol.Invalid("expected a dictionary of fields")
    fields: dict[str, str] = {}
    for key, field in value.items():
        if not isinstance(key, str) or not FIELD_NAME_PATTERN.fullmatch(key):
            raise vol.Invalid(
                f"invalid field name {key!r}: use letters, digits and underscores, "
                "starting with a letter"
            )
        fields[key] = cv.string(field)
    return fields


SEND_RAW_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_RAW_COMMAND): _raw_command,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


def _not_none(value: Any) -> Any:
    """No value is not no zones: only an empty list turns them all off.

    A template that renders to none must not close every zone.
    """
    if value is None:
        raise vol.Invalid("zones needs a value; give [] for no zones")
    return value


_ZONES = vol.All(_not_none, cv.ensure_list, [cv.string])

SET_ZONES_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ZONES): _ZONES,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


def _whole_number(value: Any) -> int:
    """A whole number, also as 3.0 or "3": a fraction is refused, not cut.

    The range is checked with the mode, for one message.
    """
    try:
        number = float(value)
        whole = int(number)
    except (TypeError, ValueError, OverflowError) as error:
        raise vol.Invalid("expected a whole number") from error
    if whole != number:
        raise vol.Invalid("expected a whole number")
    return whole


SET_CLIMATE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_SYSTEM): vol.All(cv.string, vol.Coerce(ApplianceType)),
        vol.Required(ATTR_MODE): cv.string,
        vol.Optional(ATTR_TEMPERATURE): _whole_number,
        vol.Optional(ATTR_FAN_SPEED): vol.All(_whole_number, vol.Coerce(str)),
        vol.Optional(ATTR_LEVEL): vol.All(_whole_number, vol.Coerce(str)),
        vol.Optional(ATTR_ZONES): _ZONES,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


GET_SCHEDULE_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string})


def _entry(value: dict[str, Any]) -> Entry:
    zones = value.get(ATTR_ZONES)
    if zones is not None and ATTR_TEMPERATURE not in value:
        raise vol.Invalid("zones needs a temperature; without one, it turns off")
    return Entry(
        time=value[ATTR_TIME].replace(second=0, microsecond=0),
        set_point=value.get(ATTR_TEMPERATURE),
        zones=tuple(zones) if zones is not None else None,
    )


_ENTRY = vol.Schema(
    {
        vol.Required(ATTR_TIME): cv.time,
        vol.Optional(ATTR_TEMPERATURE): _whole_number,
        vol.Optional(ATTR_ZONES): vol.All(_ZONES, vol.Length(min=1)),
    }
)

SET_SCHEDULE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DAYS): vol.All(cv.string, vol.Lower, vol.In(RANGE_NAMES)),
        vol.Required(ATTR_PERIODS): vol.All(
            [vol.All(_ENTRY, _entry)], vol.Length(max=PERIODS)
        ),
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


def _loaded_entry(hass: HomeAssistant, entry_id: str | None) -> BonaireConfigEntry:
    """The requested entry, or the one loaded entry; it must be loaded."""
    if entry_id is not None:
        entry = hass.config_entries.async_get_entry(entry_id)
        entries = [entry] if entry is not None and entry.domain == DOMAIN else []
    else:
        entries = hass.config_entries.async_entries(DOMAIN)
    for entry in entries:
        if entry.state is ConfigEntryState.LOADED:
            return entry
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="not_loaded",
    )


async def _send_raw(hass: HomeAssistant, call: ServiceCall) -> None:
    entry = _loaded_entry(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
    try:
        await entry.runtime_data.client.send_raw(call.data[ATTR_RAW_COMMAND])
    except MyClimateError as error:
        raise translated_error(error) from error


async def _async_send_raw(call: ServiceCall) -> None:
    await _send_raw(call.hass, call)


async def _set_zones(hass: HomeAssistant, call: ServiceCall) -> None:
    """One change to exactly these zones, built like a zone switch's."""
    coordinator = _loaded_entry(hass, call.data.get(ATTR_CONFIG_ENTRY_ID)).runtime_data
    zone = current_zone(coordinator)
    installation = coordinator.data.state.installation
    if installation is None:
        raise not_ready()
    await send_command(
        coordinator,
        partial(commands.set_zones, installation, zone, call.data[ATTR_ZONES]),
    )


async def _async_set_zones(call: ServiceCall) -> None:
    await _set_zones(call.hass, call)


async def _set_climate(hass: HomeAssistant, call: ServiceCall) -> None:
    """One change to this system and mode, with its settings and zones."""
    coordinator = _loaded_entry(hass, call.data.get(ATTR_CONFIG_ENTRY_ID)).runtime_data
    zone = current_zone(coordinator)
    installation = coordinator.data.state.installation
    if installation is None:
        raise not_ready()
    await send_command(
        coordinator,
        partial(
            commands.set_climate,
            installation,
            zone,
            call.data[ATTR_SYSTEM],
            call.data[ATTR_MODE],
            set_point=call.data.get(ATTR_TEMPERATURE),
            speed=call.data.get(ATTR_FAN_SPEED),
            level=call.data.get(ATTR_LEVEL),
            zone_ids=call.data.get(ATTR_ZONES),
        ),
    )


async def _async_set_climate(call: ServiceCall) -> None:
    await _set_climate(call.hass, call)


def _period(period: Period) -> dict[str, Any]:
    return {
        "period": period.id,
        "state": period.state,
        "time": period.time.strftime("%H:%M") if period.time is not None else None,
        "temperature": period.set_point,
        "zones": list(period.zones),
    }


async def _get_schedule(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    """The wall controller's schedule, as the unit reports it."""
    entry = _loaded_entry(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
    try:
        schedule = await entry.runtime_data.async_get_schedule()
    except MyClimateError as error:
        if isinstance(error, CommandError) and error.reason is CommandFailure.TIMEOUT:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_schedule",
            ) from error
        raise translated_error(error) from error
    return {
        ATTR_SCHEDULE: {
            days: [_period(period) for period in periods]
            for days, periods in schedule.ranges.items()
        }
    }


async def _async_get_schedule(call: ServiceCall) -> ServiceResponse:
    return await _get_schedule(call.hass, call)


async def _set_schedule(hass: HomeAssistant, call: ServiceCall) -> None:
    """Replace the periods of one range of days."""
    coordinator = _loaded_entry(hass, call.data.get(ATTR_CONFIG_ENTRY_ID)).runtime_data
    installation = coordinator.data.state.installation
    if installation is None:
        raise not_ready()
    try:
        await coordinator.async_set_schedule(
            installation, call.data[ATTR_DAYS], call.data[ATTR_PERIODS]
        )
    except MyClimateError as error:
        raise translated_error(error) from error


async def _async_set_schedule(call: ServiceCall) -> None:
    await _set_schedule(call.hass, call)


def async_setup_services(hass: HomeAssistant) -> None:
    """Register the services once, from `async_setup`."""
    # compat(2025.1): register the _async_* handlers only
    send_raw: Callable[[ServiceCall], Coroutine[Any, Any, None]] = (
        _async_send_raw if SERVICE_CALL_HAS_HASS else partial(_send_raw, hass)
    )
    set_zones: Callable[[ServiceCall], Coroutine[Any, Any, None]] = (
        _async_set_zones if SERVICE_CALL_HAS_HASS else partial(_set_zones, hass)
    )
    set_climate: Callable[[ServiceCall], Coroutine[Any, Any, None]] = (
        _async_set_climate if SERVICE_CALL_HAS_HASS else partial(_set_climate, hass)
    )
    get_schedule: Callable[[ServiceCall], Coroutine[Any, Any, ServiceResponse]] = (
        _async_get_schedule if SERVICE_CALL_HAS_HASS else partial(_get_schedule, hass)
    )
    set_schedule: Callable[[ServiceCall], Coroutine[Any, Any, None]] = (
        _async_set_schedule if SERVICE_CALL_HAS_HASS else partial(_set_schedule, hass)
    )
    # Administrators only: it replaces what was entered at the wall.
    async_register_admin_service(
        hass, DOMAIN, SERVICE_SET_SCHEDULE, set_schedule, schema=SET_SCHEDULE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_SCHEDULE,
        get_schedule,
        schema=GET_SCHEDULE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_CLIMATE,
        set_climate,
        schema=SET_CLIMATE_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SEND_RAW,
        send_raw,
        schema=SEND_RAW_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_ZONES,
        set_zones,
        schema=SET_ZONES_SCHEMA,
    )
