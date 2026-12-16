"""Closures: topology a document references, defined in Turtle or JSON-LD."""

import copy
import json
import re
import sys
from types import SimpleNamespace

import pytest
from builders import (
    TOPOLOGY_KEYS,
    cube_doc,
    cube_with_void_doc,
    two_cubes_sharing_a_face_doc,
    units_on_a_parcel_doc,
)

from topo_encodings import (
    EncodingError,
    resolve_closure,
    to_geojson_faces,
    to_jsonfg,
)
from topo_encodings.cli import topo2geojson_faces, topo2jsonfg
from topo_encodings.closure import _BASE, check_closure_arguments, expand_paths
from topo_encodings.orientation import CrsError
from topo_encodings.transform import Topo2GeoJsonFacesTransform, Topo2JsonFgTransform

MGA50 = "http://www.opengis.net/def/crs/EPSG/0/7850"
MGA51 = "http://www.opengis.net/def/crs/EPSG/0/7851"
AHD = "http://www.opengis.net/def/crs/EPSG/0/5711"
CRS84H = "http://www.opengis.net/def/crs/OGC/0/CRS84h"
CRS = [MGA50, AHD]
CRS_ARGS = ["--crs", MGA50, "--crs", AHD]
CLOSURE_CRS_ARGS = ["--closure-crs", MGA50, "--closure-crs", AHD]
ENU = "east-north-up"
STATED = {"crs": CRS, "place_axes": ENU}
CLOSED = {**STATED, "closure_crs": CRS}

PREFIXES = """@prefix geojson: <https://purl.org/geojson/vocab#> .
@prefix topo: <https://purl.org/geojson/topo#> .
@prefix dct: <http://purl.org/dc/terms/> .
@prefix eg: <http://example.com/features/> .
"""
CONTEXT = {
    "geojson": "https://purl.org/geojson/vocab#",
    "topo": "https://purl.org/geojson/topo#",
    "dct": "http://purl.org/dc/terms/",
    "id": "@id",
    "type": "@type",
    "Feature": "geojson:Feature",
    "Point": "geojson:Point",
    "place": "dct:spatial",
    "geometry": "geojson:geometry",
    "coordinates": {"@id": "geojson:coordinates", "@container": "@list"},
    "topology": "geojson:topology",
    "references": {
        "@id": "topo:relatedFeatures",
        "@type": "@id",
        "@container": "@list",
    },
    "directed_references": {"@id": "topo:directedReferences", "@container": "@list"},
    "ref": {"@id": "topo:ref", "@type": "@id"},
    "orientation": "topo:orientation",
    **{k: f"topo:{k}" for k in ("Edge", "Ring", "Face", "Shell", "Solid")},
}

try:
    import rdflib
except ImportError:
    rdflib = None
needs_rdflib = pytest.mark.skipif(rdflib is None, reason="needs the rdf extra")


# Building closures --------------------------------------------------------------------


def split(doc, keys):
    """*doc* without its *keys* collections, and those collections' features."""
    inline = copy.deepcopy(doc)
    moved = [f for key in keys for c in inline.pop(key) for f in c["features"]]
    return inline, moved


def shifted(doc, by=(404000.123, 6471000.456, 2.5)):
    """*doc* moved to projected coordinates with millimetres."""
    for collection in doc["points"]:
        for point in collection["features"]:
            xyz = point["place"]["coordinates"]
            point["place"]["coordinates"] = [
                round(v + d, 3) for v, d in zip(xyz, by[: len(xyz)])
            ]
    return doc


def turtle(features, number=lambda v: f"{float(v):.6f}"):
    """The features as a register writes them, with decimals unless told otherwise."""
    out = [PREFIXES]
    for feature in features:
        parts = []
        for member, predicate in (("place", "dct:spatial"), ("geometry", None)):
            value = feature.get(member)
            if value:
                numbers = " ".join(number(v) for v in value["coordinates"])
                parts.append(
                    f"{predicate or 'geojson:geometry'} "
                    f"[ a geojson:Point ; geojson:coordinates ( {numbers} ) ]"
                )
        topology = feature.get("topology")
        if topology and "references" in topology:
            refs = " ".join(f"<{r}>" for r in topology["references"])
            parts.append(
                f"geojson:topology [ a topo:{topology['type']} ; "
                f"topo:relatedFeatures ( {refs} ) ]"
            )
        elif topology:
            refs = " ".join(
                f"[ topo:orientation \"{r['orientation']}\" ; topo:ref <{r['ref']}> ]"
                for r in topology["directed_references"]
            )
            parts.append(
                f"geojson:topology [ a topo:{topology['type']} ; "
                f"topo:directedReferences ( {refs} ) ]"
            )
        out.append(f"<{feature['id']}> a geojson:Feature ; {' ; '.join(parts)} .")
    return "\n".join(out)


def jsonld(features):
    return json.dumps({"@context": CONTEXT, "@graph": features})


def graph_of(features):
    """What a register's uplift holds before it is written, with relative ids kept."""
    return rdflib.Graph().parse(data=jsonld(features), format="json-ld", publicID=_BASE)


def write(tmp_path, text, name="closure.ttl"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def codes(call, *args, **kwargs):
    with pytest.raises(EncodingError) as err:
        call(*args, **kwargs)
    return err.value


def point(pid, coordinates, member="place"):
    return {"id": pid, member: {"type": "Point", "coordinates": coordinates}}


# As if inline -------------------------------------------------------------------------


@needs_rdflib
@pytest.mark.parametrize("serialise, name", [(turtle, "c.ttl"), (jsonld, "c.jsonld")])
@pytest.mark.parametrize("first", range(5))
@pytest.mark.parametrize(
    "make", [cube_doc, cube_with_void_doc, two_cubes_sharing_a_face_doc]
)
def test_encodes_as_if_the_closure_were_inline(tmp_path, make, first, serialise, name):
    """Points only, then points and edges, up to everything below the solids."""
    whole = shifted(make())
    inline, moved = split(whole, TOPOLOGY_KEYS[: first + 1])
    path = write(tmp_path, serialise(moved), name)
    expected = to_jsonfg(whole, **STATED)
    assert to_jsonfg(inline, closure=path, **CLOSED) == expected
    assert codes(to_jsonfg, inline, **STATED).codes == {"MISSING_REFERENCE"}


@needs_rdflib
def test_a_closure_may_be_split_between_files_and_share_agreeing_definitions(tmp_path):
    whole = shifted(cube_doc())
    inline, moved = split(whole, ["points", "edges", "rings"])
    write(tmp_path, turtle(moved[:15]), "a.ttl")
    write(tmp_path, jsonld(moved[10:]), "b.jsonld")
    expected = to_jsonfg(whole, **STATED)
    for closure in (
        str(tmp_path / "*"),
        [tmp_path / "a.ttl", tmp_path / "b.jsonld"],
        [str(tmp_path / "a.ttl"), str(tmp_path / "*")],
    ):
        assert to_jsonfg(inline, closure=closure, **CLOSED) == expected


@needs_rdflib
def test_a_document_that_defines_the_same_things_is_unchanged(tmp_path):
    whole = shifted(cube_doc())
    path = write(tmp_path, turtle(split(whole, TOPOLOGY_KEYS)[1]))
    assert to_jsonfg(whole, closure=path, **CLOSED) == to_jsonfg(whole, **STATED)


@needs_rdflib
def test_only_what_the_solids_reach_is_taken(tmp_path):
    """Not the closure's own solids, nor points without place that nothing uses."""
    whole = cube_doc()
    inline, moved = split(whole, ["points"])
    other = split(cube_with_void_doc(), TOPOLOGY_KEYS)[1]
    unused = point("unused", [116.0, -32.0], "geometry")
    path = write(tmp_path, turtle([*moved, *other, unused]))
    resolved = resolve_closure(inline, path, crs=CRS, closure_crs=CRS)
    assert {p["id"] for p in resolved["points"]} == {m["id"] for m in moved}
    assert len(resolved["solids"][0]["features"]) == 1
    assert "points" not in inline  # the caller's document is not changed
    assert len(to_jsonfg(inline, closure=path, **CLOSED)["features"]) == 1


@needs_rdflib
def test_adds_to_a_collection_that_exists(tmp_path):
    whole = units_on_a_parcel_doc()
    inline = copy.deepcopy(whole)
    moved = inline["points"].pop(0)["features"]
    path = write(tmp_path, turtle(moved))
    assert to_jsonfg(inline, closure=path, **CLOSED) == to_jsonfg(whole, **STATED)


@needs_rdflib
def test_geojson_faces_from_a_closure(tmp_path):
    whole = cube_doc()
    for p in whole["points"][0]["features"]:
        e, n, h = p["place"]["coordinates"]
        p["geometry"] = {
            "type": "Point",
            "coordinates": [116.1 + e * 1e-5, -32.1 + n * 1e-5, h - 31.25],
        }
    inline, moved = split(whole, ["points", "edges"])
    path = write(tmp_path, jsonld(moved), "c.jsonld")
    options = {"heights": "ellipsoidal-geometry"}
    expected = to_geojson_faces(whole, **options, **STATED)
    assert to_geojson_faces(inline, closure=path, **options, **CLOSED) == expected

    def stand_in(e, n, h):
        return 116.0 + e * 1e-5, -32.0 + n * 1e-5, h

    assert to_geojson_faces(
        inline, closure=path, transformer=stand_in, **CLOSED
    ) == to_geojson_faces(whole, transformer=stand_in, **STATED)


@needs_rdflib
def test_point_quality_is_not_read_from_a_closure(tmp_path):
    whole = cube_doc()
    for p in whole["points"][0]["features"]:
        p["properties"] = {"ptQualityMeasure": 0.02}
    inline, moved = split(whole, ["points"])
    out = to_jsonfg(inline, closure=write(tmp_path, turtle(moved)), **CLOSED)
    assert out["features"][0]["properties"]["ptQualityMeasure"] is None


# Ids ----------------------------------------------------------------------------------


@needs_rdflib
@pytest.mark.parametrize(
    "context",
    [
        {"eg": "http://example.com/features/"},
        [
            "https://example.com/remote",
            {
                "@vocab": "http://example.com/",
                "eg": {"@id": "http://example.com/features/"},
            },
        ],
    ],
)
def test_the_documents_prefixes_are_expanded_and_its_spelling_kept(tmp_path, context):
    whole = json.loads(re.sub(r'"(p\d)"', r'"eg:\1"', json.dumps(shifted(cube_doc()))))
    whole["@context"] = context
    inline, moved = split(whole, ["points", "edges"])
    text = turtle(moved).replace("<eg:", "<http://example.com/features/")
    resolved = resolve_closure(inline, write(tmp_path, text), crs=CRS, closure_crs=CRS)
    assert to_jsonfg(inline, closure=write(tmp_path, text), **CLOSED) == to_jsonfg(
        whole, **STATED
    )
    # Edges come from the closure, so nothing in the document spells the points' ids.
    assert "http://example.com/features/p1" in {p["id"] for p in resolved["points"]}

    inline, moved = split(whole, ["points"])
    resolved = resolve_closure(inline, write(tmp_path, text), crs=CRS, closure_crs=CRS)
    assert "eg:p1" in {p["id"] for p in resolved["points"]}


@needs_rdflib
def test_without_a_context_a_prefixed_id_is_not_guessed(tmp_path):
    whole = json.loads(re.sub(r'"(p\d)"', r'"eg:\1"', json.dumps(cube_doc())))
    inline, moved = split(whole, ["points"])
    text = turtle(moved).replace("<eg:", "<http://example.com/features/")
    error = codes(to_jsonfg, inline, closure=write(tmp_path, text), **CLOSED)
    assert error.codes == {"MISSING_REFERENCE"}


@needs_rdflib
def test_references_as_strings_use_the_files_prefixes(tmp_path):
    whole = cube_doc()
    inline, moved = split(whole, ["shells"])
    text = turtle(moved).replace("topo:ref <", 'topo:ref "').replace("> ]", '" ]')
    assert to_jsonfg(inline, closure=write(tmp_path, text), **CLOSED) == to_jsonfg(
        whole, **STATED
    )
    text = re.sub(r'topo:ref "(\w+)"', r'topo:ref "eg:\1"', text)
    resolved = resolve_closure(inline, write(tmp_path, text), crs=CRS, closure_crs=CRS)
    refs = resolved["shells"][0]["topology"]["directed_references"]
    assert refs[0]["ref"].startswith("http://example.com/features/")


# Conflicts ----------------------------------------------------------------------------


@needs_rdflib
@pytest.mark.parametrize(
    "key, old, new, said",
    [
        ("points", "404000.123000", "404000.124000", "place"),
        ("points", "404000.123000 6471000.456000 2.500000", "404000.123 1.0", "place"),
        ("edges", "topo:Edge", "geojson:Arc", "type"),
        ("rings", "topo:Ring", "topo:Face", "type"),
        ("edges", "( <p1> <p4> )", "( <p4> <p1> )", "references"),
        ("faces", 'topo:orientation "+"', 'topo:orientation "-"', "references"),
    ],
)
def test_a_different_definition_is_refused(tmp_path, key, old, new, said):
    whole = shifted(cube_doc())
    text = turtle(split(whole, [key])[1])
    assert old in text
    path = write(tmp_path, text.replace(old, new, 1))
    error = codes(to_jsonfg, whole, closure=path, **CLOSED)
    assert error.codes == {"CLOSURE_CONFLICT"}
    assert len(error.problems) == 1 and said in str(error)
    # Between two closure files as well.
    good = write(tmp_path, text, "good.ttl")
    inline = split(whole, [key])[0]
    error = codes(to_jsonfg, inline, closure=[good, path], **CLOSED)
    assert error.codes == {"CLOSURE_CONFLICT"} and "two closure files" in str(error)


@needs_rdflib
def test_definitions_that_are_equal_in_another_notation_agree(tmp_path):
    """LineString for Edge, and a double's last digits."""
    whole = shifted(cube_doc())
    whole["points"][0]["features"][0]["place"]["coordinates"][0] = 404000.1230000001
    text = turtle(split(whole, ["points", "edges"])[1])
    text = text.replace("topo:Edge", "geojson:LineString")
    assert to_jsonfg(whole, closure=write(tmp_path, text), **CLOSED) == to_jsonfg(
        whole, **STATED
    )


@needs_rdflib
def test_two_values_in_one_file_are_refused(tmp_path):
    whole = cube_doc()
    inline, moved = split(whole, ["points", "edges"])
    twice = [point("p1", [5.0, 5.0, 5.0])]
    error = codes(
        to_jsonfg,
        inline,
        closure=write(tmp_path, turtle(moved + twice)),
        **CLOSED,
    )
    assert error.codes == {"CLOSURE_CONFLICT"} and "more than once: place" in str(error)
    twice = [{"id": "e-p1-p4", "topology": {"type": "Edge", "references": ["p1", "x"]}}]
    error = codes(
        to_jsonfg,
        inline,
        closure=write(tmp_path, turtle(moved + twice)),
        **CLOSED,
    )
    assert "more than once: topology" in str(error)
    # The same value twice is one definition.
    same = write(tmp_path, turtle(moved + moved))
    assert to_jsonfg(inline, closure=same, **CLOSED) == to_jsonfg(whole, **STATED)


@needs_rdflib
def test_files_that_complete_each_other(tmp_path):
    """place in one file and geometry in another are one point, not a conflict."""
    whole = cube_doc()
    inline, moved = split(whole, ["points"])
    geometry = [point(m["id"], [116.5, -32.5, 1.0], "geometry") for m in moved]
    a = write(tmp_path, turtle(moved), "a.ttl")
    b = write(tmp_path, turtle(geometry), "b.ttl")
    for order in ([a, b], [b, a]):
        resolved = resolve_closure(inline, order, crs=CRS, closure_crs=CRS)
        assert all(p["place"] and p["geometry"] for p in resolved["points"])


# What is not a definition -------------------------------------------------------------


@needs_rdflib
@pytest.mark.parametrize(
    "body",
    [
        "",  # an existence stub
        "; geojson:topology [ a topo:Shell ]",
        "; geojson:topology [ a topo:AggregateSolid ; topo:relatedFeatures ( <x> ) ]",
        "; geojson:geometry [ a geojson:Point ]",
        "; geojson:topology [ a topo:Shell ; topo:directedReferences _:l ] . "
        "_:l rdf:first <x> ; rdf:rest _:l",  # a list that loops
    ],
)
def test_a_stub_is_still_a_missing_reference(tmp_path, body):
    inline = split(cube_doc(), ["shells"])[0]
    text = (
        PREFIXES
        + "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .\n"
        + f"<shell> a geojson:Feature {body} ."
    )
    error = codes(to_jsonfg, inline, closure=write(tmp_path, text), **CLOSED)
    assert error.codes == {"MISSING_REFERENCE"}


@needs_rdflib
def test_malformed_definitions_are_refused_by_the_traversal(tmp_path):
    inline, moved = split(cube_doc(), ["points", "shells"])
    text = turtle(moved)
    text = text.replace("( 0.000000 0.000000 0.000000 )", '( "a" [] 0.0 )', 1)
    text = text.replace('topo:orientation "+"', 'topo:orientation "*"', 1)
    text = re.sub(r"topo:ref <top>", "topo:other <top>", text)
    error = codes(to_jsonfg, inline, closure=write(tmp_path, text), **CLOSED)
    assert {"BAD_POINT", "BAD_ORIENTATION", "MISSING_REFERENCE"} <= error.codes


@needs_rdflib
def test_a_missing_orientation_is_plus(tmp_path):
    whole = cube_doc()
    inline, moved = split(whole, ["shells"])
    text = turtle(moved).replace('topo:orientation "+" ; ', "")
    assert to_jsonfg(inline, closure=write(tmp_path, text), **CLOSED) == to_jsonfg(
        whole, **STATED
    )


@needs_rdflib
def test_problems_in_the_document_are_still_reported(tmp_path):
    path = write(tmp_path, turtle(split(cube_doc(), ["points"])[1]))
    doc = cube_doc()
    doc["points"] = "none"
    doc["edges"][0]["features"][0]["topology"] = None
    doc["edges"][0]["features"][1]["topology"] = {"references": [1]}
    doc["edges"][0]["features"].append({"type": "Feature"})
    doc["faces"][0]["features"][0]["topology"]["directed_references"] = [3]
    error = codes(to_jsonfg, doc, closure=path, **CLOSED)
    assert {"BAD_COLLECTION", "MISSING_ID", "BAD_REFERENCES"} <= error.codes
    assert codes(to_jsonfg, [], closure=path, **CLOSED).codes == {"NOT_A_DOCUMENT"}


# Rounding -----------------------------------------------------------------------------


@needs_rdflib
def test_turtle_written_by_rdflib_is_refused_unless_accepted(tmp_path):
    inline, moved = split(shifted(cube_doc()), ["points"])
    graph = graph_of(moved)
    path = write(tmp_path, graph.serialize(format="turtle"))
    error = codes(to_jsonfg, inline, closure=path, **CLOSED)
    assert error.codes == {"CLOSURE_ROUNDED"} and len(error.problems) == 8
    assert "the last is worth 1)" in str(error)
    out = to_jsonfg(
        inline,
        closure=path,
        accept_rounded_closure=True,
        check_orientation=False,
        **CLOSED,
    )
    ring = out["features"][0]["place"]["coordinates"][0][0][0]
    assert ring[0][1] == 6471000.0  # not 6471000.456


@needs_rdflib
def test_n_triples_written_by_rdflib_keep_every_digit(tmp_path):
    whole = shifted(cube_doc())
    inline, moved = split(whole, ["points"])
    graph = graph_of(moved)
    path = write(tmp_path, graph.serialize(format="nt"), "c.nt")
    assert to_jsonfg(inline, closure=path, **CLOSED) == to_jsonfg(whole, **STATED)


@needs_rdflib
def test_turtle_doubles_with_their_digits_are_not_rounded(tmp_path):
    """One coordinate with more digits shows the file was not rounded."""
    whole = shifted(cube_doc())
    whole["points"][0]["features"][0]["place"]["coordinates"][0] = 404000.0
    inline, moved = split(whole, ["points"])
    text = turtle(moved, number=lambda v: f"{v!r}e0")
    out = to_jsonfg(
        inline, closure=write(tmp_path, text), check_orientation=False, **CLOSED
    )
    assert out["features"]


@needs_rdflib
def test_small_coordinates_lose_nothing_to_seven_digits(tmp_path):
    whole = cube_doc()
    inline, moved = split(whole, ["points"])
    text = turtle(moved, number=lambda v: f"{v:e}")
    assert to_jsonfg(inline, closure=write(tmp_path, text), **CLOSED) == to_jsonfg(
        whole, **STATED
    )


@needs_rdflib
def test_rounding_in_degrees(tmp_path):
    """Four decimals of a degree are about 10 m; only coordinates in use are judged."""
    inline, moved = split(cube_doc(), ["points"])
    for m in moved:
        e, n, h = m["place"]["coordinates"]
        m["geometry"] = {
            "type": "Point",
            "coordinates": [116.1234 + e / 1000, -32.1234 + n / 1000, h],
        }
    path = write(tmp_path, turtle(moved, number=lambda v: f"{v:e}"))
    assert to_jsonfg(inline, closure=path, **CLOSED)
    error = codes(
        to_geojson_faces,
        inline,
        closure=path,
        heights="ellipsoidal-geometry",
        **CLOSED,
    )
    assert error.codes == {"CLOSURE_ROUNDED"} and "geometry" in str(error)

    inline, moved = split(cube_doc(), ["points"])
    for m in moved:
        m["place"]["coordinates"][0] += 116.1234
    path = write(tmp_path, turtle(moved, number=lambda v: f"{v:e}"))
    error = codes(to_jsonfg, inline, crs=CRS84H, closure=path, closure_crs=CRS84H)
    assert error.codes == {"CLOSURE_ROUNDED"}


@needs_rdflib
def test_an_unrounded_file_settles_a_rounded_one(tmp_path):
    """The exact file's values are used when both agree; a member only the rounded
    file has is still rounded."""
    whole = shifted(cube_doc(), (404000.0, 6471000.0, 0.0))
    inline, moved = split(whole, ["points"])
    rounded = write(tmp_path, turtle(moved, number=lambda v: f"{v:e}"), "r.ttl")
    exact = write(tmp_path, turtle(moved), "x.ttl")
    assert codes(to_jsonfg, inline, closure=rounded, **CLOSED).codes == {
        "CLOSURE_ROUNDED"
    }
    for order in ([rounded, exact], [exact, rounded]):
        # The decimal file has no doubles, so nothing in it can be rounded.
        assert to_jsonfg(inline, closure=order, **CLOSED) == to_jsonfg(whole, **STATED)


# Files --------------------------------------------------------------------------------


@needs_rdflib
@pytest.mark.parametrize(
    "context",
    [
        "https://example.com/context.jsonld",
        [CONTEXT, "https://example.com/context.jsonld"],
        {**CONTEXT, "@import": "https://example.com/context.jsonld"},
        {"x": {"@id": "topo:x", "@context": "https://example.com/context.jsonld"}},
    ],
)
def test_a_remote_context_is_refused_not_downloaded(tmp_path, context, monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("tried to open a connection")

    monkeypatch.setattr("socket.socket.connect", no_network)
    text = json.dumps({"@context": context, "@graph": []})
    path = write(tmp_path, text, "c.jsonld")
    error = codes(to_jsonfg, cube_doc(), closure=path, **CLOSED)
    assert error.codes == {"CLOSURE_REMOTE_CONTEXT"}
    assert "https://example.com/context.jsonld" in str(error)


@needs_rdflib
def test_unreadable_files_are_all_reported(tmp_path):
    bad = [
        write(tmp_path, "this is not turtle", "a.ttl"),
        write(tmp_path, "{", "b.jsonld"),
        str(tmp_path / "missing.ttl"),
        str(tmp_path / "none-*.ttl"),
        "https://example.com/closure.ttl",
    ]
    error = codes(to_jsonfg, cube_doc(), closure=bad, **CLOSED)
    assert [p.code for p in error.problems] == ["CLOSURE_UNREADABLE"] * 5


def test_expand_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "reg").mkdir()
    for name in ("b.ttl", "a.ttl", "x[1].ttl"):
        (tmp_path / "reg" / name).write_text("", encoding="utf-8")
    base = str(tmp_path / "reg")
    assert expand_paths("a.ttl") == []
    assert [p[-5:] for p in expand_paths("[ab].ttl", [None, base])] == [
        "a.ttl",
        "b.ttl",
    ]
    assert len(expand_paths("x[1].ttl", [base])) == 1
    assert expand_paths(str(tmp_path / "a.ttl"), [base]) == []


# Arguments ----------------------------------------------------------------------------


@needs_rdflib
@pytest.mark.parametrize(
    "crs, closure_crs",
    [
        (CRS, ["EPSG:7850", "epsg:5711"]),
        (CRS, ["urn:ogc:def:crs:EPSG::7850", "urn:ogc:def:crs:EPSG::5711"]),
        (MGA50.replace("http:", "https:"), MGA50),
        (CRS84H, "OGC:CRS84h"),
        ("a local grid", "a local grid"),
    ],
)
def test_the_same_crs_in_another_form(crs, closure_crs):
    check_closure_arguments("c.ttl", crs, closure_crs)


@pytest.mark.parametrize(
    "closure_crs", [[MGA51, AHD], MGA50, [AHD, MGA50], "EPSG:7850+5711", "a local grid"]
)
def test_another_crs_is_refused(closure_crs):
    with pytest.raises(CrsError) as err:
        to_jsonfg(cube_doc(), closure="c.ttl", closure_crs=closure_crs, **STATED)
    assert err.value.code == "CLOSURE_CRS"


def test_both_crss_are_needed():
    with pytest.raises(ValueError, match="needs both crs and closure_crs"):
        to_jsonfg(cube_doc(), closure="c.ttl", **STATED)
    with pytest.raises(ValueError, match="needs both crs and closure_crs"):
        to_geojson_faces(
            cube_doc(),
            place_axes=ENU,
            heights="ellipsoidal-geometry",
            closure="c.ttl",
            closure_crs=CRS,
        )
    with pytest.raises(ValueError, match="without a closure"):
        to_jsonfg(cube_doc(), **CLOSED)


def test_without_rdflib_the_extra_is_named(monkeypatch):
    monkeypatch.setitem(sys.modules, "rdflib", None)
    with pytest.raises(ValueError, match=r"topo-encodings\[rdf\]"):
        to_jsonfg(cube_doc(), closure="c.ttl", **CLOSED)
    assert to_jsonfg(cube_doc(), **STATED)  # without a closure it is not needed


@needs_rdflib
def test_without_pyproj_a_place_crs_counts_as_projected(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pyproj", None)
    whole = cube_doc()
    inline, moved = split(whole, ["points"])
    path = write(tmp_path, turtle(moved))
    assert to_jsonfg(inline, closure=path, **CLOSED) == to_jsonfg(whole, **STATED)


# Transforms and command line ----------------------------------------------------------


@needs_rdflib
def test_transforms_take_ttl(tmp_path):
    whole = cube_doc()
    for p in whole["points"][0]["features"]:
        e, n, h = p["place"]["coordinates"]
        p["geometry"] = {"type": "Point", "coordinates": [116.0 + e, -32.0 + n, h]}
    inline, moved = split(whole, ["points"])
    write(tmp_path, jsonld(moved), "points.jsonld")
    metadata = {**CLOSED, "ttl": "points.jsonld"}
    host = SimpleNamespace(
        input_data=json.dumps(inline),
        metadata=metadata,
        context=SimpleNamespace(working_dir=str(tmp_path)),
    )
    out = json.loads(Topo2JsonFgTransform().transform(host))
    assert out == to_jsonfg(whole, **STATED)
    heights = {"heights": "ellipsoidal-geometry"}
    host.metadata = {**metadata, **heights, "ttl": ["points.*"]}
    out = json.loads(Topo2GeoJsonFacesTransform().transform(host))
    assert out == to_geojson_faces(whole, **heights, **STATED)


@needs_rdflib
def test_command_line(tmp_path, capsys):
    whole = shifted(cube_doc())
    inline, moved = split(whole, ["points", "edges"])
    document = write(tmp_path, json.dumps(inline), "in.json")
    path = write(tmp_path, turtle(moved))
    common = [document, *CRS_ARGS, "--place-axes", ENU]
    assert topo2jsonfg([*common, "--closure", path, *CLOSURE_CRS_ARGS]) == 0
    assert json.loads(capsys.readouterr().out) == to_jsonfg(whole, **STATED)

    graph = graph_of(moved)
    path = write(tmp_path, graph.serialize(format="turtle"))
    args = [*common, "--closure", path, *CLOSURE_CRS_ARGS, "--no-orientation-check"]
    assert topo2jsonfg(args) == 1
    assert "CLOSURE_ROUNDED" in capsys.readouterr().err
    assert topo2jsonfg([*args, "--accept-rounded-closure"]) == 0


@pytest.mark.parametrize(
    "args",
    [
        ["--closure", "c.ttl"],
        [*CLOSURE_CRS_ARGS],
        ["--closure", "c.ttl", "--closure-crs", MGA51, "--closure-crs", AHD],
    ],
)
def test_command_line_usage_errors_exit_2(args):
    common = ["in.json", *CRS_ARGS, "--place-axes", ENU, *args]
    for run, more in (
        (topo2jsonfg, []),
        (topo2geojson_faces, ["--heights", "ellipsoidal-geometry"]),
    ):
        with pytest.raises(SystemExit) as exc:
            run([*common, *more])
        assert exc.value.code == 2
