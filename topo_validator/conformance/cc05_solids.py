#!/usr/bin/env python3

"""Conformance checks for CC-05 solid topology.

This module validates solid-level topology rules for a `TopologyData` instance,
including positive volume, minimum thickness, self-intersection, shell
orientation, declared volume, and void containment.
"""

from __future__ import annotations

import math

from ..geometry import (
    point_coordinates,
    polygon_area_vector,
    segments_intersect_3d,
    shell_polygons,
    signed_volume_of_polygons,
    solid_bbox,
    solid_shells,
)

from ..model import (
    Issue,
    Shell,
    ShellType,
    Solid,
    TOLERANCE_GEOMETRY,
    Tolerances,
    TopologyData,
    build_indexes,
    err,
    not_applicable,
)

from ..solid_geometry import (
    boundary_escapes_solid,
    face_edges,
    solid_face_geometries,
)

from .cc04_shells import shell_edges_match

CONFORMANCE_CLASS_ID = "CC-05"
CONFORMANCE_CLASS_NAME = "Solid topology"
RULE_IDS = ["TR-07", "TR-19", "TR-24", "TR-25", "TR-26", "TR-30"]

ZERO_OR_NEGATIVE_VOLUME_CODE = "ZERO_OR_NEGATIVE_VOLUME"
SOLID_BELOW_MINIMUM_THICKNESS = "SOLID_BELOW_MINIMUM_THICKNESS"
OUTER_SHELL_TYPE: ShellType = "outer"
OUTER_SHELL_REVERSED_CODE = "SHELL_ORIENTATION_REVERSED"
INNER_SHELL_REVERSED_CODE = "INNER_SHELL_ORIENTATION_REVERSED"
DECLARED_VOLUME_MISMATCH_CODE = "DECLARED_VOLUME_MISMATCH"
VOID_NOT_CONTAINED_CODE = "VOID_NOT_CONTAINED"
DECLARED_VOLUME_RELATIVE_TOLERANCE = 0.002
DECLARED_VOLUME_ABSOLUTE_TOLERANCE = 0.02

# TR-26 treats a solid as enclosing nothing when its volume is at most this
# thickness, in metres, over its surface area.  A solid that encloses nothing
# rarely integrates to exactly zero: the round-off grows with its area (under
# 1e-10 m of thickness at projected coordinates).  A bound on the volume itself
# would have to be too large for a small solid or too small for a large one; a
# 5 mm cube, the smallest that TR-12 allows, is 8e-4 m on this measure.
EMPTY_SOLID_THICKNESS = 1e-6

SolidSegment = tuple[int, list[float], list[float]]
SolidIntersection = tuple[SolidSegment, SolidSegment]




def _declares_volume(solid: Solid) -> bool:
    """Return whether TR-07 and TR-26 apply to a solid (see ``Solid``)."""
    return solid.get("volume_declared", True)


def _undeclared_volume_issues(data: TopologyData) -> list[Issue]:
    """Return the notice that TR-07 and TR-26 skipped solids, if they did."""
    solids = data.get("solids", [])
    skipped = [solid["id"] for solid in solids if not _declares_volume(solid)]
    if not skipped:
        return []
    return [
        not_applicable(
            ["TR-07", "TR-26"],
            "the encoding they were read from declares no volume for them",
            solid_ids=skipped,
            whole_dataset=len(skipped) == len(solids),
        )
    ]


# ---------------------------------------------------------------------------
# TR-07  Positive volume
# ---------------------------------------------------------------------------


def _non_positive_volume_issue(solid_id: str, volume: float) -> Issue:
    """Create a TR-07 issue for a solid with non-positive declared volume."""
    return err(
        ZERO_OR_NEGATIVE_VOLUME_CODE,
        f"Solid {solid_id} has non-positive volume {volume}",
        object_id=solid_id,
        extra={"volume": volume},
    )


def validate_positive_volume(
    data: TopologyData,
    min_positive_volume: float = Tolerances.volume,
) -> list[Issue]:
    """TR-07: every solid must declare a strictly positive volume."""
    issues: list[Issue] = []
    solids = data.get("solids", [])

    for solid in solids:
        if not _declares_volume(solid):
            continue

        solid_id = solid["id"]
        volume = solid.get("volume", 0.0)

        if volume <= min_positive_volume:
            issues.append(_non_positive_volume_issue(solid_id, volume))

    return issues


# ---------------------------------------------------------------------------
# TR-19  Minimum solid thickness
# ---------------------------------------------------------------------------


def validate_minimum_solid_thickness(
    data: TopologyData,
    min_thickness: float = Tolerances.thickness,
) -> list[Issue]:
    """
    TR-19: the bounding box of each solid must have a minimum extent of
    *min_thickness* in every axis direction.

    Solids that are effectively flat in one or more directions (slivers) are
    numerically unstable and must be flagged.
    """
    issues: list[Issue] = []
    indexes = build_indexes(data)
    surfaces = indexes["surfaces"]
    curves = indexes["curves"]
    points = indexes["points"]

    for solid in data.get("solids", []):
        solid_id = solid["id"]
        bbox = solid_bbox(solid, surfaces, curves, points)

        if bbox is None:
            continue

        dimensions = _solid_bbox_dimensions(bbox)
        thin_axes = _thin_axes(dimensions, min_thickness)

        if thin_axes:
            issues.append(
                _minimum_solid_thickness_issue(
                    solid_id,
                    thin_axes,
                    dimensions,
                    min_thickness,
                )
            )

    return issues


def _solid_bbox_dimensions(
    bbox: tuple[float, float, float, float, float, float],
) -> dict[str, float]:
    """Return x/y/z extents from a solid bounding box."""
    xmin, ymin, zmin, xmax, ymax, zmax = bbox

    return {
        "x": xmax - xmin,
        "y": ymax - ymin,
        "z": zmax - zmin,
    }


def _thin_axes(
    dimensions: dict[str, float],
    min_thickness: float,
) -> list[str]:
    """Return axis names whose dimension is below the minimum thickness."""
    return [
        axis
        for axis, dimension in dimensions.items()
        if dimension < min_thickness
    ]


def _minimum_solid_thickness_issue(
    solid_id: str,
    thin_axes: list[str],
    dimensions: dict[str, float],
    min_thickness: float,
) -> Issue:
    """Build a TR-19 issue for a solid with insufficient AABB thickness."""
    return err(
        SOLID_BELOW_MINIMUM_THICKNESS,
        f"Solid {solid_id} has thickness below {min_thickness:.3e} "
        f"in axis/axes: {thin_axes}",
        object_id=solid_id,
        extra={
            "thin_axes": thin_axes,
            "dimensions": dimensions,
            "min_thickness": min_thickness,
        },
    )


# ---------------------------------------------------------------------------
# TR-24  No solid self-intersection
# ---------------------------------------------------------------------------


def _solid_segments(
    solid: Solid,
    surfaces: dict,
    curves: dict,
    points: dict,
) -> list[SolidSegment]:
    """Collect all curve segments from a solid, tagged with their face index."""
    segments: list[SolidSegment] = []

    for face_index, face_id in enumerate(solid.get("faces", [])):
        surface = surfaces.get(face_id)
        if not isinstance(surface, dict):
            continue

        for ring in surface.get("rings", []):
            for member in ring.get("members", []):
                curve = curves.get(member["ref"])
                if not isinstance(curve, dict):
                    continue

                vertices = curve.get("vertices", [])
                if not isinstance(vertices, list):
                    continue

                for vertex_index in range(len(vertices) - 1):
                    start_coords = point_coordinates(points, vertices[vertex_index])
                    end_coords = point_coordinates(points, vertices[vertex_index + 1])

                    if start_coords is None or end_coords is None:
                        continue

                    segments.append((face_index, start_coords, end_coords))

    return segments


def _find_solid_self_intersection(
    segments: list[SolidSegment],
) -> SolidIntersection | None:
    """Return the first pair of cross-face segments that properly intersect."""
    for first_index, first_segment in enumerate(segments):
        face_index_a, start_a, end_a = first_segment

        for second_segment in segments[first_index + 1:]:
            face_index_b, start_b, end_b = second_segment

            if face_index_a == face_index_b:
                continue

            if segments_intersect_3d(start_a, end_a, start_b, end_b):
                return first_segment, second_segment

    return None


def _solid_self_intersection_issue(
    solid_id: str,
    intersection: SolidIntersection,
) -> Issue:
    """Build a SOLID_SELF_INTERSECTION issue for a detected segment crossing."""
    first_segment, second_segment = intersection
    face_index_a, start_a, end_a = first_segment
    face_index_b, start_b, end_b = second_segment

    return err(
        "SOLID_SELF_INTERSECTION",
        f"Solid {solid_id}: segment on face index {face_index_a} "
        f"({start_a}→{end_a}) crosses segment on face index {face_index_b} "
        f"({start_b}→{end_b})",
        object_id=solid_id,
        extra={"face_index_a": face_index_a, "face_index_b": face_index_b},
    )


def validate_no_solid_self_intersection(
    data: TopologyData,
) -> list[Issue]:
    """
    TR-24: no two faces of the same solid may have curve segments that
    properly cross each other in 3D space.

    For each solid, every curve segment from every face is collected together
    with its face index in "solid[" faces"]". Segment pairs from different
    faces are tested for proper 3D intersection. At most one error per solid
    is reported.
    """
    issues: list[Issue] = []
    indexes = build_indexes(data)
    surfaces = indexes["surfaces"]
    curves = indexes["curves"]
    points = indexes["points"]

    for solid in data.get("solids", []):
        solid_id = solid["id"]
        segments = _solid_segments(solid, surfaces, curves, points)
        intersection = _find_solid_self_intersection(segments)

        if intersection is None:
            continue

        issues.append(_solid_self_intersection_issue(solid_id, intersection))

    return issues


# ---------------------------------------------------------------------------
# TR-25  Shell orientation
# ---------------------------------------------------------------------------


# ``solid_shells`` and ``shell_polygons`` moved to ``..geometry`` when CC-04
# gained the TR-27 closure check, so both classes read a solid's shells the
# same way.  The deliberate duplication in this project is between the package
# and the test suite's independent validator, not within the package itself.


def _shell_orientation_issue(
    solid_id: str,
    shell: Shell,
    signed_volume: float,
    tol: float,
) -> Issue | None:
    """Return a shell-orientation issue when the shell volume sign is invalid."""
    is_outer_shell = shell.get("type", OUTER_SHELL_TYPE) == OUTER_SHELL_TYPE

    if is_outer_shell and signed_volume < -tol:
        return err(
            OUTER_SHELL_REVERSED_CODE,
            f"Solid {solid_id} outer shell has reversed orientation "
            f"(signed volume = {signed_volume:.6g}; expected positive)",
            object_id=solid_id,
            extra={"signed_volume": signed_volume},
        )

    if not is_outer_shell and signed_volume > tol:
        return err(
            INNER_SHELL_REVERSED_CODE,
            f"Solid {solid_id} inner shell has reversed orientation "
            f"(signed volume = {signed_volume:.6g}; expected negative for a void)",
            object_id=solid_id,
            extra={"signed_volume": signed_volume},
        )

    return None


def validate_shell_orientation(
    data: TopologyData,
    tol: float = Tolerances.volume,
) -> list[Issue]:
    """
    TR-25: every shell of every solid must have the correct normal orientation.

    Outer shells must have positive signed volume. Inner shells representing
    voids or cavities must have negative signed volume when evaluated in
    isolation.
    """
    errors: list[Issue] = []
    indexes = build_indexes(data)
    surfaces = indexes["surfaces"]
    curves = indexes["curves"]
    points = indexes["points"]

    for solid in data.get("solids", []):
        solid_id = solid["id"]

        for shell in solid_shells(solid):
            polygons = shell_polygons(shell, surfaces, curves, points)
            if not polygons:
                continue

            signed_volume = signed_volume_of_polygons(polygons)
            issue = _shell_orientation_issue(
                solid_id,
                shell,
                signed_volume,
                tol,
            )

            if issue is not None:
                errors.append(issue)

    return errors


# ---------------------------------------------------------------------------
# TR-26  Declared volume consistency
# ---------------------------------------------------------------------------


def _declared_volume_mismatch_issue(
    solid_id: str,
    declared: float,
    expected: float,
    tolerance: float,
) -> Issue:
    """Create a TR-26 issue for a solid whose declared volume is inconsistent."""
    return err(
        DECLARED_VOLUME_MISMATCH_CODE,
        f"Solid {solid_id} declares volume {declared:.3f} but its topology "
        f"encloses {expected:.3f} (delta {declared - expected:+.3f}; "
        f"tolerance {tolerance:.3f})",
        object_id=solid_id,
        extra={
            "declared_volume": declared,
            "topology_volume": expected,
            "tolerance": tolerance,
        },
    )


def _surface_area(polygons: list[list[list[float]]]) -> float:
    """Return the total area of a set of polygons."""
    return sum(
        math.hypot(*polygon_area_vector(poly)) / 2.0
        for poly in polygons
        if len(poly) >= 3
    )


def validate_declared_volume_matches_topology(data: TopologyData) -> list[Issue]:
    """
    TR-26: a solid's declared volume must match the volume of its own topology.

    The declared value is derived by the producer from published face areas and
    face normals via the divergence theorem's z-integral. This recomputes it
    from the points and rings alone, so an error in any of those inputs shows up
    as a mismatch rather than cancelling out.

    Shell contributions are summed *signed* before the absolute value is taken,
    so a void's negative contribution subtracts from the outer shell rather than
    inflating the total. Solids whose topology encloses no volume, to within
    round-off (``EMPTY_SOLID_THICKNESS``), are skipped: their geometry is
    unusable and other rules report that.
    """
    indexes = build_indexes(data)
    surfaces = indexes["surfaces"]
    curves = indexes["curves"]
    points = indexes["points"]

    issues: list[Issue] = []

    for solid in data.get("solids", []):
        if not _declares_volume(solid):
            continue

        solid_id = solid["id"]

        signed_volume = 0.0
        surface_area = 0.0
        for shell in solid_shells(solid):
            polygons = shell_polygons(shell, surfaces, curves, points)
            signed_volume += signed_volume_of_polygons(polygons)
            surface_area += _surface_area(polygons)

        expected = abs(signed_volume)
        if expected <= EMPTY_SOLID_THICKNESS * surface_area:
            continue

        # Relative for solids large enough that rounding is negligible,
        # absolute for small ones. Rounding the published coordinates perturbs
        # the integral by an amount set by the solid's own dimensions, not by
        # its volume, so a purely relative bound is unreasonably tight on a
        # small solid.
        tolerance = max(
            DECLARED_VOLUME_RELATIVE_TOLERANCE * expected,
            DECLARED_VOLUME_ABSOLUTE_TOLERANCE,
        )
        declared = solid.get("volume", 0.0)

        if abs(declared - expected) > tolerance:
            issues.append(
                _declared_volume_mismatch_issue(
                    solid_id,
                    declared,
                    expected,
                    tolerance,
                )
            )

    return issues


# ---------------------------------------------------------------------------
# TR-30  Void containment
# ---------------------------------------------------------------------------


def _void_not_contained_issue(
    solid_id: str,
    shell_index: int,
    void_face_ids: list[str],
) -> Issue:
    """Create a TR-30 issue for a void that is not inside the outer shell."""
    return err(
        VOID_NOT_CONTAINED_CODE,
        f"Solid {solid_id} void shell (shell {shell_index}) is not inside the "
        f"solid's outer shell: part of the void's boundary is outside it",
        object_id=solid_id,
        extra={"shell_index": shell_index, "void_face_ids": void_face_ids},
    )


def validate_void_containment(
    data: TopologyData,
    tol: float = TOLERANCE_GEOMETRY,
) -> list[Issue]:
    """
    TR-30: a solid's void shells must lie inside its outer shell.

    A void is a cavity within the solid, so a void with any vertex or stretch of
    edge outside the outer shell is not one.  No other rule sees this: each shell
    can be closed and correctly oriented on its own, and the volume is the same
    wherever the void lies.

    The test is TR-09's (``boundary_escapes_solid``), so it is exact for concave
    outer shells.  A point on the outer shell, to within *tol*, is not outside
    it, so a void that only touches the outer shell is not reported.

    A solid whose outer shell is not closed is skipped: it has no inside to test
    against, and TR-27 reports it.  Voids that intersect one another, and a void
    whose edges are all inside while a recess of the outer shell pierces one of
    its faces, are not detected.
    """
    indexes = build_indexes(data)
    surfaces = indexes["surfaces"]
    curves = indexes["curves"]
    points = indexes["points"]

    issues: list[Issue] = []

    for solid in data.get("solids", []):
        shells = solid_shells(solid)
        outer_shells = [
            s for s in shells if s.get("type", OUTER_SHELL_TYPE) == OUTER_SHELL_TYPE
        ]
        if len(outer_shells) == len(shells):
            continue  # no voids
        if not all(
            shell_edges_match(s, surfaces, curves, points) for s in outer_shells
        ):
            continue

        outer_faces = solid_face_geometries(
            {**solid, "shells": outer_shells}, surfaces, curves, points
        )
        if not outer_faces:
            continue

        for shell_index, shell in enumerate(shells):
            if shell.get("type", OUTER_SHELL_TYPE) == OUTER_SHELL_TYPE:
                continue

            void_faces = solid_face_geometries(
                {**solid, "shells": [shell]}, surfaces, curves, points
            )
            if boundary_escapes_solid(
                void_faces, face_edges(void_faces), outer_faces, tol
            ):
                issues.append(
                    _void_not_contained_issue(
                        solid["id"], shell_index, list(shell.get("faces", []))
                    )
                )

    return issues


def validate(data: TopologyData, tolerances: Tolerances | None = None) -> list[Issue]:
    """Validate CC-05 solid topology rules.

    Args:
        data: Topology data to validate.
        tolerances: Optional tolerance overrides. If omitted, default tolerances
            are used.

    Returns:
        A list of validation issues found in `data`.
    """
    t = tolerances or Tolerances()

    issues: list[Issue] = []
    issues.extend(validate_positive_volume(data, min_positive_volume=t.volume))
    issues.extend(validate_minimum_solid_thickness(data, min_thickness=t.thickness))
    issues.extend(validate_no_solid_self_intersection(data))
    # TR-25's sign threshold is a volume tolerance, so it takes the same
    # override as TR-07.  Omitting it here silently pinned the rule to the
    # module default and made a caller-supplied Tolerances.volume a no-op.
    issues.extend(validate_shell_orientation(data, tol=t.volume))
    issues.extend(validate_declared_volume_matches_topology(data))
    issues.extend(_undeclared_volume_issues(data))
    issues.extend(validate_void_containment(data))
    return issues
