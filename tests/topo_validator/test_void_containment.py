"""TR-30: a solid's void shells lie inside its outer shell."""

import copy

import pytest

from conftest import _cv, _pt, _ring, _sf, _solid, cube_data
from test_solid_shell_orientation import LOADERS, _csdm
from topo_validator.conformance.cc05_solids import validate_void_containment
from topo_validator.model import errors_only
from topo_validator.validator import validate_topology

CODE = "VOID_NOT_CONTAINED"

# A 3 x 3 square with a notch removed from x = 1 to 3, y = 1 to 2.
U_FOOTPRINT = [(0, 0), (3, 0), (3, 1), (1, 1), (1, 2), (3, 2), (3, 3), (0, 3)]


@pytest.mark.parametrize("loader", LOADERS)
@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [
        pytest.param((0.5, 0.5, 0.5), (1.5, 1.5, 1.5), set(), id="inside"),
        pytest.param((20.5, 0.5, 0.5), (21.5, 1.5, 1.5), {CODE}, id="outside"),
        pytest.param((1.5, 0.5, 0.5), (2.5, 1.5, 1.5), {CODE}, id="partly-outside"),
        pytest.param((0.5, 0.5, 1.0), (1.5, 1.5, 2.0), set(), id="touching"),
    ],
)
def test_a_void_in_a_cube_from_both_loaders(loader, low, high, expected):
    """The outer shell is a 2 x 2 x 2 cube and each void is 1 x 1 x 1."""
    void = cube_data("ex:inn-", *low, *high)
    data = LOADERS[loader](_csdm(("+", "+"), ("+", "-"), void_cube=void))

    codes = {issue["code"] for issue in errors_only(validate_topology(data))}

    assert codes == expected


def _prism(prefix, footprint, z0, z1):
    """Return a vertical prism's points, curves and surfaces."""
    n = len(footprint)
    points = [
        _pt(f"{prefix}{level}{i}", float(x), float(y), z)
        for level, z in (("b", z0), ("t", z1))
        for i, (x, y) in enumerate(footprint)
    ]
    curves = [
        _cv(f"{prefix}{lv}e{i}", f"{prefix}{lv}{i}", f"{prefix}{lv}{(i + 1) % n}")
        for lv in "bt"
        for i in range(n)
    ] + [_cv(f"{prefix}v{i}", f"{prefix}b{i}", f"{prefix}t{i}") for i in range(n)]
    surfaces = [
        _sf(
            f"{prefix}bottom",
            _ring(*[(f"{prefix}be{i}", "-") for i in reversed(range(n))]),
        ),
        _sf(f"{prefix}top", _ring(*[(f"{prefix}te{i}", "+") for i in range(n)])),
    ] + [
        _sf(
            f"{prefix}side{i}",
            _ring(
                (f"{prefix}be{i}", "+"),
                (f"{prefix}v{(i + 1) % n}", "+"),
                (f"{prefix}te{i}", "-"),
                (f"{prefix}v{i}", "-"),
            ),
        )
        for i in range(n)
    ]
    return points, curves, surfaces


def _with_voids(outer, *voids):
    """Return one solid bounded by the prism *outer*, with each void prism in it."""
    data = {"points": [], "curves": [], "surfaces": []}
    shells = []
    for index, part in enumerate((outer, *voids)):
        for key, items in zip(data, part):
            data[key].extend(items)
        ids = [surface["id"] for surface in part[2]]
        sign = "-" if index else "+"
        shells.append(
            {
                "type": "inner" if index else "outer",
                "faces": ids,
                "face_orientations": {i: sign for i in ids},
            }
        )
    faces = [f for shell in shells for f in shell["faces"]]
    data["solids"] = [_solid("s", faces, volume=1.0, shells=shells)]
    return data


def _box(prefix, x0, y0, x1, y1, z0=0.25, z1=0.75):
    return _prism(prefix, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], z0, z1)


def _found(data):
    return [
        (i["code"], i["extra"]["shell_index"]) for i in validate_void_containment(data)
    ]


def test_a_void_in_one_arm_of_a_concave_solid_is_inside():
    outer = _prism("u", U_FOOTPRINT, 0.0, 1.0)

    assert _found(_with_voids(outer, _box("v", 1.5, 0.25, 2.5, 0.75))) == []


def test_a_void_in_the_notch_of_a_concave_solid_is_outside():
    """It is inside the solid's bounding box."""
    outer = _prism("u", U_FOOTPRINT, 0.0, 1.0)

    assert _found(_with_voids(outer, _box("v", 1.5, 1.25, 2.5, 1.75))) == [(CODE, 1)]


def test_a_void_whose_edges_cross_the_notch_is_outside():
    """Every vertex is inside an arm; only the edges between them are outside."""
    outer = _prism("u", U_FOOTPRINT, 0.0, 1.0)

    assert _found(_with_voids(outer, _box("v", 1.5, 0.5, 2.5, 2.5))) == [(CODE, 1)]


def test_a_void_around_the_outer_shell_is_outside():
    outer = _box("o", 0, 0, 1, 1)

    assert _found(_with_voids(outer, _box("v", -1, -1, 2, 2, -1.0, 2.0))) == [(CODE, 1)]


def test_only_the_void_that_is_outside_is_reported():
    outer = _box("o", 0, 0, 10, 10, 0.0, 10.0)
    data = _with_voids(outer, _box("v", 1, 1, 2, 2), _box("w", 11, 1, 12, 2))

    (issue,) = validate_void_containment(data)

    assert issue["extra"]["shell_index"] == 2
    assert issue["extra"]["void_face_ids"] == data["solids"][0]["shells"][2]["faces"]


def test_a_void_in_an_open_outer_shell_is_left_to_tr27():
    outer = _box("o", 0, 0, 10, 10, 0.0, 10.0)
    data = _with_voids(outer, _box("v", 11, 1, 12, 2))
    assert _found(data) == [(CODE, 1)]

    data = copy.deepcopy(data)
    data["solids"][0]["shells"][0]["faces"].pop()

    assert _found(data) == []


def test_projected_coordinates_do_not_change_the_result():
    east, north = 390000.123, 6450000.457
    outer = _box("o", east, north, east + 10, north + 10, 0.0, 10.0)
    inside = _box("v", east + 1, north + 1, east + 2, north + 2)
    outside = _box("w", east + 9.5, north + 1, east + 10.5, north + 2)

    assert _found(_with_voids(outer, inside, outside)) == [(CODE, 2)]
