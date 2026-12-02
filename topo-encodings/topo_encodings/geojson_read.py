"""Per-face GeoJSON (RFC 7946), as :func:`to_geojson_faces` writes it, back to Topo
Feature topology (D-34).

GeoJSON has no solids (brief §5.3): shells and solids are rebuilt only from the
per-face profile's properties on every feature (``solid``, ``shell``, ``shellRole``,
``orientationInSolid``, ``outwardNormal``), recognised by their presence until the
profile has a URI, and the record says so.
Without them the result is faces only.
Each face's orientation in its solid is restored from ``outwardNormal`` (RFC 7946
rewinding may have reversed the rings) and checked against ``reversedForRfc7946`` when
the feature has it; a face's ``id`` declares that two solids share it.
Positions are WGS 84 longitude, latitude and ellipsoidal height (RFC 7946 §4); they go
into each point's ``geometry``, and into ``place`` only through a ``transformer`` the
caller supplies (the library has no geoid grids).
"""

from __future__ import annotations

import math
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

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
    local_enu,
)
from .orientation import CRS84H, PLACE_AXES, Crs, CrsError, crs_uris, describe_crs

Validate = Callable[[Any], Iterable[str]]
Transformer = Callable[[float, float, float], Sequence[float]]
PROFILE = ("solid", "shell", "shellRole", "orientationInSolid", "outwardNormal")
# Below this |cos| between the rings' normal and outwardNormal the face's direction
# cannot be told from its coordinates (about 87 degrees apart).
AGREEMENT = 0.05


def read_geojson_faces(
    doc: Any,
    *,
    validate: Optional[Validate] = None,
    transformer: Optional[Transformer] = None,
    crs: Optional[Crs] = None,
    place_axes: Optional[str] = None,
    tolerance: Optional[float] = None,
    id_prefix: Optional[str] = None,
) -> Ingested:
    """The Topo Feature document and ingestion record for per-face GeoJSON (see
    :func:`parse_geojson_faces`)."""
    parsed = parse_geojson_faces(
        doc,
        validate=validate,
        transformer=transformer,
        crs=crs,
        place_axes=place_axes,
        tolerance=tolerance,
        id_prefix=id_prefix,
    )
    return Ingested(document=parsed.to_document(), record=parsed.record)


def parse_geojson_faces(
    doc: Any,
    *,
    validate: Optional[Validate] = None,
    transformer: Optional[Transformer] = None,
    crs: Optional[Crs] = None,
    place_axes: Optional[str] = None,
    tolerance: Optional[float] = None,
    id_prefix: Optional[str] = None,
) -> Parsed:
    """The faces (and, with the profile, the solids) of a GeoJSON FeatureCollection;
    raise :class:`EncodingError` with every problem found.

    ``transformer`` maps longitude, latitude and ellipsoidal height to ``place`` in
    ``crs`` (whose axis order, or ``place_axes``, is recorded); ``validate``,
    ``tolerance`` (metres, geocentric) and ``id_prefix`` are as for
    :func:`~topo_encodings.jsonfg_read.parse_jsonfg`.
    """
    if place_axes is not None and place_axes not in PLACE_AXES:
        raise ValueError(f"place_axes must be one of {', '.join(PLACE_AXES)}")
    record = IngestionRecord(encoding="geojson-faces")
    if not isinstance(doc, Mapping):
        raise EncodingError([Problem("NOT_A_DOCUMENT", "the input is not an object")])
    problems: list[Problem] = []
    if validate is not None:
        errors = list(validate(doc))
        record.schema = "invalid" if errors else "valid"
        problems += [Problem("SCHEMA_INVALID", str(e)) for e in errors]
    if "crs" in doc:
        problems.append(
            Problem("CRS_MEMBER", "a crs member, removed by RFC 7946 §4; not read")
        )
    features = doc.get("features")
    if doc.get("type") != "FeatureCollection" or not isinstance(features, list):
        problems.append(
            Problem("BAD_COLLECTION", "not a FeatureCollection with a features list")
        )
        features = []
    record.derive("positions-crs", f"positions in {CRS84H} (RFC 7946 §4)")
    _place_crs(crs, place_axes, transformer, record, problems)
    faces = []
    for index, feature in enumerate(features):
        face = _face(feature, index, problems)
        if face is not None:
            faces.append(face)
    if problems:
        raise EncodingError(problems)
    profile = bool(faces) and all(
        all(key in properties for key in PROFILE) for _, properties, _ in faces
    )
    solids: list[SolidInput] = []
    loose: list[FaceInput] = []
    if profile:
        record.derive(
            "per-face-profile",
            "shells and solids rebuilt from the per-face profile's properties "
            "(recognised by their presence; the profile has no URI yet)",
        )
        solids = _solids(faces, record, problems)
    else:
        record.derive(
            "faces-only",
            "the features lack the per-face profile's properties: faces only, no "
            "shells or solids, rings as given (RFC 7946 winding, not 3D orientation)",
        )
        loose = [face for face, _, _ in faces]
    if problems:
        raise EncodingError(problems)

    def to_point(position: Position):
        if transformer is None:
            return None, position
        place = transformer(*position)
        return tuple(float(v) for v in place), position

    if transformer is not None:
        _check_transformer(faces, transformer, problems)
        if problems:
            raise EncodingError(problems)
    else:
        record.not_evaluate(
            "place (no transformer from longitude, latitude and height)"
        )
    record.not_evaluate("per-point ptQualityMeasure (GeoJSON has one per face)")
    return assemble(
        solids,
        record,
        loose_faces=loose,
        to_point=to_point,
        to_metric=lambda p: geocentric(*p),
        tolerance=tolerance,
        id_prefix=id_prefix,
    )


def _place_crs(crs, place_axes, transformer, record, problems) -> None:
    if crs is None and place_axes is None:
        return
    if transformer is None:
        raise ValueError("crs and place_axes describe place, which needs a transformer")
    if crs is not None:
        record.crs, record.crs_source = crs, "given"
        try:
            order, _ = describe_crs(crs_uris(crs))
        except ImportError:
            order = None
        except CrsError as exc:
            if exc.code != "CRS_UNKNOWN" or place_axes is None:
                problems.append(Problem(exc.code, str(exc)))
                return
            order = None
        if order is not None:
            if place_axes is not None and place_axes != order:
                problems.append(
                    Problem(
                        "AXIS_ORDER_CONFLICT",
                        f"place_axes {place_axes!r} differs from the CRS's {order!r}",
                    )
                )
            record.axis_order, record.axis_order_source = order, "crs"
            return
    if place_axes is not None:
        record.axis_order, record.axis_order_source = place_axes, "place_axes"


def _face(feature: Any, index: int, problems: list[Problem]):
    """(FaceInput with rings as given, properties, geometry type) or None."""
    where = f"feature {index + 1}"
    if not isinstance(feature, Mapping):
        problems.append(Problem("BAD_COLLECTION", f"{where} is not an object"))
        return None
    fid = feature.get("id")
    fid = (
        str(fid) if isinstance(fid, (str, int)) and not isinstance(fid, bool) else None
    )
    geometry = feature.get("geometry")
    if not isinstance(geometry, Mapping) or geometry.get("type") != "Polygon":
        kind = geometry.get("type") if isinstance(geometry, Mapping) else geometry
        problems.append(
            Problem(
                "UNSUPPORTED_GEOMETRY",
                f"{where}: geometry is {kind!r}; per-face GeoJSON has Polygons",
                fid,
            )
        )
        return None
    loops = []
    for ring in geometry.get("coordinates") or [None]:
        positions = []
        for position in ring if isinstance(ring, list) else [None]:
            ok = isinstance(position, list) and all(_number(v) for v in position)
            if ok and len(position) == 2:
                problems.append(
                    Problem(
                        "POINT_NOT_3D",
                        f"{where}: a position has no height; a solid's faces would "
                        "collapse onto their footprints",
                        fid,
                    )
                )
                return None
            if not ok or len(position) != 3:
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
    properties = feature.get("properties")
    properties = properties if isinstance(properties, Mapping) else {}
    return FaceInput(loops=loops, id=fid, where=where), properties, "Polygon"


def _solids(
    faces, record: IngestionRecord, problems: list[Problem]
) -> list[SolidInput]:
    by_solid: dict[str, dict[str, Any]] = {}
    for face, properties, _ in faces:
        oriented = _oriented(face, properties, record, problems)
        if oriented is None:
            continue
        solid = by_solid.setdefault(str(properties["solid"]), {"shells": {}})
        shell = solid["shells"].setdefault(
            str(properties["shell"]),
            {"role": properties["shellRole"], "faces": []},
        )
        if shell["role"] != properties["shellRole"]:
            problems.append(
                Problem(
                    "BAD_SHELL_ROLES",
                    f"{face.where}: shell {properties['shell']} has faces with "
                    "different roles",
                    face.id,
                )
            )
        shell["faces"].append(oriented)
    solids = []
    for sid, solid in by_solid.items():
        shells = solid["shells"]
        exterior = [k for k, s in shells.items() if s["role"] == "exterior"]
        voids = [k for k, s in shells.items() if s["role"] == "void"]
        if len(exterior) != 1 or len(exterior) + len(voids) != len(shells):
            problems.append(
                Problem(
                    "BAD_SHELL_ROLES",
                    f"solid {sid} needs one exterior shell and voids only, not "
                    f"{sorted(s['role'] for s in shells.values())}",
                    sid,
                )
            )
            continue
        solids.append(
            SolidInput(
                id=sid,
                shells=[
                    ShellInput(role=shells[k]["role"], faces=shells[k]["faces"], id=k)
                    for k in exterior + voids
                ],
            )
        )
    if any(p.get("ptQualityMeasure") is not None for _, p, _ in faces):
        record.derive(
            "ptQualityMeasure",
            "ptQualityMeasure is a summary per face; it is not spread to points",
        )
    return solids


def _oriented(
    face: FaceInput,
    properties: Mapping[str, Any],
    record: IngestionRecord,
    problems: list[Problem],
) -> Optional[FaceInput]:
    """The face with its rings in its orientation in the solid."""
    normal = properties.get("outwardNormal")
    if not (
        isinstance(normal, list)
        and len(normal) == 3
        and all(_number(v) for v in normal)
    ):
        problems.append(
            Problem(
                "BAD_PROFILE", f"{face.where}: outwardNormal is not 3 numbers", face.id
            )
        )
        return None
    computed = _normal(face.loops)
    if computed is None:
        problems.append(
            Problem("DEGENERATE_FACE", f"{face.where}: face has no area", face.id)
        )
        return None
    agreement = sum(a * b for a, b in zip(computed, normal))
    flag = properties.get("reversedForRfc7946")
    if isinstance(flag, bool):
        expected = -1 if flag else 1
        if abs(agreement) >= AGREEMENT and (agreement > 0) != (expected > 0):
            problems.append(
                Problem(
                    "ORIENTATION_CONFLICT",
                    f"{face.where}: reversedForRfc7946 and outwardNormal disagree",
                    face.id,
                )
            )
            return None
        reverse = flag
        record.derive(
            "orientation",
            "faces' 3D orientation restored from reversedForRfc7946, checked "
            "against outwardNormal",
        )
    else:
        if abs(agreement) < AGREEMENT:
            problems.append(
                Problem(
                    "ORIENTATION_UNKNOWN",
                    f"{face.where}: the rings' normal is nearly perpendicular to "
                    "outwardNormal, so the face's direction cannot be told",
                    face.id,
                )
            )
            return None
        reverse = agreement < 0
        record.derive(
            "orientation", "faces' 3D orientation restored from outwardNormal"
        )
    # Undo the writer's reversal of each closed ring, which keeps its first position.
    loops = [[lp[0]] + lp[:0:-1] for lp in face.loops] if reverse else face.loops
    return FaceInput(loops=loops, id=face.id, where=face.where)


def _normal(loops: Sequence[Sequence[Position]]) -> Optional[list[float]]:
    """The unit normal of a face's loops in east, north, up at its first position."""
    origin = loops[0][0]
    total = [0.0, 0.0, 0.0]
    for loop in loops:
        points = [local_enu(*p, origin=origin) for p in loop]
        for a, b in zip(points, points[1:] + points[:1]):
            total[0] += a[1] * b[2] - a[2] * b[1]
            total[1] += a[2] * b[0] - a[0] * b[2]
            total[2] += a[0] * b[1] - a[1] * b[0]
    length = math.sqrt(sum(v * v for v in total))
    if length == 0.0:
        return None
    return [v / length for v in total]


def _check_transformer(faces, transformer: Transformer, problems: list[Problem]):
    for face, _, _ in faces:
        for loop in face.loops:
            for position in loop:
                try:
                    values = [float(v) for v in transformer(*position)]
                except Exception as exc:  # the caller's transformer: report it
                    problems.append(
                        Problem(
                            "TRANSFORM_FAILED", f"transformer raised {exc!r}", face.id
                        )
                    )
                    return
                if len(values) != 3 or not all(math.isfinite(v) for v in values):
                    problems.append(
                        Problem(
                            "TRANSFORM_FAILED",
                            f"transformer gave {values!r}, not three finite numbers",
                            face.id,
                        )
                    )
                    return


def _number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )
