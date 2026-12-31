"""Each negative fixture reports exactly the issue codes its defect should give.

The whole set is asserted, not only the code of the rule a file is named for: a rule
that stops reporting, and one that starts reporting something else, both fail here.
The expected codes follow from the defect and ``topology_rules.md``.
"""

import json
from pathlib import Path

import pytest

from topo_validator.loader import from_csdm_json
from topo_validator.model import errors_only
from topo_validator.validator import validate_topology

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

EXPECTED_CODES = {
    # One edge detours through two other points and crosses itself, so the two faces
    # that share it cross themselves and each other.
    "tr02-curve-self-intersection-fail.json": {
        "CURVE_SELF_INTERSECTION",
        "SURFACE_SELF_INTERSECTION",
        "SOLID_SELF_INTERSECTION",
    },
    # An extra edge that no ring uses.
    "tr03-no-dangling-fail.json": {"DANGLING_CURVE"},
    # A ring without its last edge; there is no solid for the solid rules to check.
    "tr04-open-ring-fail.json": {"SURFACE_RING_NOT_CLOSED"},
    # A ring that uses one edge twice, which breaks the ring and leaves its shell open.
    "tr04-surface-closed-ring-fail.json": {
        "SURFACE_RING_NOT_CLOSED",
        "SURFACE_RING_REPEATED_VERTEX",
        "SHELL_NOT_CLOSED",
        "DECLARED_VOLUME_MISMATCH",
    },
    # An open tube: edges used once. The area vectors cancel; the edges do not match.
    "tr06-missing-opposite-faces-fail.json": {"OPEN_SOLID_SHELL", "SHELL_NOT_CLOSED"},
    # An edge to an unknown point; TR-12 measures it as zero length.
    "tr11-dangling-edge-reference-fail.json": {
        "UNKNOWN_POINT_REFERENCE",
        "CURVE_BELOW_MINIMUM_LENGTH",
    },
    # An edge to an unknown point, in a solid that encloses nothing without it (TR-26
    # skips it, although rounding leaves about 1e-9 m³).
    "tr11-point-missing-fail.json": {
        "UNKNOWN_POINT_REFERENCE",
        "CURVE_BELOW_MINIMUM_LENGTH",
        "SHELL_NOT_CLOSED",
    },
    # An edge that starts and ends at one point, which breaks both rings that use it
    # and leaves a hole in the shell.
    "tr12-minimum-length-fail.json": {
        "CURVE_BELOW_MINIMUM_LENGTH",
        "SURFACE_RING_NOT_CLOSED",
        "SURFACE_RING_REPEATED_VERTEX",
        "SHELL_NOT_CLOSED",
        "DECLARED_VOLUME_MISMATCH",
    },
    # A second edge between the same two points, which no ring uses.
    "tr13-no-duplicate-curve-fail.json": {"DUPLICATE_CURVE", "DANGLING_CURVE"},
    # Three edges of the bottom face are rerouted so that two of them cross.
    "tr14-curve-intersection-fail.json": {
        "CURVE_INTERSECTION_NOT_AT_NODE",
        "SURFACE_RING_NOT_CLOSED",
        "SURFACE_SELF_INTERSECTION",
        "SURFACE_RING_REPEATED_VERTEX",
        "SHELL_NOT_CLOSED",
        "SOLID_SELF_INTERSECTION",
        "DECLARED_VOLUME_MISMATCH",
    },
    # A ring that lists its first edge again at the end.
    "tr22-curve-orientation-fail.json": {
        "CURVE_REPEATED_IN_RING",
        "SURFACE_RING_NOT_CLOSED",
        "SURFACE_RING_REPEATED_VERTEX",
        "OPEN_SOLID_SHELL",
    },
    # One face reversed: every edge is still used twice, so TR-06 passes.
    "tr27-flipped-face-fail.json": {"SHELL_NOT_CLOSED"},
    # Two opposite faces reversed: the area vectors cancel; the edges do not match.
    "tr27-flipped-opposite-faces-fail.json": {"SHELL_NOT_CLOSED"},
    # The void shell is 20 m east of the solid; both shells are sound on their own.
    "tr30-void-outside-fail.json": {"VOID_NOT_CONTAINED"},
}


@pytest.mark.parametrize("name", EXPECTED_CODES)
def test_fixture_reports_exactly_the_expected_codes(name):
    document = json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))

    issues = validate_topology(from_csdm_json(document))

    assert {issue["code"] for issue in errors_only(issues)} == EXPECTED_CODES[name]
