"""JSON-FG and per-face GeoJSON, read by ``topo_encodings`` and validated.

The documents are written from this repository's own solids, then damaged. Tests that
need ``topo_encodings`` are skipped without it; CI runs them both ways.
"""

import copy
import json
import math
import sys
from pathlib import Path

import pytest

from topo_validator import (
    EncodingsNotInstalled,
    NoTopologyError,
    detect_encoding,
    errors_only,
    from_csdm_json,
    from_encoding,
    merge_topology,
    validate_topology,
)
from topo_validator.cli import main
from topo_validator.encodings import INSTALL_COMMAND
from topo_validator.report import RULE_CHECKS, to_html_report, to_json_report

TESTS_DIR = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
SOLIDS = {
    "cube": FIXTURES / "cube.json",
    "tetrahedron": FIXTURES / "tetrahedron.json",
    "4-unit-up-down": FIXTURES / "4-unit-up-down.json",
    "cube-with-void": TESTS_DIR / "cube-with-void.json",
}
VOLUMES = {"cube": 999.5, "tetrahedron": 117.783, "cube-with-void": 487.736}
MGA50_AHD = [
    "http://www.opengis.net/def/crs/EPSG/0/7850",
    "http://www.opengis.net/def/crs/EPSG/0/5711",
]
NZTM_NZVD = [
    "http://www.opengis.net/def/crs/EPSG/0/2193",
    "http://www.opengis.net/def/crs/EPSG/0/7839",
]
JSONFG_CORE = "http://www.opengis.net/spec/json-fg-1/1.0/conf/core"


def _source(name):
    return json.loads(SOLIDS[name].read_text(encoding="utf-8"))


def _to_lonlat(x, y, z):
    """MGA50 to longitude and latitude; the height is kept, as no grid is at hand."""
    import pyproj

    transformer = pyproj.Transformer.from_crs(7850, 7844, always_xy=True)
    lon, lat = transformer.transform(x, y)
    return lon, lat, z


@pytest.fixture
def encodings():
    return pytest.importorskip("topo_encodings")


@pytest.fixture
def jsonfg(encodings):
    return lambda name: encodings.to_jsonfg(_source(name), crs=MGA50_AHD)


@pytest.fixture
def geojson(encodings):
    return lambda name: encodings.to_geojson_faces(
        _source(name), crs=MGA50_AHD, transformer=_to_lonlat
    )


@pytest.fixture(params=["jsonfg", "geojson"])
def encode(request):
    return request.getfixturevalue(request.param)


def _validate(document, encoding=None):
    return validate_topology(from_encoding(document, encoding).topology)


def _error_codes(document):
    return {issue["code"] for issue in errors_only(_validate(document))}


def _statuses(issues, reading=None):
    report = json.loads(to_json_report(issues, reading=reading))
    return {rule["id"]: rule["status"] for rule in report["ruleResults"]}


def _run(tmp_path, document, *arguments):
    path = tmp_path / "input.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return main([str(path), *arguments])


def _shells(document):
    """The shells of the JSON-FG document's first solid: shell, face, ring, position."""
    return document["features"][0]["place"]["coordinates"]


# --- valid solids -------------------------------------------------------------


@pytest.mark.parametrize("name", SOLIDS)
def test_a_valid_solid_is_valid_in_both_encodings(encode, name):
    topology, reading = from_encoding(encode(name))
    issues = validate_topology(topology)

    assert len(topology["solids"]) == (5 if name == "4-unit-up-down" else 1)
    assert errors_only(issues) == []
    assert [issue["code"] for issue in issues] == ["RULE_NOT_APPLICABLE"]
    statuses = _statuses(issues, reading)
    assert {k for k, v in statuses.items() if v != "PASS"} == {"TR-07", "TR-26"}
    assert statuses["TR-07"] == statuses["TR-26"] == "NOT_APPLICABLE"


def test_coordinates_are_put_in_metres(geojson):
    """In degrees, the cube's 10 m edges would measure 0.0001 or less."""
    topology, reading = from_encoding(geojson("cube"))

    corners = {point["id"]: point["coordinates"] for point in topology["points"]}
    assert len(topology["curves"]) == 12
    for curve in topology["curves"]:
        start, end = (corners[vertex] for vertex in curve["vertices"])
        assert math.dist(start, end) == pytest.approx(10, abs=0.01)
    assert reading["coordinates"].startswith("metres east, north and up")


@pytest.mark.parametrize("name", ["cube", "cube-with-void"])
def test_a_north_east_crs_is_not_read_as_left_handed(encodings, jsonfg, name):
    """TR-25 takes x as east, so NZTM's own axis order would turn every solid over."""
    document = jsonfg(name)
    document["coordRefSys"] = NZTM_NZVD
    for shell in _shells(document):
        for face in shell:
            for ring in face:
                ring[:] = [[y, x, z] for x, y, z in ring]

    topology, reading = from_encoding(document)

    assert errors_only(validate_topology(topology)) == []
    assert reading["record"]["crs"]["axisOrder"] == "north-east-up"


def test_jsonfg_without_a_crs_is_in_degrees(jsonfg):
    document = jsonfg("cube")
    del document["coordRefSys"]
    for shell in _shells(document):
        for face in shell:
            for ring in face:
                ring[:] = [list(_to_lonlat(*position)) for position in ring]

    topology, reading = from_encoding(document)

    assert errors_only(validate_topology(topology)) == []
    assert reading["record"]["crs"]["source"] == "defaulted"
    assert reading["coordinates"].startswith("metres east, north and up")


def test_a_stated_axis_order_serves_an_unknown_crs(jsonfg):
    document = jsonfg("cube")
    document["coordRefSys"] = "https://example.org/crs/site-grid"

    topology, _ = from_encoding(document, place_axes="east-north-up")

    assert errors_only(validate_topology(topology)) == []


# --- defects ------------------------------------------------------------------


def _reverse_face(document):
    for ring in _shells(document)[0][0]:
        ring.reverse()


def _remove_face(document):
    del _shells(document)[0][0]


def _reverse_void(document):
    for face in _shells(document)[1]:
        for ring in face:
            ring.reverse()


def _move_vertex_in_one_face(document):
    _shells(document)[0][0][0][1][0] += 0.002


@pytest.mark.parametrize(
    "damage, expected",
    [
        (_reverse_face, {"SHARED_EDGE_SAME_ORIENTATION", "SHELL_NOT_CLOSED"}),
        (_remove_face, {"OPEN_SOLID_SHELL", "SHELL_NOT_CLOSED"}),
        (_reverse_void, {"INNER_SHELL_ORIENTATION_REVERSED"}),
        (_move_vertex_in_one_face, {"DUPLICATE_POINT_PROXIMITY"}),
    ],
)
def test_a_damaged_jsonfg_solid_is_reported(jsonfg, damage, expected):
    document = jsonfg("cube-with-void")
    damage(document)

    assert expected <= _error_codes(document)


def test_a_missing_geojson_face_is_reported(geojson):
    document = geojson("cube")
    del document["features"][0]

    assert {"OPEN_SOLID_SHELL", "SHELL_NOT_CLOSED"} <= _error_codes(document)


def test_a_reversed_geojson_face_is_reported(geojson):
    """The profile says which way the face points, whatever its rings do."""
    document = geojson("cube")
    face = document["features"][0]
    face["properties"]["outwardNormal"] = [
        -value for value in face["properties"]["outwardNormal"]
    ]
    face["properties"]["reversedForRfc7946"] = not face["properties"][
        "reversedForRfc7946"
    ]

    assert {"SHARED_EDGE_SAME_ORIENTATION", "SHELL_NOT_CLOSED"} <= _error_codes(
        document
    )


# --- volumes ------------------------------------------------------------------


@pytest.mark.parametrize("name", VOLUMES)
def test_a_declared_volume_is_checked(jsonfg, name):
    document = jsonfg(name)
    properties = document["features"][0]["properties"]

    properties["volume"] = VOLUMES[name]
    assert _validate(document) == []

    properties["volume"] = VOLUMES[name] * 1.1
    assert _error_codes(document) == {"DECLARED_VOLUME_MISMATCH"}

    properties["volume"] = 0
    assert _error_codes(document) == {
        "ZERO_OR_NEGATIVE_VOLUME",
        "DECLARED_VOLUME_MISMATCH",
    }


@pytest.mark.parametrize("features", ["per-solid", "multi"])
def test_volumes_belong_to_their_own_solids(encodings, features):
    """Two of five solids declare a volume: the rules run on those two only."""
    source = _source("4-unit-up-down")
    declared = {
        solid["id"]: solid["volume"] for solid in from_csdm_json(source)["solids"]
    }
    document = encodings.to_jsonfg(source, crs=MGA50_AHD, features=features)
    if features == "multi":
        entries = document["features"][0]["properties"]["solids"]
    else:
        entries = [dict(id=f["id"], of=f["properties"]) for f in document["features"]]
    for entry in entries[1:3]:
        entry.get("of", entry)["volume"] = declared[entry["id"]]
    skipped = {entry["id"] for entry in entries[:1] + entries[3:]}

    issues = _validate(document)

    (notice,) = issues
    assert notice["code"] == "RULE_NOT_APPLICABLE"
    assert set(notice["extra"]["solid_ids"]) == skipped
    assert _statuses(issues)["TR-26"] == "PASS"

    entries[2].get("of", entries[2])["volume"] *= 2
    (error,) = errors_only(_validate(document))
    assert (error["code"], error["object_id"]) == (
        "DECLARED_VOLUME_MISMATCH",
        entries[2]["id"],
    )


def test_a_topo_feature_solid_without_a_volume_still_fails():
    source = _source("cube")
    del source["solids"][0]["features"][0]["properties"]["volume"]

    issues = validate_topology(from_csdm_json(source))

    assert {i["code"] for i in issues} == {
        "ZERO_OR_NEGATIVE_VOLUME",
        "DECLARED_VOLUME_MISMATCH",
    }


# --- GeoJSON without the profile ----------------------------------------------


def test_plain_geojson_faces_have_no_direction(geojson):
    document = geojson("cube")
    for feature in document["features"]:
        feature["properties"] = {}

    topology, reading = from_encoding(document)
    issues = validate_topology(topology)
    statuses = _statuses(issues, reading)

    assert topology["solids"] == []
    assert errors_only(issues) == []
    assert statuses["TR-05"] == "NOT_APPLICABLE"
    assert statuses["TR-04"] == "PASS"
    assert statuses["TR-07"] == statuses["TR-18"] == "NOT_TESTED"
    # Merging keeps the reason, or TR-05 would report false errors after it.
    assert errors_only(validate_topology(merge_topology(topology))) == []


# --- what the report says -----------------------------------------------------


def test_the_rules_said_not_to_fail_exist_and_do_not(jsonfg):
    known = {check["id"] for check in RULE_CHECKS}
    for damage in (_reverse_face, _remove_face, _reverse_void):
        document = jsonfg("cube-with-void")
        damage(document)
        topology, reading = from_encoding(document)
        listed = {
            rule_id
            for group in reading["rulesThatCannotFail"]
            for rule_id in group["rule_ids"]
        }

        assert listed < known
        statuses = _statuses(validate_topology(topology))
        assert {statuses[rule_id] for rule_id in listed} == {"PASS"}


@pytest.mark.parametrize("report_format", ["text", "json", "html"])
def test_every_format_describes_the_reading(tmp_path, capsys, jsonfg, report_format):
    output = tmp_path / "report"
    code = _run(
        tmp_path,
        jsonfg("cube"),
        f"--format={report_format}",
        f"--output={output}",
    )
    report = output.read_text(encoding="utf-8")

    assert code == 0
    for expected in ("json-fg", MGA50_AHD[0], "NOT_APPLICABLE", "TR-07, TR-26 not"):
        assert expected in report
    if report_format == "json":
        reading = json.loads(report)["reading"]
        assert reading["record"]["crs"]["value"] == MGA50_AHD
        assert reading["rulesThatCannotFail"]
    else:
        assert "How the document was read" in report
        assert "Cannot fail: TR-02, TR-03" in report


def test_a_geojson_report_states_the_crs(tmp_path, capsys, geojson):
    assert _run(tmp_path, geojson("cube")) == 0
    assert "CRS84h" in capsys.readouterr().out


def test_reading_text_is_escaped_in_html(jsonfg):
    document = jsonfg("cube")
    document["conformsTo"].append("<script>alert(1)</script>")
    topology, reading = from_encoding(document)

    report = to_html_report(validate_topology(topology), reading=reading)

    assert "&lt;script&gt;" in report
    assert "<script>" not in report


def test_a_topo_feature_report_has_nothing_new():
    report = json.loads(
        to_json_report(validate_topology(from_csdm_json(_source("cube"))))
    )

    assert "reading" not in report
    assert "notApplicable" not in report


# --- refusals and input errors ------------------------------------------------


def _open_ring(document):
    _shells(document)[0][0][0].pop()


def _repeat_face(document):
    _shells(document)[0].append(copy.deepcopy(_shells(document)[0][0]))


def _undeclare_conformance(document):
    del document["conformsTo"]


@pytest.mark.parametrize(
    "damage, expected",
    [
        (_open_ring, "RING_NOT_CLOSED"),
        (_repeat_face, "DUPLICATE_FACE"),
        (_undeclare_conformance, "CONFORMANCE_UNDECLARED"),
    ],
)
def test_a_refused_document_is_an_error_and_passes_nothing(
    tmp_path, capsys, jsonfg, damage, expected
):
    document = jsonfg("cube")
    damage(document)

    assert _run(tmp_path, document, "--format=json") == 1
    report = json.loads(capsys.readouterr().out)

    assert report["valid"] is False
    assert expected in {issue["code"] for issue in report["issues"]}
    assert {rule["status"] for rule in report["ruleResults"]} == {"NOT_TESTED"}
    assert report["reading"] == {"encoding": "json-fg", "refused": True}


@pytest.mark.parametrize("report_format", ["text", "html"])
def test_a_refusal_is_in_every_format(tmp_path, jsonfg, report_format):
    document = jsonfg("cube")
    _open_ring(document)
    output = tmp_path / "report"

    assert _run(tmp_path, document, f"--format={report_format}", f"--output={output}")
    report = output.read_text(encoding="utf-8")
    assert "RING_NOT_CLOSED" in report
    assert "The reader refused the document" in report


def test_a_refusal_sharing_a_structure_code_is_not_a_structure_result(jsonfg):
    document = jsonfg("4-unit-up-down")
    document["features"][1]["id"] = document["features"][0]["id"]
    encodings = pytest.importorskip("topo_encodings")
    from topo_validator import refusal_issues

    with pytest.raises(encodings.EncodingError) as refused:
        from_encoding(document)
    report = json.loads(to_json_report(refusal_issues(refused.value)))

    assert "DUPLICATE_ID" in {issue["code"] for issue in report["issues"]}
    assert report["ruleResults"][0]["issues"] == []


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"type": "FeatureCollection", "features": []},
        {"points": [], "edges": [], "faces": []},
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [0, 0, 0]},
            "properties": {},
        },
    ],
)
def test_a_document_without_topology_is_an_input_error(tmp_path, capsys, document):
    assert _run(tmp_path, document) == 2
    assert "no topology found" in capsys.readouterr().err


def test_jsonfg_without_solids_is_an_input_error(tmp_path, capsys, encodings):
    document = {
        "type": "FeatureCollection",
        "conformsTo": [
            JSONFG_CORE,
            JSONFG_CORE.replace("core", "polyhedra"),
        ],
        "features": [{"type": "Feature", "place": None, "geometry": None}],
    }

    assert _run(tmp_path, document) == 2
    assert "no feature has a polyhedron" in capsys.readouterr().err


def test_geojson_without_faces_is_an_input_error(encodings):
    with pytest.raises(NoTopologyError, match="no feature has a polygon"):
        from_encoding({"type": "FeatureCollection", "features": []}, "geojson-faces")


def test_from_encoding_refuses_what_it_does_not_read():
    with pytest.raises(NoTopologyError, match="neither"):
        from_encoding(_source("cube"))
    with pytest.raises(ValueError, match="only to JSON-FG"):
        from_encoding({}, "geojson-faces", place_axes="east-north-up")


@pytest.mark.parametrize(
    "document, arguments",
    [
        ({"type": "Feature", "place": {"type": "Polyhedron"}}, []),
        ({"type": "FeatureCollection", "features": []}, ["--from=geojson-faces"]),
    ],
)
def test_a_missing_package_is_explained(
    tmp_path, capsys, monkeypatch, document, arguments
):
    monkeypatch.setitem(sys.modules, "topo_encodings", None)

    assert _run(tmp_path, document, *arguments) == 2
    assert INSTALL_COMMAND in capsys.readouterr().err
    with pytest.raises(EncodingsNotInstalled):
        from_encoding(document, "json-fg")


def test_options_for_other_inputs_are_refused(tmp_path, capsys):
    document = {"type": "Feature", "place": {"type": "Polyhedron"}}

    assert _run(tmp_path, document, "--ttl=closure.ttl") == 2
    assert "--ttl applies to Topo Feature" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exit_:
        _run(tmp_path, document, "--raw-internal", "--from=json-fg")
    assert exit_.value.code == 2


# --- detection ----------------------------------------------------------------

POLYGON = {"type": "Polygon", "coordinates": []}


@pytest.mark.parametrize(
    "document, expected",
    [
        ({"points": [{}], "conformsTo": [JSONFG_CORE]}, "topo-feature"),
        ({"conformsTo": [JSONFG_CORE]}, "json-fg"),
        ({"features": [{"place": {"type": "MultiPolyhedron"}}]}, "json-fg"),
        ({"features": [{"place": {"type": "Prism"}}]}, "json-fg"),
        ({"features": [{"geometry": {"type": "Polyhedron"}}]}, "json-fg"),
        ({"features": [{"geometry": POLYGON}]}, "geojson-faces"),
        ({"type": "Feature", "geometry": POLYGON}, "geojson-faces"),
        ({"features": [{"geometry": POLYGON, "topology": {}}]}, None),
        ({"features": [{"place": {"type": "Point"}}, None, 1]}, None),
        ({"features": [{"geometry": {"type": ["Polygon"]}}]}, None),
        ({"conformsTo": ["http://www.opengis.net/spec/ogcapi-features-1"]}, None),
        ({"type": "FeatureCollection", "features": []}, None),
    ],
)
def test_detection(document, expected):
    assert detect_encoding(document) == expected


@pytest.mark.parametrize("name", SOLIDS)
def test_written_documents_are_detected(jsonfg, geojson, name):
    assert detect_encoding(_source(name)) == "topo-feature"
    assert detect_encoding(jsonfg(name)) == "json-fg"
    assert detect_encoding(geojson(name)) == "geojson-faces"
