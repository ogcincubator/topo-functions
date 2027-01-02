#!/usr/bin/env python3

"""Command-line interface for the topology boundary-block validator."""

from __future__ import annotations

import argparse
import glob
import sys
from pathlib import Path

from .encodings import (
    ENCODINGS,
    TOPO_FEATURE,
    EncodingsNotInstalled,
    NoTopologyError,
    detect_encoding,
    from_encoding,
    has_topology,
    refusal_issues,
    refused_reading,
)
from .loader import from_csdm_json, load_json
from .merge import merge_topology
from .model import errors_only
from .rdf_loader import from_rdf_graph
from .report import to_html_report, to_json_report, to_text_report
from .validator import validate_topology

INPUT_ERROR_EXIT_CODE = 2


def _default_report_path(fixture_path: Path, report_format: str) -> Path:
    """Return the default report output path for a fixture and format."""
    suffix = "html" if report_format == "html" else report_format
    return fixture_path.resolve().parent / "reports" / (
        f"{fixture_path.stem}-validation-report.{suffix}"
    )


def _report_content(
    issues,
    report_format: str,
    source_name: str | None = None,
    reading: dict | None = None,
) -> str:
    """Return report content in the requested format."""
    if report_format == "json":
        return to_json_report(issues, reading=reading)
    if report_format == "html":
        return to_html_report(issues, source_name=source_name, reading=reading)
    return to_text_report(issues, reading=reading)


def _build_parser() -> argparse.ArgumentParser:
    """Build the validator CLI argument parser."""
    parser = argparse.ArgumentParser(
        description=(
            "Validate the topology of Topo Feature / 3D CSDM, JSON-FG (polyhedra) "
            "or per-face GeoJSON documents."
        )
    )
    parser.add_argument("fixture", help="Path to a JSON fixture")
    parser.add_argument("--format", choices=["text", "json", "html"], default="text")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help=(
            "Path to save the report. If omitted, reports are printed to stdout, "
            "except HTML reports, which are saved under tests/reports by default."
        ),
    )
    parser.add_argument(
        "--raw-internal",
        action="store_true",
        help="Input is already in internal points/curves/surfaces/solids format",
    )
    parser.add_argument(
        "--from",
        dest="encoding",
        choices=["auto", *ENCODINGS],
        default="auto",
        help=(
            "The input's encoding (default: detected). json-fg and geojson-faces "
            "need the topo-encodings package."
        ),
    )
    parser.add_argument(
        "--ttl",
        action="append",
        default=[],
        metavar="RDF_FILE",
        help=(
            "TTL or JSON-LD file providing topology for objects referenced but "
            "not defined inline (repeatable, supports glob). Merged with the "
            "fixture's own topology by id; see topo_validator.rdf_loader."
        ),
    )
    parser.add_argument(
        "--extra-observation-curve-source",
        action="append",
        default=[],
        metavar="COLLECTION_NAME",
        dest="extra_observation_curve_sources",
        help=(
            "Additional top-level collection name to treat as an "
            "observation-curve exemption source (repeatable), for fixtures "
            "that cannot be edited to add a `topologyRole: \"nonParticipating\"` "
            "marker. Extends rather than replaces the defaults "
            "('observedVectors', 'vectorObservations') and any marked collections."
        ),
    )
    return parser


def _load_and_validate_fixture(
    fixture_path: Path,
    raw_internal: bool,
    ttl_files: list[str] | None = None,
    extra_observation_curve_sources: list[str] | None = None,
    encoding: str = "auto",
):
    """Load a fixture, adapt it when required, and run topology validation.

    Returns the issues and, for JSON-FG and GeoJSON, how the document was read.
    """
    raw_fixture = load_json(fixture_path)

    if not raw_internal:
        if encoding == "auto":
            encoding = detect_encoding(raw_fixture) or TOPO_FEATURE
        if encoding != TOPO_FEATURE:
            if ttl_files:
                raise ValueError(f"--ttl applies to Topo Feature input, not {encoding}")
            return _read_and_validate(raw_fixture, encoding)

    topology_data = (
        raw_fixture
        if raw_internal
        else from_csdm_json(
            raw_fixture,
            extra_observation_curve_sources=set(extra_observation_curve_sources or []),
        )
    )

    if ttl_files:
        rdf_topologies = [from_rdf_graph(path) for pattern in ttl_files
                           for path in (sorted(glob.glob(pattern)) or [pattern])]
        topology_data = merge_topology(*rdf_topologies, topology_data)

    if not raw_internal and not has_topology(topology_data):
        raise NoTopologyError(
            "no topology found: expected Topo Feature collections (points, edges, "
            "rings, faces, shells, solids), JSON-FG polyhedra or GeoJSON polygons"
        )

    return validate_topology(topology_data), None


def _read_and_validate(document: dict, encoding: str):
    """Validate a JSON-FG or GeoJSON document, or report why it cannot be read."""
    try:
        topology, reading = from_encoding(document, encoding)
    except ValueError as exc:
        if not hasattr(exc, "problems"):  # topo_encodings.EncodingError has them
            raise
        return refusal_issues(exc), refused_reading(encoding)
    return validate_topology(topology), reading


def _resolve_output_path(
    fixture_path: Path,
    report_format: str,
    requested_output_path: Path | None,
) -> Path | None:
    """Return the explicit or default report output path if one should be used."""
    if requested_output_path is not None:
        return requested_output_path

    if report_format == "html":
        return _default_report_path(fixture_path, report_format)

    return None


def _write_or_print_report(content: str, output_path: Path | None) -> None:
    """Write report content to disk when an output path exists; otherwise print it."""
    if output_path is None:
        print(content)
        return

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")
    print(f"Report written to {output_path}")


def main(argv: list[str] | None = None) -> int:
    """Run the validator CLI.

    Args:
        argv: Optional command-line arguments. Uses `sys.argv` when omitted.

    Returns:
        Process exit code. Returns 0 when no errors are found, 1 for validation
        errors, and 2 for CLI/input failures.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.raw_internal and args.encoding != "auto":
        parser.error("--raw-internal and --from cannot be used together")

    fixture_path = Path(args.fixture)
    report_format = args.format

    try:
        issues, reading = _load_and_validate_fixture(
            fixture_path=fixture_path,
            raw_internal=args.raw_internal,
            ttl_files=args.ttl,
            extra_observation_curve_sources=args.extra_observation_curve_sources,
            encoding=args.encoding,
        )
    except (OSError, ValueError, EncodingsNotInstalled) as exc:
        print(f"Input error: {exc}", file=sys.stderr)
        return INPUT_ERROR_EXIT_CODE

    report_content = _report_content(
        issues,
        report_format,
        source_name=fixture_path.name,
        reading=reading,
    )
    output_path = _resolve_output_path(
        fixture_path=fixture_path,
        report_format=report_format,
        requested_output_path=args.output,
    )
    _write_or_print_report(report_content, output_path)

    has_validation_errors = bool(errors_only(issues))
    return 1 if has_validation_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
