"""Closures: topology a Topo Feature document references but does not define.

A *closure* is one or more RDF files (Turtle, JSON-LD or N-Triples, in the
geojson-topo vocabulary the Building Blocks registers use) that define points, edges,
rings, faces and shells by id.
It is the graph of referenced objects, what ``topo_validator`` takes as ``--ttl`` and
``topo2geojson`` as ``ttl``; it has nothing to do with closing an open shell.

:func:`resolve_closure` adds to a document the closure's definitions of the objects its
solids reach, so that the strict traversal reads them as if they were inline.
Reading RDF needs rdflib, the optional ``rdf`` extra; nothing is downloaded, so a
JSON-LD file that refers to a remote context is refused.

- Nothing overrides: an id that two sources define must have the same type, references,
  orientations and coordinates in both.
- The closure and the document must be in the same ``place`` CRS.
  Neither states it, so the caller states both; nothing is converted.
- Turtle written by rdflib keeps seven significant digits of an ``xsd:double``, which
  moves projected coordinates by up to half a metre; coordinates that look rounded so
  are refused unless the caller accepts them.
- A closure's own solids are not added, and a bare ``a geojson:Feature`` (an existence
  stub, as in a SHACL closure) is not a definition.
"""

from __future__ import annotations

import glob
import json
import math
import os
import re
from dataclasses import dataclass, replace
from typing import Any, Iterable, Mapping, Optional, Sequence, Union

from .diagnostics import EncodingError, Problem
from .orientation import Crs, CrsError, crs_uris, describe_crs
from .traverse import COLLECTIONS, _features

Closure = Union[str, "os.PathLike[str]", Sequence[Union[str, "os.PathLike[str]"]]]

GEOJSON = "https://purl.org/geojson/vocab#"
TOPO = "https://purl.org/geojson/topo#"
DCT = "http://purl.org/dc/terms/"

# Topology type -> the document collection its objects belong to. The edge types are
# topo-feature's; the traversal refuses the curved ones, as it does inline.
_COLLECTION = {
    "Ring": "rings",
    "Face": "faces",
    "Shell": "shells",
    "Solid": "solids",
    **dict.fromkeys(
        (
            "Edge",
            "LineString",
            "Arc",
            "ArcWithCenter",
            "ArcByChord",
            "CircleByCenter",
            "CubicSpline",
        ),
        "edges",
    ),
}
# A straight edge is typed either way in the registers' data.
_SAME_TYPE = {"LineString": "Edge"}

# Relative ids are read against this base and the base removed again, so "p1" in a
# closure is "p1" in the document.
_BASE = "http://topo-encodings.invalid/"

# Equal coordinates: 12 significant digits, far below any survey accuracy, so that the
# last digit of a double written in another notation is not a conflict.
_EQUAL = 1e-12
# The coarsest last digit accepted in a rounded closure: 1 mm, or 1e-8 degrees.
_METRES, _DEGREES = 1e-3, 1e-8

_CRS_NAME = re.compile(
    r"(?:https?://www\.opengis\.net/def/crs/([^/]+)/[^/]+/"
    r"|urn:ogc:def:crs:([^:]+):[^:]*:"
    r"|([A-Za-z]+):)([^/:+]+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _Definition:
    """What one source says about an id; references and ids as full IRIs."""

    collection: Optional[str] = None
    type: Optional[str] = None
    references: Optional[tuple[tuple[str, Optional[str]], ...]] = None
    place: Optional[dict] = None
    geometry: Optional[dict] = None
    rounded: bool = False  # has doubles, and its file's all have seven digits or fewer


def check_closure_arguments(
    closure: Optional[Closure], crs: Optional[Crs], closure_crs: Optional[Crs]
) -> None:
    """Raise ``ValueError`` unless the closure's CRS is stated and is the document's,
    and rdflib is installed.

    The two are compared as authority and code, so ``EPSG:7850`` and its OGC URI are
    the same; a different CRS raises :class:`~topo_encodings.orientation.CrsError`
    with the code ``CLOSURE_CRS``.
    """
    if not closure:
        if closure_crs:
            raise ValueError("closure_crs is given without a closure")
        return
    if not crs or not closure_crs:
        raise ValueError(
            "a closure needs both crs and closure_crs, the place CRS of the document "
            "and of the closure: neither states its own"
        )
    if _crs_key(crs) != _crs_key(closure_crs):
        raise CrsError(
            "CLOSURE_CRS",
            f"the closure's CRS {closure_crs!r} is not the document's, {crs!r}; "
            "coordinates are never converted",
        )
    try:
        import rdflib  # noqa: F401  (optional: the ``rdf`` extra)
    except ImportError:
        raise ValueError(
            'a closure needs rdflib: pip install "topo-encodings[rdf]"'
        ) from None


def resolve_closure(
    doc: Mapping[str, Any],
    closure: Optional[Closure],
    *,
    crs: Optional[Crs] = None,
    closure_crs: Optional[Crs] = None,
    sources: Sequence[str] = ("place",),
    accept_rounded: bool = False,
) -> Mapping[str, Any]:
    """``doc`` with the closure's definitions of the objects its solids reach.

    ``closure`` is a path, a glob pattern, or a list of either; without one, ``doc``
    is returned as it is.
    ``crs`` and ``closure_crs`` are the ``place`` CRSs of the document and the closure
    and must be the same.
    ``sources`` names the point members the caller will use (``place``, ``geometry``),
    which are the ones checked for rounding; ``accept_rounded`` skips that check.
    Point properties (such as a quality measure) are not read from a closure.

    Raises ``ValueError`` for wrong arguments or without rdflib, and
    :class:`EncodingError` with every ``CLOSURE_UNREADABLE``,
    ``CLOSURE_REMOTE_CONTEXT``, ``CLOSURE_CONFLICT`` or ``CLOSURE_ROUNDED`` problem.
    References that stay unresolved are left for the traversal to report.
    """
    check_closure_arguments(closure, crs, closure_crs)
    if not closure or not isinstance(doc, Mapping):
        return doc
    problems: list[Problem] = []
    defined = _read_files(closure, problems)
    if problems:
        raise EncodingError(problems)

    expand = _expander(doc.get("@context"))
    inline: dict[str, Mapping[str, Any]] = {}
    spelling: dict[str, str] = {}
    solids = []
    for key in COLLECTIONS:
        for feature in _features(doc, key, []):
            fid = feature.get("id")
            if not isinstance(fid, str) or not fid:
                continue  # the traversal reports it
            iri = expand(fid)
            inline.setdefault(iri, feature)
            spelling.setdefault(iri, fid)
            if key == "solids":
                solids.append(iri)
            if iri in defined:
                differs = _difference(
                    _inline_definition(key, feature, expand), defined[iri]
                )
                if differs:
                    problems.append(
                        _conflict(fid, "the document and the closure", differs)
                    )

    taken: dict[str, _Definition] = {}
    pending, seen = list(solids), set(solids)
    while pending:
        iri = pending.pop(0)
        if iri in inline:
            references = []
            for ref in _inline_references(inline[iri]):
                spelling.setdefault(expand(ref), ref)
                references.append(expand(ref))
        elif iri in defined:
            taken[iri] = defined[iri]
            references = [ref for ref, _ in defined[iri].references or ()]
        else:
            continue  # MISSING_REFERENCE, from the traversal
        for ref in references:
            if ref not in seen:
                seen.add(ref)
                pending.append(ref)

    if not accept_rounded:
        limit = _DEGREES if _is_geographic(crs) else _METRES
        for iri, definition in taken.items():
            if definition.rounded:
                for source in sources:
                    problems += _rounding(
                        spelling.get(iri, iri),
                        source,
                        getattr(definition, source),
                        _DEGREES if source == "geometry" else limit,
                    )
    if problems:
        raise EncodingError(problems)

    out = dict(doc)
    for iri, definition in taken.items():
        key = definition.collection
        if out.get(key) is None:
            out[key] = []
        if isinstance(out[key], list):  # otherwise BAD_COLLECTION, from the traversal
            out[key] = [*out[key], _feature(iri, definition, spelling)]
    return out


# The closure's files ------------------------------------------------------------------


def _read_files(closure: Closure, problems: list[Problem]) -> dict[str, _Definition]:
    entries = [closure] if isinstance(closure, (str, os.PathLike)) else closure
    paths: dict[str, None] = {}
    for entry in entries:
        paths.update(dict.fromkeys(expand_paths(os.fspath(entry)) or [entry]))
    merged: dict[str, _Definition] = {}
    for path in paths:
        for iri, found in _read_file(os.fspath(path), problems).items():
            if iri not in merged:
                merged[iri] = found
                continue
            differs = _difference(merged[iri], found)
            if differs:
                problems.append(_conflict(iri, "two closure files", differs))
            else:
                merged[iri] = _union(merged[iri], found)
    return merged


def expand_paths(pattern: str, base_dirs: Iterable[Optional[str]] = ()) -> list[str]:
    """The files a path or glob pattern names; a relative one that names none is tried
    in each of ``base_dirs``, as ``topo2geojson`` does in a register."""
    for base in ("", *(() if os.path.isabs(pattern) else base_dirs)):
        path = os.path.join(base or "", pattern)
        found = [path] if os.path.exists(path) else sorted(glob.glob(path))
        if found:
            return found
    return []


def _read_file(path: str, problems: list[Problem]) -> dict[str, _Definition]:
    import rdflib

    try:
        with open(path, encoding="utf-8-sig") as handle:
            text = handle.read()
        if path.lower().endswith(".nt"):
            syntax = "nt"
        elif text.lstrip()[:1] in ("{", "["):
            syntax = "json-ld"
            remote = sorted(set(_remote_contexts(json.loads(text))))
            if remote:
                problems.append(
                    Problem(
                        "CLOSURE_REMOTE_CONTEXT",
                        f"{path} refers to {', '.join(remote)}; nothing is downloaded, "
                        "so give the context inline",
                    )
                )
                return {}
        else:
            syntax = "turtle"
        graph = rdflib.Graph()
        graph.parse(data=text, format=syntax, publicID=_BASE)
    except Exception as exc:  # rdflib's parsers raise many types
        problems.append(Problem("CLOSURE_UNREADABLE", f"cannot read {path}: {exc}"))
        return {}
    return _read_graph(graph, syntax == "turtle", problems)


def _remote_contexts(node: Any) -> Iterable[str]:
    """Every context a JSON-LD document refers to instead of stating."""
    if isinstance(node, list):
        for item in node:
            yield from _remote_contexts(item)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key == "@context":
                values = value if isinstance(value, list) else [value]
                yield from (v for v in values if isinstance(v, str))
            if key == "@import" and isinstance(value, str):
                yield value
            yield from _remote_contexts(value)


def _read_graph(
    graph: Any, turtle: bool, problems: list[Problem]
) -> dict[str, _Definition]:
    from rdflib import RDF, URIRef

    namespaces = {prefix: str(uri) for prefix, uri in graph.namespaces()}
    found: dict[str, _Definition] = {}
    features = {
        s
        for s in graph.subjects(RDF.type, URIRef(GEOJSON + "Feature"))
        if isinstance(s, URIRef)
    }
    for subject in sorted(features):
        iri = str(subject).removeprefix(_BASE)
        values: dict[str, list[dict]] = {}
        topologies = _distinct(
            _topology(graph, node, namespaces)
            for node in graph.objects(subject, URIRef(GEOJSON + "topology"))
        )
        # An edge may carry a line as its geometry; only a point's coordinates are read.
        for member, predicate in (
            ("place", DCT + "spatial"),
            ("geometry", GEOJSON + "geometry"),
        ):
            values[member] = (
                []
                if topologies
                else _distinct(
                    _position(graph, node)
                    for node in graph.objects(subject, URIRef(predicate))
                )
            )
        several = [m for m, v in values.items() if len(v) > 1]
        if len(topologies) > 1:
            several.append("topology")
        if several:
            problems.append(
                _conflict(iri, "one closure file, more than once", ", ".join(several))
            )
        elif topologies:
            found[iri] = topologies[0]
        elif values["place"] or values["geometry"]:
            found[iri] = _Definition(
                collection="points",
                type="Point",
                **{m: v[0] for m, v in values.items() if v},
            )
    if turtle and _looks_rounded(found.values()):
        found = {
            iri: replace(d, rounded=bool(_doubles(d.place) or _doubles(d.geometry)))
            for iri, d in found.items()
        }
    return found


def _topology(
    graph: Any, node: Any, namespaces: Mapping[str, str]
) -> Optional[_Definition]:
    """A topology node's type and references; None when it states neither or is of a
    type solids do not use."""
    from rdflib import RDF, Literal, URIRef

    def iri(value: Any) -> str:
        text = str(value)
        if isinstance(value, Literal):  # "uuid:…" as a string, in older closures
            text = _expand_prefix(text, namespaces)
        return text.removeprefix(_BASE)

    kinds = sorted(
        local
        for local in (_local(t) for t in graph.objects(node, RDF.type))
        if local in _COLLECTION
    )
    if not kinds:
        return None
    collection = _COLLECTION[kinds[0]]
    if collection == "edges":
        head = graph.value(node, URIRef(TOPO + "relatedFeatures")) or graph.value(
            node, URIRef(GEOJSON + "relatedFeatures")
        )
        references = [(iri(item), None) for item in _items(graph, head)]
    else:
        references = []
        head = graph.value(node, URIRef(TOPO + "directedReferences"))
        for item in _items(graph, head):
            ref = graph.value(item, URIRef(TOPO + "ref"))
            sign = graph.value(item, URIRef(TOPO + "orientation"))
            references.append(
                (
                    # an item without a ref stays a reference that cannot resolve
                    iri(item if ref is None else ref),
                    "+" if sign is None else str(sign),
                )
            )
    if not references:
        return None
    return _Definition(collection, kinds[0], tuple(references))


def _position(graph: Any, node: Any) -> Optional[dict]:
    """A geometry node as a GeoJSON Point; a value that is not a number is kept as
    text, which the traversal refuses."""
    from rdflib import RDF, URIRef

    items = _items(graph, graph.value(node, URIRef(GEOJSON + "coordinates")))
    if not items:
        return None
    coordinates = []
    for item in items:
        value = item.toPython() if hasattr(item, "toPython") else str(item)
        try:
            coordinates.append(value if isinstance(value, int) else float(value))
        except (TypeError, ValueError):
            coordinates.append(str(value))
    kind = graph.value(node, RDF.type)
    position = {"type": _local(kind) if kind else "Point", "coordinates": coordinates}
    if any(_is_double(item) for item in items):
        position["doubles"] = [_is_double(item) for item in items]
    return position


def _items(graph: Any, head: Any) -> list:
    """An RDF list's items; empty for no list, or one that loops."""
    try:
        return [] if head is None else list(graph.items(head))
    except ValueError:
        return []


def _is_double(item: Any) -> bool:
    return str(getattr(item, "datatype", "")).endswith(("#double", "#float"))


def _local(iri: Any) -> str:
    return re.split(r"[#/]", str(iri))[-1]


def _distinct(definitions: Iterable[Any]) -> list:
    out: list = []
    for item in definitions:
        if item is not None and item not in out:
            out.append(item)
    return out


# Comparing definitions ----------------------------------------------------------------


def _difference(a: _Definition, b: _Definition) -> str:
    """What two definitions of an id disagree on, or an empty string.

    A point's ``place`` and ``geometry`` are compared only where both have them.
    """
    if a.collection != b.collection or _SAME_TYPE.get(a.type, a.type) != _SAME_TYPE.get(
        b.type, b.type
    ):
        return f"type ({a.type}, {b.type})"
    differs = []
    if a.references != b.references:
        differs.append("references")
    for member in ("place", "geometry"):
        p, q = getattr(a, member), getattr(b, member)
        if p is not None and q is not None and not _same_position(p, q):
            differs.append(f"{member} ({p['coordinates']}, {q['coordinates']})")
    return ", ".join(differs)


def _same_position(p: Mapping[str, Any], q: Mapping[str, Any]) -> bool:
    a, b = p["coordinates"], q["coordinates"]
    return len(a) == len(b) and all(
        (
            math.isclose(x, y, rel_tol=_EQUAL)
            if isinstance(x, (int, float)) and isinstance(y, (int, float))
            else x == y
        )
        for x, y in zip(a, b)
    )


def _union(a: _Definition, b: _Definition) -> _Definition:
    """Two agreeing definitions of one id from different closure files.

    A member only one of them has is taken from it; where both have it, the one whose
    file is not rounded is used.
    """
    if a.rounded and not b.rounded:
        a, b = b, a
    adds = (a.place is None and b.place is not None) or (
        a.geometry is None and b.geometry is not None
    )
    return replace(
        a,
        place=a.place if a.place is not None else b.place,
        geometry=a.geometry if a.geometry is not None else b.geometry,
        rounded=a.rounded or (adds and b.rounded),
    )


def _conflict(fid: str, where: str, differs: str) -> Problem:
    return Problem(
        "CLOSURE_CONFLICT", f"defined differently in {where}: {differs}", fid
    )


# Rounding -----------------------------------------------------------------------------


def _doubles(position: Optional[Mapping[str, Any]]) -> list[tuple[int, float]]:
    """The coordinates written as ``xsd:double``, with their index."""
    if position is None:
        return []
    return [
        (index, value)
        for index, (value, double) in enumerate(
            zip(position["coordinates"], position.get("doubles", ()))
        )
        if double and isinstance(value, float) and math.isfinite(value)
    ]


def _looks_rounded(definitions: Iterable[_Definition]) -> bool:
    """Whether no double in a Turtle file has more than seven significant digits, which
    is how rdflib writes them: a file from another tool shows more somewhere."""
    return all(
        value == float(f"{value:.6e}")
        for d in definitions
        for position in (d.place, d.geometry)
        for _, value in _doubles(position)
    )


def _rounding(
    fid: str, source: str, position: Optional[Mapping[str, Any]], limit: float
) -> list[Problem]:
    """``CLOSURE_ROUNDED`` when a coordinate's seventh digit is worth more than the
    limit (heights are always metres)."""
    coarsest = 0.0
    for index, value in _doubles(position):
        if value:
            digit = 10.0 ** (math.floor(math.log10(abs(value))) - 6)
            if digit > (limit if index < 2 else _METRES) * 1.000001:
                coarsest = max(coarsest, digit)
    if not coarsest:
        return []
    return [
        Problem(
            "CLOSURE_ROUNDED",
            f"{source} {position['coordinates']} looks rounded to seven significant "
            f"digits (the last is worth {coarsest:g}), as rdflib writes doubles in "
            "Turtle; use JSON-LD, N-Triples or Turtle decimals, or accept a rounded "
            "closure",
            fid,
        )
    ]


# The document -------------------------------------------------------------------------


def _expander(context: Any):
    """A function from the document's ids to IRIs, by its inline context's prefixes."""
    prefixes: dict[str, str] = {}
    for part in context if isinstance(context, list) else [context]:
        if isinstance(part, Mapping):
            for term, value in part.items():
                if isinstance(value, Mapping):
                    value = value.get("@id")
                if isinstance(value, str) and not term.startswith("@"):
                    prefixes[term] = value
    return lambda text: _expand_prefix(text, prefixes)


def _expand_prefix(text: str, prefixes: Mapping[str, str]) -> str:
    prefix, colon, local = text.partition(":")
    if colon and not local.startswith("//") and ":" in prefixes.get(prefix, ""):
        return prefixes[prefix] + local
    return text


def _inline_references(feature: Mapping[str, Any]) -> list[str]:
    topology = feature.get("topology")
    if not isinstance(topology, Mapping):
        return []
    out = []
    for member in ("references", "directed_references"):
        refs = topology.get(member)
        for ref in refs if isinstance(refs, list) else []:
            ref = ref.get("ref") if isinstance(ref, Mapping) else ref
            if isinstance(ref, str):
                out.append(ref)
    return out


def _inline_definition(key: str, feature: Mapping[str, Any], expand) -> _Definition:
    if key == "points":
        return _Definition(
            "points",
            "Point",
            place=_inline_position(feature.get("place")),
            geometry=_inline_position(feature.get("geometry")),
        )
    topology = feature.get("topology")
    topology = topology if isinstance(topology, Mapping) else {}
    if key == "edges":
        references = [(expand(r), None) for r in _inline_references(feature)]
    else:
        refs = topology.get("directed_references")
        references = [
            (expand(str(r.get("ref"))), r.get("orientation", "+"))
            for r in (refs if isinstance(refs, list) else [])
            if isinstance(r, Mapping)
        ]
    return _Definition(key, topology.get("type"), tuple(references))


def _inline_position(member: Any) -> Optional[dict]:
    coordinates = member.get("coordinates") if isinstance(member, Mapping) else None
    return {"coordinates": coordinates} if isinstance(coordinates, list) else None


def _feature(
    iri: str, definition: _Definition, spelling: Mapping[str, str]
) -> dict[str, Any]:
    """A closure's definition as a Topo Feature feature, with ids as the document
    spells them."""
    feature: dict[str, Any] = {"id": spelling.get(iri, iri), "type": "Feature"}
    if definition.collection == "points":
        for member in ("place", "geometry"):
            position = getattr(definition, member)
            feature[member] = position and {
                "type": position["type"],
                "coordinates": list(position["coordinates"]),
            }
    else:
        refs = [(spelling.get(r, r), sign) for r, sign in definition.references]
        feature["geometry"] = None
        feature["topology"] = {
            "type": definition.type,
            **(
                {"references": [r for r, _ in refs]}
                if definition.collection == "edges"
                else {
                    "directed_references": [
                        {"ref": r, "orientation": sign} for r, sign in refs
                    ]
                }
            ),
        }
    feature["properties"] = {}
    return feature


# CRSs ---------------------------------------------------------------------------------


def _crs_key(crs: Crs) -> list:
    """A CRS as (authority, code) pairs where its names are recognised."""
    key: list = []
    for uri in crs_uris(crs):
        match = _CRS_NAME.fullmatch(uri)
        if match:
            authority = next(g for g in match.groups()[:3] if g)
            key.append((authority.upper(), match.group(4).upper()))
        else:
            key.append(uri)
    return key


def _is_geographic(crs: Optional[Crs]) -> bool:
    try:
        return describe_crs(crs)[1]
    except (ImportError, ValueError):  # no pyproj, or not a CRS it knows
        return False
