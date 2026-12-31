"""TR-27 on defects whose area vectors cancel, and TR-26 on solids that enclose nothing.

The other TR-27 and TR-26 cases are in ``test_negative_fixtures.py``, from files.
"""

import pytest

from conftest import _cv, _pt, _ring, _sf, _solid, cube_data
from topo_validator.conformance.cc04_shells import validate_shell_closure
from topo_validator.conformance.cc05_solids import (
    validate_declared_volume_matches_topology,
)
from topo_validator.geometry import shell_polygons, signed_volume_of_polygons
from topo_validator.model import build_indexes


def _codes(issues):
    return [issue["code"] for issue in issues]


def _pancake(size):
    """Two sloping hexagons on the same six edges, one each way up, at projected
    coordinates: they enclose nothing, but round-off leaves a small volume, because the rings start
    at different vertices and so split into different triangles."""
    corners = [(1, 0), (0.5, 0.9), (-0.5, 0.9), (-1, 0), (-0.5, -0.9), (0.5, -0.9)]
    points = [
        _pt(
            f"p{i}",
            390000.123 + size * x,
            6450000.457 + size * y,
            50.0 + size * (0.37 * x + 0.21 * y),
        )
        for i, (x, y) in enumerate(corners)
    ]
    curves = [_cv(f"e{i}", f"p{i}", f"p{(i + 1) % 6}") for i in range(6)]
    surfaces = [
        _sf("up", _ring(*[(f"e{i}", "+") for i in range(6)])),
        _sf("down", _ring(*[(f"e{i}", "-") for i in (4, 3, 2, 1, 0, 5)])),
    ]
    return {
        "points": points,
        "curves": curves,
        "surfaces": surfaces,
        "solids": [_solid("flat", ["up", "down"], volume=100.0)],
    }


def test_a_box_is_closed():
    assert validate_shell_closure(cube_data("a-", 0, 0, 0, 10, 10, 10)) == []


def test_two_opposite_reversed_faces_are_reported_with_the_faces_to_correct():
    data = cube_data("a-", 0, 0, 0, 10, 10, 10)
    shell = data["solids"][0]["shells"][0]
    bottom, top = shell["faces"][:2]
    shell["face_orientations"] = {bottom: "-", top: "-"}

    (issue,) = validate_shell_closure(data)

    assert issue["code"] == "SHELL_NOT_CLOSED"
    assert issue["extra"]["area_defect"] == pytest.approx(0.0)
    assert issue["extra"]["unmatched_edge_count"] == 16
    assert {bottom, top} <= set(issue["extra"]["offending_face_ids"])
    assert "16 directed edge(s) have no reverse twin" in issue["message"]


@pytest.mark.parametrize("size", [1.0, 100.0, 1000.0])
def test_a_solid_that_encloses_nothing_has_no_volume_to_compare(size):
    data = _pancake(size)
    solid = data["solids"][0]
    indexes = build_indexes(data)
    volume = signed_volume_of_polygons(
        shell_polygons(
            solid["shells"][0],
            indexes["surfaces"],
            indexes["curves"],
            indexes["points"],
        )
    )

    assert volume != 0.0  # else this does not test the bound
    assert validate_declared_volume_matches_topology(data) == []


@pytest.mark.parametrize("size", [0.005, 0.01, 10.0])
def test_a_small_solid_still_has_its_declared_volume_checked(size):
    data = cube_data("a-", 0, 0, 0, size, size, size, volume=size**3 + 100.0)

    issues = validate_declared_volume_matches_topology(data)

    assert _codes(issues) == ["DECLARED_VOLUME_MISMATCH"]
