"""Per-face triangulation helpers in the OCC shim."""

from __future__ import annotations

import numpy as np

from app.machining import occ

from . import fixtures
from .conftest import requires_kernel

pytestmark = requires_kernel


def _faces(shape):
    return [occ.to_face(f) for f in occ.iter_unique_shapes(shape, occ.TopAbs_FACE)]


def test_box_faces_wind_outward():
    box = fixtures._box(0, 0, 0, 10, 20, 30)
    occ.mesh_shape(box, 0.1, 0.5, False)

    faces = _faces(box)
    # A box carries both orientations, so this exercises the REVERSED flip.
    assert any(f.Orientation() == occ.TopAbs_REVERSED for f in faces)
    for face in faces:
        pos, tri = occ.face_triangles(face)
        assert pos.dtype == np.float32 and pos.shape[1] == 3
        assert tri.dtype == np.uint32 and tri.shape[1] == 3
        assert tri.min() == 0 and tri.max() == len(pos) - 1
        normal = np.cross(pos[tri[:, 1]] - pos[tri[:, 0]], pos[tri[:, 2]] - pos[tri[:, 0]])
        outward = pos[tri].mean(axis=1) - np.array([5, 10, 15])
        assert (np.einsum("ij,ij->i", normal, outward) > 0).all()


def test_location_is_applied():
    gp = fixtures._mod("gp")
    trsf = gp.gp_Trsf()
    trsf.SetTranslation(gp.gp_Vec(100, 0, 0))
    location = fixtures._mod("TopLoc").TopLoc_Location(trsf)
    moved = fixtures._box(0, 0, 0, 10, 20, 30).Moved(location)
    occ.mesh_shape(moved, 0.1, 0.5, False)

    xs = np.concatenate([occ.face_triangles(f)[0][:, 0] for f in _faces(moved)])
    assert xs.min() >= 99.999 and xs.max() <= 110.001


def test_untriangulated_face_returns_none():
    box = fixtures._box(0, 0, 0, 10, 20, 30)
    assert occ.face_triangles(_faces(box)[0]) is None


def test_mirrored_location_still_winds_outward():
    gp = fixtures._mod("gp")
    trsf = gp.gp_Trsf()
    # Mirror about the YZ plane: x -> -x.
    trsf.SetMirror(gp.gp_Ax2(gp.gp_Pnt(0, 0, 0), gp.gp_Dir(1, 0, 0)))
    assert trsf.IsNegative()
    location = fixtures._mod("TopLoc").TopLoc_Location(trsf)
    # OCCT 7.6+ refuses a negative-scale location unless told not to.
    mirrored = fixtures._box(0, 0, 0, 10, 20, 30).Moved(location, False)
    occ.mesh_shape(mirrored, 0.1, 0.5, False)

    for face in _faces(mirrored):
        pos, tri = occ.face_triangles(face)
        assert pos[:, 0].min() >= -10.001 and pos[:, 0].max() <= 0.001
        normal = np.cross(pos[tri[:, 1]] - pos[tri[:, 0]], pos[tri[:, 2]] - pos[tri[:, 0]])
        outward = pos[tri].mean(axis=1) - np.array([-5, 10, 15])
        assert (np.einsum("ij,ij->i", normal, outward) > 0).all()


def test_remeshing_coarser_replaces_the_finer_triangulation():
    gp = fixtures._mod("gp")
    sphere = fixtures._mod("BRepPrimAPI").BRepPrimAPI_MakeSphere(gp.gp_Pnt(0, 0, 0), 50.0).Shape()

    def triangle_count(linear):
        occ.mesh_shape(sphere, linear, 0.5, False)
        return sum(len(occ.face_triangles(f)[1]) for f in _faces(sphere))

    fine = triangle_count(0.01)
    assert triangle_count(5.0) < fine
