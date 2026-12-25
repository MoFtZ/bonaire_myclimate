"""The notice of what changed, raised once for an entry made with zone presets."""

import json
from pathlib import Path
from unittest.mock import patch

from homeassistant.components.repairs import ConfirmRepairFlow
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.bonaire_myclimate import repairs
from custom_components.bonaire_myclimate.const import DOMAIN, ISSUE_UPGRADED, NAME
from tests.integration.common import assert_not_ready, sim_coordinator
from tests.sim.unit import SimulatedUnit

# The repairs REST API, the same at every supported Home Assistant.
FIX_URL = "/api/repairs/issues/fix"


def notice(hass: HomeAssistant) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_UPGRADED)


def old_entry(hass: HomeAssistant) -> MockConfigEntry:
    """An entry as the release with zone presets made it."""
    entry = MockConfigEntry(domain=DOMAIN, title=NAME, version=1, data={})
    entry.add_to_hass(hass)
    return entry


async def test_old_entry_gets_the_notice_once(
    hass: HomeAssistant,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    entry = old_entry(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (1, 2)
    created = notice(hass)
    assert created is not None
    assert created.severity is ir.IssueSeverity.WARNING
    assert created.is_persistent
    assert created.is_fixable
    assert created.translation_key == ISSUE_UPGRADED

    # Once dismissed, a reload does not raise it again: the minor version
    # moves once.
    ir.async_delete_issue(hass, DOMAIN, ISSUE_UPGRADED)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert notice(hass) is None


async def test_no_notice_for_a_new_entry(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
) -> None:
    assert notice(hass) is None


async def test_notice_needs_no_unit(
    hass: HomeAssistant,
    unit: SimulatedUnit,
) -> None:
    """Migration runs before setup, so an unreachable unit still gets it."""
    entry = old_entry(hass)

    with (
        patch(
            "custom_components.bonaire_myclimate.BonaireCoordinator",
            sim_coordinator(unit, connect=False),
        ),
        patch("custom_components.bonaire_myclimate.CONNECT_TIMEOUT", 0.2),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)

    assert_not_ready(entry, "no_response")
    assert entry.minor_version == 2
    assert notice(hass) is not None


async def test_entry_from_a_newer_minor_version_loads(
    hass: HomeAssistant,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    """A newer minor version is compatible: the entry loads as it is."""
    entry = MockConfigEntry(domain=DOMAIN, title=NAME, version=1, minor_version=3)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 3
    assert notice(hass) is None


async def test_entry_from_a_newer_version_not_loaded(
    hass: HomeAssistant,
    use_sim: None,
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title=NAME, version=2)
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.MIGRATION_ERROR


async def test_notice_dismissed_by_confirming(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    entry = old_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert notice(hass) is not None

    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    client = await hass_client()

    response = await client.post(
        FIX_URL, json={"handler": DOMAIN, "issue_id": ISSUE_UPGRADED}
    )
    assert response.status == 200
    flow = await response.json()
    assert flow["step_id"] == "confirm"

    response = await client.post(f"{FIX_URL}/{flow['flow_id']}")
    assert response.status == 200
    assert (await response.json())["type"] == "create_entry"
    assert notice(hass) is None


async def test_fix_flow_is_a_plain_confirmation(hass: HomeAssistant) -> None:
    flow = await repairs.async_create_fix_flow(hass, ISSUE_UPGRADED, None)
    assert isinstance(flow, ConfirmRepairFlow)


async def test_removing_the_entry_deletes_the_notice(
    hass: HomeAssistant,
    use_sim: None,
    unit: SimulatedUnit,
) -> None:
    entry = old_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert notice(hass) is not None

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert notice(hass) is None


def test_notice_text() -> None:
    component = Path(repairs.__file__).parent
    strings = json.loads((component / "strings.json").read_text(encoding="utf-8"))
    upgraded = strings["issues"][ISSUE_UPGRADED]
    # hassfest: a fixable issue has a fix_flow, never a description.
    assert "description" not in upgraded
    text = upgraded["fix_flow"]["step"]["confirm"]["description"]
    assert "switch.bonaire_myclimate_zone_1" in text
    assert "switch.bonaire_myclimate_zone_2" in text
    assert text == text.strip()
