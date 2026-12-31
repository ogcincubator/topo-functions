"""A solid's shell references carry an orientation, which both loaders must apply.

A shell is stored with its normals pointing out of the region it encloses, and a
void is referenced from the solid with "-", which reverses it so its normals point
into the void (topo-feature's topo-solid description). Dropping that "-" made TR-25
and TR-26 accept a void that is reversed twice and reject a correct one.

Each case is one 2 x 2 x 2 cube with a 1 x 1 x 1 void (volume 7), written as CSDM JSON
and as Turtle, so that both loaders are held to the same results.
"""

from typing import Any

import pytest

from conftest import cube_data
from topo_validator.loader import from_csdm_json
from topo_validator.model import errors_only
from topo_validator.rdf_loader import from_rdf_graph
from topo_validator.validator import validate_topology

VOLUME = 7.0
OUTER_REVERSED = "SHELL_ORIENTATION_REVERSED"
VOID_REVERSED = "INNER_SHELL_ORIENTATION_REVERSED"
VOLUME_MISMATCH = "DECLARED_VOLUME_MISMATCH"

OUTER = cube_data("ex:out-", 0, 0, 0, 2, 2, 2)
VOID = cube_data("ex:inn-", 0.5, 0.5, 0.5, 1.5, 1.5, 1.5)


def _refs(ids, orientation):
    return [{"ref": i, "orientation": orientation} for i in ids]


def _csdm(outer, void, void_cube=VOID) -> dict[str, Any]:
    """Return the solid as CSDM JSON.

    Args:
        outer: (orientation of the faces in the shell, of the shell in the solid).
        void: The same pair for the void. ``cube_data``'s faces point outward, so
            "+" stores a shell outward from the region it encloses. A shell
            orientation of None leaves the member out.
        void_cube: The void's own ``cube_data``.
    """

    def feature(feature_id, **topology):
        return {"id": feature_id, "type": "Feature", "topology": topology}

    collections: dict[str, list[Any]] = {
        key: [] for key in ("points", "edges", "rings", "faces", "shells")
    }
    solid_refs = []
    for name, cube, (faces, shell) in (
        ("ex:outer", OUTER, outer),
        ("ex:void", void_cube, void),
    ):
        for point in cube["points"]:
            collections["points"].append(
                {
                    "id": point["id"],
                    "type": "Feature",
                    "place": {"type": "Point", "coordinates": point["coordinates"]},
                }
            )
        for curve in cube["curves"]:
            collections["edges"].append(
                feature(curve["id"], type="LineString", references=curve["vertices"])
            )
        for surface in cube["surfaces"]:
            ring_id = f"{surface['id']}-ring"
            members = surface["rings"][0]["members"]
            collections["rings"].append(
                feature(ring_id, type="Ring", directed_references=members)
            )
            collections["faces"].append(
                feature(
                    surface["id"],
                    type="Face",
                    directed_references=_refs([ring_id], "+"),
                )
            )
        face_refs = _refs([s["id"] for s in cube["surfaces"]], faces)
        collections["shells"].append(
            feature(name, type="Shell", directed_references=face_refs)
        )
        solid_refs.append(
            {"ref": name} if shell is None else {"ref": name, "orientation": shell}
        )

    solid = feature("ex:solid", type="Solid", directed_references=solid_refs)
    solid["properties"] = {"volume": VOLUME}
    document: dict[str, Any] = {
        key: [{"type": "FeatureCollection", "features": features}]
        for key, features in collections.items()
    }
    document["solids"] = [{"type": "FeatureCollection", "features": [solid]}]
    return document


def _turtle(document: dict[str, Any]) -> str:
    """Write the CSDM document's points and topology as Turtle."""
    lines = [
        "@prefix geojson: <https://purl.org/geojson/vocab#> .",
        "@prefix topo: <https://purl.org/geojson/topo#> .",
        "@prefix ex: <http://example.com/void/> .",
    ]
    for point in document["points"][0]["features"]:
        x, y, z = (float(v) for v in point["place"]["coordinates"])
        lines.append(
            f"{point['id']} a geojson:Feature ; geojson:geometry "
            f"[ a geojson:Point ; geojson:coordinates ( {x} {y} {z} ) ] ."
        )
    for edge in document["edges"][0]["features"]:
        vertices = " ".join(edge["topology"]["references"])
        lines.append(
            f"{edge['id']} a geojson:Feature ; geojson:topology "
            f"[ a topo:Edge ; topo:relatedFeatures ( {vertices} ) ] ."
        )
    for key in ("rings", "faces", "shells", "solids"):
        for item in document[key][0]["features"]:
            topology = item["topology"]
            predicate = "topo:shells" if key == "solids" else "topo:directedReferences"
            refs = []
            for ref in topology["directed_references"]:
                orientation = (
                    f' ; topo:orientation "{ref["orientation"]}"'
                    if "orientation" in ref
                    else ""
                )
                refs.append(f'[ topo:ref "{ref["ref"]}"{orientation} ]')
            lines.append(
                f"{item['id']} a geojson:Feature ; geojson:topology "
                f"[ a topo:{topology['type']} ; {predicate} ( {' '.join(refs)} ) ] ."
            )
    return "\n".join(lines)


def _from_rdf(document):
    """Load the Turtle form, adding the declared volume, which RDF solids lack."""
    topology = from_rdf_graph(_turtle(document), format="turtle")
    for solid in topology["solids"]:
        solid["volume"] = VOLUME
    return topology


LOADERS = {"csdm": from_csdm_json, "rdf": _from_rdf}


@pytest.fixture(params=LOADERS)
def load(request):
    return LOADERS[request.param]


def _codes(topology):
    return {issue["code"] for issue in errors_only(validate_topology(topology))}


def test_void_stored_outward_and_referenced_minus_is_valid(load):
    assert _codes(load(_csdm(outer=("+", "+"), void=("+", "-")))) == set()


def test_void_stored_inward_and_referenced_plus_is_valid(load):
    """The same orientations in the solid, written the other way round."""
    assert _codes(load(_csdm(outer=("+", "+"), void=("-", "+")))) == set()


def test_doubly_reversed_void_is_reported(load):
    """The state of topo-feature's cube-with-void.json before its correction."""
    codes = _codes(load(_csdm(outer=("+", "+"), void=("-", "-"))))
    assert codes == {VOID_REVERSED, VOLUME_MISMATCH}


def test_void_that_is_never_reversed_is_reported(load):
    codes = _codes(load(_csdm(outer=("+", "+"), void=("+", "+"))))
    assert codes == {VOID_REVERSED, VOLUME_MISMATCH}


def test_outer_shell_referenced_minus_is_reported(load):
    codes = _codes(load(_csdm(outer=("+", "-"), void=("+", "-"))))
    assert OUTER_REVERSED in codes


def test_missing_shell_orientation_is_read_as_plus(load):
    assert _codes(load(_csdm(outer=("+", None), void=("-", None)))) == set()


def test_invalid_shell_orientation_is_read_as_plus(load):
    assert _codes(load(_csdm(outer=("+", "?"), void=("-", "?")))) == set()


def test_orientations_are_in_the_solids_frame_and_agree_when_flattened(load):
    solid = load(_csdm(outer=("+", "+"), void=("+", "-")))["solids"][0]
    outer, void = solid["shells"]

    assert (outer["type"], void["type"]) == ("outer", "inner")
    assert set(outer["face_orientations"].values()) == {"+"}
    assert set(void["face_orientations"].values()) == {"-"}
    assert solid["face_orientations"] == {
        **outer["face_orientations"],
        **void["face_orientations"],
    }


def test_a_shell_shared_by_two_solids_is_reversed_only_where_referenced_minus():
    """The void's filling is a solid of its own, referencing the same shell with "+"."""
    document = _csdm(outer=("+", "+"), void=("+", "-"))
    document["solids"][0]["features"].append(
        {
            "id": "ex:filling",
            "type": "Feature",
            "topology": {
                "type": "Solid",
                "directed_references": _refs(["ex:void"], "+"),
            },
            "properties": {"volume": 1.0},
        }
    )
    hollow, filling = from_csdm_json(document)["solids"]

    assert set(hollow["shells"][1]["face_orientations"].values()) == {"-"}
    assert set(filling["shells"][0]["face_orientations"].values()) == {"+"}
