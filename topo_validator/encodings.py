#!/usr/bin/env python3

"""Read JSON-FG polyhedra and per-face GeoJSON for validation.

Both are read by ``topo_encodings``, a separate distribution in this repository
that is installed only when needed. Its readers build points, edges, rings, faces,
shells and solids from the encoding's coordinates; ``from_csdm_json`` then loads
them like any Topo Feature document.

The rules measure in metres, with x east, y north and z up, so the positions are
put in that frame first: a projected CRS's axes are reordered when it is not
east-north, and geographic positions (all GeoJSON, and JSON-FG in a geographic
CRS) become metres east, north and up of the document's first point.
"""

from __future__ import annotations

from typing import Any, Mapping, NamedTuple

from .loader import CSDM_COLLECTION_KEYS, from_csdm_json
from .model import Issue, TopologyData, err, warn
from .report import GEOMETRY_TIER_NOT_TESTED_CODE, READING_STAGE, RULE_CHECKS

TOPO_FEATURE = "topo-feature"
JSON_FG = "json-fg"
GEOJSON_FACES = "geojson-faces"
ENCODINGS = (TOPO_FEATURE, JSON_FG, GEOJSON_FACES)

INSTALL_COMMAND = (
    'pip install "topo-encodings[crs] @ '
    "git+https://github.com/ogcincubator/topo-functions.git"
    '#subdirectory=topo-encodings"'
)

_POLYHEDRON_TYPES = {"Polyhedron", "MultiPolyhedron", "Prism", "MultiPrism"}

# Rules that no document read from an encoding can break, because the reader makes
# the objects they check. TR-16 is not one of them: a GeoJSON face whose id is new
# is a new face, even on the edges of another.
_MADE_BY_READER = {
    "rule_ids": ["TR-02", "TR-03", "TR-04", "TR-11", "TR-13", "TR-17"],
    "reason": (
        "the reader makes the points, the edges (straight, one for each pair of "
        "points) and the closed rings from the faces' coordinates"
    ),
}
_SHELLS_MADE_BY_READER = {
    "rule_ids": ["TR-18"],
    "reason": "the reader puts every face in a shell of a solid",
}
_NOT_IN_ENCODING = {
    "rule_ids": ["TR-09", "TR-20", "TR-21", "TR-28", "TR-29"],
    "reason": (
        "parcels, and the properties that relate a solid to its parent, burdened "
        "parcel or host, are not read from the encoding"
    ),
}


class EncodingsNotInstalled(ImportError):
    """``topo_encodings`` is needed to read the document and is not installed."""


class NoTopologyError(ValueError):
    """The document has no topology to validate."""


class EncodedTopology(NamedTuple):
    """Topology read from an encoding, and what the report says about the reading."""

    topology: TopologyData
    reading: dict[str, Any]


def detect_encoding(data: Mapping[str, Any]) -> str | None:
    """Return which of ``ENCODINGS`` a document is in, or None for none of them.

    Topology collections make it a Topo Feature document, whatever else it has.
    Otherwise it is JSON-FG when it declares a JSON-FG conformance class or has a
    polyhedron or prism, and per-face GeoJSON when it has a polygon. Features with
    a ``topology`` member are Topo Feature's, so their polygons do not count.
    """
    if any(data.get(key) for key in (*CSDM_COLLECTION_KEYS, "parcels")):
        return TOPO_FEATURE

    declared = data.get("conformsTo")
    if isinstance(declared, list) and any("/json-fg" in str(c) for c in declared):
        return JSON_FG

    features = data.get("features")
    if not isinstance(features, list):
        features = [data]
    features = [f for f in features if isinstance(f, Mapping) and "topology" not in f]
    geometry_types = {_type(f.get("geometry")) for f in features}
    if (geometry_types | {_type(f.get("place")) for f in features}) & _POLYHEDRON_TYPES:
        return JSON_FG
    if "Polygon" in geometry_types:
        return GEOJSON_FACES
    return None


def _type(geometry: Any) -> str | None:
    """Return a geometry's type, or None when it has none."""
    kind = geometry.get("type") if isinstance(geometry, Mapping) else None
    return kind if isinstance(kind, str) else None


def has_topology(topology: TopologyData) -> bool:
    """Return whether a topology has any points, curves, surfaces or solids."""
    return any(topology.get(key) for key in ("points", "curves", "surfaces", "solids"))


def from_encoding(
    data: Mapping[str, Any],
    encoding: str | None = None,
    *,
    place_axes: str | None = None,
) -> EncodedTopology:
    """Read a JSON-FG or per-face GeoJSON document to internal topology data.

    Args:
        data: Parsed JSON-FG or GeoJSON document.
        encoding: ``"json-fg"`` or ``"geojson-faces"``; detected when omitted.
        place_axes: The axis order of a JSON-FG document's CRS, such as
            ``"north-east-up"``, where pyproj cannot look the CRS up. The CRS is
            then taken to be projected, in metres.

    Returns:
        The topology, for `validate_topology`, and the reading, for the reports'
        ``reading`` argument.

    Raises:
        EncodingsNotInstalled: If ``topo_encodings`` is not installed.
        NoTopologyError: If the document has no polyhedra or faces, or is in
            neither encoding.
        topo_encodings.EncodingError: If the reader refuses the document; see
            `refusal_issues`.
    """
    encoding = encoding or detect_encoding(data)
    if encoding not in (JSON_FG, GEOJSON_FACES):
        raise NoTopologyError("the document is neither JSON-FG nor per-face GeoJSON")
    if place_axes is not None and encoding != JSON_FG:
        raise ValueError("place_axes applies only to JSON-FG")

    try:
        from topo_encodings import EncodingError, parse_geojson_faces, parse_jsonfg
    except ImportError as exc:
        raise EncodingsNotInstalled(
            f"reading {encoding} needs the topo-encodings package: {INSTALL_COMMAND}"
        ) from exc

    try:
        if encoding == JSON_FG:
            parsed = parse_jsonfg(data, place_axes=place_axes)
            volumes = _jsonfg_volumes(data)
        else:
            parsed = parse_geojson_faces(data)
            # The features are faces, so there is nowhere for a solid's volume.
            volumes = [None] * len(parsed.traversal.solids)
    except EncodingError as exc:
        if exc.codes == {"NO_SOLIDS"}:
            raise NoTopologyError("no feature has a polyhedron in place") from exc
        raise

    document = parsed.to_document()
    if "points" not in document:
        raise NoTopologyError("no feature has a polygon")
    points = document["points"][0]["features"]
    frame = _to_metres(points, parsed.record)

    topology = from_csdm_json(document)
    for solid, volume in zip(topology["solids"], volumes, strict=True):
        if volume is None:
            del solid["volume"]
            solid["volume_declared"] = False
        else:
            solid["volume"] = volume

    cannot_fail = [_MADE_BY_READER]
    if topology["solids"]:
        cannot_fail += [_SHELLS_MADE_BY_READER, _NOT_IN_ENCODING]
    else:
        topology["rules_not_applicable"] = {
            "TR-05": (
                "the features lack the per-face profile, and the direction of a "
                "GeoJSON polygon's rings does not give the face's direction in 3D"
            )
        }

    reading = {
        "encoding": encoding,
        "refused": False,
        "coordinates": frame,
        "rulesThatCannotFail": cannot_fail,
        "record": parsed.record.to_dict(),
    }
    return EncodedTopology(topology, reading)


def _to_metres(points: list[dict[str, Any]], record: Any) -> str:
    """Put the points' positions in metres east, north and up; describe the frame."""
    from topo_encodings.ingest import local_enu
    from topo_encodings.orientation import axes, crs_uris, describe_crs

    if record.encoding == GEOJSON_FACES:
        positions = [point["geometry"]["coordinates"] for point in points]
        geographic = True
    else:
        to_enu = axes(record.axis_order)
        positions = [to_enu(point["place"]["coordinates"]) for point in points]
        # When the axis order was stated, it is because the CRS cannot be looked up.
        geographic = (
            record.axis_order_source != "place_axes"
            and describe_crs(crs_uris(record.crs))[1]
        )

    if geographic:
        origin = positions[0]
        positions = [local_enu(*position, origin=origin) for position in positions]
        frame = (
            "metres east, north and up of the first point "
            f"(longitude {origin[0]}, latitude {origin[1]}, height {origin[2]})"
        )
    else:
        frame = "the CRS's own, as east, north, up"

    for point, position in zip(points, positions, strict=True):
        point["place"] = {"type": "Point", "coordinates": position}
    return frame


def _jsonfg_volumes(data: Mapping[str, Any]) -> list[float | None]:
    """Return each polyhedron's declared volume, in the order the reader has them.

    The reader keeps a solid's id and name only, so the volume comes from the
    source: a ``Polyhedron``'s is in its feature's properties, and a
    ``MultiPolyhedron``'s are in ``properties.solids``, one entry for each member.
    """
    features = [data] if data["type"] == "Feature" else data["features"]
    volumes: list[float | None] = []
    for feature in features:
        place = feature.get("place")
        if place is None:
            continue
        properties = feature.get("properties")
        properties = properties if isinstance(properties, Mapping) else {}
        if place["type"] == "Polyhedron":
            volumes.append(_volume(properties))
            continue
        members = len(place["coordinates"])
        listed = properties.get("solids")
        if not isinstance(listed, list) or len(listed) != members:
            listed = [None] * members
        volumes += [_volume(entry) for entry in listed]
    return volumes


def _volume(properties: Any) -> float | None:
    """Return the declared volume; None without one, 0 (as in Topo Feature) for one
    that is not a number."""
    value = properties.get("volume") if isinstance(properties, Mapping) else None
    if value is None:
        return None
    return float(value) if isinstance(value, int | float) else 0.0


def refusal_issues(error: Any) -> list[Issue]:
    """Return the issues for a document that the reader refused.

    Args:
        error: The ``topo_encodings.EncodingError`` raised by `from_encoding`.

    Returns:
        One error for each of the reader's problems, under the reader's own code,
        and a notice that no rule was tested.
    """
    issues = [
        err(
            problem.code,
            problem.message,
            object_id=problem.id,
            extra={"stage": READING_STAGE},
        )
        for problem in error.problems
    ]
    reason = "the document could not be read, so there is no topology to check"
    issues.append(
        warn(
            GEOMETRY_TIER_NOT_TESTED_CODE,
            f"No rule was tested -- {reason}.",
            extra={
                "rule_ids": [check["id"] for check in RULE_CHECKS],
                "reason": reason,
            },
        )
    )
    return issues


def refused_reading(encoding: str) -> dict[str, Any]:
    """Return the reports' ``reading`` for a document that the reader refused."""
    return {"encoding": encoding, "refused": True}
