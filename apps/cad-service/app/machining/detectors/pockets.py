"""Pocket detection.

A pocket is recognised topologically: a planar face that is *recessed* below
the model silhouette and enclosed by faces rising from it. A planar face with
no surrounding walls is just a flat surface, and is never reported as a pocket.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Tuple

from ..config import MachiningConfig
from ..raycast import PointClassifier, RayProbe
from ..records import CONE, CYLINDER, PLANE, SPHERE, TORUS, FaceRecord, ShapeModel
from ..schemas import Detection, DetectionMethod, FeatureStatus, PocketFeature, Vector3
from ..vectors import Vec, add, dot, project_scalar, scale
from .shared import (
    axial_range,
    bbox_corners,
    feature_id,
    group_coplanar,
    is_outer_face,
    is_tangent_across,
    local_normal,
    min_corner_radius,
    planar_dimensions_from_corners,
    wall_faces_of,
)

logger = logging.getLogger(__name__)

#: Surfaces that can sit between a floor and its wall (floor fillet or chamfer).
_BLEND_TYPES = (TORUS, CONE, SPHERE)

#: Grid used to find a point on a floor whose centroid is not on the floor.
_VISIBILITY_SAMPLES = 5

_ORIGIN = (0.0, 0.0, 0.0)


@dataclass
class PocketCandidate:
    """A recessed floor plus everything measured about it.

    Shared with :mod:`.slots` so slots and pockets come from one detection pass
    and can never both claim the same floor. ``floors`` holds every coplanar
    fragment the kernel split the floor into - one element for the common case
    of a single intact floor face.
    """

    floors: List[FaceRecord]
    walls: List[FaceRecord]
    normal: Vec
    depth_mm: float
    length_mm: float
    width_mm: float
    long_axis: Vec
    short_axis: Vec
    area_mm2: float
    corner_radius_mm: Optional[float]
    closed: bool
    bottom_type: str
    position: Vec
    evidence: List[str] = field(default_factory=list)

    @property
    def floor(self) -> FaceRecord:
        """The lowest-id fragment, kept as a stable representative face."""
        return self.floors[0]

    @property
    def aspect_ratio(self) -> float:
        return self.length_mm / self.width_mm if self.width_mm > 0 else 0.0

    @property
    def face_ids(self) -> List[int]:
        return sorted({f.id for f in self.floors} | {w.id for w in self.walls})


class PocketDetector:
    """Finds recessed planar floors and reports the non-slot ones as pockets."""

    def __init__(self, config: MachiningConfig):
        self.config = config
        #: ``face_id -> reason`` for planar faces turned down as pocket floors.
        #: Reported through ``debug_geometry`` so an empty pocket list can be
        #: told apart from a detector that quietly dropped everything.
        self.rejections: Dict[int, str] = {}
        self._walls: Dict[int, List[FaceRecord]] = {}

    # -- candidate discovery ----------------------------------------------

    def find_candidates(self, model: ShapeModel) -> List[PocketCandidate]:
        # Face ids restart per model; a reused detector must not carry the
        # previous part's rejections into this one.
        self.rejections = {}
        self._walls: Dict[int, List[FaceRecord]] = {}
        probe = RayProbe(model, self.config)
        if not probe.available:
            logger.warning(
                "Ray probing unavailable; pocket floors cannot be distinguished "
                "from pocket walls and no pockets will be reported."
            )
            return []
        solid = PointClassifier(model, self.config)

        fragments = [
            face
            for face in sorted(model.faces.values(), key=lambda f: f.id)
            if self._is_floor_fragment(model, face, probe, solid)
        ]

        candidates: List[PocketCandidate] = []
        for group in group_coplanar(model, fragments, self.config):
            candidate = self._evaluate_group(model, group, solid)
            if candidate is not None:
                candidates.append(candidate)
        return candidates

    def _reject(self, floor: FaceRecord, reason: str) -> None:
        """Record why a planar face was not accepted as a pocket floor.

        Only planar faces are recorded: every other surface type is not a
        candidate in the first place, and listing them would bury the
        interesting rejections in noise.
        """
        self.rejections[floor.id] = reason

    def _is_floor_fragment(
        self, model: ShapeModel, floor: FaceRecord, probe: RayProbe, solid: PointClassifier
    ) -> bool:
        """Structural floor checks that hold regardless of how big the piece is.

        Area is deliberately not judged here: a floor can reach the kernel as
        several coplanar fragments (split by a tangent edge, a small feature
        cutting across it, or how the solid was built), each individually
        undersized. Those are merged by :func:`group_coplanar` first, so the
        area threshold is applied to the merged floor in
        :meth:`_evaluate_group` instead.
        """
        if floor.surface_type != PLANE or floor.normal is None:
            return False
        if floor.claimed_by == "hole":
            self._reject(floor, "already claimed by a hole or bore")
            return False
        if is_outer_face(model, floor, self.config):
            # Sits on the silhouette - this is stock surface, not a pocket floor.
            self._reject(floor, "lies on the model silhouette - stock surface")
            return False

        # A pocket *wall* also has a recessed position and perpendicular
        # neighbours, so geometry alone cannot separate it from a floor. The
        # difference is that a floor is visible looking down its own normal,
        # while a wall is edge-on to that view and hidden behind the part.
        if not self._has_rising_neighbour(model, floor):
            self._reject(floor, "nothing rises from it")
            return False
        if not self._is_visible(model, floor, probe, solid):
            self._reject(
                floor, "not visible along its own normal - a wall, not a floor"
            )
            return False
        return True

    def _is_visible(
        self, model: ShapeModel, floor: FaceRecord, probe: RayProbe, solid: PointClassifier
    ) -> bool:
        """True when some point of the floor is seen looking down its normal.

        The centroid is tried first. On a floor that wraps a boss or a hole it
        is not on the floor at all, and only then are points across the floor
        tried: a centroid on the surface that cannot be seen means a wall.
        """
        if probe.is_face_exposed(floor.centroid, floor.normal):
            return True
        if solid.state(floor.centroid) == "ON" or not self._rising_walls(model, floor, solid):
            return False
        corners = bbox_corners(floor)
        _, _, long_axis, short_axis = planar_dimensions_from_corners(corners, floor.normal)
        spans = []
        for axis in (long_axis, short_axis):
            values = [dot(corner, axis) for corner in corners]
            spans.append((min(values) - dot(floor.centroid, axis), max(values) - min(values)))
        (u_low, u_size), (v_low, v_size) = spans
        for i in range(_VISIBILITY_SAMPLES):
            u = u_low + u_size * (i + 0.5) / _VISIBILITY_SAMPLES
            for j in range(_VISIBILITY_SAMPLES):
                v = v_low + v_size * (j + 0.5) / _VISIBILITY_SAMPLES
                point = add(floor.centroid, add(scale(long_axis, u), scale(short_axis, v)))
                if probe.is_face_exposed(point, floor.normal):
                    return True
        return False

    def _rising_walls(
        self, model: ShapeModel, floor: FaceRecord, solid: PointClassifier
    ) -> List[FaceRecord]:
        """Cached: every call classifies points against the whole solid."""
        if floor.id not in self._walls:
            self._walls[floor.id] = self._find_rising_walls(model, floor, solid)
        return self._walls[floor.id]

    def _has_rising_neighbour(self, model: ShapeModel, floor: FaceRecord) -> bool:
        """A test on topology alone, to spare ray casts on faces with no walls."""
        level = project_scalar(floor.centroid, _ORIGIN, floor.normal)
        return any(
            axial_range(face, floor.normal, _ORIGIN)[1]
            > level + self.config.linear_tolerance_mm * 10
            for face in model.neighbors(floor.id)
        )

    def _find_rising_walls(
        self, model: ShapeModel, floor: FaceRecord, solid: PointClassifier
    ) -> List[FaceRecord]:
        """The walls that rise from a floor, through any fillet at its foot.

        A neighbour that drops away from the floor is the side of a step or a
        boss below it, not a wall of a recess.
        """
        level = project_scalar(floor.centroid, _ORIGIN, floor.normal)

        def rises(face: FaceRecord) -> bool:
            top = axial_range(face, floor.normal, _ORIGIN)[1]
            return top > level + self.config.linear_tolerance_mm * 10

        upright = {f.id for f in wall_faces_of(model, floor, self.config)}
        walls: Dict[int, FaceRecord] = {}
        for neighbor in model.neighbors(floor.id):
            if not rises(neighbor):
                continue
            if neighbor.surface_type in _BLEND_TYPES or is_tangent_across(
                model, floor, neighbor, self.config
            ):
                walls[neighbor.id] = neighbor
                for beyond in wall_faces_of(model, replace(neighbor, normal=floor.normal), self.config):
                    if (
                        beyond.id != floor.id
                        and rises(beyond)
                        and self._is_inside_corner(model, floor, neighbor, beyond, solid)
                    ):
                        walls[beyond.id] = beyond
            elif neighbor.id in upright and self._is_inside_corner(
                model, floor, floor, neighbor, solid
            ):
                walls[neighbor.id] = neighbor
        return list(walls.values())

    def _is_inside_corner(
        self,
        model: ShapeModel,
        floor: FaceRecord,
        foot: FaceRecord,
        wall: FaceRecord,
        solid: PointClassifier,
    ) -> bool:
        """True when there is material just behind the wall, above the floor.

        ``foot`` is what the wall stands on: the floor, or the blend between.
        """
        step = max(self.config.linear_tolerance_mm * 10, 0.01)
        for edge in model.shared_edge_records(foot.id, wall.id):
            outward = local_normal(wall, edge.midpoint)
            if outward is None:
                return True
            point = add(edge.midpoint, add(scale(floor.normal, step), scale(outward, -step)))
            if solid.is_material(point) is not False:
                return True
        return False

    def _evaluate_group(
        self, model: ShapeModel, group: List[FaceRecord], solid: PointClassifier
    ) -> Optional[PocketCandidate]:
        total_area = sum(f.area_mm2 for f in group)
        if total_area < self.config.pocket_min_area_mm2:
            suffix = f", combined across {len(group)} coplanar fragment(s)" if len(group) > 1 else ""
            for face in group:
                self._reject(
                    face,
                    f"area {round(total_area, 2)} mm2 is below "
                    f"pocket_min_area_mm2 ({self.config.pocket_min_area_mm2})" + suffix,
                )
            return None

        member_ids = {f.id for f in group}
        walls: List[FaceRecord] = []
        seen_wall_ids: set = set()
        for face in group:
            for wall in self._rising_walls(model, face, solid):
                if wall.id in member_ids or wall.id in seen_wall_ids:
                    continue
                seen_wall_ids.add(wall.id)
                walls.append(wall)

        # Walls standing on an island inside the floor belong to a boss, not to
        # a recess: only those on the outer boundary enclose the floor.
        outer_edges = {edge for face in group for edge in (face.outer_edge_ids or face.edge_ids)}
        enclosing = [w for w in walls if outer_edges.intersection(w.edge_ids)]
        enclosing += [
            w
            for w in walls
            if w not in enclosing
            and any(w.id in model.face_neighbors.get(e.id, ()) for e in enclosing)
            and not any(w.id in model.face_neighbors.get(face.id, ()) for face in group)
        ]

        closed = all(
            self._is_closed(model, face, member_ids | seen_wall_ids) for face in group
        )
        # Either walled all round, or gripped between two walls that face each
        # other (a through slot or an open notch). Rising faces beside a floor
        # are not enough: the side of a lug on a plate has those too.
        surrounded = closed and len(enclosing) >= self.config.pocket_min_wall_count
        if not surrounded and not self._has_facing_walls(enclosing):
            for face in group:
                self._reject(
                    face,
                    f"{len(enclosing)} surrounding wall face(s), neither enclosing "
                    "the floor nor facing each other",
                )
            return None

        normal = group[0].normal
        depth = self._depth(group[0], enclosing, normal)
        if depth < self.config.pocket_min_depth_mm:
            for face in group:
                self._reject(
                    face,
                    f"depth {round(depth, 3)} mm is below pocket_min_depth_mm "
                    f"({self.config.pocket_min_depth_mm})",
                )
            return None

        corners = [corner for face in group for corner in bbox_corners(face)]
        length, width, long_axis, short_axis = planar_dimensions_from_corners(corners, normal)
        if width <= 0:
            for face in group:
                self._reject(face, "degenerate in-plane dimensions")
            return None

        position = self._area_weighted_centroid(group, total_area)

        if len(group) > 1:
            evidence = [
                f"{len(group)} coplanar floor face(s) merged into one recessed "
                f"floor: {sorted(member_ids)}",
                f"{len(walls)} enclosing wall face(s)",
                f"depth {round(depth, 3)} mm along the floor normal",
            ]
        else:
            evidence = [
                f"planar floor face {group[0].id} recessed below the silhouette",
                f"{len(walls)} enclosing wall face(s)",
                f"depth {round(depth, 3)} mm along the floor normal",
            ]

        return PocketCandidate(
            floors=group,
            walls=walls,
            normal=normal,
            depth_mm=depth,
            length_mm=length,
            width_mm=width,
            long_axis=long_axis,
            short_axis=short_axis,
            area_mm2=total_area,
            corner_radius_mm=min_corner_radius(walls),
            closed=closed,
            bottom_type="planar",
            position=position,
            evidence=evidence,
        )

    def _has_facing_walls(self, walls: List[FaceRecord]) -> bool:
        """True when two planar walls look at each other across the floor."""
        planar = [w for w in walls if w.surface_type == PLANE and w.normal is not None]
        return any(
            dot(a.normal, b.normal) < -0.98
            and dot(add(b.centroid, scale(a.centroid, -1.0)), a.normal) > 0
            for index, a in enumerate(planar)
            for b in planar[index + 1 :]
        )

    def _area_weighted_centroid(self, faces: List[FaceRecord], total_area: float) -> Vec:
        if total_area <= 0:
            return faces[0].centroid
        weighted = (0.0, 0.0, 0.0)
        for face in faces:
            weighted = add(weighted, scale(face.centroid, face.area_mm2))
        return scale(weighted, 1.0 / total_area)

    def _depth(self, floor: FaceRecord, walls: List[FaceRecord], normal: Vec) -> float:
        """Height the walls rise above the floor, along the floor normal."""
        origin = (0.0, 0.0, 0.0)
        floor_level = project_scalar(floor.centroid, origin, normal)
        wall_tops = [axial_range(w, normal, origin)[1] for w in walls]
        if not wall_tops:
            return 0.0
        return max(0.0, max(wall_tops) - floor_level)

    def _is_closed(self, model: ShapeModel, floor: FaceRecord, ok_ids: set) -> bool:
        """True when every boundary edge of the floor is met by a wall.

        An edge that runs out to a face which is not a wall means the pocket
        opens out to the side - an open pocket, which a downstream planner may
        machine very differently. ``ok_ids`` also includes the floor's own
        coplanar sibling fragments, so a seam between two pieces of one merged
        floor is not itself mistaken for an open boundary.
        """
        for edge_id in floor.edge_ids:
            edge = model.edges.get(edge_id)
            if edge is None:
                continue
            others = [fid for fid in edge.face_ids if fid != floor.id]
            if not others:
                return False  # free edge - open boundary
            if not any(fid in ok_ids for fid in others):
                return False
        return True

    # -- output ------------------------------------------------------------

    def build(self, candidates: List[PocketCandidate]) -> List[PocketFeature]:
        features: List[PocketFeature] = []
        for index, candidate in enumerate(candidates, start=1):
            features.append(
                PocketFeature(
                    id=feature_id("POCKET", index),
                    length_mm=candidate.length_mm,
                    width_mm=candidate.width_mm,
                    depth_mm=candidate.depth_mm,
                    area_mm2=candidate.area_mm2,
                    bottom_type=candidate.bottom_type,
                    closed=candidate.closed,
                    corner_radius_mm=candidate.corner_radius_mm,
                    minimum_internal_radius_mm=candidate.corner_radius_mm,
                    machining_direction=list(candidate.normal),
                    position=Vector3.from_tuple(candidate.position),
                    depth_width_ratio=(
                        candidate.depth_mm / candidate.width_mm
                        if candidate.width_mm > 0
                        else None
                    ),
                    wall_count=len(candidate.walls),
                    face_ids=candidate.face_ids,
                    detection=Detection(
                        method=DetectionMethod.TOPOLOGY_AND_SURFACE,
                        confidence=0.9 if candidate.closed else 0.75,
                        evidence=candidate.evidence
                        + (
                            []
                            if candidate.bottom_type == "through"
                            else ["floor boundary fully enclosed by walls"]
                            if candidate.closed
                            else ["floor boundary opens to a non-wall face"]
                        ),
                    ),
                    status=(
                        FeatureStatus.RESOLVED
                        if candidate.closed
                        else FeatureStatus.AMBIGUOUS
                    ),
                    reason=(
                        None
                        if candidate.closed
                        else (
                            "Floor is recessed and walled but its boundary is not "
                            "closed; this may be an open pocket, a step, or a face "
                            "adjoining another feature."
                        )
                    ),
                )
            )
        return features
