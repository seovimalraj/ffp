"""face_fingerprint: the key pairing a stored analysis with a later mesh.

The golden vector is pinned here and in the FAQS backend, which recomputes the
value from stored ``face_details``.
"""

from __future__ import annotations

from copy import deepcopy

from app.machining.fingerprint import face_fingerprint

from .conftest import requires_kernel
from .fixtures import plate_with_hole_pattern

GOLDEN_FACES = [
    {
        "face_id": 2,
        "surface_type": "CYLINDER",
        "area_mm2": 31.4159,
        "centroid": {"x": 1.5, "y": -0.004, "z": 0.0},
    },
    {
        "face_id": 1,
        "surface_type": "PLANE",
        "area_mm2": 100.0,
        "centroid": {"x": 0, "y": 0, "z": 5},
    },
    {"face_id": 3, "surface_type": "OTHER", "area_mm2": 0.005, "centroid": None},
]
GOLDEN_HEX = "6a2cdff33d1bec596b8ced0aef239ff550fd2982bf4526b3f69c17cfd3e9ba24"


def test_golden_vector():
    assert face_fingerprint(GOLDEN_FACES) == GOLDEN_HEX


def test_order_of_input_does_not_matter():
    assert face_fingerprint(reversed(GOLDEN_FACES)) == face_fingerprint(GOLDEN_FACES)


def test_area_change_in_second_decimal_changes_it():
    changed = deepcopy(GOLDEN_FACES)
    changed[1]["area_mm2"] = 100.01
    assert face_fingerprint(changed) != face_fingerprint(GOLDEN_FACES)


@requires_kernel
def test_response_carries_fingerprint_even_without_face_details(analyze, tmp_path):
    payload = analyze(plate_with_hole_pattern(tmp_path), include_face_details=False)
    with_details = analyze(plate_with_hole_pattern(tmp_path), include_face_details=True)
    assert payload["face_details"] is None
    assert payload["face_fingerprint"] == with_details["face_fingerprint"]
    assert payload["face_fingerprint"] == face_fingerprint(with_details["face_details"])


@requires_kernel
def test_same_file_gives_same_fingerprint(analyze, tmp_path):
    path = plate_with_hole_pattern(tmp_path)
    first = analyze(path)["face_fingerprint"]
    assert first
    assert analyze(path)["face_fingerprint"] == first


@requires_kernel
def test_fingerprint_is_the_same_in_imperial_units(analyze, tmp_path):
    path = plate_with_hole_pattern(tmp_path)
    metric = analyze(path)
    imperial = analyze(path, unit_system="imperial")
    assert imperial["face_fingerprint"] == metric["face_fingerprint"]
