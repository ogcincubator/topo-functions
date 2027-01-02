#!/usr/bin/env python3

"""Merge multiple `TopologyData` sources into one, by id.

Used to combine topology built inline from CSDM JSON (`loader.from_csdm_json`)
with topology resolved by reference from an external RDF graph
(`rdf_loader.from_rdf_graph`) -- both need to be visible to a single
`validate_topology()` call for cross-referencing rules (e.g. a curve's
vertices, or a surface's referenced curves) to resolve correctly regardless
of which source actually defined the referenced object.
"""

from __future__ import annotations

from .model import (
    Curve,
    MarkedNonParticipatingFace,
    ObservationCurve,
    Point,
    Solid,
    Surface,
    SurfaceShellFaceReference,
    TopologyData,
)


def merge_topology(*topologies: TopologyData) -> TopologyData:
    """Union multiple `TopologyData` dicts by object id.

    Later arguments take precedence when the same id appears in more than one
    source (e.g. an inline CSDM override of an RDF-supplied default).
    Observation-curve exemptions are deduplicated by (ref, source) and
    surface shell face references by (ref, shell_id) instead, since neither
    has an id of its own. Marked non-participating faces are deduplicated by
    ref alone, since a face is either marked or not. A rule that does not apply
    to one source (`rules_not_applicable`) is not applied to the merged data.
    """
    points: dict[str, Point] = {}
    curves: dict[str, Curve] = {}
    surfaces: dict[str, Surface] = {}
    solids: dict[str, Solid] = {}
    observation_curves: list[ObservationCurve] = []
    seen_observation_refs: set[tuple[str, str]] = set()
    surface_shell_face_refs: list[SurfaceShellFaceReference] = []
    seen_surface_shell_face_refs: set[tuple[str, str]] = set()
    marked_non_participating_faces: list[MarkedNonParticipatingFace] = []
    seen_marked_non_participating_face_refs: set[str] = set()
    rules_not_applicable: dict[str, str] = {}

    for topology in topologies:
        for point in topology.get("points", []):
            points[point["id"]] = point
        for curve in topology.get("curves", []):
            curves[curve["id"]] = curve
        for surface in topology.get("surfaces", []):
            surfaces[surface["id"]] = surface
        for solid in topology.get("solids", []):
            solids[solid["id"]] = solid
        for observation_curve in topology.get("observation_curves", None) or []:
            key = (observation_curve["ref"], observation_curve["source"])
            if key not in seen_observation_refs:
                seen_observation_refs.add(key)
                observation_curves.append(observation_curve)
        for face_ref in topology.get("surface_shell_face_refs", None) or []:
            key = (face_ref["ref"], face_ref["shell_id"])
            if key not in seen_surface_shell_face_refs:
                seen_surface_shell_face_refs.add(key)
                surface_shell_face_refs.append(face_ref)
        for marked_face in topology.get("marked_non_participating_faces", None) or []:
            if marked_face["ref"] not in seen_marked_non_participating_face_refs:
                seen_marked_non_participating_face_refs.add(marked_face["ref"])
                marked_non_participating_faces.append(marked_face)
        rules_not_applicable.update(topology.get("rules_not_applicable", {}))

    merged: TopologyData = {
        "points": list(points.values()),
        "curves": list(curves.values()),
        "surfaces": list(surfaces.values()),
        "solids": list(solids.values()),
        "observation_curves": observation_curves,
        "surface_shell_face_refs": surface_shell_face_refs,
        "marked_non_participating_faces": marked_non_participating_faces,
    }
    if rules_not_applicable:
        merged["rules_not_applicable"] = rules_not_applicable
    return merged
