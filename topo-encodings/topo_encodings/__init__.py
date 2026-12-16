"""Topo Feature encodings: a strict traversal of solids, writers to JSON-FG 1.0.0 and
per-face GeoJSON (RFC 7946), and readers back to topology with an ingestion record.
Standard library only; pyproj (the ``crs`` extra) and rdflib (``rdf``, for closures)
are optional."""

from .closure import resolve_closure
from .diagnostics import EncodingError, Problem
from .geojson_faces import to_geojson_faces
from .geojson_read import parse_geojson_faces, read_geojson_faces
from .ingest import Ingested, IngestionRecord, Parsed
from .jsonfg_read import parse_jsonfg, read_jsonfg
from .jsonfg_write import to_jsonfg
from .traverse import (
    FaceUse,
    Point,
    ShellView,
    SolidView,
    Traversal,
    require_coordinates,
    solids,
    traverse,
)

__all__ = [
    "EncodingError",
    "FaceUse",
    "Ingested",
    "IngestionRecord",
    "Parsed",
    "Point",
    "Problem",
    "ShellView",
    "SolidView",
    "Traversal",
    "parse_geojson_faces",
    "parse_jsonfg",
    "read_geojson_faces",
    "read_jsonfg",
    "require_coordinates",
    "resolve_closure",
    "solids",
    "to_geojson_faces",
    "to_jsonfg",
    "traverse",
]
