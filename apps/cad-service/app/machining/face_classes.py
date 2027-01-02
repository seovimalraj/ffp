"""Name every face that no feature already accounts for as milled or turned.

Holes, bores, pockets, slots, grooves, chamfers and threads carry their own
faces, except that a chamfer turned on the part's axis is still typed here, as
it is cut in the turning pass. Each face left over gets exactly one type, which is what a cycle
time estimate needs: how much area is faced, side milled, contoured or turned.

The rules, in order:

1. On a round part, faces on its axis are turned (diameter, face or form). A
   diameter that does not go all the way round is circular milled.
2. Blends are edge milling: concave fillet or convex profile.
3. A flat face across the main direction is face milled, one along it is side
   milled. On a turned part every remaining flat is simply flat milled.
4. Anything else is curved milled.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, List, Optional, Set

from . import occ
from .config import MachiningConfig
from .records import CONE, CYLINDER, PLANE, SPHERE, TORUS, FaceRecord, ShapeModel
from .schemas import FeatureCollection, MachinedFaceGroup
from .vectors import Vec, add, cross, dot, is_parallel, normalize, scale

logger = logging.getLogger(__name__)

#: A part is round when nothing sticks out past its largest diameter by more.
_ROUNDNESS_MARGIN = 1.1
#: Arcs of one diameter that add up to this are a full turn.
_FULL_TURN_DEG = 359.0
_HALF_TURN_DEG = 180.0


@dataclass
class _Axis:
    origin: Vec
    direction: Vec


def classify_faces(
    model: ShapeModel, features: FeatureCollection, config: MachiningConfig
) -> List[MachinedFaceGroup]:
    """The machined faces of ``model``, grouped by type."""
    taken = _faces_in_features(features)
    blends = {i for fillet in features.fillets for i in fillet.face_ids}
    axis = _turning_axis(model, config)
    primary = _primary_direction(model)
    full = _full_turns(model, axis, config) if axis else set()
    if axis:
        taken -= {
            i
            for chamfer in features.chamfers
            for i in chamfer.face_ids
            if model.faces[i].surface_type == CONE and _on_axis(model.faces[i], axis, config)
        }

    groups: Dict[str, List[FaceRecord]] = {}
    for face in sorted(model.faces.values(), key=lambda f: f.id):
        if face.id in taken:
            continue
        kind = _turned_type(face, axis, full, config) if axis else None
        if kind is None and face.id in blends:
            concave = _is_concave_blend(model, face)
            kind = "concave_fillet_edge_milled" if concave else "convex_profile_edge_milled"
        if kind is None and face.surface_type == PLANE and face.normal is not None:
            if axis:
                kind = "flat_milled"
            elif primary and abs(dot(face.normal, primary)) < 0.05:
                kind = "flat_side_milled"
            else:
                kind = "flat_face_milled"
        groups.setdefault(kind or "curved_milled", []).append(face)

    return [
        MachinedFaceGroup(
            type=kind,
            count=len(faces),
            area_mm2=sum(f.area_mm2 for f in faces),
            face_ids=[f.id for f in faces],
        )
        for kind, faces in sorted(groups.items())
    ]


def _faces_in_features(features: FeatureCollection) -> Set[int]:
    found = (
        features.holes
        + features.bores
        + features.internal_cylindrical_features
        + features.pockets
        + features.slots
        + features.grooves
        + features.chamfers
        + features.threads
    )
    return {face_id for feature in found for face_id in feature.face_ids}


def _on_axis(face: FaceRecord, axis: _Axis, config: MachiningConfig) -> bool:
    if face.axis is None or face.axis_location is None:
        return False
    if not is_parallel(face.axis, axis.direction, config.angular_tolerance_deg):
        return False
    offset = add(face.axis_location, scale(axis.origin, -1.0))
    sideways = cross(offset, axis.direction)
    return dot(sideways, sideways) ** 0.5 <= config.linear_tolerance_mm * 100


def _turning_axis(model: ShapeModel, config: MachiningConfig) -> Optional[_Axis]:
    """The lathe axis, if the part is round enough to be held and spun on one.

    Either an outside diameter that goes at least half way round and that
    nothing reaches much past, or (for a gear or a flanged shaft, where teeth
    and corners do reach past) a square cross-section centred on several full
    diameters. Only axes along X, Y or Z are considered, which is how parts are
    almost always modelled.
    """
    outside = [
        f
        for f in model.faces.values()
        if f.surface_type == CYLINDER and f.radius_mm and f.is_internal is False
        and f.axis is not None and f.axis_location is not None
    ]
    for face in sorted(outside, key=lambda f: (-f.radius_mm, f.id)):
        direction = normalize(face.axis)
        along = [i for i in range(3) if abs(direction[i]) > 0.999]
        if not along:
            continue
        axis = _Axis(origin=face.axis_location, direction=direction)
        spans = _spans(model, axis, config)
        if spans.get(_surface_key(face, axis), 0.0) < _HALF_TURN_DEG:
            continue
        across = [i for i in range(3) if i != along[0]]
        reach = [
            max(model.bbox_max[i] - face.axis_location[i], face.axis_location[i] - model.bbox_min[i])
            for i in across
        ]
        if max(reach) <= face.radius_mm * _ROUNDNESS_MARGIN:
            return axis
        sizes = [model.bbox_size[i] for i in across]
        centred = all(abs(2 * r - size) <= 0.02 * size for r, size in zip(reach, sizes))
        full_radii = {
            round(f.radius_mm, 2)
            for f in outside
            if _on_axis(f, axis, config) and spans.get(_surface_key(f, axis), 0.0) >= _FULL_TURN_DEG
        }
        if centred and abs(sizes[0] - sizes[1]) <= 0.02 * max(sizes) and len(full_radii) >= 3:
            return axis
    return None


def _surface_key(face: FaceRecord, axis: _Axis) -> tuple:
    ends = sorted(dot(point, axis.direction) for point in (face.bbox_min, face.bbox_max))
    return (face.surface_type, round(face.radius_mm or 0.0, 2), round(ends[0], 1), round(ends[1], 1))


def _full_turns(model: ShapeModel, axis: _Axis, config: MachiningConfig) -> Set[tuple]:
    """Surfaces on the axis that go all the way round, whole or in pieces."""
    return {key for key, span in _spans(model, axis, config).items() if span >= _FULL_TURN_DEG}


def _spans(model: ShapeModel, axis: _Axis, config: MachiningConfig) -> Dict[tuple, float]:
    """How far round each surface on the axis goes, adding up its pieces."""
    spans: Dict[tuple, float] = {}
    for face in model.faces.values():
        if _on_axis(face, axis, config):
            key = _surface_key(face, axis)
            span = 360.0 if face.angular_span_deg is None else face.angular_span_deg
            spans[key] = spans.get(key, 0.0) + span
    return spans


def _turned_type(
    face: FaceRecord, axis: _Axis, full: Set[tuple], config: MachiningConfig
) -> Optional[str]:
    if face.surface_type == PLANE and face.normal is not None:
        if is_parallel(face.normal, axis.direction, config.angular_tolerance_deg):
            return "turn_face"
        return None
    if face.surface_type not in (CYLINDER, CONE, TORUS, SPHERE) or not _on_axis(face, axis, config):
        return None
    if _surface_key(face, axis) not in full:
        return "circular_milled"
    # A taper is cut in the same pass as the diameters either side of it.
    return "turn_diameter" if face.surface_type in (CYLINDER, CONE) else "turn_form"


def _is_concave_blend(model: ShapeModel, face: FaceRecord) -> bool:
    if face.surface_type != TORUS:
        return bool(face.is_internal)
    # The classifier leaves a torus unmarked: compare its normal with the
    # direction away from the centre of the tube it was swept from.
    raw = model._occ_faces.get(face.id)
    if raw is None or occ.BRepLProp_SLProps is None:
        return False
    try:
        umin, umax, vmin, vmax = occ.face_uv_bounds(raw)
        props = occ.BRepLProp_SLProps(
            occ.BRepAdaptor_Surface(raw, True), (umin + umax) / 2, (vmin + vmax) / 2, 1, 1e-6
        )
        normal = props.Normal()
        value = props.Value()
    except Exception as exc:
        logger.debug("Concavity probe failed on torus face %s: %s", face.id, exc)
        return False
    point = (value.X(), value.Y(), value.Z())
    outward = (normal.X(), normal.Y(), normal.Z())
    if face.reversed_orientation:
        outward = scale(outward, -1.0)
    offset = add(point, scale(face.axis_location, -1.0))
    radial = normalize(add(offset, scale(face.axis, -dot(offset, face.axis))))
    tube_centre = add(face.axis_location, scale(radial, face.radius_mm))
    return dot(outward, add(point, scale(tube_centre, -1.0))) < 0


def _primary_direction(model: ShapeModel) -> Optional[Vec]:
    """The direction most flat area faces along, either way."""
    areas: Dict[Vec, float] = {}
    for face in model.faces.values():
        if face.surface_type != PLANE or face.normal is None:
            continue
        key = tuple(round(abs(c), 3) for c in normalize(face.normal))
        areas[key] = areas.get(key, 0.0) + face.area_mm2
    if not areas:
        return None
    best = max(sorted(areas), key=areas.get)
    # Keep the signs of a real face, not the folded key.
    for face in sorted(model.faces.values(), key=lambda f: f.id):
        if face.surface_type == PLANE and face.normal is not None:
            if tuple(round(abs(c), 3) for c in normalize(face.normal)) == best:
                return normalize(face.normal)
    return None
