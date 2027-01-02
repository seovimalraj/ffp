"""Every face not already part of a feature is named as milled or turned."""

from __future__ import annotations

from . import fixtures
from .conftest import requires_kernel

pytestmark = requires_kernel


def _counts(result):
    return {group["type"]: group["count"] for group in result["machined_faces"]}


class TestMilledFaces:
    def test_a_block_splits_into_flat_faces_and_flat_sides(self, analyze, step_dir):
        result = analyze(fixtures.block_with_pocket(step_dir))
        # Top and bottom, and the four sides. The pocket's faces belong to it.
        assert _counts(result) == {"flat_face_milled": 2, "flat_side_milled": 4}

    def test_a_face_is_never_both_in_a_feature_and_machined(self, analyze, step_dir):
        result = analyze(fixtures.block_with_pocket(step_dir))
        in_pocket = set(result["features"]["pockets"][0]["face_ids"])
        machined = {i for group in result["machined_faces"] for i in group["face_ids"]}
        assert not in_pocket & machined
        assert len(in_pocket | machined) == sum(result["topology"]["faces_per_solid"])

    def test_rounded_outside_corners_are_convex_profile_edges(self, analyze, step_dir):
        result = analyze(fixtures.filleted_block(step_dir))
        assert _counts(result) == {
            "flat_face_milled": 2,
            "flat_side_milled": 4,
            "convex_profile_edge_milled": 4,
        }

    def test_a_rounded_inside_corner_is_a_concave_fillet(self, analyze, step_dir):
        result = analyze(fixtures.angle_bracket_with_inner_fillet(step_dir))
        assert _counts(result)["concave_fillet_edge_milled"] == 1

    def test_a_part_that_is_not_round_has_no_turned_faces(self, analyze, step_dir):
        result = analyze(fixtures.plate_with_boss(step_dir))
        assert not [t for t in _counts(result) if t.startswith("turn_")]


class TestTurnedFaces:
    def test_a_stepped_shaft_is_all_turned(self, analyze, step_dir):
        result = analyze(fixtures.stepped_shaft(step_dir))
        assert _counts(result) == {"turn_diameter": 3, "turn_face": 4}

    def test_a_flat_along_a_shaft_is_milled(self, analyze, step_dir):
        result = analyze(fixtures.shaft_with_a_flat(step_dir))
        # What is left of the diameter is an arc, which turning alone cannot cut.
        assert _counts(result) == {"turn_face": 2, "flat_milled": 1, "circular_milled": 1}

    def test_a_taper_is_turned_with_the_diameters(self, analyze, step_dir):
        result = analyze(fixtures.shaft_with_a_chamfered_end(step_dir))
        assert _counts(result) == {"turn_diameter": 2, "turn_face": 2}

    def test_a_turned_chamfer_still_counts_as_a_turned_diameter(self, analyze, step_dir):
        result = analyze(fixtures.chamfered_disc(step_dir))
        assert result["features"]["chamfers"]
        # The chamfer is cut in the turning pass, so it is timed with it too.
        assert _counts(result) == {"turn_diameter": 2, "turn_face": 2}

    def test_one_large_arc_does_not_make_a_part_round(self, analyze, step_dir):
        result = analyze(fixtures.arm_with_a_curved_end(step_dir))
        assert not [t for t in _counts(result) if t.startswith("turn_")]

    def test_a_stepped_part_with_a_square_flange_is_still_turned(self, analyze, step_dir):
        result = analyze(fixtures.stepped_shaft_with_a_square_flange(step_dir))
        assert _counts(result)["turn_diameter"] == 3
