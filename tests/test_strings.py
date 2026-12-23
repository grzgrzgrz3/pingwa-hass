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


def test_every_options_step_field_error_and_abort_has_a_string() -> None:
    from custom_components.pingwa import config_flow

    source = Path(config_flow.__file__).read_text()
    options_src = source[source.index("class PingwaOptionsFlow"):]
    options = _strings()["options"]
    steps = set(re.findall(r'step_id="([a-z_]+)"', options_src))
    assert steps == set(options["step"])
    for field in ("action_id", "secret", "label"):
        assert field in options["step"]["add_action"]["data"]
    assert "listen_actions" in options["step"]["listen"]["data"]
    errors = set(re.findall(r'errors\["[a-z_]+"\] = "([a-z_]+)"', options_src))
    assert errors <= set(options["error"])
    aborts = set(re.findall(r'async_abort\(reason="([a-z_]+)"\)', options_src))
    assert aborts <= set(options["abort"])


def test_every_failed_call_has_a_text_in_the_forms() -> None:
    from custom_components.pingwa.config_flow import _FORM_ERRORS

    options = _strings()["options"]
    codes = {*_FORM_ERRORS.values(), "name_taken", "url_refused", "refused"}
    assert codes <= set(options["error"])
    assert {"no_answer_button", "no_answer_guest"} <= set(options["error"])
    # Listing the buttons: no form yet, so the dialog ends with the reason.
    not_from_a_list = {
        "guests_unavailable", "name_taken", "no_external_url", "url_refused"}
    assert codes - not_from_a_list <= set(options["abort"])


def test_every_field_of_the_forms_has_a_name() -> None:
    steps = _strings()["options"]["step"]
    for step, fields in (
        ("create_button", {"name", "confirm", "script", "reply"}),
        ("invite_guest", {"name", "buttons", "days"}),
        ("guest_invited", {"link"}),
    ):
        assert set(steps[step]["data"]) == fields
        assert set(steps[step]["data_description"]) == fields


def test_the_forms_hold_no_url() -> None:
    """hassfest refuses a URL inside a string."""
    assert "://" not in json.dumps(_strings()["options"])


def test_every_repair_issue_has_a_title_and_description() -> None:
    issues = _strings().get("issues") or {}
    used = set()
    for source in COMPONENT.glob("*.py"):
        used |= set(re.findall(r'^ISSUE_[A-Z_]+ = "([a-z_]+)"', source.read_text(), re.MULTILINE))
    assert used, "no repair issues found"
    assert used <= set(issues), used - set(issues)
    for key in used:
        assert issues[key]["title"] and issues[key]["description"]


def test_monthly_limit_issues_and_upgrade_button_have_strings() -> None:
    strings = _strings()
    issues = strings["issues"]
    for key in ("monthly_limit", "monthly_limit_panel"):
        assert "{offer}" in issues[key]["description"], key
    assert "{" not in issues["monthly_limit_no_offer"]["description"]
    for key in ("monthly_limit", "monthly_limit_panel", "monthly_limit_no_offer"):
        assert issues[key]["title"] == "pingwa monthly limit reached"
        assert "http" not in issues[key]["description"], key
    assert strings["entity"]["button"]["upgrade"]["name"] == "Upgrade"
