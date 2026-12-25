"""Diagnostics: state and recent messages, with serial and addresses redacted."""

import json
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import PropertyMock, patch

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bonaire_myclimate.diagnostics import (
    async_get_config_entry_diagnostics,
)
from tests.integration.common import FAST, HOST, SERIAL

MANIFEST = (
    Path(__file__).parents[2]
    / "custom_components"
    / "bonaire_myclimate"
    / "manifest.json"
)


async def test_diagnostics_redacted(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    result = await async_get_config_entry_diagnostics(hass, loaded_entry)
    text = json.dumps(result)

    assert SERIAL not in text
    assert HOST not in text
    assert result["state"]["discovery"]["serial"] == "**REDACTED**"
    assert result["state"]["discovery"]["version"] == "1.2.3"
    assert result["state"]["zone_info"]["set_point"] == 22
    assert result["state"]["installation"]["zones"]["heat"] == ["1", "2"]

    version = json.loads(MANIFEST.read_text(encoding="utf-8"))["version"]
    assert result["integration_version"] == version
    assert result["timings"]["stable_after"] == FAST.stable_after
    connection = result["connection"]
    assert connection["connected"] is True
    assert connection["session_age"] >= 0
    assert connection["reconnect_failures"] == 0
    assert connection["failing_for"] is None
    # Monotonic times are shown as ages only.
    assert "session_started" not in result["state"]
    assert "failing_since" not in result["state"]

    records = result["records"]
    assert {record["direction"] for record in records} == {"in", "out"}
    assert any("getzoneinfo" in record["text"] for record in records)


async def test_diagnostics_while_failing(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    client = loaded_entry.runtime_data.client
    failing = replace(
        client.state,
        connected=False,
        session_started=None,
        reconnect_failures=4,
        failing_since=time.monotonic() - 42,
    )
    with patch.object(type(client), "state", new_callable=PropertyMock) as state:
        state.return_value = failing
        result = await async_get_config_entry_diagnostics(hass, loaded_entry)

    assert result["connection"] == {
        "connected": False,
        "session_age": None,
        "reconnect_failures": 4,
        "failing_for": 42,
    }
