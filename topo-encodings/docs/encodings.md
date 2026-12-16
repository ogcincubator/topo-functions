# Topo Feature encodings: the mapping

This document states how `topo_encodings` turns the solids of a Topo Feature document into JSON-FG 1.0.0 and into per-face GeoJSON, and reads both back: which element becomes which member, what is lost, what is derived, and what is refused.
It is the contract the writers and readers are tested against.

- [Why the mapping is needed](#why-the-mapping-is-needed)
- [Reading the Topo Feature document](#reading-the-topo-feature-document)
- [Closures](#closures)
- [JSON-FG 1.0.0](#json-fg-100)
- [Per-face GeoJSON](#per-face-geojson)
- [Coordinates, CRS and heights](#coordinates-crs-and-heights)
- [What is lost](#what-is-lost)
- [What is refused](#what-is-refused)
- [Transforms and command line](#transforms-and-command-line)
- [Reading JSON-FG](#reading-json-fg)
- [Reading per-face GeoJSON](#reading-per-face-geojson)
- [The ingestion record](#the-ingestion-record)
- [Open questions](#open-questions)

## Why the mapping is needed

JSON-FG and GeoJSON have no topology: a JSON-FG `Polyhedron` repeats the coordinates of every face it bounds, and GeoJSON has no solids at all.
Topo Feature describes solids by references (solids to shells, shells to faces, faces to rings, rings to edges, edges to points), each with an orientation.
The mapping is therefore the only place where the correspondence between the two is stated: which faces make up a shell, which way each face faces in each solid, and what cannot be carried across.

## Reading the Topo Feature document

Both writers read the document through one strict traversal (`topo_encodings.traverse`).

| Topo Feature | Read as |
| :- | :- |
| `points`, `edges`, `rings`, `faces`, `shells`, `solids` | Each a list whose entries are Features or FeatureCollections (both allowed by `topo-feature-multi-collection`, and mixed in one list); every feature is read. |
| Point `place`, `geometry` | 2D or 3D `Point` coordinates; a point used by a solid must be 3D in the coordinate source a writer uses. |
| Edge `topology.references` | `[start, end]`; only straight edges with two points are supported. Features in `edges` that no ring uses (for example observed vectors of a parcel boundary) are not checked. |
| Ring, face, shell, solid `topology.directed_references` | `{"ref", "orientation"}`; a missing `orientation` is `+`. |
| First ring of a face | Its outer boundary; the others are holes. |
| First shell of a solid | Its exterior; the others are voids. |
| Solid `topology.relationships` | Kept unchanged (for example the link to a containing parcel). |
| Solid `properties.name` | Kept. |
| Point `properties.ptQualityMeasure` | Read as metres at 95 % confidence; used for each solid's or face's `ptQualityMeasure`. |

### Orientation

A face's loop of points is traversed as the face is used *in a solid*: the ring's orientation in its face, the face's orientation in its shell, and the shell's orientation in its solid all apply.
The shell's orientation matters for voids.
As `topo-solid`'s description specifies, a void shell is stored with its faces pointing out of the region it encloses and is referenced from the solid with `-`, so that in the solid its faces point into the void, away from the material.
This is the point raised in [#3](https://github.com/ogcincubator/topo-functions/issues/3): `topo_validator`'s loader does not read that orientation.

A face shared by two solids appears once in each, in that solid's orientation, so its two uses face opposite ways.

### Physical orientation

A face's outward side is physical: it is given by the right-hand rule in east, north, up, whatever the order of the `place` CRS's axes.
So a ring's order of points does not change when the same solid is given in a CRS with the other axis order, such as MGA (east-north) and NZTM (north-east); only each point's coordinates are swapped.
Applied to a north-east-up CRS's coordinates as stored, the right-hand rule gives the opposite side, because that system is left-handed; the writers therefore need the axis order (see [Axis order](#coordinates-crs-and-heights)).

JSON-FG 1.0.0 states its orientation requirements for a right-handed Cartesian system: every face normal points away from the solid's material, outward on an exterior shell and into the void on a void shell.
That is the same reading, so JSON-FG coordinates are written in the CRS's axis order with the rings in the source's order, unchanged.

### Orientation check

Both writers check, in east, north, up, that each exterior shell's faces enclose a positive volume and each void's a negative one, after the ring, face and shell orientations are composed, so every normal points away from the material (`topo_encodings.orientation`).
A shell that fails is refused (`SHELL_INSIDE_OUT`), as is a shell enclosing no volume (`SHELL_WITHOUT_VOLUME`).
The check catches data written for the other reading of orientation, coordinates that are not in the axis order used, and defects such as a void reversed twice.
Coordinates in the other axis order turn every shell inside out, so when every shell fails with `SHELL_INSIDE_OUT` the writers add `AXIS_ORDER_SUSPECTED`: the check cannot tell a solid reversed throughout from swapped axes, and says so rather than guess.

`check_orientation=False` (library) or `--no-orientation-check` (command line) skips the check, to encode a source whose defect should be shown rather than refused; the defect is then carried into the encoding as it is.
The Building Blocks transforms always check.
Nothing is ever repaired.

## Closures

A document may reference topology it does not define, such as a point and edge fabric shared by several documents.
A *closure* is the files that define it: the graph of referenced objects, what `topo_validator` takes as `--ttl` and `topo2geojson` as `ttl`.
(The word is not used here for closing an open shell, which is never done.)

`closure` is a path, a glob pattern, or a list of either, to Turtle, JSON-LD or N-Triples in the vocabulary the registers' contexts map Topo Feature to.
Reading it needs rdflib (the `rdf` extra).
The definitions the document's solids reach are added to it before the traversal (`topo_encodings.resolve_closure`), so the encoding, and every refusal, is the same as if they were inline.

| RDF | Read as |
| :- | :- |
| A `geojson:Feature` with `geojson:topology` of type `topo:Edge` (or `geojson:LineString`), with `topo:relatedFeatures` or `geojson:relatedFeatures` | An edge |
| One of type `topo:Ring`, `topo:Face` or `topo:Shell`, with `topo:directedReferences` of `topo:ref` and `topo:orientation` | A ring, face or shell; a missing orientation is `+` |
| One without topology, with `dct:spatial` or `geojson:geometry` | A point's `place` or `geometry` |
| Its other properties, such as a point's quality measure | Not read, so a solid or face that uses a point from a closure has `ptQualityMeasure: null` |
| A bare `a geojson:Feature` (the existence stubs of a SHACL closure), or a topology without references | Not a definition; a reference to it is a `MISSING_REFERENCE` |
| `topo:Solid` | Compared with the document's, but never added: a closure's own solids are not encoded |

- **Nothing overrides.**
  An id defined in the document and in the closure, or twice in the closure, must have the same type, references, orientations and coordinates in each (`CLOSURE_CONFLICT` otherwise), whether or not a solid uses it.
  Coordinates are equal at 12 significant digits; `place` and `geometry` are compared where both definitions have them, and closure files may complete each other.
  `topo_validator` merges by id with the later source winning, so a pair of files it accepts may be refused here.
- **One CRS.**
  Neither a Topo Feature document nor a closure states its CRS, and equal coordinates in two MGA zones are different places, so a closure needs both `crs` and `closure_crs`, and they must be the same CRS (compared as authority and code, so `EPSG:7850` and its OGC URI match); nothing is converted.
- **Ids.**
  A prefixed id in the document (`eg:p1`) is expanded by the prefixes of its inline `@context`; a context given as a URL is not fetched.
  Ids from the closure are written as the document spells them, and otherwise in full.
- **Offline.**
  A JSON-LD closure that refers to a remote context is refused (`CLOSURE_REMOTE_CONTEXT`).

### Rounded closures

rdflib writes an `xsd:double` in Turtle with seven significant digits, so a Turtle file it produced, such as a register's uplifted examples, has a northing of 6471542.499 as `6.471542e+06` and a longitude of 115.994191610 as `1.159942e+02`.
That is half a metre and about a metre lost, with nothing in the file to say so.
A Turtle file is therefore taken as rounded when no double in it has more than seven significant digits, and a coordinate in use whose seventh digit is worth more than 1 mm (or 1e-8 degrees) is then refused (`CLOSURE_ROUNDED`).
Coordinates that happen to need no more digits are refused as well, because the file cannot tell them apart.
`accept_rounded_closure=True` (`--accept-rounded-closure`) takes them as they are.
JSON-LD, N-Triples and Turtle decimals (`6471542.499`, without an exponent) keep every digit.

## JSON-FG 1.0.0

`to_jsonfg(doc, *, crs, place_axes=None, features="per-solid", name=None, derived_from=None, check_orientation=True, closure=None, closure_crs=None, accept_rounded_closure=False)`; OGC 21-045r1, conformance classes core and polyhedra.

| Topo Feature | JSON-FG |
| :- | :- |
| The document | A `FeatureCollection` with `conformsTo` (core and polyhedra), `coordRefSys` (the `crs` given by the caller), `geometryDimension: 3`, `name` and, when given, `derivedFrom`. No `featureType` is written, which would bring in the types-schemas class. |
| A solid (`features="per-solid"`) | A `Feature` with the solid's `id`, `time: null`, its `Polyhedron` in `place`, and `geometry: null` (JSON-FG allows only GeoJSON geometry types in `geometry`). A solid has no temporal extent. `time` is written as `null` **temporarily**: 1.0.0 requires neither `time` nor `place` (a deliberate simplification after the 2024 feedback in [ogc-feat-geo-json#128](https://github.com/opengeospatial/ogc-feat-geo-json/issues/128)), but the OGC Building Blocks JSON-FG `feature` block (based on JSON-FG 0.1.1) still requires `time`; the member is to be dropped once the blocks follow 1.0.0. |
| All solids (`features="multi"`) | One `Feature` with the document's `id`, `time: null` and a `MultiPolyhedron` in `place`. |
| A shell | One element of the `Polyhedron`'s coordinates, the exterior first. |
| A face | One polygon of its shell, its rings closed (the first position repeated at the end), in the face's orientation in the solid: its normal points away from the material. |
| A point | Its `place` coordinates, unchanged, in the CRS's axis order. |
| Solid `name` | `properties.name`. |
| Points' `ptQualityMeasure` | `properties.ptQualityMeasure`: the largest of the solid's points, or `null` if any point has none. |
| Shells | `properties.shells`: `[{"id", "role" ("exterior" or "void"), "faces" (count)}]`. |
| Solid `relationships` | `properties.relationships`, unchanged, when the solid has any. |

With `features="multi"`, the per-solid properties are listed in `properties.solids`, each with the solid's `id`.

## Per-face GeoJSON

`to_geojson_faces(doc, *, crs=None, place_axes=None, transformer=None, heights=None, decimals=(9, 4), name=None, derived_from=None, check_orientation=True, closure=None, closure_crs=None, accept_rounded_closure=False)`; RFC 7946.

The output is a view of the faces, not a solid, and does not claim to be one.
It is a separate encoding from `topo2geojson`'s, whose outputs are unchanged.

| Topo Feature | GeoJSON |
| :- | :- |
| The document | A `FeatureCollection` with `name` and, when given, `derivedFrom`. |
| A face, as used in a solid | A `Feature` with the face's `id` and a `Polygon` in longitude, latitude and ellipsoidal height. A face used by two solids gives two features with the same `id`. |
| The solid, shell and shell's role | `properties.solid`, `properties.shell`, `properties.shellRole` (`"exterior"` or `"void"`). |
| The face's orientation in the solid | `properties.orientationInSolid` (`"+"` or `"-"`). |
| Points' `ptQualityMeasure` | `properties.ptQualityMeasure`: the largest of the face's points, or `null`. |
| The face's outward direction | `properties.outwardNormal`: the outward unit normal (Newell's method), computed from `place` and given as east, north, up, rounded to 9 decimals. |
| Ring winding | RFC 7946 section 3.1.6: exterior counter-clockwise and holes clockwise in longitude and latitude. `properties.reversedForRfc7946` says whether the face's rings were reversed for it. |

### Winding

A face whose outward normal points down is reversed, all its rings together, so the relation between its exterior and its holes stays as the source has it.
A vertical face (the normal's vertical component at most 1e-6, a tilt of about 0.00006°) is left as it is: its winding in longitude and latitude is undefined.
Both decisions come from the normal in `place`, not from the rings' area in longitude and latitude, because for a wall that area comes only from rounding the coordinates.
This assumes that `place` is in a conformal projection, so that a face facing up is counter-clockwise in longitude and latitude.

## Coordinates, CRS and heights

- **One coordinate source per document.**
  JSON-FG is written from `place`; every point must have `place`, so CRSs are never mixed.
  Points that no solid uses may be 2D.
- **The CRS is stated by the caller.**
  A Topo Feature document does not give its `place` CRS in a form JSON-FG can use, so `crs` (a URI, or a list of URIs for a compound CRS such as MGA zone 50 with AHD) is required and written as `coordRefSys`, once, on the collection: JSON-FG 1.0.0 allows `coordRefSys` only in the root object (Requirement 12, `/req/core/same-crs`), so features and `place` never carry one.
- **Axis order.**
  `place` coordinates are in the CRS's authority (EPSG) axis order, as JSON-FG coordinates are (`/req/core/axis-order`): east-north for some projections (MGA), north-east for others (NZTM).
  JSON-FG coordinates are written unchanged, in that order.
  Both writers need the order for the [orientation check](#orientation-check) and the per-face normals: orientation is [physical](#physical-orientation), and a north-east-up system is left-handed.
  With pyproj installed (the `crs` extra), it is taken from `crs`: the first two axes must be horizontal (east, north, west or south), followed by up; for a compound CRS the URIs' axes are read in turn.
  A CRS without a vertical axis (MGA zone 50 alone, say) is refused, with or without `place_axes`: solids need three dimensions, and JSON-FG polyhedra a 3D CRS (`/req/polyhedra/coordinates` B).
  `OGC:CRS84h` (longitude, latitude, ellipsoidal height) is known without pyproj.
  `place_axes` (one of the eight orders such as `east-north-up` or `north-east-up`) is needed only without pyproj, or for a CRS pyproj cannot look up (a local grid, say); when the CRS is known, a `place_axes` that differs from its order is refused, because the coordinates or the CRS would then be wrong.
  The per-face writer takes `crs` only for the axis order and does not write it.
- **Ellipsoidal heights for GeoJSON.**
  RFC 7946 positions carry height above the ellipsoid.
  The per-face writer takes positions from a `transformer` the caller supplies (called with each point's `place` in the CRS's axis order, returning longitude, latitude and ellipsoidal height), or from `geometry` when the caller states that its heights are ellipsoidal (`heights="ellipsoidal-geometry"`).
  It never assumes heights are ellipsoidal, and it does not download geoid grids.
- **Rounding.**
  JSON-FG coordinates are not rounded.
  GeoJSON longitude and latitude are rounded to 9 decimals (about 0.1 mm) and heights to 4, by default.

## What is lost

- Edges and rings as features, and the ids of faces and rings in JSON-FG (a `Polyhedron` has no ids below the feature; the shells' ids are kept in `properties.shells`).
- Point ids and point properties, except `ptQualityMeasure`, which is summarised per solid or face.
- Solid properties other than `name` (for example a stored `volume`).
- Features other than solids and the points, edges, rings, faces and shells they use, including parcels' own 2D boundaries; a solid's link to its parcel is kept in `relationships`.
- The document's other members.
- In GeoJSON, the shell structure as geometry: faces are separate features, grouped only by their properties.

## What is refused

Every problem found is reported together, as an `EncodingError` listing a stable code, a message and the feature id for each.

| Code | Meaning |
| :- | :- |
| `NOT_A_DOCUMENT` | The input is not a JSON object. |
| `BAD_COLLECTION` | A topology key is not a list, or an entry in it is neither a Feature nor a FeatureCollection with a `features` list. |
| `MISSING_ID`, `DUPLICATE_ID` | A feature has no id, or an id is used twice. |
| `BAD_POINT` | A point's `place` or `geometry` is present but not a 2D or 3D `Point`. |
| `BAD_REFERENCES`, `BAD_ORIENTATION` | A directed reference has no `ref`, or an orientation other than `+` or `-`. |
| `MISSING_REFERENCE` | A reference does not resolve in the collection it should (for example a solid referencing a face). |
| `CLOSURE_UNREADABLE`, `CLOSURE_REMOTE_CONTEXT` | A closure file is missing or cannot be parsed, or refers to a context that would have to be downloaded. |
| `CLOSURE_CONFLICT` | An id is defined differently in two sources. |
| `CLOSURE_ROUNDED` | A closure's coordinate looks rounded to seven significant digits. |
| `EMPTY_TOPOLOGY` | A solid with no shells, a shell with no faces, or a face with no rings. |
| `EDGE_NOT_STRAIGHT` | A ring uses an edge that is not `[start, end]` (curved or multi-point edges). |
| `RING_TOO_SHORT`, `RING_NOT_CONNECTED`, `RING_NOT_CLOSED` | A ring with fewer than three edges, or whose edges do not form one closed loop. |
| `POINT_WITHOUT_PLACE`, `POINT_WITHOUT_GEOMETRY` | A point lacks the coordinate source the writer needs. |
| `POINT_NOT_3D` | A point a solid uses is 2D. |
| `NO_SOLIDS` | The document has no solids. |
| `NO_HEIGHT_SOURCE`, `TWO_HEIGHT_SOURCES` | Per-face GeoJSON was asked for with neither, or both, of a transformer and a stated height source. |
| `TRANSFORM_FAILED` | The caller's transformer raised, or did not return three finite numbers, for a point. |
| `DEGENERATE_FACE` | A face has no area, so it has no normal. |
| `SHELL_INSIDE_OUT` | In east, north, up, an exterior shell's normals point into the solid, or a void's into the material. |
| `SHELL_WITHOUT_VOLUME` | A shell encloses no volume. |
| `AXIS_ORDER_SUSPECTED` | Every shell is inside out: the solids are reversed throughout, or `place` is not in the axis order used. Added after the `SHELL_INSIDE_OUT` problems, with no `id`. |

A missing or empty `crs`, an unknown `features`, `heights` or `place_axes` value, no axis order (neither a `crs` pyproj can look up nor `place_axes`), a `place_axes` that differs from the CRS's, and a CRS whose axes are not two horizontal ones and up are wrong arguments and raise `ValueError` (exit status 2 on the command line); its subclass `CrsError` gives a `code`: `CRS_UNKNOWN`, `CRS_NOT_3D`, `CRS_AXES` or `CLOSURE_CRS` (the closure's CRS is not the document's).
A closure without both CRSs, or without rdflib installed, is a wrong argument too.

Not supported, and so refused or not produced:

- JSON-FG prisms (`Prism`, `MultiPrism`): Topo Feature has no extrusion concept, so the writers produce polyhedra only.
- Curved edges (`EDGE_NOT_STRAIGHT`); `topo2geojson` renders arcs and splines for its own outputs.

## Transforms and command line

The OGC Building Blocks transforms follow the same plugin convention as `topo2geojson`, in module `topo_encodings.transform`:

| Transform | Output | `metadata` |
| :- | :- | :- |
| `topo2jsonfg` | JSON-FG | `crs` (required), `place_axes` (without pyproj), `features`, `name` |
| `topo2geojson-faces` | GeoJSON | `crs` or `place_axes` (one required, for the axis order), `heights: ellipsoidal-geometry` (required), `name` |

Both declare their output as `application/geo+json`, as OGC 21-045r1's profile examples do: a JSON-FG document is also a GeoJSON document, and its `conformsTo` says it is JSON-FG.
`application/vnd.ogc.fg+json` (OGC testbeds) and `application/fg+json` (a possible registered form) are not used while neither is registered.

Both also take `ttl` (the closure's files, as for `topo2geojson`; a relative path is also looked for in the host's working directory), `closure_crs` (required with it) and `accept_rounded_closure`; a register then installs `topo-encodings[crs,rdf]`.

A register has no geoid grid, so `topo2geojson-faces` in a register needs `geometry` heights that are ellipsoidal.

A register installs only this distribution, with the `crs` extra so that the axis order comes from `crs` (the extra in a `pip:` line is untried in a register build):

```yaml
plugins:
  transforms:
    - pip: topo-encodings[crs] @ git+https://github.com/ogcincubator/topo-functions.git#subdirectory=topo-encodings
      modules:
        - topo_encodings.transform
```

```yaml
transforms:
  - id: Solids-as-JSON-FG
    description: JSON-FG polyhedra for the solids
    type: topo2jsonfg
    metadata:
      crs:
        - http://www.opengis.net/def/crs/EPSG/0/7850
        - http://www.opengis.net/def/crs/EPSG/0/5711
```

The command-line tools write to standard output or `-o`, and exit with 1 (and the problems on standard error) when a document cannot be encoded:

```bash
topo2jsonfg solid.json --crs http://www.opengis.net/def/crs/EPSG/0/7850 \
    --crs http://www.opengis.net/def/crs/EPSG/0/5711 -o solid.jsonfg.json
topo2geojson-faces solid.json --crs http://www.opengis.net/def/crs/EPSG/0/7850 \
    --crs http://www.opengis.net/def/crs/EPSG/0/5711 \
    --heights ellipsoidal-geometry -o solid-faces.geojson
topo-ingest solid.jsonfg.json --record solid.record.json -o solid.json
```

Both writers take a [closure](#closures) with `--closure FILE` (repeatable) and `--closure-crs URI` (repeated as `--crs` is).

`topo-ingest` reads JSON-FG, or per-face GeoJSON (`--from geojson-faces`, or detected when the document has neither `conformsTo` nor `place`), back to a Topo Feature document and writes the [ingestion record](#the-ingestion-record) to `--record`.
It has no schema validation and, for GeoJSON, no transformer, so its record says neither was evaluated; `--tolerance` merges positions closer than it (metres), `--place-axes` states a JSON-FG CRS's axis order where pyproj cannot look it up, and `--id-prefix` starts the ids it generates.

## Reading JSON-FG

`read_jsonfg(doc, *, validate=None, place_axes=None, tolerance=None, id_prefix=None)` gives an `Ingested` (`document`, `record`); `parse_jsonfg`, with the same arguments, gives a `Parsed` whose `traversal` holds the solids as the writers see them, and whose `to_document()` builds the Topo Feature document.
A validator can use the traversal without building a document.

| JSON-FG | Topo Feature |
| :- | :- |
| A feature's `place` `Polyhedron` | A solid; its id is the feature's `id` |
| A `MultiPolyhedron` | One solid per polyhedron; ids and properties from `properties.solids[]` when it has one entry per polyhedron, otherwise generated |
| The first shell | The exterior: faces stored as given, the shell referenced with `+` |
| Each further shell | A void: in JSON-FG its faces point into the void, away from the material; they are stored reversed, pointing out of the region the void encloses, and the shell is referenced with `-`, as `topo-solid` specifies |
| `properties.shells[]` | The shells' ids, when it matches the polyhedron (one entry per shell, roles and face counts agreeing); otherwise ignored, and the record says so |
| A polygon | A face; its rings, the first the outer one, without the closing position |
| A position | A point's `place`, as given; `geometry` is left unset |
| Consecutive positions | An edge, one per pair of points whichever way it is used |
| `properties.name`, `properties.relationships` | Kept on the solid |
| `properties.ptQualityMeasure` | Recorded: it summarises the solid, so it is not spread to points, and per-vertex planarity cannot be tested after reading |

**The CRS.**
The CRS of `place` is the root object's `coordRefSys` (a bare Feature's counts as the root); it may be a URI, a list for a compound CRS, or objects with `href`.
Without one, positions with three coordinates are in `OGC:CRS84h`, as JSON-FG 1.0.0 specifies (8.4); the record says the CRS was defaulted, and longitudes or latitudes out of range are refused (`COORDINATES_OUT_OF_RANGE`), since they mean a projected document that lost its `coordRefSys`.
The axis order comes from the CRS as for the writers, or from `place_axes` where pyproj cannot look it up; coordinates are not converted.

**Points.**
Positions that are equal are one point.
With `tolerance` (metres; geocentric for a geographic CRS, the CRS's own units, metres for MGA, for a projected one), a position joins the one point within it; a position within it of two points is refused (`MERGE_AMBIGUOUS`), rather than chained, and two consecutive positions that become one point make a degenerate edge (`DEGENERATE_EDGE`).

**Faces used by two solids.**
The same cycle of points (the outer ring and every hole) in another solid is the same face.
Used the other way round, it is the normal shared face; used the same way, it cannot face away from both materials, and it is kept as it is and noted, never corrected.
The same face twice in one shell is refused (`DUPLICATE_FACE`).

**Ids.**
The reader generates the ids the source does not give, numbered in reading order, as `<prefix>point-1`, `edge-1`, `ring-1`, `face-1`, `shell-1` and `solid-1`; the prefix defaults to `urn:topo-encodings:ingest:<first solid id>:`, so they are IRIs, and a generated id that equals one the source gives is refused (`ID_COLLISION`); give `id_prefix` then.

**Refused**, every problem together, as `EncodingError`:

| Code | Meaning |
| :- | :- |
| `NOT_A_DOCUMENT`, `BAD_COLLECTION` | Not an object; not a FeatureCollection with `features`, or a feature that is not an object |
| `NOT_JSONFG` | No `conformsTo` and no `place` anywhere: plain GeoJSON |
| `SCHEMA_INVALID` | The `validate` function returned errors |
| `CONFORMANCE_UNDECLARED` | No `conformsTo`, or one without the core and polyhedra classes (`/req/core/metadata`, `/req/polyhedra/metadata`); other classes are recorded, not refused |
| `NESTED_CRS` | `coordRefSys` on a feature in a collection, or inside `place` (`/req/core/same-crs`); never converted |
| `MEMBER_NOT_ALLOWED` | `conformsTo` on a feature in a collection; `conformsTo` or `measures` inside `place` |
| `BAD_CRS`, `CRS_UNKNOWN`, `CRS_NOT_3D`, `CRS_AXES`, `AXIS_ORDER_CONFLICT` | A `coordRefSys` that is not a URI, list or `href`; one that cannot be looked up and no `place_axes`; one without a vertical axis; axes other than two horizontal and up; a `place_axes` that differs from the CRS's |
| `COORDINATES_OUT_OF_RANGE` | No `coordRefSys`, and positions that are not longitudes and latitudes |
| `POLYHEDRON_IN_GEOMETRY` | A polyhedron or prism in `geometry`, which allows only GeoJSON types |
| `UNSUPPORTED_GEOMETRY`, `NO_SOLIDS` | A `place` other than `Polyhedron` or `MultiPolyhedron` (prisms are not supported); no polyhedron in any `place` |
| `BAD_GEOMETRY`, `POINT_NOT_3D`, `RING_NOT_CLOSED`, `RING_TOO_SHORT` | Malformed coordinates; a position with two coordinates; a ring that does not end where it starts; under three points |
| `MERGE_AMBIGUOUS`, `DEGENERATE_EDGE`, `DUPLICATE_FACE`, `DUPLICATE_ID`, `ID_COLLISION` | As above |

Ignored and recorded: `time`, a GeoJSON `geometry` fallback beside the polyhedron, and features without `place`.

## Reading per-face GeoJSON

`read_geojson_faces(doc, *, validate=None, transformer=None, crs=None, place_axes=None, tolerance=None, id_prefix=None)` and `parse_geojson_faces` read what `to_geojson_faces` writes.
GeoJSON has no solids, so shells and solids are rebuilt only when every feature has the per-face profile's properties (`solid`, `shell`, `shellRole`, `orientationInSolid`, `outwardNormal`); the profile has no URI yet, so it is recognised by them, and the record says so.
Without them the result is faces only, with their rings as given.

- **Orientation.** Each face's 3D orientation is restored from `reversedForRfc7946`, checked against `outwardNormal` (`ORIENTATION_CONFLICT` when they disagree), or, without the flag, from `outwardNormal` alone, comparing it with the rings' normal in east, north, up at the face (`ORIENTATION_UNKNOWN` when they are nearly perpendicular).
- **Shells and solids.** Faces are grouped by `properties.solid` and `shell`; each solid needs exactly one exterior shell (`BAD_SHELL_ROLES` otherwise), which comes first; voids are stored as for JSON-FG.
- **Ids.** A face's `id`, and the solid and shell ids, are kept; a face id used by two solids declares that they share it, and the same id with other rings is refused (`FACE_ID_CONFLICT`).
- **Coordinates.** Positions are WGS 84 longitude, latitude and ellipsoidal height (RFC 7946 §4) and go into each point's `geometry`; `place` is filled only through a `transformer` the caller gives (longitude, latitude, height to `place` in `crs`, whose axis order, or `place_axes`, is recorded). `tolerance` is geocentric, in metres.
- **Refused:** a `crs` member (`CRS_MEMBER`, removed by RFC 7946 §4), geometry other than `Polygon` (`UNSUPPORTED_GEOMETRY`), positions without height (`POINT_NOT_3D`), a face without area (`DEGENERATE_FACE`), a malformed `outwardNormal` (`BAD_PROFILE`), a transformer that fails (`TRANSFORM_FAILED`), and the ring and merging problems as for JSON-FG.

## The ingestion record

`IngestionRecord.to_dict()` gives the record as JSON:

```json
{
  "encoding": "json-fg",
  "conformsTo": ["http://www.opengis.net/spec/json-fg-1/1.0/conf/core", "…/polyhedra"],
  "schema": "valid",
  "crs": {
    "value": ["http://www.opengis.net/def/crs/EPSG/0/7850", "http://www.opengis.net/def/crs/EPSG/0/5711"],
    "source": "declared",
    "axisOrder": "east-north-up",
    "axisOrderSource": "crs"
  },
  "derivations": [
    {"kind": "void-storage", "detail": "…"},
    {"kind": "vertex-merging", "detail": "…", "tolerance": 0.001, "merged": 4, "largestDisplacement": 0.001}
  ],
  "generatedIds": {"prefix": "urn:topo-encodings:ingest:cube:", "point": 8, "edge": 12, "ring": 6, "face": 6},
  "ignored": ["time"],
  "notEvaluated": ["per-point ptQualityMeasure (JSON-FG has one per solid)"]
}
```

| Member | Values |
| :- | :- |
| `encoding` | `json-fg` or `geojson-faces` |
| `schema` | `valid`, `invalid` (then the read was refused) or `not evaluated` (no `validate`) |
| `crs.source` | `declared` (the document's `coordRefSys`), `defaulted` (`OGC:CRS84h`), `given` (the caller's `crs`, for GeoJSON's `place`) or `none` |
| `crs.axisOrderSource` | `crs`, `place_axes` or `default` |
| `derivations[].kind` | `void-storage`, `vertex-merging`, `tolerance-units`, `shared-face`, `shared-face-same-direction`, `ptQualityMeasure`, and for GeoJSON `positions-crs`, `per-face-profile`, `faces-only` and `orientation`; each has a `detail` for people, and some have values |
| `generatedIds` | The prefix, and how many ids of each kind were generated |
| `ignored`, `notEvaluated` | Members not read, and what the reader could not evaluate |

## Open questions

- **Orientation in Topo Feature.**
  `topo-solid`'s description does not yet say that orientation is physical; this library reads it so, as JSON-FG does.
  `topo_validator` computes a solid's signed volume from `place` as stored, so it would find a correct solid in a north-east-up CRS inside out.
  Nor does a Topo Feature document state its `place` CRS, or that `place` is in that CRS's axis order, so the axis order comes from the caller's `crs`; proposed upstream are both statements, so that software can take the order from the document.
