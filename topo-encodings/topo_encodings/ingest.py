"""The readers' common core: coordinate loops back to Topo Feature topology.

A reader (:mod:`topo_encodings.jsonfg_read`, :mod:`topo_encodings.geojson_read`) turns
its encoding into solids, shells and faces whose rings are loops of positions, each
loop in the face's orientation *in its solid* (normals away from the material), and
hands them to :func:`assemble`, which builds:

- points: one per distinct position, exactly by default; with a tolerance (metres),
  a position joins the one point within it, and one within it of two points is
  refused (``MERGE_AMBIGUOUS``) rather than chained;
- edges: one per unordered pair of consecutive points;
- rings and faces: a face per polygon, its rings as given; the same cycle of points
  (outer ring and every hole) in another solid is the same face, used the other way
  round, or, when it runs the same way, used the same way and noted, never corrected;
  the same face twice in one shell is refused (``DUPLICATE_FACE``); a face id given
  by the source declares the sharing, and the same id with other rings is refused
  (``FACE_ID_CONFLICT``);
- shells and solids: the first shell is the exterior, its faces stored as given and
  the shell referenced with ``+``; a void's faces are stored pointing out of the
  region it encloses and the shell referenced with ``-``, as ``topo-solid``
  specifies (D-27).

Orientation is never corrected: the composed orientations reproduce the source's.
Ids the source does not give are generated as ``<prefix>point-1`` and so on (the
prefix is a URN by default, so they are IRIs and cannot collide with kept ids).
Every derivation is written to the :class:`IngestionRecord`.
The result is a :class:`Parsed`: a :class:`~topo_encodings.traverse.Traversal` of the
solids, which Phase 2's validator loader can use directly, and
:meth:`Parsed.to_document`, the Topo Feature document.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

from .diagnostics import EncodingError, Problem
from .traverse import FaceUse, Point, ShellView, SolidView, Traversal

Position = tuple[float, float, float]
ID_PREFIX = "urn:topo-encodings:ingest:"

# WGS 84, for geocentric distances between geographic positions.
_A = 6378137.0
_F = 1 / 298.257223563
_E2 = _F * (2 - _F)


@dataclass
class IngestionRecord:
    """What a reader read, assumed and derived (brief §5.2; D-34).

    Its JSON form is :meth:`to_dict`, documented in ``docs/encodings.md``.
    """

    encoding: str
    conforms_to: list[str] = field(default_factory=list)
    schema: str = "not evaluated"
    crs: Any = None
    crs_source: str = "none"
    axis_order: Optional[str] = None
    axis_order_source: Optional[str] = None
    id_prefix: Optional[str] = None
    derivations: list[dict[str, Any]] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    not_evaluated: list[str] = field(default_factory=list)
    generated_ids: dict[str, int] = field(default_factory=dict)

    def derive(self, kind: str, detail: str, **values: Any) -> None:
        """Record a derivation once (the same kind and detail are not repeated)."""
        entry = {"kind": kind, "detail": detail, **values}
        if entry not in self.derivations:
            self.derivations.append(entry)

    def ignore(self, member: str) -> None:
        if member not in self.ignored:
            self.ignored.append(member)

    def not_evaluate(self, what: str) -> None:
        if what not in self.not_evaluated:
            self.not_evaluated.append(what)

    def to_dict(self) -> dict[str, Any]:
        """The record as JSON-ready data."""
        return {
            "encoding": self.encoding,
            "conformsTo": list(self.conforms_to),
            "schema": self.schema,
            "crs": {
                "value": self.crs,
                "source": self.crs_source,
                "axisOrder": self.axis_order,
                "axisOrderSource": self.axis_order_source,
            },
            "derivations": [dict(d) for d in self.derivations],
            "generatedIds": {"prefix": self.id_prefix, **self.generated_ids},
            "ignored": list(self.ignored),
            "notEvaluated": list(self.not_evaluated),
        }


@dataclass
class FaceInput:
    """A face as a reader found it: loops of positions in its solid's orientation
    (the first is the outer ring), and the source's id if it has one."""

    loops: list[list[Position]]
    id: Optional[str] = None
    where: str = ""  # for messages: where in the source the face is


@dataclass
class ShellInput:
    role: str  # "exterior" or "void"
    faces: list[FaceInput]
    id: Optional[str] = None


@dataclass
class SolidInput:
    shells: list[ShellInput]
    id: Optional[str] = None
    properties: Mapping[str, Any] = field(default_factory=dict)
    relationships: Optional[list[Mapping[str, Any]]] = None


@dataclass(frozen=True)
class Parsed:
    """A reader's result before it becomes a document.

    ``traversal`` holds the points and the solids as :func:`traverse` would give them
    for :meth:`to_document`'s output; ``faces`` lists every face read, with its
    stored loops (faces-only input has faces but no solids).
    """

    traversal: Traversal
    record: IngestionRecord
    edges: Mapping[str, tuple[str, str]]
    rings: Mapping[str, tuple[tuple[str, int], ...]]
    faces: Mapping[str, tuple[str, ...]]
    shells: Mapping[str, tuple[tuple[str, int], ...]]
    solid_shells: Mapping[str, tuple[tuple[str, int], ...]]

    def to_document(self) -> dict[str, Any]:
        """The Topo Feature document: points, edges, rings, faces, shells and solids,
        each in one FeatureCollection, with ``directed_references`` and
        orientations as ``topo-feature-multi-collection`` has them."""
        points = [
            {
                "id": point.id,
                "type": "Feature",
                "geometry": _point(point.geometry),
                "place": _point(point.place),
                "properties": dict(point.properties),
            }
            for point in self.traversal.points.values()
        ]
        edges = [
            _feature(eid, {"type": "Edge", "references": list(ends)})
            for eid, ends in self.edges.items()
        ]
        rings = [
            _feature(rid, _directed("Ring", refs)) for rid, refs in self.rings.items()
        ]
        faces = [
            _feature(fid, _directed("Face", [(r, 1) for r in rings_]))
            for fid, rings_ in self.faces.items()
        ]
        shells = [
            _feature(sid, _directed("Shell", refs)) for sid, refs in self.shells.items()
        ]
        solids = []
        for solid in self.traversal.solids:
            topology = _directed("Solid", self.solid_shells[solid.id])
            if solid.relationships is not None:
                topology["relationships"] = [dict(r) for r in solid.relationships]
            feature = _feature(solid.id, topology)
            feature["properties"] = dict(solid.properties)
            solids.append(feature)
        doc: dict[str, Any] = {"type": "FeatureCollection", "features": []}
        for key, features in (
            ("points", points),
            ("edges", edges),
            ("rings", rings),
            ("faces", faces),
            ("shells", shells),
            ("solids", solids),
        ):
            if features:
                doc[key] = [{"type": "FeatureCollection", "features": features}]
        return doc


@dataclass(frozen=True)
class Ingested:
    """A reader's output: the Topo Feature document and the ingestion record."""

    document: dict[str, Any]
    record: IngestionRecord


def assemble(
    solids: Sequence[SolidInput],
    record: IngestionRecord,
    *,
    loose_faces: Sequence[FaceInput] = (),
    to_point: Any = None,
    to_metric: Any = None,
    tolerance: Optional[float] = None,
    id_prefix: Optional[str] = None,
) -> Parsed:
    """Build the topology of ``solids`` (and of ``loose_faces``, faces that belong
    to no solid); raise :class:`EncodingError` with every problem.

    ``to_point(position)`` gives a point's ``(place, geometry)``; ``to_metric``
    maps a position to metres for the tolerance (east, north, up for a projected
    CRS; geocentric for a geographic one).
    """
    if tolerance is not None and (
        isinstance(tolerance, bool)
        or not isinstance(tolerance, (int, float))
        or not math.isfinite(tolerance)
        or tolerance < 0
    ):
        raise ValueError(f"tolerance must be a non-negative number, not {tolerance!r}")
    if id_prefix is None:
        first = next((s.id for s in solids if s.id), None)
        id_prefix = f"{ID_PREFIX}{first or 'document'}:"
    record.id_prefix = id_prefix
    builder = _Builder(record, to_point, to_metric, tolerance or None, id_prefix)
    built = [builder.solid(solid) for solid in solids]
    for face in loose_faces:
        builder.face(face, shell_key=None, shell_sign=1, solid_id=None)
    builder.check_ids()
    if builder.merged:
        record.derive(
            "vertex-merging",
            "positions within the tolerance of a point merged into it",
            tolerance=tolerance,
            merged=builder.merged,
            largestDisplacement=builder.largest,
        )
    if builder.problems:
        raise EncodingError(builder.problems)
    record.generated_ids = {k: v for k, v in builder.counts.items() if v}
    return Parsed(
        traversal=Traversal(points=builder.points, solids=tuple(built)),
        record=record,
        edges=builder.edges,
        rings=builder.rings,
        faces={fid: face.rings for fid, face in builder.faces.items()},
        shells=builder.shells,
        solid_shells=builder.solid_shells,
    )


def geocentric(lon: float, lat: float, height: float) -> tuple[float, float, float]:
    """WGS 84 longitude, latitude (degrees) and ellipsoidal height to geocentric
    X, Y, Z (metres)."""
    phi, lam = math.radians(lat), math.radians(lon)
    n = _A / math.sqrt(1 - _E2 * math.sin(phi) ** 2)
    return (
        (n + height) * math.cos(phi) * math.cos(lam),
        (n + height) * math.cos(phi) * math.sin(lam),
        (n * (1 - _E2) + height) * math.sin(phi),
    )


def local_enu(
    lon: float, lat: float, height: float, origin: Sequence[float]
) -> list[float]:
    """A geographic position in metres east, north and up of ``origin`` (longitude,
    latitude, height), in the tangent plane at the origin."""
    x, y, z = geocentric(lon, lat, height)
    x0, y0, z0 = geocentric(*origin)
    dx, dy, dz = x - x0, y - y0, z - z0
    phi, lam = math.radians(origin[1]), math.radians(origin[0])
    sp, cp, sl, cl = math.sin(phi), math.cos(phi), math.sin(lam), math.cos(lam)
    return [
        -sl * dx + cl * dy,
        -sp * cl * dx - sp * sl * dy + cp * dz,
        cp * cl * dx + cp * sl * dy + sp * dz,
    ]


@dataclass
class _Face:
    id: str
    rings: tuple[str, ...]
    loops: tuple[tuple[str, ...], ...]  # stored orientation
    keys: tuple[Any, Any]  # (same direction, reversed)
    declared: bool
    first_solid: Optional[str]
    first_sign: int  # its orientation in the first solid that uses it


class _Builder:
    def __init__(self, record, to_point, to_metric, tolerance, prefix):
        self.record = record
        self.to_point = to_point or (lambda p: (p, None))
        self.to_metric = to_metric or (lambda p: p)
        self.tolerance = tolerance
        self.prefix = prefix
        self.problems: list[Problem] = []
        self.counts = {
            k: 0 for k in ("point", "edge", "ring", "face", "shell", "solid")
        }
        self.points: dict[str, Point] = {}
        self.exact: dict[Position, str] = {}
        self.cells: dict[tuple[int, int, int], list[tuple[str, Sequence[float]]]] = {}
        self.merged = 0
        self.largest = 0.0
        self.edges: dict[str, tuple[str, str]] = {}
        self.edge_ids: dict[frozenset, str] = {}
        self.rings: dict[str, tuple[tuple[str, int], ...]] = {}
        self.faces: dict[str, _Face] = {}
        self.face_keys: dict[Any, str] = {}
        self.shells: dict[str, tuple[tuple[str, int], ...]] = {}
        self.solid_shells: dict[str, tuple[tuple[str, int], ...]] = {}
        self.kept: dict[str, str] = {}  # id -> kind, for the source's own ids

    # --- ids -------------------------------------------------------------------

    def new_id(self, kind: str) -> str:
        self.counts[kind] += 1
        return f"{self.prefix}{kind}-{self.counts[kind]}"

    def keep(self, fid: str, kind: str, where: str) -> bool:
        if fid in self.kept:  # (a face id used again is handled as sharing first)
            self.problem("DUPLICATE_ID", f"id {fid!r} used twice ({where})", fid)
            return False
        self.kept[fid] = kind
        return True

    def check_ids(self) -> None:
        generated = [
            f"{self.prefix}{kind}-{n}"
            for kind, count in self.counts.items()
            for n in range(1, count + 1)
        ]
        for fid in generated:
            if fid in self.kept:
                self.problem(
                    "ID_COLLISION",
                    "a generated id equals one the source gives; give id_prefix",
                    fid,
                )

    # --- points ----------------------------------------------------------------

    def point(self, position: Position) -> str:
        if position in self.exact:
            return self.exact[position]
        metric = None
        if self.tolerance is not None:
            metric = self.to_metric(position)
            near = self._near(metric)
            if len(near) > 1:
                self.problem(
                    "MERGE_AMBIGUOUS",
                    f"position {list(position)} is within the tolerance of "
                    f"{len(near)} points ({', '.join(sorted(near))})",
                )
            if len(near) == 1:
                ((pid, distance),) = near.items()
                self.exact[position] = pid
                self.merged += 1
                self.largest = max(self.largest, distance)
                return pid
        pid = self.new_id("point")
        place, geometry = self.to_point(position)
        self.points[pid] = Point(id=pid, place=place, geometry=geometry)
        self.exact[position] = pid
        if metric is not None:
            self.cells.setdefault(self._cell(metric), []).append((pid, metric))
        return pid

    def _cell(self, metric: Sequence[float]) -> tuple[int, int, int]:
        return tuple(math.floor(v / self.tolerance) for v in metric)  # type: ignore

    def _near(self, metric: Sequence[float]) -> dict[str, float]:
        cx, cy, cz = self._cell(metric)
        near: dict[str, float] = {}
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for pid, other in self.cells.get((cx + dx, cy + dy, cz + dz), []):
                        distance = math.dist(metric, other)
                        if distance <= self.tolerance:
                            near[pid] = distance
        return near

    # --- faces, shells and solids ---------------------------------------------

    def solid(self, solid: SolidInput) -> SolidView:
        if solid.id is not None:
            self.keep(solid.id, "solid", "a solid")  # a repeat is reported
            sid = solid.id
        else:
            sid = self.new_id("solid")
        shells = []
        refs = []
        for shell in solid.shells:
            shell_sign = 1 if shell.role == "exterior" else -1
            if shell_sign < 0:
                self.record.derive(
                    "void-storage",
                    "void faces stored pointing out of the region the void encloses, "
                    "the void shell referenced with '-' (topo-solid; D-27)",
                )
            if shell.id is not None and self.keep(shell.id, "shell", "a shell"):
                shell_id = shell.id
            else:
                shell_id = self.new_id("shell")
            uses = []
            stored = []
            seen: set[str] = set()
            for face in shell.faces:
                use = self.face(face, shell_id, shell_sign, sid)
                if use is None:
                    continue
                if use.id in seen:
                    self.problem(
                        "DUPLICATE_FACE", "the same face twice in one shell", use.id
                    )
                    continue
                seen.add(use.id)
                uses.append(use)
                stored.append((use.id, use.sign * shell_sign))
            self.shells[shell_id] = tuple(stored)
            refs.append((shell_id, shell_sign))
            shells.append(
                ShellView(
                    id=shell_id, sign=shell_sign, role=shell.role, faces=tuple(uses)
                )
            )
        self.solid_shells[sid] = tuple(refs)
        return SolidView(
            id=sid,
            shells=tuple(shells),
            properties=dict(solid.properties),
            relationships=(
                tuple(solid.relationships) if solid.relationships is not None else None
            ),
        )

    def face(
        self,
        face: FaceInput,
        shell_key: Optional[str],
        shell_sign: int,
        solid_id: Optional[str],
    ) -> Optional[FaceUse]:
        """The face as used in its solid; None when it cannot be built."""
        loops = []
        for loop in face.loops:
            ids = [self.point(p) for p in loop]
            if any(a == b for a, b in zip(ids, ids[1:] + ids[:1])):
                self.problem(
                    "DEGENERATE_EDGE",
                    f"two consecutive positions are the same point ({face.where})",
                    face.id,
                )
                return None
            if len(ids) < 3:
                self.problem(
                    "RING_TOO_SHORT",
                    f"ring has {len(ids)} points ({face.where})",
                    face.id,
                )
                return None
            loops.append(tuple(ids))
        if not loops:
            self.problem("BAD_GEOMETRY", f"face has no rings ({face.where})", face.id)
            return None
        # The face as its shell has it: a void's faces point out of the region the
        # void encloses (topo-solid; D-27), so they are the given loops reversed.
        # Reversing the tuple is what the traversal undoes, so it gives the loops
        # back exactly, starting where the source started.
        stored_loops = tuple(lp[::-1] for lp in loops) if shell_sign < 0 else loops
        same = _face_key(stored_loops)
        reversed_ = _face_key([lp[::-1] for lp in stored_loops])
        if face.id is not None:
            if face.id in self.faces:
                stored = self.faces[face.id]
                if same == stored.keys[0]:
                    in_shell = 1
                elif same == stored.keys[1]:
                    in_shell = -1
                else:
                    self.problem(
                        "FACE_ID_CONFLICT",
                        f"face id used again with other rings ({face.where})",
                        face.id,
                    )
                    return None
                self._shared(stored, in_shell * shell_sign, True, solid_id)
                return _use(stored, in_shell * shell_sign)
            if not self.keep(face.id, "face", face.where):
                return None
            fid = face.id
        elif same in self.face_keys or reversed_ in self.face_keys:
            stored = self.faces[self.face_keys.get(same) or self.face_keys[reversed_]]
            in_shell = 1 if same in self.face_keys else -1
            self._shared(stored, in_shell * shell_sign, False, solid_id)
            return _use(stored, in_shell * shell_sign)
        else:
            fid = self.new_id("face")
        rings = tuple(self.ring(loop) for loop in stored_loops)
        self.faces[fid] = _Face(
            id=fid,
            rings=rings,
            loops=tuple(stored_loops),
            keys=(same, reversed_),
            declared=face.id is not None,
            first_solid=solid_id,
            first_sign=shell_sign,
        )
        self.face_keys.setdefault(same, fid)
        return FaceUse(id=fid, sign=shell_sign, loops=tuple(loops))

    def _shared(self, stored: _Face, sign: int, declared: bool, solid_id) -> None:
        """Record a face used again; ``sign`` is its orientation in this solid
        relative to the stored face."""
        how = "by id" if declared else "by equal coordinates"
        if solid_id is not None and solid_id == stored.first_solid:
            return  # a duplicate in the same solid is caught per shell
        if sign == stored.first_sign:
            self.record.derive(
                "shared-face-same-direction",
                "a face used by two solids points the same way in both, so it cannot "
                "face away from both materials; kept as it is, not corrected",
                face=stored.id,
                sharing=how,
            )
        else:
            self.record.derive(
                "shared-face",
                f"faces used by two solids in opposite directions, identified {how}",
                sharing=how,
            )

    def ring(self, loop: tuple[str, ...]) -> str:
        refs = []
        for a, b in zip(loop, loop[1:] + loop[:1]):
            key = frozenset((a, b))
            if key not in self.edge_ids:
                eid = self.new_id("edge")
                self.edge_ids[key] = eid
                self.edges[eid] = (a, b)
            eid = self.edge_ids[key]
            refs.append((eid, 1 if self.edges[eid][0] == a else -1))
        rid = self.new_id("ring")
        self.rings[rid] = tuple(refs)
        return rid

    def problem(self, code: str, message: str, fid: Optional[str] = None) -> None:
        problem = Problem(code, message, fid)
        if problem not in self.problems:
            self.problems.append(problem)


def _use(stored: _Face, sign: int) -> FaceUse:
    """A stored face used again: its loops as the traversal of the written document
    gives them (the stored rings, reversed when used the other way round)."""
    loops = stored.loops if sign > 0 else tuple(lp[::-1] for lp in stored.loops)
    return FaceUse(id=stored.id, sign=sign, loops=loops)


def _face_key(loops: Sequence[Sequence[str]]) -> tuple[Any, frozenset]:
    """A face's identity by its point cycles: the outer ring, and the holes as a
    set, each loop rotated to start at its smallest id (direction kept)."""
    return (_rotated(loops[0]), frozenset(_rotated(h) for h in loops[1:]))


def _rotated(loop: Sequence[str]) -> tuple[str, ...]:
    start = min(range(len(loop)), key=lambda i: loop[i])
    return tuple(loop[start:]) + tuple(loop[:start])


def _point(coordinates: Optional[Sequence[float]]) -> Optional[dict[str, Any]]:
    if coordinates is None:
        return None
    return {"type": "Point", "coordinates": list(coordinates)}


def _directed(kind: str, refs: Sequence[tuple[str, int]]) -> dict[str, Any]:
    return {
        "type": kind,
        "directed_references": [
            {"ref": ref, "orientation": "+" if sign > 0 else "-"} for ref, sign in refs
        ],
    }


def _feature(fid: str, topology: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": fid,
        "type": "Feature",
        "geometry": None,
        "topology": topology,
        "properties": {},
    }
