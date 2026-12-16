"""Command-line tools: ``topo2jsonfg``, ``topo2geojson-faces`` and ``topo-ingest``.

Both read a Topo Feature document (a file, or ``-`` for standard input) and write the
encoding to standard output or ``--output``.
Exit status: 0 written; 1 the document cannot be encoded (each problem is printed to
standard error); 2 wrong arguments.
The orientation check, which ``--no-orientation-check`` turns off, takes the ``place``
CRS's axis order from ``--crs`` (with pyproj, the ``crs`` extra), or from
``--place-axes`` without pyproj or for a CRS it cannot look up.
``topo2geojson-faces`` takes heights only from ``geometry`` stated to be ellipsoidal:
the library has no geoid grids, so a transformation from ``place`` needs the library
called from Python with a transformer.
``topo-ingest`` reads JSON-FG or per-face GeoJSON back to a Topo Feature document,
written like the encodings, and the ingestion record to ``--record``; it has no schema
validation (the library has no schemas) and, for GeoJSON, no transformer, so its record
says both were not evaluated.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Callable, Optional, Sequence

from .closure import check_closure_arguments
from .diagnostics import EncodingError
from .geojson_faces import ELLIPSOIDAL_GEOMETRY, to_geojson_faces
from .geojson_read import read_geojson_faces
from .jsonfg_read import read_jsonfg
from .jsonfg_write import FEATURES, to_jsonfg
from .orientation import PLACE_AXES, resolve_axes
from .transform import dumps


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("input", help="Topo Feature JSON document, or - for stdin")
    parser.add_argument("-o", "--output", help="output file (default: stdout)")
    parser.add_argument("--name", help="collection name (default: from the document)")
    parser.add_argument(
        "--place-axes",
        choices=PLACE_AXES,
        help="axis order of the place CRS (its EPSG order), for orientation; needed "
        "only when it cannot be taken from --crs, and must agree with it",
    )
    parser.add_argument(
        "--no-orientation-check",
        dest="check_orientation",
        action="store_false",
        help="encode shells whose normals do not face away from the material",
    )
    parser.add_argument(
        "--closure",
        action="append",
        metavar="FILE",
        help="Turtle, JSON-LD or N-Triples defining topology the document only "
        "references (repeatable, glob patterns accepted); needs rdflib, --crs and "
        "--closure-crs",
    )
    parser.add_argument(
        "--closure-crs",
        action="append",
        metavar="URI",
        help="the closure's place CRS, which must be --crs; repeat as for --crs",
    )
    parser.add_argument(
        "--accept-rounded-closure",
        action="store_true",
        help="take closure coordinates that look rounded to seven digits",
    )


def _crs(parser: argparse.ArgumentParser, required: bool) -> None:
    written = "" if required else "; used only for the axis order"
    parser.add_argument(
        "--crs",
        action="append",
        required=required,
        metavar="URI",
        help="the place CRS URI; repeat for a compound CRS (horizontal, vertical)"
        + written,
    )


def _one_or_list(uris: Optional[list[str]]):
    return uris[0] if uris and len(uris) == 1 else uris


def _crs_value(args: argparse.Namespace):
    return _one_or_list(args.crs)


def _closure(args: argparse.Namespace) -> dict:
    return {
        "closure": args.closure,
        "closure_crs": _one_or_list(args.closure_crs),
        "accept_rounded_closure": args.accept_rounded_closure,
    }


def _check_axes(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Exit 2, before reading the document, unless the axis order is known and any
    closure is in the document's CRS."""
    try:
        resolve_axes(args.place_axes, _crs_value(args))
        check_closure_arguments(
            args.closure, _crs_value(args), _one_or_list(args.closure_crs)
        )
    except ValueError as exc:
        parser.error(str(exc))


def _run(args: argparse.Namespace, encode: Callable[[dict], dict]) -> int:
    try:
        if args.input == "-":
            doc = json.load(sys.stdin)
        else:
            with open(args.input, encoding="utf-8") as handle:
                doc = json.load(handle)
    except (OSError, ValueError) as exc:
        print(f"cannot read {args.input}: {exc}", file=sys.stderr)
        return 1
    try:
        text = dumps(encode(doc))
    except EncodingError as exc:
        print(f"cannot convert {args.input}: {exc}", file=sys.stderr)
        return 1
    if args.output:
        with open(args.output, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    else:
        sys.stdout.write(text)
    return 0


def topo2jsonfg(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="topo2jsonfg",
        description="Topo Feature solids to JSON-FG 1.0.0 polyhedra, in place.",
    )
    _common(parser)
    _crs(parser, required=True)
    parser.add_argument("--features", choices=FEATURES, default="per-solid")
    args = parser.parse_args(argv)
    _check_axes(parser, args)
    crs = _crs_value(args)
    return _run(
        args,
        lambda doc: to_jsonfg(
            doc,
            crs=crs,
            place_axes=args.place_axes,
            features=args.features,
            name=args.name,
            check_orientation=args.check_orientation,
            **_closure(args),
        ),
    )


def topo2geojson_faces(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="topo2geojson-faces",
        description="Topo Feature solids to per-face GeoJSON (RFC 7946).",
    )
    _common(parser)
    _crs(parser, required=False)
    parser.add_argument(
        "--heights",
        required=True,
        choices=[ELLIPSOIDAL_GEOMETRY],
        help="state that the document's geometry heights are ellipsoidal",
    )
    args = parser.parse_args(argv)
    _check_axes(parser, args)
    return _run(
        args,
        lambda doc: to_geojson_faces(
            doc,
            crs=_crs_value(args),
            place_axes=args.place_axes,
            heights=args.heights,
            name=args.name,
            check_orientation=args.check_orientation,
            **_closure(args),
        ),
    )


def topo_ingest(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="topo-ingest",
        description="JSON-FG polyhedra or per-face GeoJSON back to a Topo Feature "
        "document, with an ingestion record.",
    )
    parser.add_argument("input", help="JSON-FG or GeoJSON document, or - for stdin")
    parser.add_argument("-o", "--output", help="output file (default: stdout)")
    parser.add_argument(
        "--from",
        dest="source",
        choices=["auto", "json-fg", "geojson-faces"],
        default="auto",
        help="the input's encoding (default: JSON-FG when the document has "
        "conformsTo or a place member, otherwise per-face GeoJSON)",
    )
    parser.add_argument("--record", help="write the ingestion record to this file")
    parser.add_argument(
        "--place-axes",
        choices=PLACE_AXES,
        help="JSON-FG: the CRS's axis order, where pyproj cannot look it up",
    )
    parser.add_argument(
        "--tolerance", type=float, help="merge positions closer than this (metres)"
    )
    parser.add_argument("--id-prefix", help="prefix of the ids the reader generates")
    args = parser.parse_args(argv)
    record_holder: dict = {}

    def ingest(doc: dict) -> dict:
        source = args.source
        if source == "auto":
            source = "json-fg" if _looks_like_jsonfg(doc) else "geojson-faces"
        options = {"tolerance": args.tolerance, "id_prefix": args.id_prefix}
        if source == "json-fg":
            result = read_jsonfg(doc, place_axes=args.place_axes, **options)
        else:
            result = read_geojson_faces(doc, **options)
        record_holder["record"] = result.record.to_dict()
        return result.document

    try:
        code = _run(args, ingest)
    except ValueError as exc:
        parser.error(str(exc))
    if code == 0 and args.record:
        with open(args.record, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(dumps(record_holder["record"]))
    return code


def _looks_like_jsonfg(doc: object) -> bool:
    if not isinstance(doc, dict):
        return True  # read_jsonfg reports it
    features = doc.get("features")
    features = features if isinstance(features, list) else [doc]
    return "conformsTo" in doc or any(
        isinstance(f, dict) and "place" in f for f in features
    )


def main_topo2jsonfg() -> None:
    sys.exit(topo2jsonfg())


def main_topo2geojson_faces() -> None:
    sys.exit(topo2geojson_faces())


def main_topo_ingest() -> None:
    sys.exit(topo_ingest())
