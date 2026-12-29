"""Face-linked mesh: a GLB whose triangle ranges carry the analysis face ids.

One node per solid (in ``iter_unique_shapes`` order, the same as the
analysis), plus an "Other surfaces" node for faces that belong to no solid.
Each node's ranges list every face it owns exactly once, in face-id order, so
a viewer can highlight exactly the faces a recognised feature names. A face
that does not triangulate is kept with a count of 0 rather than dropped.

Size is controlled only by the deflection; triangles are never decimated.
"""

from __future__ import annotations

import logging
import math
from dataclasses import asdict, dataclass
from typing import Any, Optional, Sequence

import numpy as np

from . import occ
from .fingerprint import face_fingerprint
from .glb import GlbNode, write_glb
from .parser import LoadedModel
from .records import ShapeModel
from .schemas import ANALYSIS_VERSION

logger = logging.getLogger(__name__)

#: Bump whenever the GLB layout changes.
MESH_VERSION = 1

OTHER_SURFACES = "Other surfaces"

_LADDER_STEPS = 5
_FIRST_ANGULAR = 0.35
_MAX_ANGULAR = 1.0
_SAME_VOLUME = 1e-6
_FALLBACK_LINEAR = 0.1  # mm, for a model with no usable bounding box
# GLB header and JSON chunk header (plus 8 for the BIN chunk header when there
# are triangles), and the shortest range entry "[1,0,0]," per face: the floor
# of the non-triangle part of the size estimate.
_GLB_FIXED_BYTES = 12 + 8
_BIN_HEADER_BYTES = 8
_RANGE_MIN_BYTES = 8


@dataclass
class Deflection:
    linear: float  # mm
    angular: float  # rad
    relative: bool = False


def _ladder_from(linear: float) -> list[Deflection]:
    angular = _FIRST_ANGULAR
    ladder = []
    for _ in range(_LADDER_STEPS):
        ladder.append(Deflection(linear, angular))
        linear *= 2.0
        angular = min(angular * 1.5, _MAX_ANGULAR)
    return ladder


def deflection_ladder(bbox_min: Sequence[float], bbox_max: Sequence[float]) -> list[Deflection]:
    """Five steps from fine to coarse, for retrying a mesh that is too big."""
    return _ladder_from(max(0.01, math.dist(bbox_min, bbox_max) * 0.0005))


def _shape_box(shape: Any) -> Optional[tuple]:
    try:
        box = occ.Bnd_Box()
        occ.add_to_bbox(shape, box, False)
        if box.IsVoid():
            return None
        corners = [float(v) for v in box.Get()]
        return corners[:3], corners[3:]
    except Exception as exc:
        logger.debug("Shape bounding box for the mesh ladder failed: %s", exc)
        return None


def _ladder_for(shape: Any, model: ShapeModel) -> list[Deflection]:
    """The ladder from the model box, else the shape's box, else from 0.1 mm."""
    diagonal = math.dist(model.bbox_min, model.bbox_max)
    if diagonal > 0:  # also False for NaN
        return deflection_ladder(model.bbox_min, model.bbox_max)
    box = _shape_box(shape)
    if box is not None and math.dist(*box) > 0:
        return deflection_ladder(*box)
    return _ladder_from(_FALLBACK_LINEAR)


def _face_owners(model: ShapeModel, solids: list) -> dict[int, Optional[int]]:
    """face id -> index of the first solid containing it, or None.

    Built from shape identity, not ``FaceRecord.solid_index``, whose default of
    0 cannot tell "solid 0" from "no solid".
    """
    index = occ.ShapeIndex()
    face_of = {index.identify(face): face_id for face_id, face in model._occ_faces.items()}
    owners: dict[int, Optional[int]] = {face_id: None for face_id in model._occ_faces}
    for k, solid in enumerate(solids):
        for face in occ.iter_unique_shapes(solid, occ.TopAbs_FACE):
            identity = index.lookup(face)
            face_id = face_of.get(identity) if identity is not None else None
            if face_id is not None and owners[face_id] is None:
                owners[face_id] = k
    return owners


def _triangles(face_id: int, face: Any) -> Optional[tuple]:
    try:
        return occ.face_triangles(face)
    except Exception as exc:
        logger.warning("Face %s triangulation could not be read: %s", face_id, exc)
        return None


def _group_geometry(model: ShapeModel, face_ids: list[int]):
    """Concatenate the faces' triangles; return positions, indices, ranges."""
    positions: list[np.ndarray] = []
    indices: list[np.ndarray] = []
    ranges: list[tuple[int, int, int]] = []
    vertex_count = 0
    triangle_count = 0
    for face_id in sorted(face_ids):
        result = _triangles(face_id, model._occ_faces[face_id])
        if result is None or len(result[1]) == 0:
            ranges.append((face_id, triangle_count, 0))
            continue
        face_positions, face_indices = result
        positions.append(np.asarray(face_positions, dtype=np.float32))
        indices.append(np.asarray(face_indices, dtype=np.uint32) + np.uint32(vertex_count))
        ranges.append((face_id, triangle_count, len(face_indices)))
        vertex_count += len(face_positions)
        triangle_count += len(face_indices)
    if positions:
        return np.concatenate(positions), np.concatenate(indices), ranges
    return np.zeros((0, 3), np.float32), np.zeros((0, 3), np.uint32), ranges


def _volume(solid: Any) -> Optional[float]:
    try:
        return float(occ.volume_props(solid).Mass())
    except Exception as exc:
        logger.debug("Solid volume for instance grouping failed: %s", exc)
        return None


def _is_mirrored(solid: Any) -> bool:
    try:
        return bool(solid.Location().Transformation().IsNegative())
    except Exception as exc:
        logger.debug("Solid location could not be read: %s", exc)
        return False


def _instance_of(solids: list, raw_names: list[Optional[str]]) -> list[int]:
    """Index of the first earlier solid this one is a copy of, else its own."""
    volumes: dict[int, Optional[float]] = {}

    def volume(k: int) -> Optional[float]:
        if k not in volumes:
            volumes[k] = _volume(solids[k])
        return volumes[k]

    mirrored = [_is_mirrored(solid) for solid in solids]
    result = []
    for k, solid in enumerate(solids):
        # A mirrored copy shares the TShape but is the opposite-hand part.
        match = next(
            (
                j
                for j in range(k)
                if mirrored[j] == mirrored[k] and solid.IsPartner(solids[j])
            ),
            None,
        )
        if match is None and raw_names[k] is not None:
            for j in range(k):
                if raw_names[j] != raw_names[k]:
                    continue
                a, b = volume(j), volume(k)
                if a is None or b is None:
                    continue
                if abs(a - b) <= _SAME_VOLUME * max(abs(a), abs(b)):
                    match = j
                    break
        result.append(k if match is None else match)
    return result


@dataclass
class MeshPlan:
    """Everything about a mesh that does not depend on the deflection."""

    loaded: LoadedModel
    model: ShapeModel
    solids: list
    faces_by_owner: dict[Optional[int], list[int]]  # solid index (None: no solid) -> face ids
    displays: list[str]
    raws: list[Optional[str]]
    instances: list[int]
    fingerprint: str
    ladder: list[Deflection]


@dataclass
class MeshOutcome:
    """Result of walking the ladder: a GLB that fits, or the size that did not."""

    glb: Optional[bytes]
    deflection: Optional[Deflection]
    step: Optional[int]  # ladder index built, None when nothing fitted
    steps_tried: int
    ladder_length: int
    smallest_bytes: int  # real length where a GLB was written, else the estimate


def prepare_mesh(
    loaded: LoadedModel,
    model: ShapeModel,
    part_names: Optional[list],
    face_details: list[dict],
) -> MeshPlan:
    """Work done once per request, before any step of the ladder.

    ``model`` must be the ``ShapeModel`` built from ``loaded.shape``: its face
    ids are the ones written. ``part_names`` holds one ``PartName(display,
    raw)`` per solid, or None for "Part k". ``face_details`` are the
    ``FaceDetail.model_dump(mode="json")`` dicts the fingerprint is taken from.
    """
    solids = list(occ.iter_unique_shapes(loaded.shape, occ.TopAbs_SOLID))

    faces_by_owner: dict[Optional[int], list[int]] = {}
    for face_id, owner in sorted(_face_owners(model, solids).items()):
        faces_by_owner.setdefault(owner, []).append(face_id)

    if part_names is None:
        displays = [f"Part {k + 1}" for k in range(len(solids))]
        raws: list[Optional[str]] = [None] * len(solids)
    else:
        if len(part_names) != len(solids):
            raise ValueError(
                f"{len(part_names)} part names for {len(solids)} solids; "
                "read_part_names must return one per solid"
            )
        displays = [name.display for name in part_names]
        raws = [name.raw for name in part_names]

    return MeshPlan(
        loaded=loaded,
        model=model,
        solids=solids,
        faces_by_owner=faces_by_owner,
        displays=displays,
        raws=raws,
        instances=_instance_of(solids, raws),
        fingerprint=face_fingerprint(face_details),
        ladder=_ladder_for(loaded.shape, model),
    )


def triangulate(plan: MeshPlan, deflection: Deflection) -> int:
    """Mesh the shape at ``deflection``; return the GLB size estimate in bytes.

    The binary part is exact - 12 bytes per vertex and per triangle of every
    face that has triangles - and the JSON part is its floor, so the estimate
    never exceeds the GLB ``write_mesh`` then produces (barring a face whose
    triangles cannot be read, which is written empty). Only counts are read.
    """
    occ.mesh_shape(plan.loaded.shape, deflection.linear, deflection.angular, deflection.relative)
    binary = 0
    for face_id, face in plan.model._occ_faces.items():
        try:
            nodes, triangles = occ.face_triangulation_size(face)
        except Exception as exc:
            logger.debug("Face %s triangulation size could not be read: %s", face_id, exc)
            continue
        if triangles:
            binary += 12 * nodes + 12 * triangles
    if binary:
        binary += _BIN_HEADER_BYTES
    return binary + _GLB_FIXED_BYTES + _RANGE_MIN_BYTES * len(plan.model._occ_faces)


def write_mesh(plan: MeshPlan, deflection: Deflection) -> bytes:
    """The face-linked GLB from the triangulation ``triangulate`` just made."""
    model = plan.model
    nodes: list[GlbNode] = []
    for k in range(len(plan.solids)):
        positions, indices, ranges = _group_geometry(model, plan.faces_by_owner.get(k, []))
        extras = {
            "solidIndex": k,
            "partName": plan.displays[k],
            "rawName": plan.raws[k],
            "instanceOf": plan.instances[k],
        }
        nodes.append(GlbNode(plan.displays[k], extras, positions, indices, ranges))

    loose = plan.faces_by_owner.get(None)
    if loose:
        positions, indices, ranges = _group_geometry(model, loose)
        extras = {
            "solidIndex": None,
            "partName": OTHER_SURFACES,
            "rawName": None,
            "instanceOf": None,
        }
        nodes.append(GlbNode(OTHER_SURFACES, extras, positions, indices, ranges))

    asset_extras = {
        "analysisVersion": ANALYSIS_VERSION,
        "sourceSha256": plan.loaded.sha256,
        "faceFingerprint": plan.fingerprint,
        "meshVersion": MESH_VERSION,
        "faceCount": len(model.faces),
        "solidCount": len(plan.solids),
        "deflection": asdict(deflection),
    }
    return write_glb(nodes, asset_extras)


def mesh_within_limit(plan: MeshPlan, max_bytes: int) -> MeshOutcome:
    """Walk the ladder fine to coarse; return the first GLB of at most ``max_bytes``.

    A step whose estimate is already over the limit is not written. A written
    GLB is still checked by its real length.
    """
    smallest: Optional[int] = None
    for step, deflection in enumerate(plan.ladder):
        size = triangulate(plan, deflection)
        if size <= max_bytes:
            glb = write_mesh(plan, deflection)
            if len(glb) <= max_bytes:
                return MeshOutcome(glb, deflection, step, step + 1, len(plan.ladder), len(glb))
            size = len(glb)
            del glb
        smallest = size if smallest is None else min(smallest, size)
    return MeshOutcome(None, None, None, len(plan.ladder), len(plan.ladder), smallest or 0)


def build_mesh(
    loaded: LoadedModel,
    model: ShapeModel,
    part_names: Optional[list],
    deflection: Deflection,
    face_details: list[dict],
) -> bytes:
    """Triangulate ``loaded.shape`` at one deflection and return the GLB.

    The arguments are those of :func:`prepare_mesh`.
    """
    plan = prepare_mesh(loaded, model, part_names, face_details)
    triangulate(plan, deflection)
    return write_mesh(plan, deflection)
