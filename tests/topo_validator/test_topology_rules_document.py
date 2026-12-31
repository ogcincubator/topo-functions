"""``topology_rules.md`` agrees with the code: names, codes, functions, defaults."""

import importlib
import inspect
import pkgutil
import re
from pathlib import Path

import pytest

import topo_validator
from topo_validator import conformance
from topo_validator.report import RULE_CHECKS

DOCUMENT = Path(topo_validator.__file__).with_name("topology_rules.md")

REPORTED = {rule["id"]: rule for rule in RULE_CHECKS if rule["id"].startswith("TR-")}


def _documented():
    """Return each rule's name and section text, from its "TR-nn — Name" heading."""
    text = DOCUMENT.read_text(encoding="utf-8")
    headings = r"^#### (TR-\d+) — (\S+)\n(.*?)(?=^#{2,4} |\Z)"
    return {
        match[1]: (match[2], match[3])
        for match in re.finditer(headings, text, re.MULTILINE | re.DOTALL)
    }


def _functions():
    """Return every function in the conformance modules, by name."""
    modules = (
        importlib.import_module(f"{conformance.__name__}.{module.name}")
        for module in pkgutil.iter_modules(conformance.__path__)
    )
    return {
        name: function
        for module in modules
        for name, function in inspect.getmembers(module, inspect.isfunction)
    }


DOCUMENTED = _documented()
FUNCTIONS = _functions()
SIGNATURES = {
    rule_id: match.groups()
    for rule_id, (_name, section) in DOCUMENTED.items()
    if (match := re.search(r"\*\*Function:\*\* `(\w+)\((.*?)\)`", section))
}


def test_every_reported_rule_is_documented():
    assert set(DOCUMENTED) == set(REPORTED)


@pytest.mark.parametrize("rule_id", sorted(REPORTED))
def test_the_report_uses_the_documented_name_and_codes(rule_id):
    name, section = DOCUMENTED[rule_id]
    codes = re.search(r"\*\*Error codes?:\*\* (.*)", section)

    assert REPORTED[rule_id]["name"] == name
    if codes:
        documented = set(re.findall(r"`([A-Z][A-Z0-9_]+)`", codes[1]))
        assert REPORTED[rule_id]["codes"] == documented


@pytest.mark.parametrize("rule_id", sorted(SIGNATURES))
def test_the_documented_function_and_defaults_are_the_real_ones(rule_id):
    name, arguments = SIGNATURES[rule_id]
    parameters = inspect.signature(FUNCTIONS[name]).parameters

    for argument in arguments.split(", "):
        parameter, _, default = argument.partition("=")
        assert parameter in parameters
        if default:
            assert parameters[parameter].default == float(default)
