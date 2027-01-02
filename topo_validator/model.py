#!/usr/bin/env python3

"""Shared data model, tolerances, issue helpers, and topology indexes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, TypedDict

try:
    from typing import NotRequired
except ImportError:
    from typing_extensions import NotRequired

TOLERANCE_POINT: float = 5e-3
TOLERANCE_VOLUME: float = 1e-3
TOLERANCE_LENGTH: float = 5e-3
TOLERANCE_THICKNESS: float = 5e-3

# Crossing / containment tolerance (metres).  This must stay at or above the
# coordinate quantisation of the input: the STEP-to-topology writer rounds
# projected ordinates to a fixed number of decimal places, and rounding x and y
# independently displaces a vertex by up to half a unit in each axis.  On
# geometry set at an angle to the projection grid that destroys the exact face
# coincidence the source model had, so faces that touch arrive fractions of a
# millimetre apart.  A tolerance finer than that reads the rounding as
# interpenetration and reports contact between adjacent solids as an overlap.
#
# Not a field of ``Tolerances``: it is a property of the coordinate encoding
# rather than a per-dataset choice, and the same constant is used by the test
# suite's independent validator, so the two engines agree.
TOLERANCE_GEOMETRY: float = 1e-3

# Degenerate-face cutoff for the Newell normal.  This bounds |nx, ny, nz|,
# which is TWICE THE FACE AREA in m², not a distance — it is deliberately not
# TOLERANCE_GEOMETRY, because a millimetre distance tolerance applied to an
# area would discard every real face smaller than 5 cm².
TOLERANCE_FACE_NORMAL: float = 1e-6

Severity = Literal["error", "warning"]
Orientation = Literal["+", "-"]
ShellType = Literal["outer", "inner"]
Coordinate3D = list[float]

# Per-point dimensionality classification -- "2d" is exactly [x, y], "3d" is
# [x, y, z, ...] (three or more numeric values), "invalid" is anything else.
# See `point_dimensionality` below.
PointDimensionality = Literal["2d", "3d", "invalid"]


class Issue(TypedDict):
    """Validation issue returned by topology rule checks."""

    code: str
    severity: Severity
    message: str
    object_id: str | None
    path: str | None
    extra: dict[str, Any]


class Point(TypedDict):
    """Internal point record with an id and 3D coordinates."""

    id: str
    coordinates: Coordinate3D


class Curve(TypedDict):
    """Internal curve record referencing ordered point ids."""

    id: str
    vertices: list[str]


class RingMember(TypedDict):
    """Directed curve reference used as a surface ring member."""

    ref: str
    orientation: Orientation


class Ring(TypedDict):
    """Surface boundary ring made from directed curve members."""

    type: str
    members: list[RingMember]


class Surface(TypedDict):
    """Internal surface record containing one or more boundary rings."""

    id: str
    rings: list[Ring]
    feature_type: NotRequired[str]


class Shell(TypedDict):
    """Solid shell containing face ids and per-face orientations."""

    type: ShellType
    faces: list[str]
    face_orientations: dict[str, Orientation]


class Relationship(TypedDict):
    """Declared `topology.relationships` entry on a solid.

    Per the OGC JSON-FG link-role shape (`bblocks://ogc.geo.json-fg.link-role`)
    that the `topo-feature` topology datatype schema already defines
    `relationships` as -- `rel` is expected to be the literal string
    "topology"; entries with any other `rel` are not parsed into this shape
    (see `loader._build_relationships`).
    """

    href: str
    rel: str
    role: str
    targetFeatureType: str


class Solid(TypedDict):
    """Internal solid record used by topology validation rules."""

    id: str
    shells: NotRequired[list[Shell]]
    faces: list[str]
    face_orientations: NotRequired[dict[str, Orientation]]
    volume: NotRequired[float]
    # False only for a solid read from an encoding that states no volume for it:
    # TR-07 and TR-26 then do not apply, whereas a missing volume counts as 0.
    volume_declared: NotRequired[bool]
    theme: str
    parcel_type: str
    parent_id: str | None
    servient_id: str | None
    burdened_id: NotRequired[str | None]
    host_id: str | None
    levels: list[str]
    relationships: NotRequired[list[Relationship]]


class ObservationCurve(TypedDict):
    """Observation curve exemption for dangling-curve validation.

    `source` is a free-form provenance tag naming the collection or
    mechanism that produced the exemption (e.g. the CSDM collection name it
    was read from). It is validated only for shape (a non-empty string),
    not against a closed vocabulary -- any collection explicitly marked
    `topologyRole: "nonParticipating"`, not just the two legacy cadastral
    collection names, can contribute entries here.
    """

    ref: str
    source: str


class SurfaceShellFaceReference(TypedDict):
    """Face reference from a CSDM shell used to exempt surface-only shells
    from the dangling-face check."""

    ref: str
    shell_id: str


class MarkedNonParticipatingFace(TypedDict):
    """Face explicitly marked non-participating via a feature's own
    `topologyRole: "nonParticipating"` property, independent of shell
    membership."""

    ref: str


class TopologyData(TypedDict):
    """Complete internal topology dataset used by the validator."""

    points: list[Point]
    curves: list[Curve]
    surfaces: list[Surface]
    solids: list[Solid]
    observation_curves: NotRequired[list[ObservationCurve]]
    surface_shell_face_refs: NotRequired[list[SurfaceShellFaceReference]]
    marked_non_participating_faces: NotRequired[list[MarkedNonParticipatingFace]]
    # Rule id to the reason the rule cannot be applied to this data.
    rules_not_applicable: NotRequired[dict[str, str]]


class TopologyIndexes(TypedDict):
    """Lookup indexes for topology records keyed by object id."""

    points: dict[str, Point]
    curves: dict[str, Curve]
    surfaces: dict[str, Surface]
    solids: dict[str, Solid]


@dataclass(frozen=True)
class Tolerances:
    """Validation tolerances used by topology rule checks."""

    point: float = TOLERANCE_POINT
    volume: float = TOLERANCE_VOLUME
    length: float = TOLERANCE_LENGTH
    thickness: float = TOLERANCE_THICKNESS


def err(
    code: str,
    message: str,
    object_id: str | None = None,
    path: str | None = None,
    extra: dict[str, Any] | None = None,
    severity: Severity = "error",
) -> Issue:
    """Build a validation issue.

    Args:
        code: Stable issue code.
        message: Human-readable issue description.
        object_id: Optional id of the affected topology object.
        path: Optional data path for structural issues.
        extra: Optional machine-readable issue metadata.
        severity: Issue severity.

    Returns:
        Validation issue dictionary.
    """
    return {
        "code": code,
        "severity": severity,
        "message": message,
        "object_id": object_id,
        "path": path,
        "extra": extra or {},
    }


def warn(
    code: str,
    message: str,
    object_id: str | None = None,
    path: str | None = None,
    extra: dict[str, Any] | None = None,
) -> Issue:
    """Build a warning validation issue.

    Args:
        code: Stable issue code.
        message: Human-readable issue description.
        object_id: Optional id of the affected topology object.
        path: Optional data path for structural issues.
        extra: Optional machine-readable issue metadata.

    Returns:
        Warning validation issue dictionary.
    """
    return err(code, message, object_id, path, extra, severity="warning")


RULE_NOT_APPLICABLE_CODE = "RULE_NOT_APPLICABLE"


def not_applicable(
    rule_ids: list[str],
    reason: str,
    *,
    solid_ids: list[str] | None = None,
    whole_dataset: bool = True,
) -> Issue:
    """Build the notice that rules do not apply to the data, or to some solids.

    Args:
        rule_ids: The rules that were not applied.
        reason: Why they do not apply.
        solid_ids: The solids they were not applied to, when it depends on the solid.
        whole_dataset: Whether the rules were applied to nothing at all, so that
            reports show them as not applicable instead of passed.

    Returns:
        Warning validation issue dictionary.
    """
    target = f" to {len(solid_ids)} solid(s)" if solid_ids else ""
    return warn(
        RULE_NOT_APPLICABLE_CODE,
        f"{', '.join(rule_ids)} not applicable{target} -- {reason}.",
        extra={
            "rule_ids": rule_ids,
            "reason": reason,
            "whole_dataset": whole_dataset,
            **({"solid_ids": solid_ids} if solid_ids else {}),
        },
    )


def has_error(items: list[Issue], code: str) -> bool:
    """Return whether any issue has the requested code.

    Args:
        items: Validation issues to search.
        code: Issue code to find.

    Returns:
        True when an issue with the requested code exists.
    """
    return any(e["code"] == code for e in items)


def errors_only(items: list[Issue]) -> list[Issue]:
    """Return only error-severity issues

    Args:
        items: Validation issues to filter.

    Returns:
        Issues whose severity is "error" or omitted.
    """
    return [e for e in items if e.get("severity", "error") == "error"]


def build_indexes(data: TopologyData) -> TopologyIndexes:
    """Build lookup indexes for topology collections.

    Args:
        data: Valid internal topology data.

    Returns:
        Lookup dictionaries keyed by object id.
    """
    points: dict[str, Point] = {point["id"]: point for point in data.get("points", [])}
    curves: dict[str, Curve] = {curve["id"]: curve for curve in data.get("curves", [])}
    surfaces: dict[str, Surface] = {
        surface["id"]: surface for surface in data.get("surfaces", [])
    }
    solids: dict[str, Solid] = {solid["id"]: solid for solid in data.get("solids", [])}

    return {
        "points": points,
        "curves": curves,
        "surfaces": surfaces,
        "solids": solids,
    }


def solid_face_ids(solid: Solid) -> list[str]:
    """Return the ids of every face bounding one solid.

    The flat ``faces`` list is authoritative when present; a solid carrying
    only structured ``shells`` falls back to the union of its shell faces.
    ``loader`` populates both, so the fallback only matters for hand-built and
    ``--raw-internal`` data — but every rule that asks "which faces does this
    solid own?" must answer it the same way, or the rules disagree with each
    other on the same solid.  TR-06, TR-10, and TR-18 all resolve ownership
    through this function for that reason.

    Args:
        solid: Internal solid record.

    Returns:
        Ids of the faces bounding *solid*, in declaration order.
    """
    face_ids = solid.get("faces")
    if face_ids:
        return list(face_ids)

    return [
        face_id
        for shell in solid.get("shells") or []
        for face_id in shell.get("faces", [])
    ]


def solid_owned_face_ids(data: TopologyData) -> set[str]:
    """Return the ids of every face that bounds a solid.

    Ownership is defined as TR-10, and TR-18 defines it — see
    :func:`solid_face_ids`, which resolves it for a single solid.

    Args:
        data: Valid internal topology data.

    Returns:
        Ids of the faces that bound at least one solid.
    """
    owned: set[str] = set()
    for solid in data.get("solids", []):
        owned.update(solid_face_ids(solid))
    return owned


def solid_owned_curve_ids(data: TopologyData) -> set[str]:
    """Return the ids of every curve used by a ring of a solid-owned face.

    A curve is solid-owned when at least one face that uses it bounds a solid.
    The complement is the curves used only by surface-only faces — footprints,
    ground surfaces, administrative planes — which bound no volume. These are
    the same features TR-18 exempts as surface-only shells.

    Args:
        data: Valid internal topology data.

    Returns:
        Ids of the curves reachable from a solid-owned face.
    """
    owned_faces = solid_owned_face_ids(data)
    owned: set[str] = set()
    for surface in data.get("surfaces", []):
        if surface["id"] not in owned_faces:
            continue
        for ring in surface.get("rings", []):
            for member in ring.get("members", []):
                owned.add(member["ref"])
    return owned


# ---------------------------------------------------------------------------
# Mixed 2D/3D dataset support (vocabulary only -- not yet wired in)
# ---------------------------------------------------------------------------
#
# `point_dimensionality` and `MIXED_DIMENSION_CURVE_CODE` are the shared
# vocabulary for an upcoming per-point 2D/3D partitioning pass: a dataset may
# legitimately mix 3D topology with 2D content (e.g. a cadastral parcel
# outline) that should be excluded from 3D conformance checks rather than
# rejected outright. Neither is used anywhere yet -- `validate_structure`
# still classifies a dataset as uniformly 2D or 3D via
# `points_are_all_two_dimensional`, and no rule emits
# `MIXED_DIMENSION_CURVE_CODE`. They exist now so the eventual partitioning
# module has settled names to build against instead of inventing them ad hoc.

# Reserved for a curve whose vertices resolve to a mix of 2D and 3D points --
# a genuine defect (unlike a curve whose vertices are consistently 2D, which
# is legitimate 2D content), not yet detected by any rule.
MIXED_DIMENSION_CURVE_CODE = "MIXED_DIMENSION_CURVE"


def point_dimensionality(point: Any) -> PointDimensionality:
    """Classify one point's coordinate dimensionality.

    Args:
        point: A candidate point record (typically a `Point`, but accepted as
            `Any` so callers can classify a raw, not-yet-validated dict).

    Returns:
        "2d" for an exact [x, y] numeric pair, "3d" for [x, y, z, ...] (three
        or more numeric values), or "invalid" for anything else -- wrong
        length, non-numeric values, or a missing/malformed "coordinates"
        field.

    Unlike `points_are_all_two_dimensional` (validator.py), which classifies
    an entire dataset as uniformly 2D or not, this classifies one point at a
    time -- the building block a future mixed-dataset partitioning pass needs,
    since today's all-or-nothing check cannot tell a legitimate 2D point in a
    mostly-3D dataset apart from a genuinely malformed one.
    """
    if not isinstance(point, dict):
        return "invalid"

    coordinates = point.get("coordinates")
    if not isinstance(coordinates, list):
        return "invalid"

    if not all(
        isinstance(value, int | float) and not isinstance(value, bool)
        for value in coordinates
    ):
        return "invalid"

    if len(coordinates) == 2:
        return "2d"
    if len(coordinates) >= 3:
        return "3d"
    return "invalid"
