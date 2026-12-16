# topo-encodings

Topo Feature solids to JSON-FG 1.0.0 polyhedra and to per-face GeoJSON (RFC 7946), from one strict traversal of solids, shells, faces and rings, and both back to topology with an ingestion record.
Standard library only: no runtime dependencies.
Two optional extras: `crs` (pyproj) lets the writers take the `place` CRS's axis order from the CRS, and `rdf` (rdflib) lets them read [closures](#closures).

This is a second distribution in [`topo-functions`](../README.md), beside `topo-rdf-geojson`; `topo2geojson`'s outputs and `topo_validator` are unchanged by it.
The mapping (what becomes what, what is lost, what is refused) is in [`docs/encodings.md`](docs/encodings.md).

## Installation

```bash
pip install "topo-encodings[crs] @ git+https://github.com/ogcincubator/topo-functions.git#subdirectory=topo-encodings"
```

Without `[crs]`, pyproj is not installed and the caller states the axis order (`place_axes`).

This provides two console scripts, `topo2jsonfg` and `topo2geojson-faces`, and the OGC Building Blocks transforms `topo2jsonfg` and `topo2geojson-faces` in `topo_encodings.transform`.

## Usage

```python
import json

from topo_encodings import EncodingError, to_geojson_faces, to_jsonfg

doc = json.load(open("solid.json"))

jsonfg = to_jsonfg(
    doc,
    crs=[
        "http://www.opengis.net/def/crs/EPSG/0/7850",  # MGA zone 50
        "http://www.opengis.net/def/crs/EPSG/0/5711",  # AHD
    ],
    # place is in the CRS's axis order, taken from crs with pyproj (the crs extra);
    # without it, state it: place_axes="east-north-up" (NZTM: "north-east-up").
)

# Ellipsoidal heights need a transformation from place (here with pyproj and the
# AUSGeoid2020 grid, installed separately); the library itself downloads nothing.
from pyproj import Transformer

to_gda2020 = Transformer.from_crs("EPSG:7850+5711", "EPSG:7843", always_xy=True)
faces = to_geojson_faces(
    doc,
    crs=[  # for the axis order only; solids need a 3D CRS
        "http://www.opengis.net/def/crs/EPSG/0/7850",
        "http://www.opengis.net/def/crs/EPSG/0/5711",
    ],
    transformer=lambda e, n, h: to_gda2020.transform(e, n, h, errcheck=True),
)
```

Orientation is physical (right-hand rule in east, north, up), so both writers need the `place` CRS's axis order; `place` is in the CRS's authority (EPSG) axis order, as JSON-FG coordinates are.
With pyproj the order comes from `crs`, and a stated `place_axes` must agree with it; without pyproj, or for a CRS pyproj cannot look up, `place_axes` is used as stated.
Both writers check that every shell faces away from its solid's material; when every shell is inside out they add `AXIS_ORDER_SUSPECTED`, since coordinates in the other axis order give exactly that.
`check_orientation=False` encodes a defective source as it is.
A CRS without a vertical axis is refused: solids need three dimensions.
A document that cannot be encoded raises `EncodingError`, whose `problems` list every problem found, each with a stable `code`.

### Closures

A document may reference points, edges, rings, faces or shells that it does not define.
Give the files that define them as `closure` (Turtle, JSON-LD or N-Triples; a path, a glob pattern or a list), with the `rdf` extra installed:

```python
jsonfg = to_jsonfg(doc, crs=crs, closure="fabric.jsonld", closure_crs=crs)
```

The output is the same as if the definitions were inline.
An id defined differently in two sources is refused, and so is a closure in another CRS, which the caller states because neither file does.

**Turtle written by rdflib rounds coordinates** to seven significant digits: a northing of 6471542.499 becomes 6471542.
Such files are refused (`CLOSURE_ROUNDED`) unless `accept_rounded_closure=True`; JSON-LD, N-Triples and Turtle decimals keep every digit.
See [`docs/encodings.md`](docs/encodings.md#closures).

### Reading JSON-FG and per-face GeoJSON

```python
from topo_encodings import read_geojson_faces, read_jsonfg

result = read_jsonfg(json.load(open("solid.jsonfg.json")))  # CRS from coordRefSys
result.document          # a Topo Feature document
result.record.to_dict()  # what was read, assumed and derived

to_mga = Transformer.from_crs("EPSG:7843", "EPSG:7850+5711", always_xy=True)
faces = read_geojson_faces(
    json.load(open("solid-faces.geojson")),
    # optional: place from longitude, latitude and ellipsoidal height
    transformer=lambda lon, lat, h: to_mga.transform(lon, lat, h, errcheck=True),
    crs=["http://www.opengis.net/def/crs/EPSG/0/7850",
         "http://www.opengis.net/def/crs/EPSG/0/5711"],
)
```

The readers refuse rather than repair, and write every derivation (vertex merging, shared faces, generated ids, how voids are stored) to the ingestion record.
`parse_jsonfg` and `parse_geojson_faces` give the solids as a `Traversal`, without building a document.
`validate=` takes a function that checks the input against the JSON-FG 1.0.0 schemas and returns error messages; the library has no schemas, so without it the record says the schema was not evaluated.
The mapping, the refusals and the record's format are in [`docs/encodings.md`](docs/encodings.md).

## Tests

```bash
cd topo-encodings
pip install -e ".[test]"
python -m pytest              # the pyproj and rdflib tests are skipped
pip install -e ".[test,crs,rdf]"
python -m pytest              # all of them
```

The tests use synthetic solids and need no network.
