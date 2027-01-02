"""Representative STEP fixtures, built with the CAD kernel at test time.

Generating the parts rather than committing binary STEP files keeps the repo
free of opaque blobs and makes each fixture's intent readable: the expected
feature counts follow directly from the construction below.

Every builder returns a path to a STEP file inside ``tmp_path``. If no kernel is
installed the module-level :data:`KERNEL` flag is False and the tests that need
these fixtures skip.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import List, Optional, Tuple

from app.machining import occ

KERNEL = occ.kernel_available()

if KERNEL:  # pragma: no branch - import guard
    import importlib

    _ROOT = "OCP" if occ.kernel_name() == "OCP" else "OCC.Core"

    def _mod(name: str):
        return importlib.import_module(f"{_ROOT}.{name}")

    _prim = _mod("BRepPrimAPI")
    _algo = _mod("BRepAlgoAPI")
    _fillet = _mod("BRepFilletAPI")
    _gp = _mod("gp")
    _step = _mod("STEPControl")
    _explorer = _mod("TopExp")
    _abs = _mod("TopAbs")
    _brep = _mod("BRep")
    _topods = _mod("TopoDS")


def _write_step(shape, path: Path) -> str:
    writer = _step.STEPControl_Writer()
    writer.Transfer(shape, _step.STEPControl_StepModelType.STEPControl_AsIs)
    writer.Write(str(path))
    return str(path)


def _box(x: float, y: float, z: float, dx: float, dy: float, dz: float):
    return _prim.BRepPrimAPI_MakeBox(_gp.gp_Pnt(x, y, z), dx, dy, dz).Shape()


def _cylinder(x: float, y: float, z: float, radius: float, height: float, axis=(0, 0, 1)):
    frame = _gp.gp_Ax2(_gp.gp_Pnt(x, y, z), _gp.gp_Dir(*axis))
    return _prim.BRepPrimAPI_MakeCylinder(frame, radius, height).Shape()


def _common(a, b):
    return _algo.BRepAlgoAPI_Common(a, b).Shape()


def _cut(base, tool):
    return _algo.BRepAlgoAPI_Cut(base, tool).Shape()


def _fuse(a, b):
    return _algo.BRepAlgoAPI_Fuse(a, b).Shape()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def simple_block_with_through_hole(tmp_path: Path) -> str:
    """100 x 60 x 20 block, one 10 mm through hole on the Z axis.

    Expected: volume 120000 - pi*25*20, one through hole, six planar faces plus
    one internal cylinder.
    """
    shape = _cut(_box(0, 0, 0, 100, 60, 20), _cylinder(30, 30, -5, 5.0, 30.0))
    return _write_step(shape, tmp_path / "simple_block_with_through_hole.step")


def block_with_blind_hole(tmp_path: Path) -> str:
    """Blind hole 12 mm deep in a 60 x 60 x 25 block - flat bottom."""
    shape = _cut(_box(0, 0, 0, 60, 60, 25), _cylinder(30, 30, 13, 4.0, 20.0))
    return _write_step(shape, tmp_path / "block_with_blind_hole.step")


def plate_with_hole_pattern(tmp_path: Path) -> str:
    """120 x 120 x 12 plate with four identical 6 mm through holes.

    The holes sit on the corners of a 60 mm square, so they are both a
    rectangular arrangement and a circle about the plate centre.
    """
    shape = _box(0, 0, 0, 120, 120, 12)
    for x, y in ((30, 30), (90, 30), (30, 90), (90, 90)):
        shape = _cut(shape, _cylinder(x, y, -5, 3.0, 25.0))
    return _write_step(shape, tmp_path / "plate_with_hole_pattern.step")


def block_with_pocket(tmp_path: Path) -> str:
    """100 x 60 x 25 block with one open-top rectangular pocket 8 mm deep."""
    shape = _cut(_box(0, 0, 0, 100, 60, 25), _box(25, 18, 17, 50, 25, 20))
    return _write_step(shape, tmp_path / "block_with_pocket.step")


def block_with_pocket_around_boss(tmp_path: Path) -> str:
    """A 60 x 40 pocket, 8 mm deep, with a round boss standing in its middle.

    The floor's centroid falls inside the boss, so it is not on the floor.
    """
    shape = _cut(_box(0, 0, 0, 100, 60, 20), _box(20, 10, 12, 60, 40, 8))
    shape = _fuse(shape, _cylinder(50, 30, 12, 8.0, 8.0))
    return _write_step(shape, tmp_path / "block_with_pocket_around_boss.step")


def block_with_raised_ledge(tmp_path: Path) -> str:
    """A step: one taller block beside a lower ledge, both on a base plate.

    The ledge has one wall rising from it and three dropping away, so it is not
    a pocket floor.
    """
    shape = _fuse(_box(0, 0, 0, 100, 60, 10), _box(30, 10, 10, 30, 40, 10))
    shape = _fuse(shape, _box(60, 10, 10, 20, 40, 25))
    return _write_step(shape, tmp_path / "block_with_raised_ledge.step")


def block_with_filleted_pocket(tmp_path: Path) -> str:
    """The block_with_pocket shape with a 3 mm fillet around the pocket floor."""
    tool = _box(25, 18, 17, 50, 25, 20)
    maker = _fillet.BRepFilletAPI_MakeFillet(tool)
    explorer = _explorer.TopExp_Explorer(tool, _abs.TopAbs_EDGE)
    seen = []
    while explorer.More():
        edge = _topods.TopoDS.Edge_s(explorer.Current()) if _ROOT == "OCP" else _topods.topods.Edge(explorer.Current())
        vertices = _explorer.TopExp_Explorer(edge, _abs.TopAbs_VERTEX)
        heights = []
        while vertices.More():
            vertex = _topods.TopoDS.Vertex_s(vertices.Current()) if _ROOT == "OCP" else _topods.topods.Vertex(vertices.Current())
            point = (_brep.BRep_Tool.Pnt_s if _ROOT == "OCP" else _brep.BRep_Tool.Pnt)(vertex)
            heights.append(point.Z())
            vertices.Next()
        if all(abs(z - 17) < 1e-6 for z in heights) and not any(edge.IsSame(e) for e in seen):
            seen.append(edge)
            maker.Add(3.0, edge)
        explorer.Next()
    shape = _cut(_box(0, 0, 0, 100, 60, 25), maker.Shape())
    return _write_step(shape, tmp_path / "block_with_filleted_pocket.step")


def block_with_through_slot(tmp_path: Path) -> str:
    """A 10 mm wide, 5 mm deep channel running the full length of a block."""
    shape = _cut(_box(0, 0, 0, 100, 60, 25), _box(-5, 25, 20, 110, 10, 10))
    return _write_step(shape, tmp_path / "block_with_through_slot.step")


def block_with_upright_on_a_plate(tmp_path: Path) -> str:
    """A five-sided upright standing on a plate, none of its sides parallel.

    Each side has the plate and two neighbours around it, but nothing on it
    faces anything else, so no side is the floor of a pocket.
    """
    polygon = _mod("BRepBuilderAPI").BRepBuilderAPI_MakePolygon()
    for index in range(5):
        angle = math.radians(72 * index)
        polygon.Add(_gp.gp_Pnt(50 + 20 * math.cos(angle), 50 + 20 * math.sin(angle), 10))
    polygon.Close()
    face = _mod("BRepBuilderAPI").BRepBuilderAPI_MakeFace(polygon.Wire()).Face()
    upright = _prim.BRepPrimAPI_MakePrism(face, _gp.gp_Vec(0, 0, 30)).Shape()
    shape = _fuse(_box(0, 0, 0, 100, 100, 10), upright)
    return _write_step(shape, tmp_path / "block_with_upright_on_a_plate.step")


def block_with_filleted_side_lugs(tmp_path: Path) -> str:
    """Two round lugs on one side of a plate, blended into it with fillets.

    The side between them has a fillet rising at each end and the plate's top
    and bottom beyond those, but it is the outside of the part, not a pocket.
    """
    shape = _box(0, 0, 0, 100, 60, 20)
    for x in (20, 80):
        shape = _fuse(shape, _cylinder(x, 63, 0, 8.0, 20.0))
    edge_of = _topods.TopoDS.Edge_s if _ROOT == "OCP" else _topods.topods.Edge
    vertex_of = _topods.TopoDS.Vertex_s if _ROOT == "OCP" else _topods.topods.Vertex
    point_of = _brep.BRep_Tool.Pnt_s if _ROOT == "OCP" else _brep.BRep_Tool.Pnt
    # One top and one bottom face each, or the kernel cannot run the fillets out.
    unify = _mod("ShapeUpgrade").ShapeUpgrade_UnifySameDomain(shape, True, True, False)
    unify.Build()
    shape = unify.Shape()
    maker = _fillet.BRepFilletAPI_MakeFillet(shape)
    explorer = _explorer.TopExp_Explorer(shape, _abs.TopAbs_EDGE)
    seen = []
    while explorer.More():
        edge = edge_of(explorer.Current())
        vertices = _explorer.TopExp_Explorer(edge, _abs.TopAbs_VERTEX)
        points = []
        while vertices.More():
            points.append(point_of(vertex_of(vertices.Current())))
            vertices.Next()
        upright = len(points) == 2 and abs(points[0].Z() - points[1].Z()) > 19
        on_side = all(abs(p.Y() - 60) < 1e-6 and 5 < p.X() < 95 for p in points)
        if upright and on_side and not any(edge.IsSame(e) for e in seen):
            seen.append(edge)
            maker.Add(3.0, edge)
        explorer.Next()
    return _write_step(maker.Shape(), tmp_path / "block_with_filleted_side_lugs.step")


def plate_with_a_window(tmp_path: Path) -> str:
    """A 10 mm plate with a 30 x 20 rectangular opening right through it."""
    shape = _cut(_box(0, 0, 0, 100, 60, 10), _box(35, 20, -5, 30, 20, 20))
    return _write_step(shape, tmp_path / "plate_with_a_window.step")


def plate_with_a_long_rounded_opening(tmp_path: Path) -> str:
    """A through opening with two flat sides and two round ends, 40 x 10."""
    tool = _fuse(_box(35, 25, -5, 30, 10, 20), _cylinder(35, 30, -5, 5.0, 20.0))
    tool = _fuse(tool, _cylinder(65, 30, -5, 5.0, 20.0))
    shape = _cut(_box(0, 0, 0, 100, 60, 10), tool)
    return _write_step(shape, tmp_path / "plate_with_a_long_rounded_opening.step")


def two_plates_joined_by_a_square_post(tmp_path: Path) -> str:
    """Walls running from a loop in one face to a loop in another, around a post."""
    shape = _fuse(_box(0, 0, 0, 100, 60, 5), _box(0, 0, 25, 100, 60, 5))
    shape = _fuse(shape, _box(40, 20, 5, 20, 20, 20))
    return _write_step(shape, tmp_path / "two_plates_joined_by_a_square_post.step")


def angle_bracket_with_inner_fillet(tmp_path: Path) -> str:
    """An L bracket with an R5 fillet in its inside corner."""
    shape = _fuse(_box(0, 0, 0, 100, 40, 10), _box(0, 0, 0, 10, 40, 50))
    unify = _mod("ShapeUpgrade").ShapeUpgrade_UnifySameDomain(shape, True, True, False)
    unify.Build()
    shape = unify.Shape()
    maker = _fillet.BRepFilletAPI_MakeFillet(shape)
    explorer = _explorer.TopExp_Explorer(shape, _abs.TopAbs_ShapeEnum.TopAbs_EDGE)
    vertex_of = _topods.TopoDS.Vertex_s if _ROOT == "OCP" else _topods.topods.Vertex
    point_of = _brep.BRep_Tool.Pnt_s if _ROOT == "OCP" else _brep.BRep_Tool.Pnt
    seen = []
    while explorer.More():
        edge = occ.to_edge(explorer.Current())
        vertices = _explorer.TopExp_Explorer(edge, _abs.TopAbs_ShapeEnum.TopAbs_VERTEX)
        points = []
        while vertices.More():
            points.append(point_of(vertex_of(vertices.Current())))
            vertices.Next()
        inside = all(abs(q.X() - 10) < 1e-6 and abs(q.Z() - 10) < 1e-6 for q in points)
        if inside and not any(edge.IsSame(e) for e in seen):
            seen.append(edge)
            maker.Add(5.0, edge)
        explorer.Next()
    return _write_step(maker.Shape(), tmp_path / "angle_bracket_with_inner_fillet.step")


def shaft_with_a_flat(tmp_path: Path) -> str:
    """A 20 mm shaft, 40 long, with one flat milled along its whole length."""
    shape = _cut(_cylinder(0, 0, 0, 10.0, 40.0), _box(8, -20, -5, 20, 40, 50))
    return _write_step(shape, tmp_path / "shaft_with_a_flat.step")


def shaft_with_a_chamfered_end(tmp_path: Path) -> str:
    """A 20 mm shaft with a wide conical lead on one end."""
    frame = _gp.gp_Ax2(_gp.gp_Pnt(0, 0, 40), _gp.gp_Dir(0, 0, 1))
    cone = _prim.BRepPrimAPI_MakeCone(frame, 10.0, 4.0, 10.0).Shape()
    shape = _fuse(_cylinder(0, 0, 0, 10.0, 40.0), cone)
    return _write_step(shape, tmp_path / "shaft_with_a_chamfered_end.step")


def arm_with_a_curved_end(tmp_path: Path) -> str:
    """A flat arm ending in a large quarter-round: curved, but not a round part."""
    quarter = _common(_cylinder(0, 0, 0, 90.0, 10.0), _box(0, 0, 0, 90, 90, 10))
    shape = _fuse(quarter, _box(-10, 0, 0, 10, 90, 10))
    return _write_step(shape, tmp_path / "arm_with_a_curved_end.step")


def stepped_shaft_with_a_square_flange(tmp_path: Path) -> str:
    """Three turned diameters and a square flange centred on them."""
    shape = _fuse(_cylinder(0, 0, 0, 8.0, 20.0), _cylinder(0, 0, 20, 10.0, 20.0))
    shape = _fuse(shape, _cylinder(0, 0, 40, 6.0, 20.0))
    shape = _fuse(shape, _box(-25, -25, 60, 50, 50, 8))
    return _write_step(shape, tmp_path / "stepped_shaft_with_a_square_flange.step")


def block_with_slot(tmp_path: Path) -> str:
    """100 x 60 x 25 block with a long narrow channel - aspect ratio 8:1."""
    shape = _cut(_box(0, 0, 0, 100, 60, 25), _box(20, 26, 20, 64, 8, 12))
    return _write_step(shape, tmp_path / "block_with_slot.step")


def block_with_counterbored_hole(tmp_path: Path) -> str:
    """6 mm through hole with a 12 mm counterbore 5 mm deep at the top face."""
    shape = _box(0, 0, 0, 60, 60, 30)
    shape = _cut(shape, _cylinder(30, 30, -5, 3.0, 45.0))
    shape = _cut(shape, _cylinder(30, 30, 25, 6.0, 10.0))
    return _write_step(shape, tmp_path / "block_with_counterbored_hole.step")


def block_with_oversized_coaxial_recess(tmp_path: Path) -> str:
    """Ø15 through bore with a Ø42 recess 6 mm deep at the top face.

    Ratio 42/15 = 2.8, above the default ``counterbore_max_diameter_ratio``
    of 2.0 - unlike :func:`block_with_counterbored_hole` (ratio 2.0, at the
    ceiling but not over it), this is expected to come back as two linked
    coaxial hole features rather than one merged counterbore.
    """
    shape = _box(0, 0, 0, 100, 100, 30)
    shape = _cut(shape, _cylinder(50, 50, -5, 7.5, 40.0))
    shape = _cut(shape, _cylinder(50, 50, 24, 21.0, 7.0))
    return _write_step(shape, tmp_path / "block_with_oversized_coaxial_recess.step")


def plate_with_boss(tmp_path: Path) -> str:
    """80 x 80 x 10 plate with a 30 mm diameter, 12 mm tall cylindrical boss."""
    shape = _fuse(_box(0, 0, 0, 80, 80, 10), _cylinder(40, 40, 10, 15.0, 12.0))
    return _write_step(shape, tmp_path / "plate_with_boss.step")


def filleted_block(tmp_path: Path) -> str:
    """60 x 40 x 20 block with every vertical edge filleted R5."""
    box = _box(0, 0, 0, 60, 40, 20)
    maker = _fillet.BRepFilletAPI_MakeFillet(box)

    explorer = _explorer.TopExp_Explorer(box, _abs.TopAbs_ShapeEnum.TopAbs_EDGE)
    added = 0
    while explorer.More():
        edge = occ.to_edge(explorer.Current())
        if _is_vertical_edge(edge):
            maker.Add(5.0, edge)
            added += 1
        explorer.Next()
    shape = maker.Shape() if added else box
    return _write_step(shape, tmp_path / "filleted_block.step")


def _chamfered_disc():
    """A 40 mm disc, 10 thick, with a 1 x 45 deg chamfer round its top edge."""
    disc = _cylinder(0, 0, 0, 20.0, 10.0)
    maker = _fillet.BRepFilletAPI_MakeChamfer(disc)
    explorer = _explorer.TopExp_Explorer(disc, _abs.TopAbs_ShapeEnum.TopAbs_EDGE)
    while explorer.More():
        edge = occ.to_edge(explorer.Current())
        curve = occ.BRepAdaptor_Curve(edge)
        middle = curve.Value((curve.FirstParameter() + curve.LastParameter()) / 2)
        if abs(middle.Z() - 10.0) < 1e-6 and math.hypot(middle.X(), middle.Y()) > 19.0:
            maker.Add(1.0, edge)
            break
        explorer.Next()
    return maker.Shape()


def chamfered_disc(tmp_path: Path) -> str:
    return _write_step(_chamfered_disc(), tmp_path / "chamfered_disc.step")


def chamfered_disc_in_arcs(tmp_path: Path) -> str:
    """The same disc with every closed face cut into four, as many CAD systems export it."""
    divide = _mod("ShapeUpgrade").ShapeUpgrade_ShapeDivideClosed(_chamfered_disc())
    divide.SetNbSplitPoints(3)
    divide.Perform()
    return _write_step(divide.Result(), tmp_path / "chamfered_disc_in_arcs.step")


def tapered_disc(tmp_path: Path) -> str:
    """A cone 18 mm along its slant: a taper, far too wide to be a chamfer."""
    frame = _gp.gp_Ax2(_gp.gp_Pnt(0, 0, 0), _gp.gp_Dir(0, 0, 1))
    shape = _prim.BRepPrimAPI_MakeCone(frame, 20.0, 10.0, 15.0).Shape()
    return _write_step(shape, tmp_path / "tapered_disc.step")


def pin_with_flat_point_in_arcs(tmp_path: Path) -> str:
    """A 6 mm pin ending in a shallow point, every closed face cut into four."""
    frame = _gp.gp_Ax2(_gp.gp_Pnt(0, 0, 10), _gp.gp_Dir(0, 0, 1))
    point = _prim.BRepPrimAPI_MakeCone(frame, 3.0, 0.0, 3.0 / math.tan(math.radians(72))).Shape()
    divide = _mod("ShapeUpgrade").ShapeUpgrade_ShapeDivideClosed(_fuse(_cylinder(0, 0, 0, 3.0, 10.0), point))
    divide.SetNbSplitPoints(3)
    divide.Perform()
    return _write_step(divide.Result(), tmp_path / "pin_with_flat_point_in_arcs.step")


def block_with_countersunk_hole(tmp_path: Path) -> str:
    """A 6 mm through hole with a 90 deg countersink to 10 mm at the top."""
    frame = _gp.gp_Ax2(_gp.gp_Pnt(20, 20, 8), _gp.gp_Dir(0, 0, 1))
    sink = _prim.BRepPrimAPI_MakeCone(frame, 3.0, 5.0, 2.0).Shape()
    shape = _cut(_cut(_box(0, 0, 0, 40, 40, 10), _cylinder(20, 20, -1, 3.0, 12.0)), sink)
    return _write_step(shape, tmp_path / "block_with_countersunk_hole.step")


def _is_vertical_edge(edge) -> bool:
    """True for a straight edge running along Z."""
    try:
        curve = occ.BRepAdaptor_Curve(edge)
        if curve.GetType() != occ.GeomAbs_Line:
            return False
        start = curve.Value(curve.FirstParameter())
        end = curve.Value(curve.LastParameter())
        dz = abs(end.Z() - start.Z())
        dxy = math.hypot(end.X() - start.X(), end.Y() - start.Y())
        return dz > 1e-6 and dxy < 1e-6
    except Exception:
        return False


def block_with_hole_split_into_arcs(tmp_path: Path) -> str:
    """A through hole whose wall is broken into two arcs, each under 180 deg.

    A 20 mm bore runs through a 100 x 60 x 40 block. Two channels, one on each
    side, cut from the outside into the bore across a 10 mm band centred on the
    axis. Each channel removes a 60 deg wedge of bore wall over the full depth,
    leaving two surviving arcs of about 120 deg.

    Neither arc reaches the 180 deg wrap threshold on its own, so a per-face
    test discards both and loses the hole entirely. Summing the fragments of the
    segment gives ~240 deg and recovers it.
    """
    shape = _cut(_box(0, 0, 0, 100, 60, 40), _cylinder(50, 30, -5, 10.0, 50.0))
    # +Y channel: |x - 50| <= 5 spans the arc from 60 deg to 120 deg.
    shape = _cut(shape, _box(45, 30, -5, 10, 40, 50))
    # -Y channel: the mirror image.
    shape = _cut(shape, _box(45, -10, -5, 10, 40, 50))
    return _write_step(shape, tmp_path / "block_with_hole_split_into_arcs.step")


def _shells_only(shape):
    """Strip a solid down to its shells - what a lossy converter often emits."""
    builder = _brep.BRep_Builder()
    compound = _topods.TopoDS_Compound()
    builder.MakeCompound(compound)
    explorer = _explorer.TopExp_Explorer(shape, _abs.TopAbs_ShapeEnum.TopAbs_SHELL)
    while explorer.More():
        builder.Add(compound, _topods.TopoDS.Shell_s(explorer.Current()))
        explorer.Next()
    return compound


def shell_without_solid(tmp_path: Path) -> str:
    """The block-with-hole part exported as loose shells, with no solid.

    Reproduces the common `..._converted.stp` case: the geometry is complete and
    closeable, but the exporter never built a solid. Sewing must recover it.
    """
    solid = _cut(_box(0, 0, 0, 100, 60, 20), _cylinder(30, 30, -5, 5.0, 30.0))
    return _write_step(_shells_only(solid), tmp_path / "shell_without_solid.stp")


def open_surface_patch(tmp_path: Path) -> str:
    """Two faces of a box - a genuine surface model that cannot be closed.

    Sewing these leaves an open shell, so this must still be rejected rather
    than sewn into a bogus solid.
    """
    solid = _box(0, 0, 0, 100, 60, 20)
    builder = _brep.BRep_Builder()
    compound = _topods.TopoDS_Compound()
    builder.MakeCompound(compound)
    explorer = _explorer.TopExp_Explorer(solid, _abs.TopAbs_ShapeEnum.TopAbs_FACE)
    kept = 0
    while explorer.More() and kept < 2:
        builder.Add(compound, _topods.TopoDS.Face_s(explorer.Current()))
        kept += 1
        explorer.Next()
    return _write_step(compound, tmp_path / "open_surface_patch.stp")


def two_body_assembly(tmp_path: Path) -> str:
    """Two disjoint solids in one file - must produce a MULTIPLE_SOLIDS warning."""
    compound = _fuse(_box(0, 0, 0, 20, 20, 20), _box(50, 0, 0, 20, 20, 20))
    return _write_step(compound, tmp_path / "two_body_assembly.step")


def deep_hole_block(tmp_path: Path) -> str:
    """4 mm hole, 48 mm deep - depth/diameter 12, above both deep-hole limits."""
    shape = _cut(_box(0, 0, 0, 40, 40, 50), _cylinder(20, 20, 2, 2.0, 60.0))
    return _write_step(shape, tmp_path / "deep_hole_block.step")


def round_bar_with_face_groove(tmp_path: Path) -> str:
    """200 mm long, 20 mm diameter round bar with a shallow turned groove.

    The dominant external cylinder spans the full length, so this must classify
    as ROUND_BAR rather than SQUARE_BAR.
    """
    shape = _cut(
        _cylinder(0, 0, 0, 10.0, 200.0),
        _cut(_cylinder(0, 0, 80, 10.5, 20.0), _cylinder(0, 0, 75, 8.0, 30.0)),
    )
    return _write_step(shape, tmp_path / "round_bar_with_face_groove.step")


def square_bar(tmp_path: Path) -> str:
    """200 x 20 x 20 square bar - same extents as the round bar, no cylinder."""
    return _write_step(_box(0, 0, 0, 20, 20, 200), tmp_path / "square_bar.step")


def thin_sheet_part(tmp_path: Path) -> str:
    """300 x 200 x 2 sheet with a through hole - flat enough to be SHEET."""
    shape = _cut(_box(0, 0, 0, 300, 200, 2), _cylinder(150, 100, -1, 10.0, 5.0))
    return _write_step(shape, tmp_path / "thin_sheet_part.step")


def ring(tmp_path: Path) -> str:
    """38.9 outside diameter, 16.85 tall, bored through - a turned ring.

    Its rotational axis is the *shortest* extent, so probing only the long
    axis makes it read as a block. It is round stock.
    """
    shape = _cut(_cylinder(0, 0, 0, 19.45, 16.85), _cylinder(0, 0, -2, 16.0, 21.0))
    return _write_step(shape, tmp_path / "ring.step")


def stepped_shaft(tmp_path: Path) -> str:
    """15 long turned pin carrying three different diameters.

    No single cylinder both matches the cross-section and covers the length,
    so the outside has to be read as the union of coaxial faces.
    """
    shape = _fuse(_cylinder(0, 0, 0, 1.25, 5.0), _cylinder(0, 0, 5, 1.6, 6.0))
    shape = _fuse(shape, _cylinder(0, 0, 11, 1.76, 4.0))
    return _write_step(shape, tmp_path / "stepped_shaft.step")


def bent_sheet_bracket(tmp_path: Path) -> str:
    """A 2 mm sheet bracket folded into a U - envelope 100 x 80 x 60.

    Folding destroys the flat proportions, so the extent ratios say block. The
    constant 2 mm wall is what says sheet.
    """
    web = _box(0, 0, 0, 100, 80, 2)
    shape = _fuse(web, _box(0, 0, 2, 2, 80, 58))
    shape = _fuse(shape, _box(98, 0, 2, 2, 80, 58))
    return _write_step(shape, tmp_path / "bent_sheet_bracket.step")


def formed_sheet_enclosure(tmp_path: Path) -> str:
    """A 2 mm open-topped box, 120 x 90 x 40 - a drawn enclosure."""
    shape = _cut(
        _box(0, 0, 0, 120, 90, 40),
        _box(2, 2, 2, 116, 86, 40),
    )
    return _write_step(shape, tmp_path / "formed_sheet_enclosure.step")


ALL_FIXTURES = (
    simple_block_with_through_hole,
    block_with_blind_hole,
    plate_with_hole_pattern,
    block_with_pocket,
    block_with_slot,
    block_with_counterbored_hole,
    plate_with_boss,
    filleted_block,
    block_with_hole_split_into_arcs,
    two_body_assembly,
    deep_hole_block,
    round_bar_with_face_groove,
    square_bar,
    thin_sheet_part,
    ring,
    stepped_shaft,
    bent_sheet_bracket,
    formed_sheet_enclosure,
)


def simple_block_brep(tmp_path: Path) -> str:
    """A 40 x 30 x 20 block written as BREP rather than STEP.

    Exists so the ``.brep`` import path is exercised at all - it was silently
    broken on the OCP binding because ``BRepTools.Read`` is named ``Read_s``
    there and the reader looked up the bare name only.
    """
    shape = _box(0, 0, 0, 40, 30, 20)
    path = tmp_path / "simple_block.brep"
    holder = occ.breptools or occ.BRepTools
    write = occ._resolve_static((holder,), "Write")
    write(shape, str(path))
    return str(path)


def block_declared_in_inches(tmp_path: Path) -> str:
    """A 4 x 3 x 2 *inch* block, written as a STEP file declaring INCH units.

    OCCT's writer converts the model into the declared unit, so the file holds
    the literal values 4, 3, 2 alongside a ``CONVERSION_BASED_UNIT('INCH')``.
    Reading it must therefore yield 101.6 x 76.2 x 50.8 mm. With the reader's
    unit left unpinned the raw 4/3/2 come back under ``_mm`` field names -
    wrong by a factor of 25.4, and silent.
    """
    shape = _box(0, 0, 0, 4 * 25.4, 3 * 25.4, 2 * 25.4)
    path = tmp_path / "block_in_inches.step"
    _interface = _mod("Interface")
    set_cval = occ._resolve_static((_interface.Interface_Static,), "SetCVal")
    writer = _step.STEPControl_Writer()
    set_cval("write.step.unit", "INCH")
    try:
        writer.Transfer(shape, _step.STEPControl_StepModelType.STEPControl_AsIs)
        writer.Write(str(path))
    finally:
        set_cval("write.step.unit", "MM")
    return str(path)


def block_with_rib_interrupted_bore(tmp_path: Path) -> str:
    """A Ø20 recess whose wall is broken into four arcs by radial ribs.

    Mirrors a real back-face counterbore interrupted by corner webs. Each rib
    is as wide as the bore radius, so it consumes 60 deg of wall and leaves
    four 30 deg arcs - 120 deg summed, well under the 180 deg wrap threshold a
    continuous bore has to clear. The bore is nonetheless real, and the four
    arcs sit exactly 90 deg apart, which is what identifies it.
    """
    shape = _cut(_box(-30, -30, 0, 60, 60, 20), _cylinder(0, 0, 12, 10.0, 20.0))
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        # Each rib spans the full recess depth and crosses the wall radially.
        if dx:
            rib = _box(0 if dx > 0 else -15.0, -5.0, 12, 15.0, 10.0, 10.0)
        else:
            rib = _box(-5.0, 0 if dy > 0 else -15.0, 12, 10.0, 15.0, 10.0)
        shape = _fuse(shape, rib)
    return _write_step(shape, tmp_path / "block_with_rib_interrupted_bore.step")


def block_with_edge_broken_hole(tmp_path: Path) -> str:
    """A 10 mm through hole drilled so its wall crosses the block's own edge.

    A 60 x 60 x 20 block has a radius-5 mm cylinder cut through it centred at
    x = -1 (i.e. 1 mm *outside* the block's x = 0 face), y = 30. Only the
    portion of the circle with x >= 0 is ever inside the block, so only that
    material is removed - the wall on the missing side never existed, rather
    than having been cut away by some other feature.

    The surviving wall covers a wrap of ``2 * acos(1/5) =~ 156.9 deg`` -
    comfortably under the 180 deg threshold, and (thanks to the kernel's own
    cylindrical seam falling inside this particular arc) it is reported as
    two touching fragments rather than one, which is exactly the case the
    radial probe's seam tolerance exists for. Both are true regardless: this
    is a single physical arc, with open air - not another solid - on the
    missing side, so it is expected to be admitted as an (ambiguous)
    edge-broken hole rather than silently dropped as a blend.
    """
    shape = _cut(_box(0, 0, 0, 60, 60, 20), _cylinder(-1, 30, -5, 5.0, 30.0))
    return _write_step(shape, tmp_path / "block_with_edge_broken_hole.step")


def block_with_corner_blend(tmp_path: Path) -> str:
    """A shallow concave corner fillet - a blend, not a hole.

    A stepped block (a 20 mm tall shelf from x = 0 to 20, dropping to 10 mm
    tall from x = 20 to 80, both 80 mm deep in y) has its interior step edge
    - where the vertical riser at x = 20 meets the shelf floor at z = 10 -
    rounded with a 5 mm fillet, exactly as a machinist would relieve that
    corner.

    The fillet forms a single concave cylindrical face wrapping 90 deg, the
    same ballpark as the edge-broken case above but for a completely
    different reason: the fillet is tangent to the two flat faces it blends,
    so real material continues immediately past each end of its arc - there
    is no missing wall to confirm, only a rounded transition between two
    faces that were always there. This must still be rejected as a blend,
    exactly as before the edge-broken-hole admission path existed.
    """
    tall = _box(0, 0, 0, 20, 80, 20)
    short = _box(20, 0, 0, 60, 80, 10)
    shape = _fuse(tall, short)

    maker = _fillet.BRepFilletAPI_MakeFillet(shape)
    explorer = _explorer.TopExp_Explorer(shape, _abs.TopAbs_ShapeEnum.TopAbs_EDGE)
    added = 0
    while explorer.More():
        edge = occ.to_edge(explorer.Current())
        if _is_step_corner_edge(edge):
            maker.Add(5.0, edge)
            added += 1
        explorer.Next()
    shape = maker.Shape() if added else shape
    return _write_step(shape, tmp_path / "block_with_corner_blend.step")


def _is_step_corner_edge(edge) -> bool:
    """True for the straight edge running along Y at x = 20, z = 10."""
    try:
        curve = occ.BRepAdaptor_Curve(edge)
        if curve.GetType() != occ.GeomAbs_Line:
            return False
        start = curve.Value(curve.FirstParameter())
        end = curve.Value(curve.LastParameter())
        on_corner = (
            abs(start.X() - 20.0) < 1e-6
            and abs(start.Z() - 10.0) < 1e-6
            and abs(end.X() - 20.0) < 1e-6
            and abs(end.Z() - 10.0) < 1e-6
        )
        return on_corner
    except Exception:
        return False


def counterbored_hole_with_wider_far_recess(tmp_path: Path) -> str:
    """Ø6 through hole, Ø12 counterbore at the top, Ø16 recess at the bottom.

    The widest section is at the *far* end, which is what broke counterbore
    reporting: the detector picked the globally largest cylinder and only then
    asked whether it sat at the entry, so the real Ø12 counterbore was lost.
    """
    shape = _cut(_box(-25, -25, 0, 50, 50, 30), _cylinder(0, 0, -5, 3.0, 40.0))
    shape = _cut(shape, _cylinder(0, 0, 25, 6.0, 10.0))   # entry counterbore
    shape = _cut(shape, _cylinder(0, 0, -5, 8.0, 9.0))    # wider far-end recess
    return _write_step(shape, tmp_path / "counterbore_with_far_recess.step")


def shaft_with_od_groove(tmp_path: Path) -> str:
    """Ø40 x 60 shaft with a 4 mm wide, 3 mm deep O-ring groove at mid-length.

    The groove floor (Ø34) is narrower than the Ø40 material on both sides -
    the relative step that identifies it. Radius alone cannot: Ø34 is a
    perfectly ordinary turned diameter in any other context.
    """
    shape = _cylinder(0, 0, 0, 20.0, 60.0)
    shape = _cut(shape, _cut(_cylinder(0, 0, 28, 25.0, 4.0), _cylinder(0, 0, 28, 17.0, 4.0)))
    return _write_step(shape, tmp_path / "shaft_with_od_groove.step")


def stepped_shaft_without_groove(tmp_path: Path) -> str:
    """Ø40 shaft stepping down to Ø30 once - a shoulder, not a groove.

    The narrower section has larger material on one side only, so nothing here
    should be claimed: a step is turned with the same tool as the diameters,
    while a groove needs a form tool.
    """
    shape = _fuse(_cylinder(0, 0, 0, 20.0, 30.0), _cylinder(0, 0, 30, 15.0, 30.0))
    return _write_step(shape, tmp_path / "stepped_shaft_no_groove.step")


def block_with_ring_channel_around_boss(tmp_path: Path) -> str:
    """80 x 80 x 20 block, a Ø10 boss on top, and a ring channel cut around it.

    A Ø10 boss (radius 5 mm), 15 mm tall, is fused to the top of the block, so
    it stands proud of the top face at z = 20 (boss top at z = 35). A
    ring-shaped channel is then cut *down into* the block's own material
    around the boss: outer radius 12 mm (diameter 24 mm - a candidate hole
    diameter, comfortably under ``max_hole_diameter_mm``), 5 mm deep (from
    z = 15 to z = 20), leaving the boss - and the material directly beneath
    it - untouched.

    This reproduces the annular-cap bug: the channel's outer wall (a Ø24
    internal cylinder, z = 15 to 20) is a coaxial internal cylinder just like
    a blind hole's wall, and its floor (the annulus at z = 15, from r = 5 to
    r = 12) is planar, perpendicular to the axis, and touches only one
    member of its own coaxial stack - exactly the signature ``_bottom_cap``
    used to accept as a genuine bottom. But the floor is an *annulus*, not a
    solid disk: its inner edge is bounded by the boss's own cylindrical
    wall, a face that belongs to a completely different (external) feature,
    not to this hole's ``member_ids``. Before the fix, this was wrongly
    reported as a resolved blind hole; the boss passing through the middle
    was invisible to the only check in place (touching >= 2 members of the
    same stack), because the boss is not a member of this stack at all.
    """
    block = _box(0, 0, 0, 80, 80, 20)
    boss = _cylinder(40, 40, 20, 5.0, 15.0)
    shape = _fuse(block, boss)
    # Ring tool: Ø24 outer, Ø10 inner (matching the boss), 5 mm deep, cut
    # into the block below its top face. The inner cutter is taller and
    # extends past both faces of the tool so the boolean cleanly removes
    # only the annular region, leaving the boss standing through the middle
    # of the channel.
    ring_tool = _cut(
        _cylinder(40, 40, 15, 12.0, 5.0),
        _cylinder(40, 40, 14, 5.0, 7.0),
    )
    shape = _cut(shape, ring_tool)
    return _write_step(shape, tmp_path / "block_with_ring_channel_around_boss.step")


def block_with_face_groove_ring(tmp_path: Path) -> str:
    """80 x 80 x 20 block with a shallow ring channel cut into its top face.

    Simpler than ``block_with_ring_channel_around_boss``: no boss standing
    through the middle, just a plain flat block. A ring tool cuts a 2 mm
    deep, 2 mm wide annular channel into the top face (outer radius 21.5,
    inner radius 19.5, from z = 18 down to z = 20), leaving:

    - the inner wall (radius 19.5, z = 18-20) - external/convex, since the
      untouched plateau at r < 19.5 stands full-height on the inside of it;
    - the outer wall (radius 21.5, z = 18-20) - internal/concave, since the
      block's own bulk lies outside it;
    - a genuine planar annular floor at z = 18, from r = 19.5 to r = 21.5,
      bounded by both walls;
    - an open top: both the plateau's top face and the surrounding block's
      top face already sit at z = 20, split apart by the channel rather than
      closed by any separate cap.

    This is the pattern ``GrooveDetector`` deliberately does not claim (see
    its module docstring) and ``FaceGrooveDetector`` does, once it has
    verified the floor. Unlike ``block_with_ring_channel_around_boss``,
    nothing continues past the open end at either wall's radius, so this is
    not also read as a coaxial-neighbour groove by ``GrooveDetector``.
    """
    block = _box(0, 0, 0, 80, 80, 20)
    ring_tool = _cut(
        _cylinder(40, 40, 18, 21.5, 2.0),
        _cylinder(40, 40, 17, 19.5, 4.0),
    )
    shape = _cut(block, ring_tool)
    return _write_step(shape, tmp_path / "block_with_face_groove_ring.step")


def block_with_tap_drill_hole(tmp_path: Path) -> str:
    """60 x 60 x 20 block, one 6.8 mm blind hole - the M8x1.25 tap-drill size.

    Exists solely to exercise the `thread_candidate` heuristic end to end: no
    CAD metadata or helical geometry backs this hole, so `threads[]` must stay
    empty while `thread_candidate` should still be populated from diameter
    alone.
    """
    shape = _cut(_box(0, 0, 0, 60, 60, 20), _cylinder(30, 30, 8, 3.4, 15.0))
    return _write_step(shape, tmp_path / "block_with_tap_drill_hole.step")


def sleeve_with_internal_groove(tmp_path: Path) -> str:
    """Ø50 sleeve, Ø30 bore, with a Ø36 x 5 mm internal circlip groove."""
    shape = _cut(_cylinder(0, 0, 0, 25.0, 60.0), _cylinder(0, 0, -5, 15.0, 70.0))
    shape = _cut(shape, _cut(_cylinder(0, 0, 28, 18.0, 5.0), _cylinder(0, 0, 28, 15.0, 5.0)))
    return _write_step(shape, tmp_path / "sleeve_with_internal_groove.step")


# ---------------------------------------------------------------------------
# Assemblies (face-linked mesh)

_BOLT_X = (20.0, 50.0, 80.0)


def _plate_and_bolt():
    """A 100 x 60 x 10 plate and one Ø6 x 20 bolt standing at the origin."""
    return _box(0, 0, 0, 100, 60, 10), _cylinder(0, 0, 0, 3.0, 20.0)


def _bolt_location(x: float):
    trsf = _gp.gp_Trsf()
    trsf.SetTranslation(_gp.gp_Vec(x, 30.0, 10.0))
    return _mod("TopLoc").TopLoc_Location(trsf)


def _static(holder, name: str):
    # OCP keeps an instance method under the bare name (TDataStd_Name.Set) next
    # to the static one, so the "_s" spelling must win when it exists.
    return getattr(holder, f"{name}_s", None) or getattr(holder, name)


def _xcaf_document():
    doc = _mod("TDocStd").TDocStd_Document(
        _mod("TCollection").TCollection_ExtendedString("MDTV-XCAF")
    )
    tool = _static(_mod("XCAFDoc").XCAFDoc_DocumentTool, "ShapeTool")(doc.Main())
    return doc, tool


def _set_name(label, name: str) -> None:
    _static(_mod("TDataStd").TDataStd_Name, "Set")(
        label, _mod("TCollection").TCollection_ExtendedString(name)
    )


def _write_xcaf(doc, path: Path) -> str:
    writer = _mod("STEPCAFControl").STEPCAFControl_Writer()
    writer.Transfer(doc, _step.STEPControl_StepModelType.STEPControl_AsIs)
    writer.Write(str(path))
    return str(path)


def assembly_with_repeated_bolts(tmp_path: Path) -> str:
    """A plate plus one bolt shape used three times (x = 20, 50, 80), no names.

    The bolts share one TShape through ``Moved``. Measured: the plain STEP
    writer and reader keep that sharing, so the loaded bolts are partners
    (``test_repeated_bolts_share_one_shape_after_the_step_round_trip``).
    """
    plate, bolt = _plate_and_bolt()
    parts = [plate] + [bolt.Moved(_bolt_location(x)) for x in _BOLT_X]
    return _write_step(occ.make_compound(parts), tmp_path / "assembly_with_repeated_bolts.step")


def named_assembly(tmp_path: Path) -> str:
    """The same plate and bolts written through XCAF with product names.

    "Fixture" holds "Base Plate" once and "Bolt M6" three times.
    """
    plate, bolt = _plate_and_bolt()
    doc, tool = _xcaf_document()
    bolt_label = tool.AddShape(bolt, False)
    _set_name(bolt_label, "Bolt M6")
    plate_label = tool.AddShape(plate, False)
    _set_name(plate_label, "Base Plate")
    top = tool.NewShape()
    tool.AddComponent(top, plate_label, _mod("TopLoc").TopLoc_Location())
    for x in _BOLT_X:
        tool.AddComponent(top, bolt_label, _bolt_location(x))
    tool.UpdateAssemblies()
    _set_name(top, "Fixture")
    return _write_xcaf(doc, tmp_path / "named_assembly.step")


def flat_multibody_named(tmp_path: Path) -> str:
    """One product "Bracket" whose shape is two separated boxes, not an assembly."""
    shape = occ.make_compound([_box(0, 0, 0, 20, 20, 20), _box(50, 0, 0, 20, 20, 20)])
    doc, tool = _xcaf_document()
    label = tool.AddShape(shape, False)
    _set_name(label, "Bracket")
    return _write_xcaf(doc, tmp_path / "flat_multibody_named.step")
