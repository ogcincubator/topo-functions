"""The valid reference solids that this repository's tests use pass the validator.

They are copies of topo-feature's examples. ``tests/cube-with-void.json`` once kept an
error that topo-feature had corrected (a void reversed twice), and nothing reported it.
"""

import json
from pathlib import Path

import pytest

from topo_validator.loader import from_csdm_json
from topo_validator.model import errors_only
from topo_validator.validator import validate_topology

TESTS_DIR = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "path",
    [
        "cube-with-void.json",
        "topo_validator/fixtures/4-unit-up-down.json",
        "topo_validator/fixtures/cube.json",
        "topo_validator/fixtures/tetrahedron.json",
    ],
)
def test_reference_solid_is_valid(path):
    document = json.loads((TESTS_DIR / path).read_text(encoding="utf-8"))
    data = from_csdm_json(document)

    assert data["solids"]
    assert errors_only(validate_topology(data)) == []
