"""Best-effort part names: a second XCAF read paired with the analysis solids."""

from __future__ import annotations

import os

import pytest

from app.machining import occ, part_names
from app.machining.glb import read_glb
from app.machining.mesh import build_mesh, deflection_ladder
from app.machining.part_names import PartName, clean_part_name, read_part_names

from . import fixtures
from .conftest import requires_kernel
from .test_face_mesh import _prepare


def _solids(parser, path):
    loaded = parser.load(path, os.path.basename(path), os.path.getsize(path), "0" * 64)
    return list(occ.iter_unique_shapes(loaded.shape, occ.TopAbs_SOLID))


def _displays(names):
    return [n.display for n in names]


# -- XCAF pairing ---------------------------------------------------------------


@requires_kernel
def test_named_assembly(parser, tmp_path):
    path = fixtures.named_assembly(tmp_path)
    names = read_part_names(path, _solids(parser, path))
    assert _displays(names) == ["Base Plate", "Bolt M6", "Bolt M6", "Bolt M6"]
    assert [n.raw for n in names] == ["Base Plate", "Bolt M6", "Bolt M6", "Bolt M6"]


@requires_kernel
def test_flat_multibody_gets_body_suffix(parser, tmp_path):
    path = fixtures.flat_multibody_named(tmp_path)
    names = read_part_names(path, _solids(parser, path))
    assert _displays(names) == ["Bracket \u2013 body 1", "Bracket \u2013 body 2"]
    assert [n.raw for n in names] == ["Bracket", "Bracket"]


@requires_kernel
def test_mismatched_solid_falls_back(parser, tmp_path):
    path = fixtures.named_assembly(tmp_path)
    solids = list(reversed(_solids(parser, path)))  # bolt, bolt, bolt, plate
    names = read_part_names(path, solids)
    # Plate vs bolt differ in size; bolt vs bolt match in size but not in place.
    assert names == [PartName(f"Part {k + 1}", None) for k in range(4)]


@requires_kernel
def test_extra_solids_beyond_the_tree_fall_back(parser, tmp_path):
    path = fixtures.named_assembly(tmp_path)
    solids = _solids(parser, path)
    names = read_part_names(path, solids + solids[:1])
    assert len(names) == 5
    assert names[4] == PartName("Part 5", None)
    assert _displays(names[:4]) == ["Base Plate", "Bolt M6", "Bolt M6", "Bolt M6"]


@requires_kernel
def test_unnamed_step_gives_part_k(parser, tmp_path):
    path = fixtures.two_body_assembly(tmp_path)
    names = read_part_names(path, _solids(parser, path))
    assert names == [PartName("Part 1", None), PartName("Part 2", None)]


@requires_kernel
def test_non_step_path_never_raises(parser, tmp_path):
    solids = _solids(parser, fixtures.two_body_assembly(tmp_path))
    brep = fixtures.simple_block_brep(tmp_path)
    assert read_part_names(brep, solids) == [PartName("Part 1", None), PartName("Part 2", None)]
    missing = str(tmp_path / "missing.step")
    assert read_part_names(missing, solids) == [PartName("Part 1", None), PartName("Part 2", None)]


def test_internal_failure_never_raises(monkeypatch):
    def boom(path):
        raise RuntimeError("kernel exploded")

    monkeypatch.setattr(part_names, "_xcaf_leaves", boom)
    assert read_part_names("any.step", [object(), object(), object()]) == [
        PartName("Part 1", None),
        PartName("Part 2", None),
        PartName("Part 3", None),
    ]


def test_no_solids_gives_empty_list():
    assert read_part_names("whatever.step", []) == []


# -- clean_part_name (port of getSafePartDisplayName) ----------------------------


@pytest.mark.parametrize(
    "raw, index, expected",
    [
        ("Bolt M6", 0, "Bolt M6"),  # normal name unchanged
        (None, 0, "Part 1"),  # not a string
        (42, 1, "Part 2"),  # not a string either
        ("", 2, "Part 3"),  # blank
        ("   \t\n ", 2, "Part 3"),  # whitespace only
        ("\u0001\u0002", 0, "Part 1"),  # only control characters
        ("  Base \t  Plate \n", 0, "Base Plate"),  # trimmed, whitespace collapsed
        ("Bo\u0007lt\u0085 M6", 0, "Bolt M6"),  # C0 / C1 controls removed
        ("Bolt\ufffdM6", 4, "Part 5"),  # replacement character
        ("Caf\u00c3\u00a9", 0, "Part 1"),  # mojibake "Ã©" (UTF-8 é read as Latin-1)
        ("\u00c2\u00b0 stop", 0, "Part 1"),  # mojibake "Â°"
        ("\u00e2\u0080\u0094", 0, "Part 1"),  # "â" + C1 (control stripped -> symbol only)
        ("\u00e2\u00a9x", 0, "Part 1"),  # mojibake "â©"
        ("\u00e2\u00a0x", 0, "\u00e2 x"),  # U+00A0 is JS whitespace, so it collapses
        ("\u00e2\u20ac\u201d", 0, "Part 1"),  # "â€”": no alphanumerics, all symbols
        ("Bolt \u00e2\u20ac\u201d M6", 0, "Bolt \u00e2\u20ac\u201d M6"),  # TS lets this through
        ("@#$%", 6, "Part 7"),  # symbols only
        ("\u00a7\u00a7", 0, "Part 1"),  # symbols only, non-ASCII
        ("(-_-)", 0, "(-_-)"),  # allowed punctuation is not a symbol
        ("\u4e2d\u6587", 0, "Part 1"),  # no ASCII alphanumerics -> symbols only (as in TS)
        ("Bracket \u2013 body 1", 0, "Bracket \u2013 body 1"),
    ],
)
def test_clean_part_name_cases(raw, index, expected):
    assert clean_part_name(raw, index) == expected


def test_clean_part_name_d0_with_c1_is_stripped_then_kept():
    # TS strips C1 controls before the garble check, so "Ð\u009f" + text
    # loses the U+009F and "Ðpart" passes (Ð followed by a letter, not 0x80-0xBF).
    assert clean_part_name("\u00d0\u009fpart", 0) == "\u00d0part"


# -- mesh -----------------------------------------------------------------------


@requires_kernel
def test_mesh_nodes_carry_names(parser, tmp_path):
    path = fixtures.named_assembly(tmp_path)
    loaded, model, details = _prepare(parser, path)
    solids = list(occ.iter_unique_shapes(loaded.shape, occ.TopAbs_SOLID))
    names = read_part_names(path, solids)
    step = deflection_ladder(model.bbox_min, model.bbox_max)[0]
    gltf, _ = read_glb(build_mesh(loaded, model, names, step, details))
    nodes = gltf["nodes"]
    assert [n["name"] for n in nodes] == ["Base Plate", "Bolt M6", "Bolt M6", "Bolt M6"]
    assert [n["extras"]["partName"] for n in nodes] == [n["name"] for n in nodes]
    assert [n["extras"]["rawName"] for n in nodes] == ["Base Plate"] + ["Bolt M6"] * 3
    assert [n["extras"]["instanceOf"] for n in nodes] == [0, 1, 1, 1]


@requires_kernel
def test_mesh_rejects_names_of_the_wrong_length(parser, tmp_path):
    path = fixtures.named_assembly(tmp_path)
    loaded, model, details = _prepare(parser, path)
    step = deflection_ladder(model.bbox_min, model.bbox_max)[0]
    with pytest.raises(ValueError, match="3 part names for 4 solids"):
        build_mesh(loaded, model, [PartName("A", None)] * 3, step, details)
