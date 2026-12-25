"""Climate entity: the MyClimate system as the unit reports it.

HVAC modes follow the appliances the installation lists; presets are the
heat modes, the evap modes, and `program` when the unit reports it. Fan
modes are fan speeds. Requests show at once (the coordinator's pending
overlay) until the unit confirms or refuses them.
"""

import functools
import logging
from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import (
    ATTR_HVAC_MODE,
    PRESET_BOOST,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_NONE,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_WHOLE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback

from .compat import AddConfigEntryEntitiesCallback
from .const import PRESET_PROGRAM
from .coordinator import BonaireConfigEntry, BonaireCoordinator
from .entity import BonaireEntity, not_ready
from .myclimate import (
    ApplianceType,
    Installation,
    InvalidCommandError,
    InvalidCommandReason,
    ZoneInfo,
    commands,
)
from .myclimate.const import FAN_SPEEDS

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

_BASE_FEATURES = ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
_NO_FEATURES = ClimateEntityFeature(0)

# Home Assistant preset -> the unit's mode, one table per appliance type;
# the table's order is the order presets are offered.
# `program` is the unit's schedule: shown while the unit runs it, never set.
_PRESETS: dict[ApplianceType, dict[str, str]] = {
    ApplianceType.HEAT: {
        PRESET_NONE: "thermo",
        PRESET_ECO: "econ",
        PRESET_BOOST: "boost",
        PRESET_PROGRAM: "program",
    },
    ApplianceType.COOL: {PRESET_NONE: "thermo", PRESET_PROGRAM: "program"},
    ApplianceType.EVAP: {
        PRESET_NONE: "manual",
        PRESET_BOOST: "boost",
        PRESET_COMFORT: "thermo",
    },
}
# The unit's mode -> Home Assistant preset.
_MODE_PRESETS = {
    appliance: {mode: preset for preset, mode in table.items()}
    for appliance, table in _PRESETS.items()
}
# The presets offered outside program.
_OFFERED = {
    appliance: tuple(preset for preset in table if preset != PRESET_PROGRAM)
    for appliance, table in _PRESETS.items()
}

# Home Assistant 2026.11 renamed these to `native_*`: writing the old
# `_attr_*` names logs a deprecation there and stops working in 2027.11,
# while older releases know only the old names. Chosen per name, once.
# compat(2026.11): set the _attr_native_* names, drop _TEMPERATURE_ATTRS
_TEMPERATURE_ATTRS = {
    name: (
        f"_attr_native_{name}"
        if hasattr(ClimateEntity, f"native_{name}")
        else f"_attr_{name}"
    )
    for name in ("current_temperature", "target_temperature", "temperature_unit")
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BonaireConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([BonaireClimate(entry.runtime_data)])


def _hvac_modes(installation: Installation | None) -> list[HVACMode]:
    modes = [HVACMode.OFF]
    if installation is None:
        return modes
    if installation.has(ApplianceType.HEAT):
        modes.append(HVACMode.HEAT)
    if installation.has(ApplianceType.COOL) or installation.has(ApplianceType.EVAP):
        modes.append(HVACMode.COOL)
    if any(installation.has(appliance) for appliance in ApplianceType):
        modes.append(HVACMode.FAN_ONLY)
    return modes


def _has_set_point(installation: Installation | None) -> bool:
    """Heat and cool take a temperature; evap and fan only do not."""
    return installation is not None and (
        installation.has(ApplianceType.HEAT) or installation.has(ApplianceType.COOL)
    )


def _with_program(presets: tuple[str, ...], mode: str | None) -> list[str]:
    """`program` is offered only while the unit is in it."""
    return [*presets, PRESET_PROGRAM] if mode == "program" else list(presets)


def _preset_command(zone: ZoneInfo, preset: str) -> dict[str, str]:
    """The unit's mode for `preset` in the current appliance type."""
    table = _PRESETS[zone.type] if isinstance(zone.type, ApplianceType) else {}
    mode = table.get(preset)
    if mode is None:
        raise InvalidCommandError(
            InvalidCommandReason.UNSUPPORTED, f"Preset {preset!r} cannot be set"
        )
    return commands.preset(zone, mode)


def _unsupported_mode(hvac_mode: HVACMode) -> dict[str, str]:
    raise InvalidCommandError(
        InvalidCommandReason.UNSUPPORTED, f"HVAC mode {hvac_mode} is not supported"
    )


class BonaireClimate(BonaireEntity, ClimateEntity):
    """The heating and cooling system."""

    _attr_name = None
    _attr_translation_key = "bonaire"
    _attr_min_temp = commands.TEMPERATURE_MIN
    _attr_max_temp = commands.TEMPERATURE_MAX
    _attr_target_temperature_step = 1
    _attr_precision = PRECISION_WHOLE

    def __init__(self, coordinator: BonaireCoordinator) -> None:
        super().__init__(coordinator, None)
        # Set here, not on the class: the native name is not known there.
        self._set_temperature_attr("temperature_unit", UnitOfTemperature.CELSIUS)
        self._logged: set[str] = set()
        self._update_attributes()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_attributes()
        super()._handle_coordinator_update()

    def _set_temperature_attr(self, name: str, value: float | str | None) -> None:
        """Set `_attr_<name>` under the name this Home Assistant expects."""
        setattr(self, _TEMPERATURE_ATTRS[name], value)

    def _log_once(self, key: str, message: str, value: str | None) -> None:
        if key not in self._logged:
            self._logged.add(key)
            _LOGGER.warning(message, value)

    def _update_attributes(self) -> None:
        installation = self.coordinator.data.state.installation
        self._attr_hvac_modes = _hvac_modes(installation)
        self._attr_hvac_mode = None
        self._set_temperature_attr("target_temperature", None)
        self._attr_preset_modes = None
        self._attr_preset_mode = None
        self._attr_fan_modes = None
        self._attr_fan_mode = None
        features = _BASE_FEATURES

        zone = self.coordinator.data.zone
        self._set_temperature_attr(
            "current_temperature",
            zone.room_temp if zone is not None else None,
        )
        if zone is not None:
            features |= self._update_mode(zone)
        if (
            self._attr_hvac_mode is not None
            and self._attr_hvac_mode not in self._attr_hvac_modes
        ):
            # Never show a mode that is not in the list (e.g. no installation).
            self._attr_hvac_modes = [*self._attr_hvac_modes, self._attr_hvac_mode]
        if self._attr_fan_modes:
            features |= ClimateEntityFeature.FAN_MODE
        if self._attr_preset_modes:
            features |= ClimateEntityFeature.PRESET_MODE
        self._attr_supported_features = features

    def _update_mode(self, zone: ZoneInfo) -> ClimateEntityFeature:
        """Set mode, presets and fan modes; returns the target feature."""
        if zone.system == "off":
            self._attr_hvac_mode = HVACMode.OFF
            # Offered so a temperature can come with a mode; no target is
            # shown (in heat the unit reports a placeholder 10 while off).
            if _has_set_point(self.coordinator.data.state.installation):
                return ClimateEntityFeature.TARGET_TEMPERATURE
            return _NO_FEATURES
        if zone.system != "on":
            # A neutral state, logged once per value.
            self._log_once(
                f"system:{zone.system}",
                "Unknown MyClimate power state %r; please report it",
                zone.system,
            )
            return _NO_FEATURES
        if not isinstance(zone.type, ApplianceType):
            # A neutral state, logged once per type.
            self._log_once(
                f"type:{zone.type}",
                "Unknown MyClimate appliance type %r; please report it",
                zone.type,
            )
            return _NO_FEATURES
        if zone.mode is None:
            # No mode to show presets, targets or fan speeds for: either a
            # type switch not reported yet (the unit restores that type's own
            # mode), or a report without one, which is logged once.
            reported = self.coordinator.data.state.zone_info
            if reported is not None and reported.mode is None:
                self._log_once(
                    f"no-mode:{zone.type}",
                    "MyClimate reported %s without a mode; please report it",
                    zone.type,
                )
            if zone.type is ApplianceType.HEAT:
                self._attr_hvac_mode = HVACMode.HEAT
            else:
                self._attr_hvac_mode = HVACMode.COOL
            return _NO_FEATURES
        if zone.mode == "fan":
            self._attr_hvac_mode = HVACMode.FAN_ONLY
            self._attr_fan_modes = list(FAN_SPEEDS)
            self._attr_fan_mode = zone.fan_speed
            return _NO_FEATURES
        if zone.type is ApplianceType.EVAP:
            self._update_evap(zone)
            return _NO_FEATURES
        if zone.type is ApplianceType.HEAT:
            self._attr_hvac_mode = HVACMode.HEAT
            self._attr_preset_modes = _with_program(
                _OFFERED[ApplianceType.HEAT], zone.mode
            )
        else:
            self._attr_hvac_mode = HVACMode.COOL
            # Cool has no presets of its own; they show only in program.
            if zone.mode == "program":
                self._attr_preset_modes = _with_program(
                    _OFFERED[ApplianceType.COOL], "program"
                )
        self._attr_preset_mode = _MODE_PRESETS[zone.type].get(zone.mode or "")
        if zone.mode == "program":
            # The reported set point is not a target in program.
            return _NO_FEATURES
        self._set_temperature_attr("target_temperature", zone.set_point)
        return ClimateEntityFeature.TARGET_TEMPERATURE

    def _update_evap(self, zone: ZoneInfo) -> None:
        self._attr_hvac_mode = HVACMode.COOL
        preset = _MODE_PRESETS[ApplianceType.EVAP].get(zone.mode or "")
        if preset is None:
            # Pad Clean, Pump Only and anything else: cool, nothing to set.
            self._log_once(
                f"evap:{zone.mode}",
                "Evap mode %r has no presets or fan speeds in Home Assistant",
                zone.mode,
            )
            return
        self._attr_preset_modes = list(_OFFERED[ApplianceType.EVAP])
        self._attr_preset_mode = preset
        if zone.mode == "manual":
            self._attr_fan_modes = list(FAN_SPEEDS)
            self._attr_fan_mode = zone.fan_speed
        elif zone.mode == "thermo":
            # Comfort holds a level 1-8, reported as the set point.
            self._attr_fan_modes = list(FAN_SPEEDS)
            if zone.set_point is not None:
                self._attr_fan_mode = str(min(8, max(1, zone.set_point)))

    # Commands

    def _installation(self) -> Installation:
        installation = self.coordinator.data.state.installation
        if installation is None:
            raise not_ready()
        return installation

    def _mode_command(self, hvac_mode: HVACMode) -> Callable[[], Mapping[str, str]]:
        """The builder of an HVAC mode's fields.

        A mode the unit has no equivalent for gets a builder that refuses
        it, so nothing is sent.
        """
        if hvac_mode == HVACMode.OFF:
            return commands.turn_off
        if hvac_mode == HVACMode.HEAT:
            return functools.partial(
                commands.heat,
                self._installation(),
                self._zone(),
            )
        if hvac_mode == HVACMode.COOL:
            return functools.partial(
                commands.cool,
                self._installation(),
                self._zone(),
            )
        if hvac_mode == HVACMode.FAN_ONLY:
            return functools.partial(
                commands.fan_only,
                self._installation(),
                self._zone(),
            )
        return functools.partial(_unsupported_mode, hvac_mode)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._send(self._mode_command(hvac_mode))

    async def async_turn_on(self) -> None:
        await self._send(commands.turn_on)

    async def async_turn_off(self) -> None:
        await self._send(commands.turn_off)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        zone = self._zone()
        await self._send(functools.partial(_preset_command, zone, preset_mode))

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        zone = self._zone()
        await self._send(functools.partial(commands.fan_speed, zone, fan_mode))

    async def async_set_temperature(self, **kwargs: Any) -> None:
        hvac_mode = kwargs.get(ATTR_HVAC_MODE)
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            if hvac_mode is not None:
                await self.async_set_hvac_mode(hvac_mode)
            return
        value = round(float(temperature))
        if hvac_mode is None:
            # Only the set point; refused while off, where a mode is needed.
            zone = self._zone()
            await self._send(
                functools.partial(commands.with_temperature, {}, zone, value)
            )
            return
        # One post with the mode and the set point: validated as a whole,
        # so nothing is half-applied.
        mode_command = self._mode_command(hvac_mode)
        zone = self._zone()

        def build() -> dict[str, str]:
            return commands.with_temperature(mode_command(), zone, value)

        await self._send(build)
