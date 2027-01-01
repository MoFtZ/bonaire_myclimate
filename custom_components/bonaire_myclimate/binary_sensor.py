"""Whether Home Assistant can reach the unit, and whether the unit departs
from its schedule."""

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback

from .compat import AddConfigEntryEntitiesCallback, BinarySensorDeviceClass
from .coordinator import BonaireConfigEntry, BonaireCoordinator
from .entity import BonaireEntity
from .myclimate import ApplianceType

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BonaireConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities([BonaireConnectivity(coordinator)])
    added = False

    @callback
    def add_once_reported() -> None:
        """Only a system with heating or cooling has program."""
        nonlocal added
        installation = coordinator.data.state.installation
        if added or installation is None:
            return
        if installation.has(ApplianceType.HEAT) or installation.has(ApplianceType.COOL):
            added = True
            async_add_entities([BonaireScheduleOverride(coordinator)])

    add_once_reported()
    entry.async_on_unload(coordinator.async_add_listener(add_once_reported))


class BonaireConnectivity(BonaireEntity, BinarySensorEntity):
    """On while the unit can be reached; never unavailable itself.

    A lost session alone does not turn it off: it follows the failed
    reconnects that make the other entities unavailable.
    """

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: BonaireCoordinator) -> None:
        super().__init__(coordinator, "connectivity")

    @property
    def available(self) -> bool:
        # This is what tells the user the unit cannot be reached.
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.reachable(self.coordinator.data.state)


class BonaireScheduleOverride(BonaireEntity, BinarySensorEntity):
    """On while the unit is in program with another temperature or other zones
    than its schedule has now; off too when it is not in program."""

    _attr_translation_key = "schedule_override"

    def __init__(self, coordinator: BonaireCoordinator) -> None:
        super().__init__(coordinator, "schedule_override")

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.schedule_overridden
