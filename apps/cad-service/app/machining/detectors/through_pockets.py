"""Through pocket detection.

An opening that goes right through a wall of material has no floor, so the
floor-based pass in :mod:`.pockets` cannot see it. It is recognised from its
rims instead: a loop inside one planar face, walls running straight from it, and
every wall ending on a loop inside the face on the far side.

Deliberately narrow: openings that end on a curved face, or whose walls are
filleted, chamfered, stepped or free-form, are not reported.
"""

from __future__ import annotations

import math
from typing import List, Optional, Set, Tuple

from ..config import MachiningConfig
from ..records import CYLINDER, PLANE, FaceRecord, ShapeModel
from ..vectors import Vec, add, dot, is_parallel, is_perpendicular, scale
from .pockets import PocketCandidate
from .shared import bbox_corners, min_corner_radius, planar_dimensions_from_corners


class ThroughPocketDetector:
    """Finds openings that pass right through the part."""

    def __init__(self, config: MachiningConfig):
        self.config = config

    def find_candidates(self, model: ShapeModel) -> List[PocketCandidate]:
        candidates: List[PocketCandidate] = []
        seen: Set[frozenset] = set()
        for face in sorted(model.faces.values(), key=lambda f: f.id):
            if face.surface_type != PLANE or face.normal is None:
                continue
            for loop in self._inner_loops(model, face):
                walls = self._walls_of(model, face, loop)
                # Each opening has two rims; report it from the first one met.
                key = frozenset(w.id for w in walls)
                if key in seen:
                    continue
                candidate = self._evaluate(model, face, walls)
                if candidate is not None:
                    seen.add(key)
                    candidates.append(candidate)
        return candidates

    def _inner_loops(self, model: ShapeModel, face: FaceRecord) -> List[List[int]]:
        """The edge loops inside a face, as opposed to its outer boundary."""
        if not face.outer_edge_ids:
            return []
        pending = {
            e for e in face.edge_ids
            if e not in face.outer_edge_ids and not model.edges[e].is_seam
        }
        loops: List[List[int]] = []
        while pending:
            first = min(pending)
            pending.remove(first)
            loop = [first]
            ends = list(self._ends(model, first))
            grew = True
            while grew:
                grew = False
                for edge_id in sorted(pending):
                    found = self._ends(model, edge_id)
                    if any(self._same_point(a, b) for a in ends for b in found):
                        pending.remove(edge_id)
                        loop.append(edge_id)
                        ends.extend(found)
                        grew = True
            loops.append(loop)
        return loops

    def _ends(self, model: ShapeModel, edge_id: int) -> Tuple[Vec, Vec]:
        edge = model.edges[edge_id]
        return edge.start, edge.end

    def _same_point(self, a: Vec, b: Vec) -> bool:
        return math.dist(a, b) <= self.config.linear_tolerance_mm * 10

    def _walls_of(
        self, model: ShapeModel, face: FaceRecord, loop: List[int]
    ) -> List[FaceRecord]:
        ids = {f for e in loop for f in model.edges[e].face_ids if f != face.id}
        return [model.faces[i] for i in sorted(ids)]

    def _runs_along(self, wall: FaceRecord, axis: Vec) -> bool:
        tolerance = self.config.angular_tolerance_deg
        if wall.surface_type == PLANE and wall.normal is not None:
            return is_perpendicular(wall.normal, axis, tolerance)
        if wall.surface_type == CYLINDER and wall.axis is not None:
            return is_parallel(wall.axis, axis, tolerance)
        return False

    def _far_face(
        self, model: ShapeModel, face: FaceRecord, walls: List[FaceRecord]
    ) -> Optional[FaceRecord]:
        """The opposite face whose inner rim every wall ends on."""
        wall_ids = {w.id for w in walls}
        for other_id in sorted({n for w in walls for n in model.face_neighbors.get(w.id, ())}):
            other = model.faces[other_id]
            if other_id in wall_ids or other.surface_type != PLANE or other.normal is None:
                continue
            if dot(other.normal, face.normal) > -0.99:
                continue
            rim = set(other.edge_ids) - set(other.outer_edge_ids)
            if other.outer_edge_ids and all(rim.intersection(w.edge_ids) for w in walls):
                return other
        return None

    def _evaluate(
        self, model: ShapeModel, face: FaceRecord, walls: List[FaceRecord]
    ) -> Optional[PocketCandidate]:
        # Curved walls alone are a hole, whole or split in halves.
        if not any(w.surface_type == PLANE for w in walls):
            return None
        if not all(self._runs_along(w, face.normal) for w in walls):
            return None
        far = self._far_face(model, face, walls)
        if far is None:
            return None
        # Positive only when the far face lies behind this one: a post standing
        # between two plates joins loops the other way round.
        depth = dot(add(face.centroid, scale(far.centroid, -1.0)), face.normal)
        if depth < self.config.pocket_min_depth_mm:
            return None

        corners = [corner for wall in walls for corner in bbox_corners(wall)]
        length, width, long_axis, short_axis = planar_dimensions_from_corners(
            corners, face.normal
        )
        if width <= 0 or length * width < self.config.pocket_min_area_mm2:
            return None

        position = scale(
            (
                sum(w.centroid[0] * w.area_mm2 for w in walls),
                sum(w.centroid[1] * w.area_mm2 for w in walls),
                sum(w.centroid[2] * w.area_mm2 for w in walls),
            ),
            1.0 / sum(w.area_mm2 for w in walls),
        )
        return PocketCandidate(
            floors=[],
            walls=walls,
            normal=face.normal,
            depth_mm=depth,
            length_mm=length,
            width_mm=width,
            long_axis=long_axis,
            short_axis=short_axis,
            area_mm2=length * width,
            corner_radius_mm=min_corner_radius(walls),
            closed=True,
            bottom_type="through",
            position=position,
            evidence=[
                f"{len(walls)} wall face(s) running from a loop in face {face.id} "
                f"to a loop in face {far.id}",
                f"{round(depth, 3)} mm between the two faces",
            ],
        )
