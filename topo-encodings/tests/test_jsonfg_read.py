"""Reading JSON-FG polyhedra back to topology (parse_jsonfg, read_jsonfg)."""

import copy
import importlib.util
import sys

import pytest
from builders import (
    Builder,
    box,
    cube_doc,
    cube_with_void_doc,
    two_cubes_sharing_a_face_doc,
)

from topo_encodings import (
    EncodingError,
    parse_jsonfg,
    read_jsonfg,
    to_geojson_faces,
    to_jsonfg,
    traverse,
)
from topo_encodings.jsonfg_write import CORE, POLYHEDRA
from topo_encodings.orientation import CRS84H

EPSG = "http://www.opengis.net/def/crs/EPSG/0/"
CRS = [EPSG + "7850", EPSG + "5711"]
ENU = "east-north-up"

needs_pyproj = pytest.mark.skipif(
    importlib.util.find_spec("pyproj") is None,
    reason='needs pyproj: pip install "topo-encodings[crs]"',
)


@pytest.fixture
def no_pyproj(monkeypatch):
    monkeypatch.setitem(sys.modules, "pyproj", None)


def _cube(**options):
    return to_jsonfg(cube_doc(), crs=CRS, place_axes=ENU, **options)


def _codes(doc, **options):
    with pytest.raises(EncodingError) as err:
        parse_jsonfg(doc, place_axes=ENU, **options)
    return err.value.codes


def _place(doc, n=0):
    return doc["features"][n]["place"]


# Round trips ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "build", [cube_doc, cube_with_void_doc, two_cubes_sharing_a_face_doc]
)
def test_write_read_write_gives_the_same_json_fg(build):
    written = to_jsonfg(build(), crs=CRS, place_axes=ENU)
    parsed = parse_jsonfg(written, place_axes=ENU)
    document = parsed.to_document()
    assert traverse(document) == parsed.traversal
    assert to_jsonfg(document, crs=CRS, place_axes=ENU) == written


def test_multi_polyhedron_round_trip_keeps_solid_ids():
    doc = two_cubes_sharing_a_face_doc()
    written = to_jsonfg(doc, crs=CRS, place_axes=ENU, features="multi")
    parsed = parse_jsonfg(written, place_axes=ENU)
    assert [s.id for s in parsed.traversal.solids] == ["A", "B"]
    rewritten = to_jsonfg(
        parsed.to_document(), crs=CRS, place_axes=ENU, features="multi"
    )
    assert rewritten["features"][0]["place"] == written["features"][0]["place"]


def test_a_void_is_stored_outward_and_used_with_minus():
    parsed = parse_jsonfg(
        to_jsonfg(cube_with_void_doc(), crs=CRS, place_axes=ENU), place_axes=ENU
    )
    (solid,) = parsed.traversal.solids
    assert [(s.role, s.sign) for s in solid.shells] == [("exterior", 1), ("void", -1)]
    assert parsed.solid_shells["hollow"] == (("outer", 1), ("void", -1))
    # In the document the void's faces point out of the void, used with + in their
    # shell, as topo-solid stores them; the source's void shell did the same.
    assert {sign for _, sign in parsed.shells["void"]} == {1}
    assert {k for d in parsed.record.derivations for k in [d["kind"]]} >= {
        "void-storage"
    }


def test_ids_kept_and_generated():
    parsed = parse_jsonfg(_cube(), place_axes=ENU)
    assert not any(d["kind"] == "void-storage" for d in parsed.record.derivations)
    (solid,) = parsed.traversal.solids
    assert solid.id == "cube" and solid.shells[0].id == "shell"
    prefix = "urn:topo-encodings:ingest:cube:"
    assert parsed.record.id_prefix == prefix
    assert all(p.startswith(prefix + "point-") for p in parsed.traversal.points)
    assert parsed.record.generated_ids == {
        "point": 8,
        "edge": 12,
        "ring": 6,
        "face": 6,
    }


def test_id_prefix_is_used_and_collisions_refused():
    parsed = parse_jsonfg(_cube(), place_axes=ENU, id_prefix="x:")
    assert next(iter(parsed.traversal.points)) == "x:point-1"
    doc = _cube()
    doc["features"][0]["id"] = "x:point-1"
    assert _codes(doc, id_prefix="x:") == {"ID_COLLISION"}


def test_a_solid_without_an_id_gets_one():
    doc = _cube()
    del doc["features"][0]["id"]
    parsed = parse_jsonfg(doc, place_axes=ENU)
    assert parsed.traversal.solids[0].id == "urn:topo-encodings:ingest:document:solid-1"


def test_duplicate_solid_ids_are_refused():
    doc = _cube()
    doc["features"].append(copy.deepcopy(doc["features"][0]))
    doc["features"][1]["properties"]["shells"] = None
    assert "DUPLICATE_ID" in _codes(doc)


def test_the_document_carries_place_and_no_geometry():
    document = read_jsonfg(_cube(), place_axes=ENU).document
    point = document["points"][0]["features"][0]
    assert point["geometry"] is None and point["place"]["type"] == "Point"


def test_name_and_relationships_are_kept():
    link = {"rel": "within", "href": "#parcel", "role": "x"}
    b = Builder()
    points, faces = box("", (0, 0, 0), (1, 1, 1))
    b.add_points(points)
    b.shell("s", [(b.face(f, loop), "+") for f, loop in faces.items()])
    b.solid("c", [("s", "+")], properties={"name": "Lot 1"}, relationships=[link])
    parsed = parse_jsonfg(to_jsonfg(b.doc(), crs=CRS, place_axes=ENU), place_axes=ENU)
    (solid,) = parsed.traversal.solids
    assert solid.properties == {"name": "Lot 1"}
    assert solid.relationships == (link,)
    out = parsed.to_document()["solids"][0]["features"][0]
    assert out["topology"]["relationships"] == [link]


def test_pt_quality_measure_is_recorded_not_spread():
    doc = _cube()
    doc["features"][0]["properties"]["ptQualityMeasure"] = 0.02
    parsed = parse_jsonfg(doc, place_axes=ENU)
    assert any(d["kind"] == "ptQualityMeasure" for d in parsed.record.derivations)
    assert all(p.properties == {} for p in parsed.traversal.points.values())


def test_a_shell_list_that_does_not_match_is_ignored():
    doc = _cube()
    doc["features"][0]["properties"]["shells"] = [{"id": "s", "faces": 5}]
    parsed = parse_jsonfg(doc, place_axes=ENU)
    assert parsed.traversal.solids[0].shells[0].id.endswith("shell-1")
    assert any("properties.shells" in i for i in parsed.record.ignored)


# The CRS ------------------------------------------------------------------------------


@needs_pyproj
def test_the_record_states_the_declared_crs_and_axis_order():
    record = parse_jsonfg(_cube()).record
    assert record.crs == CRS and record.crs_source == "declared"
    assert (record.axis_order, record.axis_order_source) == (ENU, "crs")
    assert record.to_dict()["crs"]["axisOrder"] == ENU


def _positions(doc, faces=None):
    """Each position list once (a ring's closing position is its first, shared)."""
    seen = {}
    for shell in _place(doc)["coordinates"]:
        for face in shell if faces is None else shell[:faces]:
            for ring in face:
                for p in ring:
                    seen.setdefault(id(p), p)
        if faces is not None:
            break
    return list(seen.values())


def _crs84h_cube(scale=1e-5):
    doc = _cube()
    del doc["coordRefSys"]
    for p in _positions(doc):
        p[0], p[1] = 116 + p[0] * scale, -32 + p[1] * scale
    return doc


def test_no_crs_means_crs84h_recorded_as_defaulted(no_pyproj):
    record = parse_jsonfg(_crs84h_cube()).record
    assert (record.crs, record.crs_source) == (CRS84H, "defaulted")
    assert record.axis_order_source == "default"


def test_no_crs_with_projected_coordinates_is_refused():
    doc = _cube()
    for p in _place(doc)["coordinates"][0][0][0]:
        p[0] += 400000
    del doc["coordRefSys"]
    assert _codes(doc) == {"COORDINATES_OUT_OF_RANGE"}


@pytest.mark.parametrize(
    "value",
    [
        {"href": EPSG + "4979"},
        [{"href": EPSG + "7850"}, EPSG + "5711"],
    ],
)
@needs_pyproj
def test_coord_ref_sys_as_href_objects(value):
    doc = _cube()
    doc["coordRefSys"] = value
    if isinstance(value, dict):
        doc = _crs84h_cube()
        doc["coordRefSys"] = value
        for p in _positions(doc):  # EPSG:4979 is latitude first
            p[0], p[1] = p[1], p[0]
    parsed = parse_jsonfg(doc)
    assert parsed.record.crs_source == "declared"


@pytest.mark.parametrize("value", [5, [], [""], [{"rel": "x"}]])
def test_a_malformed_coord_ref_sys_is_refused(value):
    doc = _cube()
    doc["coordRefSys"] = value
    assert "BAD_CRS" in _codes(doc)


@needs_pyproj
@pytest.mark.parametrize(
    "crs, code",
    [
        (EPSG + "7850", "CRS_NOT_3D"),
        (EPSG + "4978", "CRS_AXES"),
        ([EPSG + "99999", EPSG + "5711"], "CRS_UNKNOWN"),
    ],
)
def test_a_crs_that_cannot_be_used_is_refused(crs, code):
    doc = _cube()
    doc["coordRefSys"] = crs
    with pytest.raises(EncodingError) as err:
        parse_jsonfg(doc)
    assert err.value.codes == {code}


@needs_pyproj
def test_an_unknown_crs_with_place_axes_is_read_and_not_evaluated():
    doc = _cube()
    doc["coordRefSys"] = "http://example.org/crs/site-grid"
    record = parse_jsonfg(doc, place_axes=ENU).record
    assert record.axis_order_source == "place_axes"
    assert any("cannot look it up" in n for n in record.not_evaluated)


@needs_pyproj
def test_place_axes_that_contradict_the_crs_are_refused():
    with pytest.raises(EncodingError) as err:
        parse_jsonfg(_cube(), place_axes="north-east-up")
    assert err.value.codes == {"AXIS_ORDER_CONFLICT"}


def test_without_pyproj_place_axes_are_needed(no_pyproj):
    with pytest.raises(EncodingError) as err:
        parse_jsonfg(_cube())
    assert err.value.codes == {"CRS_UNKNOWN"}
    record = parse_jsonfg(_cube(), place_axes=ENU).record
    assert record.axis_order_source == "place_axes"
    assert any("pyproj is not installed" in n for n in record.not_evaluated)


def test_an_unknown_place_axes_value_is_an_argument_error():
    with pytest.raises(ValueError):
        parse_jsonfg(_cube(), place_axes="up-up-up")


def test_nested_coord_ref_sys_is_refused():
    doc = _cube()
    doc["features"][0]["coordRefSys"] = CRS
    assert _codes(doc) == {"NESTED_CRS"}
    doc = _cube()
    _place(doc)["coordRefSys"] = CRS
    assert _codes(doc) == {"NESTED_CRS"}


def test_a_bare_feature_is_its_own_root(no_pyproj):
    collection = _cube()
    feature = dict(collection["features"][0])
    feature["coordRefSys"] = CRS
    feature["conformsTo"] = collection["conformsTo"]
    parsed = parse_jsonfg(feature, place_axes=ENU)
    assert parsed.traversal.solids[0].id == "cube"


# Conformance and members -----------------------------------------------------------


def test_undeclared_conformance_is_refused():
    doc = _cube()
    del doc["conformsTo"]
    assert _codes(doc) == {"CONFORMANCE_UNDECLARED"}
    doc = _cube()
    doc["conformsTo"] = [CORE]
    assert _codes(doc) == {"CONFORMANCE_UNDECLARED"}


def test_other_conformance_classes_are_recorded(no_pyproj):
    doc = _cube()
    doc["conformsTo"] = [CORE, POLYHEDRA, "http://example.org/conf/other"]
    record = parse_jsonfg(doc, place_axes=ENU).record
    assert any("example.org" in i for i in record.ignored)


def test_geojson_is_not_json_fg():
    from builders import cube_doc as cube

    faces = to_geojson_faces(cube(), place_axes=ENU, transformer=_lonlat)
    assert _codes(faces) == {"NOT_JSONFG"}


def _lonlat(e, n, h):
    return (116 + e * 1e-5, -32 + n * 1e-5, h)


@pytest.mark.parametrize(
    "where, member", [("feature", "conformsTo"), ("place", "measures")]
)
def test_members_1_0_0_forbids_are_refused(where, member):
    doc = _cube()
    target = doc["features"][0] if where == "feature" else _place(doc)
    target[member] = [] if member == "conformsTo" else {"enabled": False}
    assert _codes(doc) == {"MEMBER_NOT_ALLOWED"}


def test_a_polyhedron_in_geometry_is_refused():
    doc = _cube()
    doc["features"][0]["geometry"] = _place(doc)
    assert "POLYHEDRON_IN_GEOMETRY" in _codes(doc)


def test_a_geometry_fallback_and_time_are_ignored(no_pyproj):
    doc = _cube()
    doc["features"][0]["geometry"] = {"type": "Point", "coordinates": [0, 0]}
    doc["features"][0]["time"] = {"date": "2026-12-01"}
    record = parse_jsonfg(doc, place_axes=ENU).record
    assert "time" in record.ignored
    assert any(i.startswith("geometry") for i in record.ignored)


def test_prisms_are_refused():
    doc = _cube()
    _place(doc)["type"] = "Prism"
    assert _codes(doc) == {"UNSUPPORTED_GEOMETRY"}


def test_features_without_place_are_skipped_and_none_left_is_refused(no_pyproj):
    doc = _cube()
    doc["features"].append({"type": "Feature", "place": None, "properties": {}})
    assert len(parse_jsonfg(doc, place_axes=ENU).traversal.solids) == 1
    doc["features"] = doc["features"][1:]
    assert _codes(doc) == {"NO_SOLIDS"}


def test_a_schema_hook_is_called_and_recorded(no_pyproj):
    assert parse_jsonfg(_cube(), place_axes=ENU).record.schema == "not evaluated"
    assert (
        parse_jsonfg(_cube(), place_axes=ENU, validate=lambda d: []).record.schema
        == "valid"
    )
    with pytest.raises(EncodingError) as err:
        parse_jsonfg(_cube(), place_axes=ENU, validate=lambda d: ["bad"])
    assert err.value.codes == {"SCHEMA_INVALID"}


# Malformed geometry -------------------------------------------------------------------


@pytest.mark.parametrize(
    "change, code",
    [
        (lambda d: d.update(type="Thing"), "BAD_COLLECTION"),
        (lambda d: d["features"].append(5), "BAD_COLLECTION"),
        (lambda d: d["features"][0].update(place=[]), "BAD_GEOMETRY"),
        (lambda d: _place(d).update(coordinates=[]), "BAD_GEOMETRY"),
        (lambda d: _place(d)["coordinates"].append([]), "BAD_GEOMETRY"),
        (lambda d: _place(d)["coordinates"][0].append([]), "BAD_GEOMETRY"),
        (lambda d: _place(d)["coordinates"][0][0].append(5), "BAD_GEOMETRY"),
        (lambda d: _place(d)["coordinates"][0][0][0].append(["a"]), "BAD_GEOMETRY"),
        (lambda d: _place(d)["coordinates"][0][0][0].pop(), "RING_NOT_CLOSED"),
        (
            lambda d: _place(d)["coordinates"][0].__setitem__(
                0, [[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 0.0]]]
            ),
            "RING_TOO_SHORT",
        ),
        (
            lambda d: _place(d)["coordinates"][0][0][0].__setitem__(1, [0.0, 0.0]),
            "POINT_NOT_3D",
        ),
    ],
)
def test_malformed_geometry_is_refused(change, code):
    doc = _cube()
    change(doc)
    assert code in _codes(doc)


def test_not_an_object_is_refused():
    with pytest.raises(EncodingError) as err:
        parse_jsonfg([])
    assert err.value.codes == {"NOT_A_DOCUMENT"}


def test_multi_polyhedron_with_unmatched_solid_list_generates_ids(no_pyproj):
    doc = to_jsonfg(
        two_cubes_sharing_a_face_doc(), crs=CRS, place_axes=ENU, features="multi"
    )
    doc["features"][0]["properties"]["solids"] = [{"id": "A"}]
    parsed = parse_jsonfg(doc, place_axes=ENU)
    assert [s.id.split(":")[-1] for s in parsed.traversal.solids] == [
        "solid-1",
        "solid-2",
    ]


def test_multi_polyhedron_without_coordinates_is_refused():
    doc = to_jsonfg(cube_doc(), crs=CRS, place_axes=ENU, features="multi")
    _place(doc)["coordinates"] = None
    assert "BAD_GEOMETRY" in _codes(doc)


# Shared faces, merging ----------------------------------------------------------------


def test_a_face_shared_the_same_way_is_kept_and_recorded(no_pyproj):
    doc = to_jsonfg(two_cubes_sharing_a_face_doc(), crs=CRS, place_axes=ENU)
    first = _place(doc, 0)["coordinates"][0]
    second = _place(doc, 1)["coordinates"][0]
    shared = next(
        i
        for i, face in enumerate(second)
        if any(set(map(tuple, f[0])) == set(map(tuple, face[0])) for f in first)
    )
    second[shared] = [ring[::-1] for ring in second[shared]]
    parsed = parse_jsonfg(doc, place_axes=ENU)
    kinds = [d["kind"] for d in parsed.record.derivations]
    assert "shared-face-same-direction" in kinds
    a, b = parsed.traversal.solids
    shared_a = {f.id: f.sign for f in a.shells[0].faces}
    shared_b = {f.id: f.sign for f in b.shells[0].faces}
    (common,) = set(shared_a) & set(shared_b)
    assert shared_a[common] == shared_b[common] == 1


def test_the_same_face_twice_in_a_shell_is_refused():
    doc = _cube()
    shell = _place(doc)["coordinates"][0]
    shell.append(copy.deepcopy(shell[0]))
    assert _codes(doc) == {"DUPLICATE_FACE"}


def _nudged_cube(delta):
    """The cube with its first face's four corners moved by ``delta`` east."""
    doc = _cube()
    for p in _positions(doc, faces=1):
        p[0] += delta
    return doc


def test_without_a_tolerance_only_equal_positions_merge(no_pyproj):
    parsed = parse_jsonfg(_nudged_cube(0.001), place_axes=ENU)
    assert len(parsed.traversal.points) == 12


@pytest.mark.parametrize("tolerance", [0.002, 0.001])
def test_positions_within_the_tolerance_merge(no_pyproj, tolerance):
    parsed = parse_jsonfg(_nudged_cube(0.001), place_axes=ENU, tolerance=tolerance)
    assert len(parsed.traversal.points) == 8
    merging = next(
        d for d in parsed.record.derivations if d["kind"] == "vertex-merging"
    )
    assert merging["merged"] == 4 and merging["largestDisplacement"] <= tolerance
    assert any(d["kind"] == "tolerance-units" for d in parsed.record.derivations)


def test_positions_outside_the_tolerance_do_not_merge(no_pyproj):
    parsed = parse_jsonfg(_nudged_cube(0.001), place_axes=ENU, tolerance=0.0009)
    assert len(parsed.traversal.points) == 12


def test_a_position_near_two_points_is_refused(no_pyproj):
    doc = _cube()
    ring = _place(doc)["coordinates"][0][-1][0]  # all its corners are read before
    a, b = ring[0], ring[1]
    ring.insert(1, [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2])
    with pytest.raises(EncodingError) as err:
        parse_jsonfg(doc, place_axes=ENU, tolerance=0.5)
    assert "MERGE_AMBIGUOUS" in err.value.codes


def test_consecutive_positions_that_merge_are_refused(no_pyproj):
    doc = _cube()
    ring = _place(doc)["coordinates"][0][0][0]
    ring.insert(1, [ring[0][0] + 0.0001, ring[0][1], ring[0][2]])
    with pytest.raises(EncodingError) as err:
        parse_jsonfg(doc, place_axes=ENU, tolerance=0.001)
    assert "DEGENERATE_EDGE" in err.value.codes


def test_geographic_tolerance_is_in_metres(no_pyproj):
    doc = _crs84h_cube()
    for p in _positions(doc, faces=1):
        p[0] += 1e-8  # about 1 mm of longitude
    parsed = parse_jsonfg(doc, tolerance=0.005)
    assert len(parsed.traversal.points) == 8


@pytest.mark.parametrize("tolerance", [-1, float("nan"), True, "1"])
def test_a_bad_tolerance_is_an_argument_error(no_pyproj, tolerance):
    with pytest.raises(ValueError):
        parse_jsonfg(_cube(), place_axes=ENU, tolerance=tolerance)
