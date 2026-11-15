"""The "Run a script when a pingwa action is tapped" blueprint (AC 2, ruling 7)."""

from __future__ import annotations

import shutil
from pathlib import Path

from homeassistant.components.automation.config import AUTOMATION_BLUEPRINT_SCHEMA
from homeassistant.components.blueprint import models
from homeassistant.core import ServiceCall
from homeassistant.setup import async_setup_component
from homeassistant.util import yaml as yaml_util

from custom_components.pingwa.const import EVENT_ACTION

REPO = Path(__file__).parent.parent
BLUEPRINT = REPO / "blueprints" / "automation" / "pingwa" / "run_script_on_action.yaml"
RELATIVE = "pingwa/run_script_on_action.yaml"


def test_blueprint_loads_with_home_assistants_schema() -> None:
    blueprint = models.Blueprint(
        yaml_util.load_yaml(BLUEPRINT),
        path=RELATIVE,
        expected_domain="automation",
        schema=AUTOMATION_BLUEPRINT_SCHEMA,
    )
    assert blueprint.name == "Run a script when a pingwa action is tapped"
    assert set(blueprint.inputs) == {"action_id", "target_script"}
    assert blueprint.metadata["source_url"].endswith(
        "blueprints/automation/pingwa/run_script_on_action.yaml"
    )


async def test_blueprint_runs_the_script_for_its_action_only(hass) -> None:
    """Imported into a real automation: a tap of the picked action runs the picked
    script with who tapped; another action's tap runs nothing."""
    target = Path(hass.config.path("blueprints", "automation", "pingwa"))
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy(BLUEPRINT, target / "run_script_on_action.yaml")

    calls: list[ServiceCall] = []
    hass.services.async_register("test", "record", calls.append)

    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "open_garage": {
                    "sequence": [
                        {
                            "action": "test.record",
                            "data": {
                                "who": "{{ actor_name }}",
                                "role": "{{ actor_role }}",
                                "action": "{{ action }}",
                                "run_id": "{{ run_id }}",
                            },
                        }
                    ]
                }
            }
        },
    )
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "use_blueprint": {
                    "path": RELATIVE,
                    "input": {
                        "action_id": "a1b2c3d4",
                        "target_script": "script.open_garage",
                    },
                }
            }
        },
    )
    await hass.async_block_till_done()
    (automation_id,) = hass.states.async_entity_ids("automation")
    assert hass.states.get(automation_id).state == "on"

    hass.bus.async_fire(EVENT_ACTION, {
        "action_id": "other", "action": "Gate", "run_id": "r0",
        "actor": {"name": "Bob", "role": "owner"}, "role": "owner",
    })
    hass.bus.async_fire(EVENT_ACTION, {
        "action_id": "a1b2c3d4", "action": "Garage door", "run_id": "r1",
        "actor": {"name": "Anna", "role": "guest"}, "role": "guest",
        "triggered_at": "2026-11-15T08:00:00+00:00",
    })
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert dict(calls[0].data) == {
        "who": "Anna", "role": "guest", "action": "Garage door", "run_id": "r1",
    }
