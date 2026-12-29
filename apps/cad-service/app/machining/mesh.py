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


@dataclass
class Deflection:
    linear: float  # mm
    angular: float  # rad
    relative: bool = False


def deflection_ladder(bbox_min: Sequence[float], bbox_max: Sequence[float]) -> list[Deflection]:
    """Five steps from fine to coarse, for retrying a mesh that is too big."""
    diag = math.dist(bbox_min, bbox_max)
    linear = max(0.01, diag * 0.0005)
    angular = _FIRST_ANGULAR
    ladder = []
    for _ in range(_LADDER_STEPS):
        ladder.append(Deflection(linear, angular))
        linear *= 2.0
        angular = min(angular * 1.5, _MAX_ANGULAR)
    return ladder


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
    except Exception:
        return None


def _instance_of(solids: list, raw_names: list[Optional[str]]) -> list[int]:
    """Index of the first earlier solid this one is a copy of, else its own."""
    volumes: dict[int, Optional[float]] = {}

    def volume(k: int) -> Optional[float]:
        if k not in volumes:
            volumes[k] = _volume(solids[k])
        return volumes[k]

    result = []
    for k, solid in enumerate(solids):
        match = next((j for j in range(k) if solid.IsPartner(solids[j])), None)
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


def build_mesh(
    loaded: LoadedModel,
    model: ShapeModel,
    part_names: Optional[list],
    deflection: Deflection,
    face_details: list[dict],
) -> bytes:
    """Triangulate ``loaded.shape`` and return the face-linked GLB.

    ``model`` must be the ``ShapeModel`` built from ``loaded.shape``: its face
    ids are the ones written. ``part_names`` holds one ``PartName(display,
    raw)`` per solid, or None for "Part k". ``face_details`` are the
    ``FaceDetail.model_dump(mode="json")`` dicts the fingerprint is taken from.
    """
    shape = loaded.shape
    occ.mesh_shape(shape, deflection.linear, deflection.angular, deflection.relative)

    solids = list(occ.iter_unique_shapes(shape, occ.TopAbs_SOLID))
    owners = _face_owners(model, solids)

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
    instances = _instance_of(solids, raws)

    nodes: list[GlbNode] = []
    for k in range(len(solids)):
        positions, indices, ranges = _group_geometry(
            model, [f for f, owner in owners.items() if owner == k]
        )
        extras = {
            "solidIndex": k,
            "partName": displays[k],
            "rawName": raws[k],
            "instanceOf": instances[k],
        }
        nodes.append(GlbNode(displays[k], extras, positions, indices, ranges))

    loose = [f for f, owner in owners.items() if owner is None]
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
        "sourceSha256": loaded.sha256,
        "faceFingerprint": face_fingerprint(face_details),
        "meshVersion": MESH_VERSION,
        "faceCount": len(model.faces),
        "solidCount": len(solids),
        "deflection": asdict(deflection),
    }
    return write_glb(nodes, asset_extras)
