"""Minimal binary glTF 2.0 (GLB) writer and reader, numpy only.

One scene, every node a root, one buffer. Face ranges
``[faceId, firstTriangle, triangleCount]`` live in ``mesh.extras.faceRanges``,
or in ``node.extras.faceRanges`` for a node with no triangles (glTF forbids an
empty mesh).
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass

import numpy as np

_MAGIC = b"glTF"
_VERSION = 2
_JSON = b"JSON"
_BIN = b"BIN\x00"

_FLOAT = 5126
_UNSIGNED_INT = 5125
_ARRAY_BUFFER = 34962
_ELEMENT_ARRAY_BUFFER = 34963
_TRIANGLES = 4


@dataclass
class GlbNode:
    name: str
    extras: dict
    positions: np.ndarray  # (N, 3)
    indices: np.ndarray  # (M, 3), 0-based into positions
    face_ranges: list[tuple[int, int, int]]


def write_glb(nodes: list[GlbNode], asset_extras: dict) -> bytes:
    binary = bytearray()
    views: list[dict] = []
    accessors: list[dict] = []
    meshes: list[dict] = []
    gltf_nodes: list[dict] = []

    def add_accessor(array: np.ndarray, target: int, **fields) -> int:
        # float32 and uint32 only, so every view stays 4-byte aligned.
        views.append({"buffer": 0, "byteOffset": len(binary), "byteLength": array.nbytes, "target": target})
        binary.extend(array.tobytes())
        accessors.append({"bufferView": len(views) - 1, **fields})
        return len(accessors) - 1

    for node in nodes:
        ranges = [[int(value) for value in face_range] for face_range in node.face_ranges]
        entry = {"name": node.name, "extras": dict(node.extras)}
        indices = np.asarray(node.indices, dtype="<u4").reshape(-1)
        if indices.size:
            positions = np.asarray(node.positions, dtype="<f4").reshape(-1, 3)
            position = add_accessor(
                positions,
                _ARRAY_BUFFER,
                componentType=_FLOAT,
                count=len(positions),
                type="VEC3",
                min=positions.min(axis=0).tolist(),
                max=positions.max(axis=0).tolist(),
            )
            index = add_accessor(
                indices,
                _ELEMENT_ARRAY_BUFFER,
                componentType=_UNSIGNED_INT,
                count=indices.size,
                type="SCALAR",
            )
            primitive = {"attributes": {"POSITION": position}, "indices": index, "mode": _TRIANGLES}
            entry["mesh"] = len(meshes)
            meshes.append({"primitives": [primitive], "extras": {"faceRanges": ranges}})
        else:
            entry["extras"]["faceRanges"] = ranges
        gltf_nodes.append(entry)

    # glTF does not allow empty arrays or a zero-length buffer, so drop them.
    gltf = {
        "asset": {"version": "2.0", "extras": asset_extras},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(gltf_nodes)))} if gltf_nodes else {}],
    }
    arrays = {"nodes": gltf_nodes, "meshes": meshes, "accessors": accessors, "bufferViews": views}
    gltf.update({key: value for key, value in arrays.items() if value})
    if binary:
        gltf["buffers"] = [{"byteLength": len(binary)}]

    text = json.dumps(gltf, separators=(",", ":"), allow_nan=False).encode("utf-8")
    text += b" " * (-len(text) % 4)
    length = 12 + 8 + len(text) + (8 + len(binary) if binary else 0)
    parts = [struct.pack("<4sII", _MAGIC, _VERSION, length), struct.pack("<I4s", len(text), _JSON), text]
    if binary:
        parts += [struct.pack("<I4s", len(binary), _BIN), binary]
    # One join, so the binary chunk is copied once rather than three times.
    return b"".join(parts)


def read_glb(data: bytes) -> tuple[dict, bytes]:
    """Return the JSON chunk and the BIN chunk (``b""`` when there is none)."""
    if len(data) < 12:
        raise ValueError("Not a GLB: shorter than the header")
    magic, version, length = struct.unpack_from("<4sII", data)
    if magic != _MAGIC:
        raise ValueError(f"Not a GLB: bad magic {magic!r}")
    if version != _VERSION:
        raise ValueError(f"Unsupported GLB version {version}")
    if length != len(data):
        raise ValueError(f"GLB length is {len(data)}, header says {length}")

    chunks: list[bytes] = []
    offset = 12
    for expected in (_JSON, _BIN):
        if expected == _BIN and offset == len(data):
            break
        if offset + 8 > len(data):
            raise ValueError("Truncated GLB chunk header")
        size, kind = struct.unpack_from("<I4s", data, offset)
        offset += 8
        if kind != expected:
            raise ValueError(f"Expected GLB chunk {expected!r}, got {kind!r}")
        if offset + size > len(data):
            raise ValueError("Truncated GLB chunk")
        chunks.append(data[offset : offset + size])
        offset += size

    return json.loads(chunks[0]), chunks[1] if len(chunks) > 1 else b""
