"""Diagnostics: the unit's state and its recent messages, redacted."""

import enum
import time
from collections.abc import Mapping
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import DOMAIN
from .coordinator import BonaireConfigEntry
from .myclimate.const import IP_MASK, IPV4_PATTERN

TO_REDACT = {"serial", "ip"}


def _plain(value: Any) -> Any:
    """JSON-ready values: enums as values, tuples as lists, str keys, and
    addresses masked."""
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(_plain(key)): _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    if isinstance(value, str):
        return IPV4_PATTERN.sub(IP_MASK, value)
    return value


def _seconds_ago(now: float, then: float | None) -> int | None:
    """Whole seconds since a monotonic time, or None: monotonic times mean
    nothing outside this process."""
    return None if then is None else round(now - then)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: BonaireConfigEntry,
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    client = coordinator.client
    state = client.state
    integration = await async_get_integration(hass, DOMAIN)
    now = time.monotonic()
    plain_state = asdict(replace(state, pending=dict(state.pending)))
    # Shown under "connection", as seconds ago.
    for key in ("connected", "reconnect_failures", "failing_since", "session_started"):
        del plain_state[key]
    data = {
        "integration_version": str(integration.version),
        "options": dict(entry.options),
        "timings": asdict(coordinator.timings),
        "connection": {
            "connected": state.connected,
            "session_age": _seconds_ago(now, state.session_started),
            "reconnect_failures": state.reconnect_failures,
            "failing_for": _seconds_ago(now, state.failing_since),
        },
        "state": plain_state,
        "records": [
            {
                "time": datetime.fromtimestamp(at, UTC).isoformat(),
                "direction": direction,
                "text": text,
            }
            for at, direction, text in client.records
        ],
    }
    redacted: dict[str, Any] = async_redact_data(_plain(data), TO_REDACT)
    return redacted
