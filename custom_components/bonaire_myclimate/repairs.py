"""Repair flows: the notice of what changed is fixable.

The notice stays persistent, so a restart before the user has read it does
not lose it. Submitting the confirm form is how they dismiss it: Home
Assistant deletes the issue when the flow finishes.
"""

from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow
from homeassistant.core import HomeAssistant


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Only the notice of what changed is fixable; it needs a confirmation."""
    return ConfirmRepairFlow()
