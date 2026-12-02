"""JSON-FG 1.0.0 (OGC 21-045r1) polyhedra back to Topo Feature topology (D-34).

Each ``Polyhedron`` in a feature's ``place`` becomes a solid (each member of a
``MultiPolyhedron`` one solid); its first shell is the exterior, the others voids,
whose faces point into the void as JSON-FG and ``topo-solid`` both have them.
:func:`parse_jsonfg` gives the solids as a
:class:`~topo_encodings.traverse.Traversal` and the ingestion record;
:func:`read_jsonfg` gives the Topo Feature document and the record.

The CRS of ``place`` is the root object's ``coordRefSys`` (a bare Feature's counts as
the root); without one, positions with three coordinates are in ``OGC:CRS84h``, as
JSON-FG 1.0.0 specifies (8.4), recorded as defaulted, and longitudes or latitudes out
of range are refused as a projected document that lost its CRS.
``coordRefSys`` anywhere else is refused (1.0.0 Requirement 12, ``/req/core/same-crs``),
never converted.
The axis order comes from the CRS as for the writers (D-32); coordinates go into
``place`` as they are, and ``geometry`` is left unset.
A document that does not declare the core and polyhedra conformance classes is
refused, and so are prisms; nothing is repaired.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Iterable, Mapping, Optional

from .diagnostics import EncodingError, Problem
from .ingest import (
    FaceInput,
    IngestionRecord,
    Ingested,
    Parsed,
    Position,
    ShellInput,
    SolidInput,
    assemble,
    geocentric,
)
from .jsonfg_write import CORE, POLYHEDRA
from .orientation import CRS84H, PLACE_AXES, CrsError, axes, describe_crs

Validate = Callable[[Any], Iterable[str]]
SOLID_TYPES = ("Polyhedron", "MultiPolyhedron")
GEOMETRY_TYPES = SOLID_TYPES + ("Prism", "MultiPrism")


def read_jsonfg(
    doc: Any,
    *,
    validate: Optional[Validate] = None,
    place_axes: Optional[str] = None,
    tolerance: Optional[float] = None,
    id_prefix: Optional[str] = None,
) -> Ingested:
    """The Topo Feature document and ingestion record for a JSON-FG document
    (see :func:`parse_jsonfg`)."""
    parsed = parse_jsonfg(
        doc,
        validate=validate,
        place_axes=place_axes,
        tolerance=tolerance,
        id_prefix=id_prefix,
    )
    return Ingested(document=parsed.to_document(), record=parsed.record)


def parse_jsonfg(
    doc: Any,
    *,
    validate: Optional[Validate] = None,
    place_axes: Optional[str] = None,
    tolerance: Optional[float] = None,
    id_prefix: Optional[str] = None,
) -> Parsed:
    """The solids of a JSON-FG FeatureCollection or Feature; raise
    :class:`EncodingError` with every problem found.

    ``validate`` checks the document against the JSON-FG 1.0.0 schemas and returns
    error messages (the library has no schemas: P1-11); without it the record says
    the schema was not evaluated.
    ``place_axes`` states the CRS's axis order where pyproj cannot look it up (as
    for the writers, D-32).
    ``tolerance`` (metres) merges positions closer than it; by default only equal
    positions are one point.
    ``id_prefix`` starts the ids the reader generates (default
    ``urn:topo-encodings:ingest:<first solid id>:``).
    """
    if place_axes is not None and place_axes not in PLACE_AXES:
        raise ValueError(f"place_axes must be one of {', '.join(PLACE_AXES)}")
    record = IngestionRecord(encoding="json-fg")
    if not isinstance(doc, Mapping):
        raise EncodingError([Problem("NOT_A_DOCUMENT", "the input is not an object")])
    problems: list[Problem] = []
    features = _features(doc, problems)
    if not isinstance(doc.get("conformsTo"), list) and not any(
        isinstance(f, Mapping) and "place" in f for f in features
    ):
        raise EncodingError(
            [
                Problem(
                    "NOT_JSONFG",
                    "no conformsTo and no place: this is not a JSON-FG document "
                    "(plain GeoJSON? read it with read_geojson_faces)",
                )
            ]
        )
    if validate is not None:
        errors = list(validate(doc))
        record.schema = "invalid" if errors else "valid"
        problems += [Problem("SCHEMA_INVALID", str(e)) for e in errors]
    _conformance(doc, record, problems)
    order, geographic = _crs(doc, place_axes, record, problems)
    solids = []
    for index, feature in enumerate(features):
        solids += _solids(feature, index, doc is feature, record, problems)
    if not solids and not problems:
        problems.append(Problem("NO_SOLIDS", "no feature has a polyhedron in place"))
    if record.crs_source == "defaulted":
        _range_check(solids, problems)
    if problems:
        raise EncodingError(problems)
    to_enu = axes(order) if order else None
    if geographic and to_enu is not None:

        def to_metric(p: Position) -> tuple[float, float, float]:
            return geocentric(*to_enu(p))

    else:
        to_metric = None
        if tolerance is not None and order is not None:
            record.derive(
                "tolerance-units",
                "tolerance compared in the CRS's own units (projected: metres)",
            )
    record.not_evaluate("per-point ptQualityMeasure (JSON-FG has one per solid)")
    return assemble(
        solids,
        record,
        to_point=lambda p: (p, None),
        to_metric=to_metric,
        tolerance=tolerance,
        id_prefix=id_prefix,
    )


def _features(doc: Mapping[str, Any], problems: list[Problem]) -> list[Any]:
    if doc.get("type") == "Feature":
        return [doc]
    features = doc.get("features")
    if doc.get("type") != "FeatureCollection" or not isinstance(features, list):
        problems.append(
            Problem("BAD_COLLECTION", "not a FeatureCollection with a features list")
        )
        return []
    return features


def _conformance(
    doc: Mapping[str, Any], record: IngestionRecord, problems: list[Problem]
) -> None:
    declared = doc.get("conformsTo")
    if not isinstance(declared, list):
        problems.append(
            Problem(
                "CONFORMANCE_UNDECLARED",
                "no conformsTo: JSON-FG 1.0.0 requires the conformance classes to be "
                "declared (/req/core/metadata)",
            )
        )
        return
    record.conforms_to = [str(c) for c in declared]
    missing = [c for c in (CORE, POLYHEDRA) if c not in declared]
    if missing:
        problems.append(
            Problem(
                "CONFORMANCE_UNDECLARED",
                f"conformsTo lacks {', '.join(missing)}, which a polyhedron in place "
                "requires (/req/core/metadata, /req/polyhedra/metadata)",
            )
        )
    for other in record.conforms_to:
        if other not in (CORE, POLYHEDRA):
            record.ignore(f"conformsTo {other} (a class this reader does not use)")


def _crs(
    doc: Mapping[str, Any],
    place_axes: Optional[str],
    record: IngestionRecord,
    problems: list[Problem],
) -> tuple[Optional[str], bool]:
    """The axis order and whether the CRS is geographic; record both."""
    value = doc.get("coordRefSys")
    if value is None:
        record.crs, record.crs_source = CRS84H, "defaulted"
        record.axis_order, record.axis_order_source = "east-north-up", "default"
        return "east-north-up", True
    uris = _crs_uris(value)
    if uris is None:
        problems.append(
            Problem("BAD_CRS", f"coordRefSys {value!r} is not a URI, a list or a href")
        )
        return None, False
    record.crs, record.crs_source = (uris[0] if len(uris) == 1 else uris), "declared"
    try:
        order, geographic = describe_crs(uris)
    except ImportError:
        if place_axes is None:
            problems.append(
                Problem(
                    "CRS_UNKNOWN",
                    "the axis order of the CRS is needed: install pyproj "
                    '(pip install "topo-encodings[crs]") or give place_axes',
                )
            )
            return None, False
        record.not_evaluate("the CRS (pyproj is not installed)")
        record.axis_order, record.axis_order_source = place_axes, "place_axes"
        return place_axes, False
    except CrsError as exc:
        if exc.code == "CRS_UNKNOWN" and place_axes is not None:
            record.not_evaluate("the CRS (pyproj cannot look it up)")
            record.axis_order, record.axis_order_source = place_axes, "place_axes"
            return place_axes, False
        problems.append(Problem(exc.code, str(exc)))
        return None, False
    if place_axes is not None and place_axes != order:
        problems.append(
            Problem(
                "AXIS_ORDER_CONFLICT",
                f"place_axes {place_axes!r} differs from the CRS's axis order "
                f"{order!r}",
            )
        )
    record.axis_order, record.axis_order_source = order, "crs"
    return order, geographic


def _crs_uris(value: Any) -> Optional[list[str]]:
    items = value if isinstance(value, list) else [value]
    uris = []
    for item in items:
        if isinstance(item, Mapping) and isinstance(item.get("href"), str):
            uris.append(item["href"])
        elif isinstance(item, str) and item:
            uris.append(item)
        else:
            return None
    return uris or None


def _solids(
    feature: Any,
    index: int,
    is_root: bool,
    record: IngestionRecord,
    problems: list[Problem],
) -> list[SolidInput]:
    where = f"feature {index + 1}"
    if not isinstance(feature, Mapping):
        problems.append(Problem("BAD_COLLECTION", f"{where} is not an object"))
        return []
    fid = feature.get("id")
    fid = (
        str(fid) if isinstance(fid, (str, int)) and not isinstance(fid, bool) else None
    )
    if not is_root:
        if "coordRefSys" in feature:
            problems.append(_nested_crs(f"{where}'s coordRefSys", fid))
        if "conformsTo" in feature:
            problems.append(_not_allowed(f"{where}'s conformsTo", fid))
    geometry = feature.get("geometry")
    if isinstance(geometry, Mapping) and geometry.get("type") in GEOMETRY_TYPES:
        problems.append(
            Problem(
                "POLYHEDRON_IN_GEOMETRY",
                f"{geometry.get('type')} in geometry, which allows only GeoJSON "
                "types (/req/core/schema-valid)",
                fid,
            )
        )
    elif geometry is not None:
        record.ignore("geometry (the GeoJSON fallback; place is read)")
    if feature.get("time") is not None:
        record.ignore("time")
    place = feature.get("place")
    if place is None:
        record.ignore(f"{where}: no place")
        return []
    if not isinstance(place, Mapping):
        problems.append(
            Problem("BAD_GEOMETRY", f"{where}: place is not an object", fid)
        )
        return []
    if "coordRefSys" in place:
        problems.append(_nested_crs(f"{where}'s place coordRefSys", fid))
    for member in ("conformsTo", "measures"):
        if member in place:
            problems.append(_not_allowed(f"{where}'s place {member}", fid))
    kind = place.get("type")
    if kind not in SOLID_TYPES:
        problems.append(
            Problem(
                "UNSUPPORTED_GEOMETRY",
                f"{where}: place is {kind!r}; only Polyhedron and MultiPolyhedron are "
                "read (prisms are not supported)",
                fid,
            )
        )
        return []
    properties = feature.get("properties")
    properties = properties if isinstance(properties, Mapping) else {}
    coordinates = place.get("coordinates")
    if kind == "Polyhedron":
        polyhedra = [coordinates]
        described = [dict(properties, id=fid)]
    else:
        polyhedra = coordinates if isinstance(coordinates, list) else [None]
        listed = properties.get("solids")
        described = (
            [s if isinstance(s, Mapping) else {} for s in listed]
            if isinstance(listed, list) and len(listed) == len(polyhedra)
            else [{} for _ in polyhedra]
        )
    solids = []
    for n, (polyhedron, about) in enumerate(zip(polyhedra, described)):
        here = where if kind == "Polyhedron" else f"{where}, polyhedron {n + 1}"
        shells = _shells(polyhedron, here, fid, problems)
        if shells is None:
            continue
        sid = about.get("id")
        sid = (
            str(sid)
            if isinstance(sid, (str, int)) and not isinstance(sid, bool)
            else None
        )
        _shell_ids(shells, about.get("shells"), record)
        kept = {k: v for k, v in about.items() if k == "name" and v is not None}
        if about.get("ptQualityMeasure") is not None:
            record.derive(
                "ptQualityMeasure",
                "ptQualityMeasure is a summary per solid; it is not spread to points",
            )
        relationships = about.get("relationships")
        solids.append(
            SolidInput(
                shells=shells,
                id=sid,
                properties=kept,
                relationships=(
                    list(relationships) if isinstance(relationships, list) else None
                ),
            )
        )
    return solids


def _shells(
    polyhedron: Any, where: str, fid: Optional[str], problems: list[Problem]
) -> Optional[list[ShellInput]]:
    if not isinstance(polyhedron, list) or not polyhedron:
        problems.append(Problem("BAD_GEOMETRY", f"{where}: no shells", fid))
        return None
    shells = []
    for s, shell in enumerate(polyhedron):
        if not isinstance(shell, list) or not shell:
            problems.append(
                Problem("BAD_GEOMETRY", f"{where}, shell {s + 1}: no faces", fid)
            )
            return None
        faces = []
        for f, polygon in enumerate(shell):
            here = f"{where}, shell {s + 1}, face {f + 1}"
            loops = _loops(polygon, here, fid, problems)
            if loops is not None:
                faces.append(FaceInput(loops=loops, where=here))
        shells.append(ShellInput(role="exterior" if s == 0 else "void", faces=faces))
    return shells


def _loops(
    polygon: Any, where: str, fid: Optional[str], problems: list[Problem]
) -> Optional[list[list[Position]]]:
    if not isinstance(polygon, list) or not polygon:
        problems.append(Problem("BAD_GEOMETRY", f"{where}: no rings", fid))
        return None
    loops = []
    for ring in polygon:
        if not isinstance(ring, list):
            problems.append(
                Problem("BAD_GEOMETRY", f"{where}: a ring is not a list", fid)
            )
            return None
        positions = []
        for position in ring:
            if (
                isinstance(position, list)
                and len(position) == 2
                and all(_number(v) for v in position)
            ):
                problems.append(
                    Problem(
                        "POINT_NOT_3D", f"{where}: a position has 2 coordinates", fid
                    )
                )
                return None
            if not (
                isinstance(position, list)
                and len(position) == 3
                and all(_number(v) for v in position)
            ):
                problems.append(
                    Problem(
                        "BAD_GEOMETRY", f"{where}: {position!r} is not a position", fid
                    )
                )
                return None
            positions.append(tuple(float(v) for v in position))
        if len(positions) < 2 or positions[0] != positions[-1]:
            problems.append(
                Problem(
                    "RING_NOT_CLOSED",
                    f"{where}: ring does not end where it starts",
                    fid,
                )
            )
            return None
        if len(positions) < 4:
            problems.append(
                Problem(
                    "RING_TOO_SHORT", f"{where}: ring has fewer than three points", fid
                )
            )
            return None
        loops.append(positions[:-1])
    return loops


def _range_check(solids: list[SolidInput], problems: list[Problem]) -> None:
    for solid in solids:
        for shell in solid.shells:
            for face in shell.faces:
                for loop in face.loops:
                    for lon, lat, _ in loop:
                        if abs(lon) > 180 or abs(lat) > 90:
                            problems.append(
                                Problem(
                                    "COORDINATES_OUT_OF_RANGE",
                                    "no coordRefSys, so the positions are taken as "
                                    f"OGC:CRS84h, but ({lon}, {lat}) is not a "
                                    "longitude "
                                    "and latitude: a projected document that lost its "
                                    "coordRefSys?",
                                )
                            )
                            return


def _number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _nested_crs(what: str, fid: Optional[str]) -> Problem:
    return Problem(
        "NESTED_CRS",
        f"{what}: JSON-FG 1.0.0 allows coordRefSys only in the root object "
        "(/req/core/same-crs); not converted",
        fid,
    )


def _not_allowed(what: str, fid: Optional[str]) -> Problem:
    return Problem("MEMBER_NOT_ALLOWED", f"{what} is not allowed by JSON-FG 1.0.0", fid)


def _shell_ids(shells: list[ShellInput], listed: Any, record: IngestionRecord) -> None:
    """Keep the writer's shell ids when ``properties.shells`` matches the polyhedron."""
    if listed is None:
        return
    ok = (
        isinstance(listed, list)
        and len(listed) == len(shells)
        and all(
            isinstance(item, Mapping)
            and isinstance(item.get("id"), str)
            and item["id"]
            and item.get("role", shell.role) == shell.role
            and item.get("faces", len(shell.faces)) == len(shell.faces)
            for item, shell in zip(listed, shells)
        )
    )
    if not ok:
        record.ignore("properties.shells (does not match the polyhedron's shells)")
        return
    for item, shell in zip(listed, shells):
        shell.id = item["id"]
