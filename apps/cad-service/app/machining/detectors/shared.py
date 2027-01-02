"""Geometry helpers shared by the feature detectors.

Everything here is pure Python over :class:`FaceRecord`, so each helper can be
unit-tested with synthetic faces and no CAD kernel present.
"""

from __future__ import annotations

import math
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from ..config import MachiningConfig
from ..records import PLANE, FaceRecord, ShapeModel
from ..vectors import (
    Vec,
    add,
    angle_between_deg,
    canonical_axis,
    dot,
    is_parallel,
    is_perpendicular,
    normalize,
    perpendicular_basis,
    project_scalar,
    scale,
    sub,
)


def bbox_corners(face: FaceRecord) -> List[Vec]:
    """The eight corners of a face's axis-aligned bounding box."""
    (x0, y0, z0), (x1, y1, z1) = face.bbox_min, face.bbox_max
    return [
        (x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)
    ]


def axial_range(face: FaceRecord, axis: Vec, origin: Vec) -> Tuple[float, float]:
    """Signed extent of a face along ``axis``, measured from ``origin``.

    Derived from the face bounding box, which slightly over-estimates for
    curved faces but never under-estimates a depth - the safe direction for a
    machining consumer.
    """
    projections = [project_scalar(corner, origin, axis) for corner in bbox_corners(face)]
    return min(projections), max(projections)


def axis_point(origin: Vec, axis: Vec, t: float) -> Vec:
    """Point at parameter ``t`` along the axis line through ``origin``."""
    return add(origin, scale(normalize(axis), t))


def face_extent_along(face: FaceRecord, direction: Vec) -> float:
    """Length of a face's bounding box measured along ``direction``."""
    low, high = axial_range(face, direction, (0.0, 0.0, 0.0))
    return high - low


def planar_dimensions(face: FaceRecord, normal: Vec) -> Tuple[float, float, Vec, Vec]:
    """In-plane bounding extents of a face.

    Returns ``(length, width, long_axis, short_axis)`` with ``length >= width``.
    The two in-plane basis vectors come from :func:`perpendicular_basis`, which
    is deterministic for a given normal, so repeated runs agree exactly.
    """
    return planar_dimensions_from_corners(bbox_corners(face), normal)


def planar_dimensions_from_corners(
    corners: Sequence[Vec], normal: Vec
) -> Tuple[float, float, Vec, Vec]:
    """Same as :func:`planar_dimensions`, over an arbitrary point set.

    Lets a caller measure the combined footprint of several faces - e.g. a
    pocket floor the kernel represents as multiple coplanar fragments - by
    passing the union of their corners instead of one face's own.
    """
    u, v = perpendicular_basis(normal)
    us = [dot(c, u) for c in corners]
    vs = [dot(c, v) for c in corners]
    extent_u = max(us) - min(us)
    extent_v = max(vs) - min(vs)
    if extent_u >= extent_v:
        return extent_u, extent_v, u, v
    return extent_v, extent_u, v, u


def is_tangent_across(
    model: ShapeModel, face_a: FaceRecord, face_b: FaceRecord, config: MachiningConfig
) -> bool:
    """True when two faces meet smoothly (no visible edge) along a shared edge.

    Tangency is the defining property of a fillet: a blend surface flows into
    both neighbours, while a chamfer or a pocket wall meets them at an angle.
    Compared at the shared edge midpoint using each face's local direction.
    """
    edges = model.shared_edge_records(face_a.id, face_b.id)
    if not edges:
        return False
    edge = max(edges, key=lambda e: e.length_mm)
    normal_a = local_normal(face_a, edge.midpoint)
    normal_b = local_normal(face_b, edge.midpoint)
    if normal_a is None or normal_b is None:
        return False
    return angle_between_deg(normal_a, normal_b) <= config.tangency_tolerance_deg


def local_normal(face: FaceRecord, point: Vec) -> Optional[Vec]:
    """Outward normal of ``face`` at (or near) ``point``.

    Exact for planes and for the analytic surfaces we care about; ``None`` when
    the face type carries no closed-form normal.
    """
    if face.surface_type == PLANE:
        return face.normal
    if face.axis is not None and face.axis_location is not None and face.radius_mm:
        # Radial direction at the point, flipped for concave surfaces.
        to_point = sub(point, face.axis_location)
        axial = dot(to_point, face.axis)
        radial = normalize(sub(to_point, scale(face.axis, axial)))
        if radial == (0.0, 0.0, 0.0):
            return None
        if face.radial_slope:
            # A cone leans: its normal has a part along the axis too.
            radial = normalize(sub(radial, scale(face.axis, face.radial_slope)))
        return scale(radial, -1.0) if face.is_internal else radial
    return None


def group_coaxial(
    faces: Sequence[FaceRecord], config: MachiningConfig
) -> List[List[FaceRecord]]:
    """Group faces sharing one axis line (same direction *and* same location).

    Two cylinders with parallel axes 40 mm apart are two different holes, so
    both the direction and the perpendicular offset are compared.
    """
    groups: List[List[FaceRecord]] = []
    axes: List[Tuple[Vec, Vec]] = []  # (canonical direction, point on the line)

    ordered = sorted(
        (f for f in faces if f.axis is not None and f.axis_location is not None),
        key=lambda f: (f.id,),
    )

    for face in ordered:
        axis = canonical_axis(face.axis)
        placed = False
        for index, (group_axis, group_point) in enumerate(axes):
            if not is_parallel(axis, group_axis, config.angular_tolerance_deg):
                continue
            offset = sub(face.axis_location, group_point)
            axial = dot(offset, group_axis)
            radial = sub(offset, scale(group_axis, axial))
            if math.sqrt(dot(radial, radial)) <= config.coaxial_tolerance_mm:
                groups[index].append(face)
                placed = True
                break
        if not placed:
            groups.append([face])
            axes.append((axis, face.axis_location))
    return groups


def group_coplanar(
    model: ShapeModel, faces: Sequence[FaceRecord], config: MachiningConfig
) -> List[List[FaceRecord]]:
    """Group planar faces into contiguous same-plane clusters.

    A single logical floor can reach the kernel as several adjoining planar
    faces - split apart by a tangent edge, a small feature cutting across it,
    or how the solid was built up - rather than one face with inner wires for
    its holes. Two faces belong together only when they are coplanar (parallel
    normals, same offset from the origin) *and* adjacent (connected through a
    chain of shared edges), so this merges genuine fragments of one surface
    without pulling in an unrelated, merely coplanar face sitting elsewhere on
    the part - two pockets machined at the same depth stay two pockets.
    """
    eligible = {f.id: f for f in faces if f.normal is not None}
    visited: set = set()
    groups: List[List[FaceRecord]] = []

    for start_id in sorted(eligible):
        if start_id in visited:
            continue
        start = eligible[start_id]
        start_normal = normalize(start.normal)  # type: ignore[arg-type]
        start_distance = dot(start.centroid, start_normal)

        visited.add(start_id)
        cluster = [start]
        stack = [start]
        while stack:
            face = stack.pop()
            for neighbor in model.neighbors(face.id):
                if neighbor.id in visited or neighbor.id not in eligible:
                    continue
                if neighbor.normal is None:
                    continue
                neighbor_normal = normalize(neighbor.normal)
                if not is_parallel(neighbor_normal, start_normal, config.angular_tolerance_deg):
                    continue
                neighbor_distance = dot(neighbor.centroid, neighbor_normal)
                if abs(neighbor_distance - start_distance) > config.linear_tolerance_mm * 10:
                    continue
                visited.add(neighbor.id)
                cluster.append(neighbor)
                stack.append(neighbor)

        groups.append(sorted(cluster, key=lambda f: f.id))
    return groups


def cluster_by_axial_contiguity(
    faces: Sequence[FaceRecord], axis: Vec, origin: Vec, tolerance: float
) -> List[List[FaceRecord]]:
    """Split faces sharing one axis line into physically separate features.

    Sharing an axis line is necessary but not sufficient for two faces to
    belong to the same physical feature: two blind holes drilled from
    opposite faces of a part, perfectly aligned, sit on the same infinite
    axis line but are two separate features with material (or open air)
    between them, not one feature spanning the gap. Faces only belong
    together when their axial extents (via :func:`axial_range`) are
    contiguous - touching or overlapping within ``tolerance`` - regardless of
    radius, since a counterbore's steps differ in radius but still touch end
    to end and must still merge into one cluster.

    This is the same interval-merging approach ``HoleDetector`` uses to keep
    diametrically opposed holes on a shared axis line from being merged into
    one; it is kept here as a shared, side-effect-free helper so other
    detectors facing the same "same line, different feature" problem (for
    example coaxial helix families) can reuse it without duplicating or
    diverging from that logic.
    """
    ranges = {f.id: axial_range(f, axis, origin) for f in faces}
    ordered = sorted(faces, key=lambda f: (ranges[f.id][0], f.id))

    clusters: List[List[FaceRecord]] = []
    cluster_high: Optional[float] = None
    for face in ordered:
        low, high = ranges[face.id]
        if clusters and cluster_high is not None and low <= cluster_high + tolerance:
            clusters[-1].append(face)
            cluster_high = max(cluster_high, high)
        else:
            clusters.append([face])
            cluster_high = high
    return clusters


def model_extreme_along(model: ShapeModel, direction: Vec) -> float:
    """Highest projection of the model bounding box along ``direction``."""
    corners = [
        (x, y, z)
        for x in (model.bbox_min[0], model.bbox_max[0])
        for y in (model.bbox_min[1], model.bbox_max[1])
        for z in (model.bbox_min[2], model.bbox_max[2])
    ]
    return max(project_scalar(c, (0.0, 0.0, 0.0), direction) for c in corners)


def is_outer_face(model: ShapeModel, face: FaceRecord, config: MachiningConfig) -> bool:
    """True when a planar face sits on the model's outer silhouette.

    Used to separate a pocket floor (recessed) from the top face of the stock.
    """
    if face.normal is None:
        return False
    face_top = axial_range(face, face.normal, (0.0, 0.0, 0.0))[1]
    model_top = model_extreme_along(model, face.normal)
    return abs(model_top - face_top) <= config.linear_tolerance_mm * 10


def wall_faces_of(
    model: ShapeModel, floor: FaceRecord, config: MachiningConfig
) -> List[FaceRecord]:
    """Neighbouring faces that rise from a floor face like a pocket wall.

    A wall is either planar and perpendicular to the floor, or a cylinder whose
    axis is parallel to the floor normal (a corner radius).
    """
    if floor.normal is None:
        return []
    walls: List[FaceRecord] = []
    for neighbor in model.neighbors(floor.id):
        if neighbor.surface_type == PLANE and neighbor.normal is not None:
            if is_perpendicular(neighbor.normal, floor.normal, config.angular_tolerance_deg * 5):
                walls.append(neighbor)
        elif neighbor.axis is not None:
            if is_parallel(neighbor.axis, floor.normal, config.angular_tolerance_deg * 5):
                walls.append(neighbor)
    return walls


def min_corner_radius(walls: Iterable[FaceRecord]) -> Optional[float]:
    """Smallest internal corner radius among a pocket's wall faces."""
    radii = [
        w.radius_mm
        for w in walls
        if w.radius_mm and w.radius_mm > 0 and w.is_internal is not False
    ]
    return min(radii) if radii else None


def opposed_planar_pairs(
    faces: Sequence[FaceRecord],
    min_gap: float,
    max_gap: float,
) -> List[Tuple[FaceRecord, FaceRecord, float]]:
    """Pairs of planar faces that form the two sides of a wall.

    A wall's two sides face away from each other, overlap when viewed along the
    wall normal, and sit a small distance apart. Returns each pair with its
    separation, ascending by face id so the result is deterministic.

    The gap bounds are a parameter rather than a fixed threshold because the
    callers ask different questions: the complexity indicators count walls
    thinner than a machining limit, while stock-form classification measures
    the dominant wall thickness of a formed part.
    """
    planar = sorted(
        (f for f in faces if f.surface_type == PLANE and f.normal is not None),
        key=lambda f: f.id,
    )
    pairs: List[Tuple[FaceRecord, FaceRecord, float]] = []
    for index, face_a in enumerate(planar):
        normal_a = normalize(face_a.normal)  # type: ignore[arg-type]
        for face_b in planar[index + 1 :]:
            # Outward normals of a wall's two sides point in opposite directions.
            if dot(normal_a, normalize(face_b.normal)) > -0.98:  # type: ignore[arg-type]
                continue
            gap = abs(dot(sub(face_b.centroid, face_a.centroid), normal_a))
            if gap <= min_gap or gap >= max_gap:
                continue
            if not faces_overlap_in_plane(face_a, face_b, normal_a):
                continue
            pairs.append((face_a, face_b, gap))
    return pairs


def faces_overlap_in_plane(a: FaceRecord, b: FaceRecord, normal: Vec) -> bool:
    """Axis-aligned overlap test in the plane perpendicular to ``normal``."""
    u, v = perpendicular_basis(normal)
    for axis in (u, v):
        a_lo, a_hi = _projected_extent(a, axis)
        b_lo, b_hi = _projected_extent(b, axis)
        if a_hi < b_lo or b_hi < a_lo:
            return False
    return True


def _projected_extent(face: FaceRecord, axis: Vec) -> Tuple[float, float]:
    projections = [dot(corner, axis) for corner in bbox_corners(face)]
    return min(projections), max(projections)


def round_vec(vec: Vec, decimals: int = 6) -> Vec:
    return (round(vec[0], decimals), round(vec[1], decimals), round(vec[2], decimals))


def feature_id(prefix: str, index: int) -> str:
    """Stable, zero-padded identifier - ``HOLE-001``."""
    return f"{prefix}-{index:03d}"
