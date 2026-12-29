"""Face-linked mesher: every analysis face id maps to its own triangle range."""

from __future__ import annotations

import os
import struct
from dataclasses import asdict
from types import SimpleNamespace

import numpy as np
import pytest

from app.machining import occ
from app.machining.fingerprint import face_fingerprint
from app.machining.glb import read_glb
from app.machining.parser import LoadedModel
from app.machining import mesh as mesh_module
from app.machining.mesh import (
    MESH_VERSION,
    Deflection,
    build_mesh,
    deflection_ladder,
    mesh_within_limit,
    prepare_mesh,
    triangulate,
    write_mesh,
)
from app.machining.schemas import ANALYSIS_VERSION
from app.machining.service import MachiningAnalysisService, fingerprint_face_details
from app.machining.topology import TopologyAnalyzer

from . import fixtures
from .conftest import requires_kernel


def _prepare(parser, path):
    loaded = parser.load(path, os.path.basename(path), os.path.getsize(path), "0" * 64)
    model = TopologyAnalyzer(parser.config).build(loaded.shape)
    details = [
        d.model_dump(mode="json")
        for d in MachiningAnalysisService(parser.config)._face_details(model)
    ]
    return loaded, model, details


def _mesh(parser, path):
    loaded, model, details = _prepare(parser, path)
    step = deflection_ladder(model.bbox_min, model.bbox_max)[0]
    return model, details, read_glb(build_mesh(loaded, model, None, step, details))


def all_face_ranges(gltf):
    """Every [faceId, first, count] in the file, from meshes or empty nodes."""
    ranges = []
    for node in gltf["nodes"]:
        if "mesh" in node:
            ranges += gltf["meshes"][node["mesh"]]["extras"]["faceRanges"]
        else:
            ranges += node["extras"]["faceRanges"]
    return ranges


def _position_accessor(gltf, node):
    mesh = gltf["meshes"][node["mesh"]]
    return gltf["accessors"][mesh["primitives"][0]["attributes"]["POSITION"]]


# -- deflection ladder ---------------------------------------------------------


def test_deflection_ladder_doubles_linear_and_caps_angular():
    ladder = deflection_ladder((0.0, 0.0, 0.0), (300.0, 400.0, 0.0))  # diag 500
    assert len(ladder) == 5
    assert ladder[0] == Deflection(0.25, 0.35, False)
    assert [s.linear for s in ladder] == [0.25, 0.5, 1.0, 2.0, 4.0]
    assert [round(s.angular, 6) for s in ladder] == [0.35, 0.525, 0.7875, 1.0, 1.0]


def test_deflection_ladder_has_a_floor_for_tiny_parts():
    assert deflection_ladder((0, 0, 0), (1, 1, 1))[0].linear == 0.01


# -- mesh ----------------------------------------------------------------------


@requires_kernel
def test_every_face_appears_exactly_once(parser, tmp_path):
    model, _, (gltf, _) = _mesh(parser, fixtures.plate_with_hole_pattern(tmp_path))
    ids = [r[0] for r in all_face_ranges(gltf)]
    assert sorted(ids) == sorted(model.faces) and len(ids) == len(set(ids))
    assert all(r[2] > 0 for r in all_face_ranges(gltf))


@requires_kernel
def test_triangle_counts_add_up(parser, tmp_path):
    _, _, (gltf, _) = _mesh(parser, fixtures.plate_with_hole_pattern(tmp_path))
    for mesh in gltf["meshes"]:
        ranges = mesh["extras"]["faceRanges"]
        index_count = gltf["accessors"][mesh["primitives"][0]["indices"]]["count"]
        assert sum(r[2] for r in ranges) == index_count // 3
        running = 0
        for _, first, count in ranges:
            assert first == running
            running += count


@requires_kernel
def test_faces_are_listed_in_face_id_order(parser, tmp_path):
    _, _, (gltf, _) = _mesh(parser, fixtures.plate_with_hole_pattern(tmp_path))
    ids = [r[0] for r in all_face_ranges(gltf)]
    assert ids == sorted(ids)


@requires_kernel
def test_two_body_assembly_gives_one_node_per_solid(parser, tmp_path):
    model, _, (gltf, _) = _mesh(parser, fixtures.two_body_assembly(tmp_path))
    nodes = gltf["nodes"]
    assert [n["extras"]["solidIndex"] for n in nodes] == [0, 1]
    assert [n["name"] for n in nodes] == ["Part 1", "Part 2"]
    assert nodes[0]["extras"] == {
        "solidIndex": 0,
        "partName": "Part 1",
        "rawName": None,
        "instanceOf": 0,
    }
    assert nodes[1]["extras"]["instanceOf"] == 1  # same box, but not a shared shape
    # Each box keeps its own faces: 6 apiece, none merged into solid 0.
    per_node = [len(gltf["meshes"][n["mesh"]]["extras"]["faceRanges"]) for n in nodes]
    assert per_node == [6, 6]
    xs = sorted(_position_accessor(gltf, n)["min"][0] for n in nodes)
    assert np.allclose(xs, [0.0, 50.0], atol=1e-3)


@requires_kernel
def test_repeated_bolts_stay_distinct_and_grouped(parser, tmp_path):
    _, _, (gltf, _) = _mesh(parser, fixtures.assembly_with_repeated_bolts(tmp_path))
    nodes = gltf["nodes"]
    assert len(nodes) == 4
    bolts = [n for n in nodes if _position_accessor(gltf, n)["max"][2] > 25]
    assert len(bolts) == 3
    min_x = sorted(_position_accessor(gltf, n)["min"][0] for n in bolts)
    assert np.allclose(min_x, [17.0, 47.0, 77.0], atol=0.05)
    first = min(n["extras"]["solidIndex"] for n in bolts)
    assert [n["extras"]["instanceOf"] for n in bolts] == [first, first, first]
    plate = next(n for n in nodes if n not in bolts)
    assert plate["extras"]["instanceOf"] == plate["extras"]["solidIndex"]


@requires_kernel
def test_repeated_bolts_share_one_shape_after_the_step_round_trip(parser, tmp_path):
    plan = _plan(parser, fixtures.assembly_with_repeated_bolts(tmp_path))
    groups: dict = {}
    for k, first in enumerate(plan.instances):
        groups.setdefault(first, []).append(plan.solids[k])
    (bolts,) = [solids for solids in groups.values() if len(solids) > 1]
    assert len(bolts) == 3
    assert all(b.IsPartner(bolts[0]) for b in bolts[1:])


@requires_kernel
def test_sewn_shell_meshes_from_repaired_shape(parser, tmp_path):
    model, _, (gltf, _) = _mesh(parser, fixtures.shell_without_solid(tmp_path))
    assert gltf["asset"]["extras"]["faceCount"] == len(model.faces)
    assert len(gltf["nodes"]) == 1
    assert gltf["nodes"][0]["extras"]["solidIndex"] == 0
    assert sorted(r[0] for r in all_face_ranges(gltf)) == sorted(model.faces)


@requires_kernel
def test_inch_step_meshes_in_mm(parser, tmp_path):
    model, _, (gltf, _) = _mesh(parser, fixtures.block_declared_in_inches(tmp_path))
    accessors = [_position_accessor(gltf, n) for n in gltf["nodes"]]
    low = np.min([a["min"] for a in accessors], axis=0)
    high = np.max([a["max"] for a in accessors], axis=0)
    assert np.allclose(low, model.bbox_min, atol=1e-3)
    assert np.allclose(high, model.bbox_max, atol=1e-3)
    assert np.allclose(high - low, [101.6, 76.2, 50.8], atol=1e-3)


@requires_kernel
def test_asset_extras(parser, tmp_path):
    model, details, (gltf, _) = _mesh(parser, fixtures.two_body_assembly(tmp_path))
    extras = gltf["asset"]["extras"]
    step = deflection_ladder(model.bbox_min, model.bbox_max)[0]
    assert extras == {
        "analysisVersion": ANALYSIS_VERSION,
        "sourceSha256": "0" * 64,
        "faceFingerprint": face_fingerprint(details),
        "meshVersion": MESH_VERSION,
        "faceCount": len(model.faces),
        "solidCount": 2,
        "deflection": {"linear": step.linear, "angular": step.angular, "relative": False},
    }
    assert MESH_VERSION == 1


@requires_kernel
def test_fingerprint_comes_from_the_passed_details(parser, tmp_path):
    loaded, model, details = _prepare(parser, fixtures.two_body_assembly(tmp_path))
    details[0] = {**details[0], "area_mm2": details[0]["area_mm2"] + 1.0}
    step = deflection_ladder(model.bbox_min, model.bbox_max)[0]
    gltf, _ = read_glb(build_mesh(loaded, model, None, step, details))
    assert gltf["asset"]["extras"]["faceFingerprint"] == face_fingerprint(details)


@requires_kernel
def test_face_that_fails_to_mesh_is_listed_with_zero(parser, tmp_path, monkeypatch):
    loaded, model, details = _prepare(parser, fixtures.plate_with_hole_pattern(tmp_path))
    step = deflection_ladder(model.bbox_min, model.bbox_max)[0]
    baseline = {r[0]: r[2] for r in all_face_ranges(read_glb(
        build_mesh(loaded, model, None, step, details))[0])}

    broken = model._occ_faces[3]
    real = occ.face_triangles
    monkeypatch.setattr(
        occ, "face_triangles", lambda face: None if face.IsSame(broken) else real(face)
    )
    gltf, _ = read_glb(build_mesh(loaded, model, None, step, details))
    counts = {r[0]: r[2] for r in all_face_ranges(gltf)}
    assert counts[3] == 0
    assert {k: v for k, v in counts.items() if k != 3} == {
        k: v for k, v in baseline.items() if k != 3
    }


@requires_kernel
def test_face_whose_triangulation_raises_is_listed_with_zero(parser, tmp_path, monkeypatch):
    loaded, model, details = _prepare(parser, fixtures.plate_with_hole_pattern(tmp_path))
    broken = model._occ_faces[2]
    real = occ.face_triangles

    def flaky(face):
        if face.IsSame(broken):
            raise RuntimeError("kernel said no")
        return real(face)

    monkeypatch.setattr(occ, "face_triangles", flaky)
    step = deflection_ladder(model.bbox_min, model.bbox_max)[0]
    gltf, _ = read_glb(build_mesh(loaded, model, None, step, details))
    counts = {r[0]: r[2] for r in all_face_ranges(gltf)}
    assert counts[2] == 0 and len(counts) == len(model.faces)


def _box_with_loose_faces(tmp_path):
    """A solid box plus two loose faces of another box, in one compound."""
    loose = fixtures._box(200, 0, 0, 30, 30, 30)
    faces = list(occ.iter_unique_shapes(loose, occ.TopAbs_FACE))[:2]
    compound = occ.make_compound([fixtures._box(0, 0, 0, 20, 20, 20)] + faces)
    return fixtures._write_step(compound, tmp_path / "box_with_loose_faces.step")


@requires_kernel
def test_faces_in_no_solid_go_to_other_surfaces(parser, tmp_path):
    model, _, (gltf, _) = _mesh(parser, _box_with_loose_faces(tmp_path))
    nodes = gltf["nodes"]
    assert [n["name"] for n in nodes] == ["Part 1", "Other surfaces"]
    assert nodes[1]["extras"] == {
        "solidIndex": None,
        "partName": "Other surfaces",
        "rawName": None,
        "instanceOf": None,
    }
    other = gltf["meshes"][nodes[1]["mesh"]]["extras"]["faceRanges"]
    assert len(other) == 2 and all(r[2] > 0 for r in other)
    assert _position_accessor(gltf, nodes[1])["min"][0] >= 199.999
    ids = [r[0] for r in all_face_ranges(gltf)]
    assert sorted(ids) == sorted(model.faces) and len(ids) == len(set(ids))
    assert gltf["asset"]["extras"]["solidCount"] == 1


def _read_accessor(gltf, bin_, index):
    accessor = gltf["accessors"][index]
    view = gltf["bufferViews"][accessor["bufferView"]]
    dtype = {5126: "<f4", 5125: "<u4"}[accessor["componentType"]]
    width = {"VEC3": 3, "SCALAR": 1}[accessor["type"]]
    data = np.frombuffer(bin_, dtype, accessor["count"] * width, view["byteOffset"])
    return data.reshape(-1, 3)


def _assert_ranges_lie_on_their_faces(model, gltf, bin_):
    """Each range's vertices sit inside the box of the face it names."""
    tolerance = 1e-3
    for node in gltf["nodes"]:
        if "mesh" not in node:
            continue
        mesh = gltf["meshes"][node["mesh"]]
        primitive = mesh["primitives"][0]
        positions = _read_accessor(gltf, bin_, primitive["attributes"]["POSITION"])
        triangles = _read_accessor(gltf, bin_, primitive["indices"])
        for face_id, first, count in mesh["extras"]["faceRanges"]:
            points = positions[triangles[first : first + count].ravel()]
            face = model.faces[face_id]
            assert np.all(points >= np.array(face.bbox_min) - tolerance), face_id
            assert np.all(points <= np.array(face.bbox_max) + tolerance), face_id


@requires_kernel
def test_each_range_holds_its_own_faces_triangles(parser, tmp_path):
    model, _, (gltf, bin_) = _mesh(parser, fixtures.plate_with_hole_pattern(tmp_path))
    _assert_ranges_lie_on_their_faces(model, gltf, bin_)


@requires_kernel
def test_instanced_bolt_ranges_hold_their_own_faces_triangles(parser, tmp_path):
    model, _, (gltf, bin_) = _mesh(parser, fixtures.assembly_with_repeated_bolts(tmp_path))
    _assert_ranges_lie_on_their_faces(model, gltf, bin_)


@requires_kernel
def test_face_shared_by_two_solids_is_listed_once_under_the_first(parser):
    # Built in memory: a STEP round trip duplicates the shared face.
    args = fixtures._mod("TopTools").TopTools_ListOfShape()
    args.Append(fixtures._box(0, 0, 0, 10, 10, 10))
    args.Append(fixtures._box(10, 0, 0, 10, 10, 10))
    fuse = fixtures._mod("BRepAlgoAPI").BRepAlgoAPI_BuilderAlgo()
    fuse.SetArguments(args)
    fuse.Build()
    loaded = LoadedModel(fuse.Shape(), "shared.step", "STEP", 0, "0" * 64, "")
    model = TopologyAnalyzer(parser.config).build(loaded.shape)
    assert len(model.faces) == 11
    details = [
        d.model_dump(mode="json")
        for d in MachiningAnalysisService(parser.config)._face_details(model)
    ]
    step = deflection_ladder(model.bbox_min, model.bbox_max)[0]
    gltf, bin_ = read_glb(build_mesh(loaded, model, None, step, details))
    per_node = [gltf["meshes"][n["mesh"]]["extras"]["faceRanges"] for n in gltf["nodes"]]
    assert [len(r) for r in per_node] == [6, 5]
    ids = [r[0] for r in all_face_ranges(gltf)]
    assert sorted(ids) == sorted(model.faces) and len(ids) == len(set(ids))
    shared = [f for f, rec in model.faces.items() if abs(rec.bbox_min[0] - 10) < 1e-6
              and abs(rec.bbox_max[0] - 10) < 1e-6]
    assert len(shared) == 1 and shared[0] in [r[0] for r in per_node[0]]
    _assert_ranges_lie_on_their_faces(model, gltf, bin_)


@requires_kernel
def test_no_other_surfaces_node_when_every_face_is_in_a_solid(parser, tmp_path):
    _, _, (gltf, _) = _mesh(parser, fixtures.two_body_assembly(tmp_path))
    assert all(n["name"] != "Other surfaces" for n in gltf["nodes"])


# -- fixtures consumed by Task 5 -----------------------------------------------


def _solid_count(parser, path):
    loaded = parser.load(path, os.path.basename(path), os.path.getsize(path), "0" * 64)
    return len(list(occ.iter_unique_shapes(loaded.shape, occ.TopAbs_SOLID)))


@requires_kernel
def test_named_assembly_loads_with_four_solids(parser, tmp_path):
    assert _solid_count(parser, fixtures.named_assembly(tmp_path)) == 4


@requires_kernel
def test_flat_multibody_named_loads_with_two_solids(parser, tmp_path):
    assert _solid_count(parser, fixtures.flat_multibody_named(tmp_path)) == 2


# -- ladder cost: plan once, estimate before writing ---------------------------


def _plan(parser, path, part_names=None):
    loaded, model, details = _prepare(parser, path)
    return prepare_mesh(loaded, model, part_names, details)


@requires_kernel
def test_plan_groups_face_ids_by_owner_once(parser, tmp_path):
    plan = _plan(parser, _box_with_loose_faces(tmp_path))
    assert set(plan.faces_by_owner) == {0, None}
    assert len(plan.faces_by_owner[0]) == 6 and len(plan.faces_by_owner[None]) == 2
    for ids in plan.faces_by_owner.values():
        assert ids == sorted(ids)
    assert sorted(sum(plan.faces_by_owner.values(), [])) == sorted(plan.model.faces)


@requires_kernel
def test_estimate_is_a_lower_bound_within_the_json_of_the_real_size(parser, tmp_path):
    plan = _plan(parser, fixtures.plate_with_hole_pattern(tmp_path))
    for step in plan.ladder[:2]:
        estimate = triangulate(plan, step)
        glb = write_mesh(plan, step)
        (json_length,) = struct.unpack_from("<I", glb, 12)
        assert estimate <= len(glb) <= estimate + json_length


@requires_kernel
def test_build_mesh_equals_triangulate_then_write(parser, tmp_path):
    loaded, model, details = _prepare(parser, fixtures.two_body_assembly(tmp_path))
    plan = prepare_mesh(loaded, model, None, details)
    step = plan.ladder[1]
    triangulate(plan, step)
    assert write_mesh(plan, step) == build_mesh(loaded, model, None, step, details)


@requires_kernel
def test_ladder_stops_at_the_first_step_that_fits(parser, tmp_path):
    plan = _plan(parser, fixtures.plate_with_hole_pattern(tmp_path))
    sizes = []
    for step in plan.ladder:
        triangulate(plan, step)
        sizes.append(len(write_mesh(plan, step)))
    k = next(i for i, size in enumerate(sizes) if size < sizes[0])

    outcome = mesh_within_limit(plan, sizes[k])

    assert (outcome.step, outcome.steps_tried, len(outcome.glb)) == (k, k + 1, sizes[k])
    assert outcome.deflection == plan.ladder[k]
    gltf, _ = read_glb(outcome.glb)
    assert gltf["asset"]["extras"]["deflection"] == asdict(plan.ladder[k])


def _fake_ladder(monkeypatch, estimates, sizes):
    """A plan whose steps estimate and write the given sizes; returns the writes."""
    plan = SimpleNamespace(ladder=deflection_ladder((0, 0, 0), (300, 400, 0)))
    written: list = []
    monkeypatch.setattr(
        mesh_module, "triangulate", lambda p, d: estimates[plan.ladder.index(d)]
    )

    def write(p, d):
        written.append(d)
        return b"x" * sizes[len(written) - 1]

    monkeypatch.setattr(mesh_module, "write_mesh", write)
    return plan, written


def test_a_step_estimated_over_the_limit_is_not_written(monkeypatch):
    plan, written = _fake_ladder(monkeypatch, [900, 800, 50, 40, 30], [50])
    outcome = mesh_within_limit(plan, 100)
    assert written == [plan.ladder[2]]
    assert (outcome.step, outcome.steps_tried, outcome.glb) == (2, 3, b"x" * 50)


def test_when_every_estimate_is_over_nothing_is_written(monkeypatch):
    plan, written = _fake_ladder(monkeypatch, [900, 800, 700, 600, 500], [])
    outcome = mesh_within_limit(plan, 100)
    assert written == []
    assert outcome.glb is None and outcome.step is None
    assert (outcome.steps_tried, outcome.smallest_bytes) == (5, 500)


def test_a_written_glb_is_checked_by_its_real_length(monkeypatch):
    plan, written = _fake_ladder(monkeypatch, [10] * 5, [150, 120, 90])
    outcome = mesh_within_limit(plan, 100)
    assert len(written) == 3 and outcome.step == 2 and len(outcome.glb) == 90


def test_smallest_size_mixes_estimates_and_real_lengths(monkeypatch):
    plan, _ = _fake_ladder(monkeypatch, [900, 10, 800, 700, 600], [150])
    outcome = mesh_within_limit(plan, 100)
    assert outcome.glb is None and outcome.smallest_bytes == 150


@requires_kernel
def test_fingerprint_face_details_is_the_dumped_service_list(parser, tmp_path):
    _, model, details = _prepare(parser, fixtures.plate_with_hole_pattern(tmp_path))
    assert fingerprint_face_details(model, parser.config) == details


# -- degenerate bounding box ---------------------------------------------------


@requires_kernel
def test_a_zero_model_box_takes_the_ladder_from_the_shape(parser, tmp_path):
    loaded, model, details = _prepare(parser, fixtures.plate_with_hole_pattern(tmp_path))
    expected = deflection_ladder(model.bbox_min, model.bbox_max)
    model.bbox_min = model.bbox_max = (0.0, 0.0, 0.0)
    plan = prepare_mesh(loaded, model, None, details)
    assert [s.linear for s in plan.ladder] == pytest.approx([s.linear for s in expected])


@requires_kernel
def test_with_no_box_at_all_the_ladder_starts_at_a_tenth_of_a_mm(
    parser, tmp_path, monkeypatch
):
    loaded, model, details = _prepare(parser, fixtures.plate_with_hole_pattern(tmp_path))
    model.bbox_min = model.bbox_max = (0.0, 0.0, 0.0)
    monkeypatch.setattr(occ, "add_to_bbox", lambda shape, box, use_triangulation=False: None)
    plan = prepare_mesh(loaded, model, None, details)
    assert [s.linear for s in plan.ladder] == pytest.approx([0.1, 0.2, 0.4, 0.8, 1.6])


# -- mirrored instances --------------------------------------------------------


def _located(shape, trsf):
    return shape.Moved(fixtures._mod("TopLoc").TopLoc_Location(trsf), False)


@requires_kernel
def test_a_mirrored_copy_is_not_an_instance_of_the_original(parser):
    gp = fixtures._mod("gp")
    box = fixtures._box(0, 0, 0, 10, 20, 30)
    mirror = gp.gp_Trsf()
    mirror.SetMirror(gp.gp_Ax2(gp.gp_Pnt(-5, 0, 0), gp.gp_Dir(1, 0, 0)))
    shift = gp.gp_Trsf()
    shift.SetTranslation(gp.gp_Vec(0, 50, 0))
    solids = [box, _located(box, mirror), _located(box, shift)]
    assert solids[1].IsPartner(box) and solids[2].IsPartner(box)
    loaded = LoadedModel(occ.make_compound(solids), "lr.step", "STEP", 0, "0" * 64, "")
    model = TopologyAnalyzer(parser.config).build(loaded.shape)
    details = [
        d.model_dump(mode="json")
        for d in MachiningAnalysisService(parser.config)._face_details(model)
    ]
    plan = prepare_mesh(loaded, model, None, details)
    assert len(plan.solids) == 3
    assert plan.instances == [0, 1, 0]
