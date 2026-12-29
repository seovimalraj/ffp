"""GLB writer and reader. Pure numpy: no kernel needed."""

import json
import struct

import numpy as np
import pytest

from app.machining.glb import GlbNode, read_glb, write_glb

POS_A = np.array([[0, 0, 0], [10, 0, 0], [10, 5, 0], [0, 5, -2.5]], dtype=np.float32)
IDX_A = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.uint32)
POS_B = np.array([[1, 1, 1], [2, 1, 1], [1, 2, 1]], dtype=np.float32)
IDX_B = np.array([[0, 1, 2]], dtype=np.uint32)


def _empty_node(name="Degenerate"):
    return GlbNode(
        name,
        {"solidIndex": 1},
        np.zeros((0, 3), dtype=np.float32),
        np.zeros((0, 3), dtype=np.uint32),
        [(4, 0, 0), (5, 0, 0)],
    )


def _read_accessor(gltf, bin_, index):
    accessor = gltf["accessors"][index]
    view = gltf["bufferViews"][accessor["bufferView"]]
    dtype = {5126: "<f4", 5125: "<u4"}[accessor["componentType"]]
    width = {"VEC3": 3, "SCALAR": 1}[accessor["type"]]
    return np.frombuffer(bin_, dtype, accessor["count"] * width, view["byteOffset"])


def test_round_trip_two_nodes():
    a = GlbNode("Plate", {"solidIndex": 0}, POS_A, IDX_A, [(1, 0, 2), (2, 2, 0)])
    b = GlbNode("Other surfaces", {"solidIndex": None}, POS_B, IDX_B, [(7, 0, 1)])
    data = write_glb([a, b], {"meshVersion": 1})
    assert data[:4] == b"glTF" and struct.unpack("<I", data[4:8])[0] == 2
    assert len(data) % 4 == 0
    gltf, bin_ = read_glb(data)
    assert [n["name"] for n in gltf["nodes"]] == ["Plate", "Other surfaces"]
    assert gltf["nodes"][1]["extras"]["solidIndex"] is None
    assert gltf["meshes"][0]["extras"]["faceRanges"] == [[1, 0, 2], [2, 2, 0]]
    acc = gltf["accessors"][gltf["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]
    assert acc["min"] == POS_A.min(0).tolist() and acc["max"] == POS_A.max(0).tolist()
    assert gltf["asset"]["version"] == "2.0" and gltf["asset"]["extras"] == {"meshVersion": 1}


def test_layout_is_valid_gltf_and_holds_the_geometry():
    a = GlbNode("Plate", {"solidIndex": 0}, POS_A, IDX_A, [(1, 0, 2)])
    b = GlbNode("Pin", {"solidIndex": 1}, POS_B, IDX_B, [(7, 0, 1)])
    data = write_glb([a, b], {})

    total, json_length = struct.unpack("<II", data[8:16])
    assert total == len(data) and json_length % 4 == 0
    gltf, bin_ = read_glb(data)
    assert gltf["scene"] == 0 and gltf["scenes"] == [{"nodes": [0, 1]}]
    assert gltf["buffers"] == [{"byteLength": len(bin_)}]
    assert [v["byteOffset"] % 4 for v in gltf["bufferViews"]] == [0, 0, 0, 0]
    assert [v["target"] for v in gltf["bufferViews"]] == [34962, 34963, 34962, 34963]

    for node, source in zip(gltf["nodes"], (a, b)):
        (primitive,) = gltf["meshes"][node["mesh"]]["primitives"]
        assert primitive["mode"] == 4
        position = primitive["attributes"]["POSITION"]
        indices = primitive["indices"]
        assert gltf["accessors"][position]["type"] == "VEC3"
        assert gltf["accessors"][indices]["type"] == "SCALAR"
        assert gltf["accessors"][indices]["componentType"] == 5125
        np.testing.assert_array_equal(
            _read_accessor(gltf, bin_, position).reshape(-1, 3), source.positions
        )
        np.testing.assert_array_equal(
            _read_accessor(gltf, bin_, indices).reshape(-1, 3), source.indices
        )


def test_numpy_face_ids_are_written_as_json_ints():
    ranges = [(np.int64(1), np.int32(0), np.uint32(2))]
    gltf, _ = read_glb(write_glb([GlbNode("Plate", {}, POS_A, IDX_A, ranges)], {}))
    assert gltf["meshes"][0]["extras"]["faceRanges"] == [[1, 0, 2]]


def test_empty_node_is_written_without_primitive_data():
    empty = _empty_node()
    full = GlbNode("Pin", {"solidIndex": 0}, POS_B, IDX_B, [(7, 0, 1)])
    gltf, _ = read_glb(write_glb([empty, full], {}))

    assert "mesh" not in gltf["nodes"][0]
    assert gltf["nodes"][0]["extras"] == {"solidIndex": 1, "faceRanges": [[4, 0, 0], [5, 0, 0]]}
    assert gltf["nodes"][1]["extras"] == {"solidIndex": 0}
    assert gltf["nodes"][1]["mesh"] == 0 and len(gltf["meshes"]) == 1
    assert [a["count"] for a in gltf["accessors"]] == [3, 3]
    assert empty.extras == {"solidIndex": 1}  # the caller's dict is not changed


def test_only_empty_nodes_writes_no_buffer_and_no_empty_arrays():
    data = write_glb([_empty_node()], {})
    gltf, bin_ = read_glb(data)
    assert bin_ == b""
    assert struct.unpack("<I", data[8:12])[0] == len(data)
    assert not {"meshes", "accessors", "bufferViews", "buffers"} & gltf.keys()


def _glb(*chunks, magic=b"glTF", version=2):
    body = b"".join(struct.pack("<I4s", len(p), kind) + p for kind, p in chunks)
    return struct.pack("<4sII", magic, version, 12 + len(body)) + body


JSON_CHUNK = (b"JSON", json.dumps({"asset": {"version": "2.0"}}).encode().ljust(32))


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not a glb file at all",
        _glb(JSON_CHUNK, magic=b"gltf"),
        _glb(JSON_CHUNK, version=1),
        _glb((b"BIN\0", b"\0\0\0\0")),
        _glb(JSON_CHUNK, (b"XXXX", b"\0\0\0\0")),
        _glb(JSON_CHUNK)[:-4],
    ],
    ids=["empty", "text", "magic", "version", "first-chunk", "second-chunk", "truncated"],
)
def test_read_glb_rejects_garbage(data):
    with pytest.raises(ValueError):
        read_glb(data)
