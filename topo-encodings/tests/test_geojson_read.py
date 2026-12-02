"""Reading per-face GeoJSON back to topology (parse_geojson_faces), the assembler's
own cases, and the topo-ingest command."""

import copy
import importlib.util
import io
import json
import sys

import pytest
from builders import cube_doc, cube_with_void_doc, two_cubes_sharing_a_face_doc

from topo_encodings import (
    EncodingError,
    parse_geojson_faces,
    read_geojson_faces,
    to_geojson_faces,
    to_jsonfg,
    traverse,
)
from topo_encodings.cli import topo_ingest
from topo_encodings.ingest import (
    FaceInput,
    IngestionRecord,
    ShellInput,
    SolidInput,
    assemble,
    geocentric,
    local_enu,
)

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


def forward(e, n, h):
    """Exact for the builders' small integer coordinates at 9 decimals."""
    return (116.0 + e * 1e-5, -32.0 + n * 1e-5, h)


def inverse(lon, lat, h):
    return ((lon - 116.0) / 1e-5, (lat + 32.0) / 1e-5, h)


def _faces(build=cube_doc, **options):
    """Per-face GeoJSON as a file would give it (no lists shared between faces)."""
    written = to_geojson_faces(build(), place_axes=ENU, transformer=forward, **options)
    return json.loads(json.dumps(written))


def _codes(doc, **options):
    with pytest.raises(EncodingError) as err:
        parse_geojson_faces(doc, **options)
    return err.value.codes


def _normals_close(a, b):
    for fa, fb in zip(a["features"], b["features"]):
        na, nb = fa["properties"].pop("outwardNormal"), fb["properties"].pop(
            "outwardNormal"
        )
        assert na == pytest.approx(nb, abs=1e-9)
    return a == b


# Round trips --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "build", [cube_doc, cube_with_void_doc, two_cubes_sharing_a_face_doc]
)
def test_write_read_write_gives_the_same_faces(build):
    written = _faces(build)
    parsed = parse_geojson_faces(written, transformer=inverse, place_axes=ENU, crs=None)
    document = parsed.to_document()
    assert traverse(document) == parsed.traversal
    again = to_geojson_faces(document, place_axes=ENU, transformer=forward)
    assert _normals_close(again, copy.deepcopy(written))


def test_read_geojson_gives_the_document_and_record():
    result = read_geojson_faces(_faces())
    point = result.document["points"][0]["features"][0]
    assert point["place"] is None and point["geometry"]["type"] == "Point"
    kinds = [d["kind"] for d in result.record.derivations]
    assert {"positions-crs", "per-face-profile", "orientation"} <= set(kinds)
    assert any(n.startswith("place") for n in result.record.not_evaluated)
    assert result.record.to_dict()["encoding"] == "geojson-faces"


def test_ids_come_from_the_profile():
    parsed = parse_geojson_faces(_faces(cube_with_void_doc))
    (solid,) = parsed.traversal.solids
    assert solid.id == "hollow"
    assert [s.id for s in solid.shells] == ["outer", "void"]
    assert {f.id for f in solid.shells[0].faces} == {
        "onorth",
        "osouth",
        "oeast",
        "owest",
        "otop",
        "obottom",
    }


def test_shared_faces_are_declared_by_id():
    parsed = parse_geojson_faces(_faces(two_cubes_sharing_a_face_doc))
    shared = [d for d in parsed.record.derivations if d["kind"] == "shared-face"]
    assert shared and shared[0]["sharing"] == "by id"


def test_a_face_id_with_other_rings_is_refused():
    doc = _faces(two_cubes_sharing_a_face_doc)
    b_face = next(
        f
        for f in doc["features"]
        if f["properties"]["solid"] == "B" and f["id"] != "aeast"
    )
    b_face["id"] = "atop"
    assert "FACE_ID_CONFLICT" in _codes(doc)


def test_without_the_profile_only_faces_are_read():
    doc = _faces()
    for feature in doc["features"]:
        del feature["properties"]["shell"]
    parsed = parse_geojson_faces(doc)
    assert parsed.traversal.solids == ()
    assert len(parsed.faces) == 6
    assert any(d["kind"] == "faces-only" for d in parsed.record.derivations)
    assert "shells" not in parsed.to_document()


def test_pt_quality_measure_is_recorded():
    doc = _faces()
    doc["features"][0]["properties"]["ptQualityMeasure"] = 0.02
    record = parse_geojson_faces(doc).record
    assert any(d["kind"] == "ptQualityMeasure" for d in record.derivations)


# Orientation --------------------------------------------------------------------------


def test_orientation_from_the_normal_alone():
    doc = _faces()
    for feature in doc["features"]:
        del feature["properties"]["reversedForRfc7946"]
    parsed = parse_geojson_faces(doc, transformer=inverse, place_axes=ENU)
    assert (
        parsed.traversal
        == parse_geojson_faces(_faces(), transformer=inverse, place_axes=ENU).traversal
    )
    detail = [
        d["detail"] for d in parsed.record.derivations if d["kind"] == "orientation"
    ]
    assert detail == ["faces' 3D orientation restored from outwardNormal"]


def test_a_flag_that_contradicts_the_normal_is_refused():
    doc = _faces()
    flat = next(f for f in doc["features"] if abs(f["properties"]["outwardNormal"][2]))
    flat["properties"]["reversedForRfc7946"] = not flat["properties"][
        "reversedForRfc7946"
    ]
    assert _codes(doc) == {"ORIENTATION_CONFLICT"}


def test_a_normal_perpendicular_to_the_face_is_refused():
    doc = _faces()
    top = next(f for f in doc["features"] if f["properties"]["outwardNormal"][2] > 0)
    del top["properties"]["reversedForRfc7946"]
    top["properties"]["outwardNormal"] = [1.0, 0.0, 0.0]
    assert _codes(doc) == {"ORIENTATION_UNKNOWN"}


@pytest.mark.parametrize("normal", [None, [1, 2], ["a", 0, 0]])
def test_a_bad_outward_normal_is_refused(normal):
    doc = _faces()
    doc["features"][0]["properties"]["outwardNormal"] = normal
    assert _codes(doc) == {"BAD_PROFILE"}


def test_a_face_without_area_is_refused():
    doc = _faces()
    a = doc["features"][0]["geometry"]["coordinates"][0][0]
    doc["features"][0]["geometry"]["coordinates"] = [[a, a, a, a]]
    assert "DEGENERATE_FACE" in _codes(doc)


# Shells and solids --------------------------------------------------------------------


def test_two_exteriors_are_refused():
    doc = _faces(cube_with_void_doc)
    for feature in doc["features"]:
        feature["properties"]["shellRole"] = "exterior"
    assert _codes(doc) == {"BAD_SHELL_ROLES"}


def test_a_shell_with_mixed_roles_is_refused():
    doc = _faces()
    doc["features"][0]["properties"]["shellRole"] = "void"
    assert "BAD_SHELL_ROLES" in _codes(doc)


# Refusals -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change, code",
    [
        (lambda d: d.update(crs={"type": "name"}), "CRS_MEMBER"),
        (lambda d: d.update(type="Feature"), "BAD_COLLECTION"),
        (lambda d: d["features"].append(5), "BAD_COLLECTION"),
        (lambda d: d["features"][0].update(geometry=None), "UNSUPPORTED_GEOMETRY"),
        (
            lambda d: d["features"][0].update(geometry={"type": "Point"}),
            "UNSUPPORTED_GEOMETRY",
        ),
        (
            lambda d: d["features"][0]["geometry"].update(coordinates=None),
            "BAD_GEOMETRY",
        ),
        (
            lambda d: d["features"][0]["geometry"]["coordinates"][0].__setitem__(
                1, [116.0, -32.0]
            ),
            "POINT_NOT_3D",
        ),
        (
            lambda d: d["features"][0]["geometry"]["coordinates"][0].__setitem__(
                1, "x"
            ),
            "BAD_GEOMETRY",
        ),
        (
            lambda d: d["features"][0]["geometry"]["coordinates"][0].pop(),
            "RING_NOT_CLOSED",
        ),
        (
            lambda d: d["features"][0]["geometry"].update(
                coordinates=[[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 0.0]]]
            ),
            "RING_TOO_SHORT",
        ),
    ],
)
def test_malformed_input_is_refused(change, code):
    doc = _faces()
    change(doc)
    assert code in _codes(doc)


def test_not_an_object_is_refused():
    with pytest.raises(EncodingError) as err:
        parse_geojson_faces("x")
    assert err.value.codes == {"NOT_A_DOCUMENT"}


def test_the_schema_hook():
    assert parse_geojson_faces(_faces(), validate=lambda d: []).record.schema == "valid"
    assert _codes(_faces(), validate=lambda d: ["bad"]) == {"SCHEMA_INVALID"}


# Place and its CRS --------------------------------------------------------------------


@needs_pyproj
def test_place_crs_and_axis_order_are_recorded():
    record = parse_geojson_faces(_faces(), transformer=inverse, crs=CRS).record
    assert (record.crs, record.crs_source) == (CRS, "given")
    assert (record.axis_order, record.axis_order_source) == (ENU, "crs")


@needs_pyproj
def test_place_axes_that_contradict_the_crs_are_refused():
    assert _codes(
        _faces(), transformer=inverse, crs=CRS, place_axes="north-east-up"
    ) == {"AXIS_ORDER_CONFLICT"}


@needs_pyproj
@pytest.mark.parametrize(
    "crs, axes, code",
    [
        (EPSG + "7850", None, "CRS_NOT_3D"),
        ("http://example.org/crs/x", None, "CRS_UNKNOWN"),
    ],
)
def test_a_place_crs_that_cannot_be_used_is_refused(crs, axes, code):
    assert _codes(_faces(), transformer=inverse, crs=crs, place_axes=axes) == {code}


@needs_pyproj
def test_an_unknown_place_crs_with_place_axes_is_recorded():
    record = parse_geojson_faces(
        _faces(), transformer=inverse, crs="http://example.org/crs/x", place_axes=ENU
    ).record
    assert record.axis_order_source == "place_axes"


def test_without_pyproj_the_place_crs_is_recorded_without_its_order(no_pyproj):
    record = parse_geojson_faces(_faces(), transformer=inverse, crs=CRS).record
    assert record.crs == CRS and record.axis_order is None


def test_place_axes_alone_are_recorded():
    record = parse_geojson_faces(_faces(), transformer=inverse, place_axes=ENU).record
    assert record.axis_order_source == "place_axes"


def test_a_crs_without_a_transformer_is_an_argument_error():
    with pytest.raises(ValueError):
        parse_geojson_faces(_faces(), crs=CRS)
    with pytest.raises(ValueError):
        parse_geojson_faces(_faces(), place_axes="up-up-up")


@pytest.mark.parametrize(
    "transformer",
    [
        lambda lon, lat, h: 1 / 0,
        lambda lon, lat, h: (1.0, 2.0),
        lambda lon, lat, h: (1.0, 2.0, float("nan")),
    ],
)
def test_a_failing_transformer_is_reported(transformer):
    assert _codes(_faces(), transformer=transformer) == {"TRANSFORM_FAILED"}


def test_geographic_tolerance_merges_close_positions():
    doc = _faces()
    for feature in doc["features"][:1]:
        for ring in feature["geometry"]["coordinates"]:
            for p in ring:
                p[0] += 1e-8  # about 1 mm of longitude
    assert len(parse_geojson_faces(doc).traversal.points) == 12
    assert len(parse_geojson_faces(doc, tolerance=0.005).traversal.points) == 8


# The assembler ------------------------------------------------------------------------


def _square(z, reverse=False):
    loop = [(0.0, 0.0, z), (4.0, 0.0, z), (4.0, 4.0, z), (0.0, 4.0, z)]
    return loop[::-1] if reverse else loop


def _hole(z, reverse=False):
    loop = [(1.0, 1.0, z), (1.0, 2.0, z), (2.0, 2.0, z), (2.0, 1.0, z)]
    return loop[::-1] if reverse else loop


def test_faces_with_holes_are_shared_only_when_every_ring_matches():
    record = IngestionRecord(encoding="test")
    face = FaceInput(loops=[_square(0), _hole(0)])
    flipped = FaceInput(loops=[_square(0, True), _hole(0, True)])
    other_hole = FaceInput(
        loops=[_square(0, True), [(p[0] + 1, p[1], p[2]) for p in _hole(0, True)]]
    )
    parsed = assemble(
        [
            SolidInput(id="a", shells=[ShellInput("exterior", [face])]),
            SolidInput(id="b", shells=[ShellInput("exterior", [flipped])]),
            SolidInput(id="c", shells=[ShellInput("exterior", [other_hole])]),
        ],
        record,
    )
    assert len(parsed.faces) == 2


def test_a_degenerate_face_and_an_empty_one_are_refused():
    record = IngestionRecord(encoding="test")
    a = (0.0, 0.0, 0.0)
    with pytest.raises(EncodingError) as err:
        assemble(
            [
                SolidInput(
                    id="s",
                    shells=[
                        ShellInput(
                            "exterior",
                            [
                                FaceInput(loops=[[a, (1.0, 0.0, 0.0)]]),
                                FaceInput(loops=[]),
                            ],
                        )
                    ],
                )
            ],
            record,
        )
    assert err.value.codes == {"RING_TOO_SHORT", "BAD_GEOMETRY"}


def test_a_face_shared_within_one_solid_is_not_recorded_as_shared():
    record = IngestionRecord(encoding="test")
    face = FaceInput(loops=[_square(0)])
    again = FaceInput(loops=[_square(0, True)])
    assemble(
        [
            SolidInput(
                id="s",
                shells=[ShellInput("exterior", [face]), ShellInput("void", [again])],
            )
        ],
        record,
    )
    assert not any("shared" in d["kind"] for d in record.derivations)


def test_kept_ids_must_be_unique_across_kinds():
    record = IngestionRecord(encoding="test")
    with pytest.raises(EncodingError) as err:
        assemble(
            [
                SolidInput(
                    id="x",
                    shells=[
                        ShellInput("exterior", [FaceInput(loops=[_square(0)], id="x")])
                    ],
                )
            ],
            record,
        )
    assert err.value.codes == {"DUPLICATE_ID"}


def test_a_loose_face_with_an_id_used_twice_differently_is_refused():
    record = IngestionRecord(encoding="test")
    with pytest.raises(EncodingError) as err:
        assemble(
            [],
            record,
            loose_faces=[
                FaceInput(loops=[_square(0)], id="f"),
                FaceInput(loops=[_square(1)], id="f"),
            ],
        )
    assert err.value.codes == {"FACE_ID_CONFLICT"}


def test_a_face_id_shared_the_same_way_is_recorded():
    record = IngestionRecord(encoding="test")
    parsed = assemble(
        [
            SolidInput(
                id=n, shells=[ShellInput("exterior", [FaceInput([_square(0)], "f")])]
            )
            for n in ("a", "b")
        ],
        record,
    )
    assert len(parsed.faces) == 1
    (entry,) = [d for d in record.derivations if d["kind"] != "vertex-merging"]
    assert entry["kind"] == "shared-face-same-direction" and entry["sharing"] == "by id"


def test_the_record_lists_each_entry_once():
    record = IngestionRecord(encoding="test")
    for _ in range(2):
        record.ignore("time")
        record.not_evaluate("place")
        record.derive("k", "d")
    assert (record.ignored, record.not_evaluated) == (["time"], ["place"])
    assert record.derivations == [{"kind": "k", "detail": "d"}]


def test_a_problem_found_twice_is_reported_once():
    record = IngestionRecord(encoding="test")
    empty = FaceInput(loops=[], where="w")
    with pytest.raises(EncodingError) as err:
        assemble(
            [SolidInput(id="s", shells=[ShellInput("exterior", [empty, empty])])],
            record,
        )
    assert len(err.value.problems) == 1


def test_geocentric_and_local_coordinates():
    x, y, z = geocentric(0.0, 0.0, 0.0)
    assert (x, y, z) == pytest.approx((6378137.0, 0.0, 0.0))
    east, north, up = local_enu(0.0, 0.0, 10.0, origin=(0.0, 0.0, 0.0))
    assert (east, north, up) == pytest.approx((0.0, 0.0, 10.0))


# topo-ingest --------------------------------------------------------------------------


def _write(tmp_path, name, doc):
    path = tmp_path / name
    path.write_text(json.dumps(doc), encoding="utf-8")
    return str(path)


def test_topo_ingest_reads_json_fg_and_writes_the_record(tmp_path, capsys):
    source = to_jsonfg(cube_doc(), crs=CRS, place_axes=ENU)
    record = tmp_path / "record.json"
    args = [_write(tmp_path, "in.json", source), "--record", str(record)]
    assert topo_ingest([*args, "--place-axes", ENU]) == 0
    document = json.loads(capsys.readouterr().out)
    assert len(traverse(document).solids) == 1
    assert json.loads(record.read_text(encoding="utf-8"))["encoding"] == "json-fg"


def test_topo_ingest_detects_geojson_and_reads_stdin(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_faces())))
    out = tmp_path / "doc.json"
    assert topo_ingest(["-", "-o", str(out), "--tolerance", "0.001"]) == 0
    assert len(traverse(json.loads(out.read_text(encoding="utf-8"))).solids) == 1


def test_topo_ingest_reports_problems(tmp_path, capsys):
    path = _write(tmp_path, "in.json", {"type": "FeatureCollection", "features": []})
    assert topo_ingest([path, "--from", "json-fg"]) == 1
    assert "NOT_JSONFG" in capsys.readouterr().err
    assert topo_ingest([path, "--from", "geojson-faces"]) == 0


def test_topo_ingest_detects_json_fg_from_a_bare_feature_or_a_list(tmp_path, capsys):
    feature = dict(to_jsonfg(cube_doc(), crs=CRS, place_axes=ENU)["features"][0])
    assert topo_ingest([_write(tmp_path, "f.json", feature), "--place-axes", ENU]) == 1
    assert "CONFORMANCE_UNDECLARED" in capsys.readouterr().err
    assert topo_ingest([_write(tmp_path, "l.json", [])]) == 1


def test_topo_ingest_rejects_a_bad_tolerance(tmp_path):
    path = _write(tmp_path, "in.json", _faces())
    with pytest.raises(SystemExit) as exit_:
        topo_ingest([path, "--tolerance", "-1"])
    assert exit_.value.code == 2


def test_main_topo_ingest_exits_with_the_status(monkeypatch, tmp_path):
    from topo_encodings import cli

    path = _write(tmp_path, "in.json", _faces())
    monkeypatch.setattr("sys.argv", ["topo-ingest", path, "-o", str(tmp_path / "o")])
    with pytest.raises(SystemExit) as exit_:
        cli.main_topo_ingest()
    assert exit_.value.code == 0
