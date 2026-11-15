"""strings.json, translations/en.json and services.yaml stay in step (ruling 9)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml
from homeassistant.helpers import selector

COMPONENT = Path(__file__).parent.parent / "custom_components" / "pingwa"


def _strings() -> dict:
    return json.loads((COMPONENT / "strings.json").read_text())


def test_english_translation_is_strings_json() -> None:
    assert json.loads((COMPONENT / "translations" / "en.json").read_text()) == _strings()


def test_every_service_and_field_has_a_name_and_description() -> None:
    services = yaml.safe_load((COMPONENT / "services.yaml").read_text())
    strings = _strings()["services"]
    assert set(services) == set(strings)
    for name, spec in services.items():
        assert strings[name]["name"] and strings[name]["description"]
        fields = spec.get("fields") or {}
        assert set(fields) == set(strings[name].get("fields") or {}), name
        for field, field_spec in fields.items():
            text = strings[name]["fields"][field]
            assert text["name"] and text["description"], (name, field)
            selector.validate_selector(field_spec["selector"])


def test_every_raised_translation_key_exists() -> None:
    exceptions = _strings()["exceptions"]
    used = set()
    for source in COMPONENT.glob("*.py"):
        used |= set(re.findall(r'_error\(\s*"([a-z_]+)"', source.read_text()))
    assert used, "no translated errors found"
    assert used <= set(exceptions), used - set(exceptions)
    for key in used:
        assert exceptions[key]["message"]
