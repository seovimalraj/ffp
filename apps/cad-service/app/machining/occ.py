"""OpenCASCADE binding shim.

Supports both binding flavours with the same call sites:

* ``OCP``            (preferred - CadQuery's binding, newer OCCT)
* ``pythonocc-core`` (accepted - module root ``OCC.Core``)

Both expose identical OCCT class names; only the package root differs. Every
other module in this package imports symbols from here rather than importing
``OCC.Core.*`` or ``OCP.*`` directly, so the rest of the code is
binding-agnostic and importable even when no kernel is installed (the symbols
are simply ``None`` and :func:`require_kernel` raises).
"""

from __future__ import annotations

import importlib
import logging
from typing import Any, Optional

import numpy as np

logger = logging.getLogger(__name__)

#: Module roots probed in preference order.
_BINDING_ROOTS = ("OCP", "OCC.Core")

_binding_name: Optional[str] = None
_root: Optional[str] = None


def _probe() -> Optional[str]:
    """Return the importable binding root, or ``None`` when no kernel exists."""
    for root in _BINDING_ROOTS:
        try:
            importlib.import_module(f"{root}.TopoDS")
            return root
        except Exception:  # pragma: no cover - depends on the environment
            continue
    return None


_root = _probe()
_binding_name = {"OCP": "OCP", "OCC.Core": "pythonocc-core"}.get(_root or "")


def kernel_available() -> bool:
    """True when an OpenCASCADE Python binding is importable."""
    return _root is not None


def kernel_name() -> Optional[str]:
    """Name of the active binding (``OCP`` / ``pythonocc-core``) or ``None``."""
    return _binding_name


def require_kernel() -> None:
    """Raise when no CAD kernel is installed.

    Callers convert this into an HTTP 503 - the service is deployable without
    OCCT, but the machining endpoint cannot function without it.
    """
    if not kernel_available():
        raise KernelUnavailable(
            "No OpenCASCADE binding found. Install 'OCP' (preferred) or "
            "'pythonocc-core' (conda-forge) to enable machining analysis."
        )
    broken = broken_symbols()
    if broken:
        raise KernelUnavailable(
            f"The {kernel_name()} binding imports but is incomplete - missing "
            f"{', '.join(broken)}. Module import failures: "
            f"{import_failures or 'none recorded'}. This is an environment "
            "problem (usually a missing OCCT shared library), not a bad file."
        )


class KernelUnavailable(RuntimeError):
    """Raised when OCCT is needed but not installed."""


#: ``{module: reason}`` for every OCC module that failed to import. A binding
#: that loads ``TopoDS`` but not ``STEPControl`` is a broken install, not an
#: unsupported feature, and the difference is only visible here.
import_failures: dict = {}

#: ``module.symbol`` names the loaded modules did not export. Mostly benign -
#: the shim deliberately probes both spellings of several helpers (``topods``
#: vs ``TopoDS``) and expects one to miss - so this is kept apart from
#: :data:`import_failures` and never used to decide that the kernel is broken.
missing_symbols: set = set()


def _load(module: str, *names: str) -> tuple:
    """Import ``names`` from ``<root>.<module>``; return ``None`` placeholders.

    Missing individual symbols are tolerated because the two bindings differ in
    a handful of helper names across OCCT versions; each call site that depends
    on an optional symbol checks for ``None`` first.

    Failures are recorded in :data:`import_failures` rather than only logged.
    A swallowed ``ImportError`` here surfaces much later as ``'NoneType' object
    is not callable`` at the call site, which says nothing about the cause -
    typically a missing OCCT shared library in the deployed environment.
    """
    if _root is None:
        return tuple(None for _ in names)
    try:
        mod = importlib.import_module(f"{_root}.{module}")
    except Exception as exc:  # pragma: no cover - depends on the environment
        import_failures[module] = f"{type(exc).__name__}: {exc}"
        logger.warning(
            "machining: OCC module %s.%s failed to import: %s", _root, module, exc
        )
        return tuple(None for _ in names)
    resolved = []
    for name in names:
        symbol = getattr(mod, name, None)
        if symbol is None:
            missing_symbols.add(f"{module}.{name}")
        resolved.append(symbol)
    return tuple(resolved)


#: Symbols without which the service cannot do its job at all. Anything else
#: being ``None`` degrades one detector; these degrade every request.
_ESSENTIAL = (
    "TopoDS_Shape",
    "TopExp_Explorer",
    "BRepAdaptor_Surface",
    "GProp_GProps",
    "STEPControl_Reader",
)


def require_symbol(name: str) -> Any:
    """Return a loaded OCC symbol, or raise explaining why it is missing."""
    symbol = globals().get(name)
    if symbol is not None:
        return symbol
    if not kernel_available():
        require_kernel()
    reason = next(
        (
            f"{module} failed to import - {why}"
            for module, why in import_failures.items()
            if name.startswith(module.split("_")[0])
        ),
        f"{name} was not exported by the loaded module",
    )
    raise KernelUnavailable(
        f"{name} is unavailable in the installed {kernel_name()} build "
        f"({reason}). The CAD kernel is present but incomplete - an environment "
        "problem, usually a missing OCCT shared library, not a bad file."
    )


def broken_symbols() -> list:
    """Essential symbols the loaded binding did not provide."""
    return [name for name in _ESSENTIAL if globals().get(name) is None]


# --- topology -------------------------------------------------------------
(TopoDS_Shape, TopoDS_Face, TopoDS_Edge, topods, TopoDS) = _load(
    "TopoDS", "TopoDS_Shape", "TopoDS_Face", "TopoDS_Edge", "topods", "TopoDS"
)
(TopExp_Explorer, topexp) = _load("TopExp", "TopExp_Explorer", "topexp")
(
    TopAbs_SOLID,
    TopAbs_SHELL,
    TopAbs_FACE,
    TopAbs_EDGE,
    TopAbs_VERTEX,
    TopAbs_COMPOUND,
    TopAbs_WIRE,
    TopAbs_REVERSED,
    TopAbs_FORWARD,
) = _load(
    "TopAbs",
    "TopAbs_SOLID",
    "TopAbs_SHELL",
    "TopAbs_FACE",
    "TopAbs_EDGE",
    "TopAbs_VERTEX",
    "TopAbs_COMPOUND",
    "TopAbs_WIRE",
    "TopAbs_REVERSED",
    "TopAbs_FORWARD",
)

# --- geometry adaptors ----------------------------------------------------
(BRepAdaptor_Surface, BRepAdaptor_Curve) = _load(
    "BRepAdaptor", "BRepAdaptor_Surface", "BRepAdaptor_Curve"
)
(
    GeomAbs_Plane,
    GeomAbs_Cylinder,
    GeomAbs_Cone,
    GeomAbs_Sphere,
    GeomAbs_Torus,
    GeomAbs_BezierSurface,
    GeomAbs_BSplineSurface,
    GeomAbs_SurfaceOfRevolution,
    GeomAbs_SurfaceOfExtrusion,
    GeomAbs_OffsetSurface,
    GeomAbs_OtherSurface,
    GeomAbs_Line,
    GeomAbs_Circle,
    GeomAbs_Ellipse,
    GeomAbs_BSplineCurve,
) = _load(
    "GeomAbs",
    "GeomAbs_Plane",
    "GeomAbs_Cylinder",
    "GeomAbs_Cone",
    "GeomAbs_Sphere",
    "GeomAbs_Torus",
    "GeomAbs_BezierSurface",
    "GeomAbs_BSplineSurface",
    "GeomAbs_SurfaceOfRevolution",
    "GeomAbs_SurfaceOfExtrusion",
    "GeomAbs_OffsetSurface",
    "GeomAbs_OtherSurface",
    "GeomAbs_Line",
    "GeomAbs_Circle",
    "GeomAbs_Ellipse",
    "GeomAbs_BSplineCurve",
)

# --- properties -----------------------------------------------------------
(GProp_GProps,) = _load("GProp", "GProp_GProps")
(brepgprop, BRepGProp) = _load("BRepGProp", "brepgprop", "BRepGProp")
(Bnd_Box, Bnd_OBB) = _load("Bnd", "Bnd_Box", "Bnd_OBB")
(brepbndlib, BRepBndLib) = _load("BRepBndLib", "brepbndlib", "BRepBndLib")

# --- shape healing --------------------------------------------------------
(BRepBuilderAPI_Sewing, BRepBuilderAPI_MakeSolid) = _load(
    "BRepBuilderAPI", "BRepBuilderAPI_Sewing", "BRepBuilderAPI_MakeSolid"
)
(ShapeFix_Solid, ShapeFix_Shell, ShapeFix_Shape) = _load(
    "ShapeFix", "ShapeFix_Solid", "ShapeFix_Shell", "ShapeFix_Shape"
)
(BRep_Builder,) = _load("BRep", "BRep_Builder")
(TopoDS_Compound, TopoDS_Shell, TopoDS_Solid) = _load(
    "TopoDS", "TopoDS_Compound", "TopoDS_Shell", "TopoDS_Solid"
)

# --- surface access -------------------------------------------------------
(BRep_Tool,) = _load("BRep", "BRep_Tool")
(breptools, BRepTools) = _load("BRepTools", "breptools", "BRepTools")
(BRepLProp_SLProps,) = _load("BRepLProp", "BRepLProp_SLProps")
(BRepCheck_Analyzer,) = _load("BRepCheck", "BRepCheck_Analyzer")
(BRepClass3d_SolidClassifier,) = _load("BRepClass3d", "BRepClass3d_SolidClassifier")
(TopAbs_IN, TopAbs_OUT, TopAbs_ON) = _load("TopAbs", "TopAbs_IN", "TopAbs_OUT", "TopAbs_ON")

# --- ray casting (accessibility) -----------------------------------------
(BRepIntCurveSurface_Inter,) = _load("BRepIntCurveSurface", "BRepIntCurveSurface_Inter")
(gp_Pnt, gp_Dir, gp_Vec, gp_Lin, gp_Ax1, gp_Pln, gp_XYZ) = _load(
    "gp", "gp_Pnt", "gp_Dir", "gp_Vec", "gp_Lin", "gp_Ax1", "gp_Pln", "gp_XYZ"
)

# --- tessellation ---------------------------------------------------------
(BRepMesh_IncrementalMesh,) = _load("BRepMesh", "BRepMesh_IncrementalMesh")
(TopLoc_Location,) = _load("TopLoc", "TopLoc_Location")

# --- readers --------------------------------------------------------------
(STEPControl_Reader,) = _load("STEPControl", "STEPControl_Reader")
(IGESControl_Reader,) = _load("IGESControl", "IGESControl_Reader")
(IFSelect_RetDone,) = _load("IFSelect", "IFSelect_RetDone")
(Interface_Static,) = _load("Interface", "Interface_Static")

# --- STEP metadata / PMI (XCAF) ------------------------------------------
(STEPCAFControl_Reader,) = _load("STEPCAFControl", "STEPCAFControl_Reader")
(TDocStd_Document,) = _load("TDocStd", "TDocStd_Document")
(XCAFDoc_DocumentTool, XCAFDoc_ShapeTool) = _load(
    "XCAFDoc", "XCAFDoc_DocumentTool", "XCAFDoc_ShapeTool"
)
(TDF_LabelSequence, TDF_Label) = _load("TDF", "TDF_LabelSequence", "TDF_Label")
(TDataStd_Name,) = _load("TDataStd", "TDataStd_Name")
(TCollection_ExtendedString, TCollection_AsciiString) = _load(
    "TCollection", "TCollection_ExtendedString", "TCollection_AsciiString"
)
(BinXCAFDrivers,) = _load("BinXCAFDrivers", "BinXCAFDrivers")


def surface_props(shape: Any) -> float:
    """Surface area of ``shape`` in file units (mm)."""
    props = GProp_GProps()
    _surface_properties(shape, props)
    return float(props.Mass())


def volume_props(shape: Any):
    """Return the OCCT volume ``GProp_GProps`` for ``shape``."""
    props = GProp_GProps()
    _volume_properties(shape, props)
    return props


def linear_props(shape: Any):
    """Return the OCCT linear (edge length) ``GProp_GProps`` for ``shape``."""
    props = GProp_GProps()
    _linear_properties(shape, props)
    return props


def _resolve_static(holders: tuple, *names: str):
    """Find a callable across binding naming conventions.

    OCP suffixes every static method with ``_s`` (``Add_s``), pythonocc exposes
    a lowercase singleton with the bare name (``brepbndlib.Add``), and older
    pythonocc builds used module-level ``brepbndlib_Add`` functions. Trying all
    three is what keeps a single call site working on both bindings.
    """
    for holder in holders:
        if holder is None:
            continue
        for name in names:
            for candidate in (name, f"{name}_s"):
                fn = getattr(holder, candidate, None)
                if fn is not None:
                    return fn
    return None


def static_method(holder: Any, name: str):
    """A class's static method, preferring OCP's ``_s`` spelling.

    :func:`_resolve_static` tries the bare name first, which is wrong where OCP
    keeps an *instance* method under the bare name next to the static one
    (``TDataStd_Name.Set`` vs ``Set_s``). Raises when neither exists.
    """
    fn = getattr(holder, f"{name}_s", None) if holder is not None else None
    if fn is None and holder is not None:
        fn = getattr(holder, name, None)
    if fn is None:
        raise KernelUnavailable(f"{getattr(holder, '__name__', holder)}.{name} unavailable")
    return fn


def _call_gprop(name: str, shape: Any, props: Any) -> None:
    """Invoke a BRepGProp routine across binding/version naming differences."""
    fn = _resolve_static((brepgprop, BRepGProp), name)
    if fn is None:
        raise KernelUnavailable(f"BRepGProp.{name} unavailable in this binding")
    fn(shape, props)


def _volume_properties(shape: Any, props: Any) -> None:
    _call_gprop("VolumeProperties", shape, props)


def _surface_properties(shape: Any, props: Any) -> None:
    _call_gprop("SurfaceProperties", shape, props)


def _linear_properties(shape: Any, props: Any) -> None:
    _call_gprop("LinearProperties", shape, props)


def add_to_bbox(shape: Any, box: Any, use_triangulation: bool = False) -> None:
    """``BRepBndLib::Add`` across bindings."""
    fn = _resolve_static((brepbndlib, BRepBndLib), "Add", "brepbndlib_Add")
    if fn is None:
        raise KernelUnavailable("BRepBndLib.Add unavailable in this binding")
    fn(shape, box, use_triangulation)


def oriented_bbox(shape: Any) -> Optional[tuple]:
    """``BRepBndLib::AddOBB`` -> ``(half_sizes, axes, center)``, or ``None``.

    The oriented box is what makes stock-form classification survive a part
    modelled off-axis: the axis-aligned box of a rotated plate has three
    comparable dimensions and reads as a block. ``Bnd_OBB`` arrived in OCCT 7.x
    and the accessor names differ between bindings, so every step is optional
    and the caller falls back to the axis-aligned box when this returns
    ``None``.
    """
    if Bnd_OBB is None:
        return None
    fn = _resolve_static((brepbndlib, BRepBndLib), "AddOBB", "brepbndlib_AddOBB")
    if fn is None:
        return None
    try:
        obb = Bnd_OBB()
        fn(shape, obb, True, True, True)
        if obb.IsVoid():
            return None
        half = (
            float(obb.XHSize()),
            float(obb.YHSize()),
            float(obb.ZHSize()),
        )
        axes = tuple(
            (float(d.X()), float(d.Y()), float(d.Z()))
            for d in (obb.XDirection(), obb.YDirection(), obb.ZDirection())
        )
        pos = obb.Center()
        center = (float(pos.X()), float(pos.Y()), float(pos.Z()))
    except Exception as exc:
        logger.debug("machining: oriented bounding box unavailable: %s", exc)
        return None
    return half, axes, center


def outer_wire(face: Any) -> Optional[Any]:
    """``BRepTools::OuterWire`` across bindings, or ``None`` when unavailable."""
    fn = _resolve_static((breptools, BRepTools), "OuterWire")
    return None if fn is None else fn(face)


def face_uv_bounds(face: Any) -> tuple:
    """``BRepTools::UVBounds`` across bindings -> ``(umin, umax, vmin, vmax)``."""
    fn = _resolve_static((breptools, BRepTools), "UVBounds")
    if fn is None:
        raise KernelUnavailable("BRepTools.UVBounds unavailable in this binding")
    result = fn(face)
    if result is not None:
        return tuple(float(v) for v in result)
    raise KernelUnavailable("BRepTools.UVBounds returned no bounds")


class ShapeIndex:
    """Collision-safe identity for ``TopoDS_Shape`` objects.

    OCCT's own indexed collections would do this, but the two bindings disagree
    about which of their methods they expose (pythonocc-core omits ``Extent``
    on ``TopTools_IndexedDataMapOfShapeListOfShape``, for one), so identity is
    resolved here instead using only methods every binding has.

    ``HashCode``/``__hash__`` alone is not enough: it is bounded, and at tens of
    thousands of faces a collision is likely rather than remote - two distinct
    faces sharing a bucket would silently merge into one record. Hashing is
    therefore used only to narrow the search, and ``IsSame`` (OCCT's own
    orientation-independent equality) decides.
    """

    __slots__ = ("_buckets", "_next_id")

    def __init__(self) -> None:
        self._buckets: dict = {}
        self._next_id = 1

    @staticmethod
    def _hash_of(shape: Any) -> int:
        hash_code = getattr(shape, "HashCode", None)
        if hash_code is not None:
            try:
                return int(hash_code(1 << 30))
            except Exception:
                pass
        # OCCT 7.8 / OCP dropped HashCode in favour of Python's __hash__.
        try:
            return hash(shape)
        except Exception:
            return id(shape)

    @staticmethod
    def _is_same(a: Any, b: Any) -> bool:
        is_same = getattr(a, "IsSame", None)
        if is_same is None:
            return a is b
        try:
            return bool(is_same(b))
        except Exception:
            return a is b

    def identify(self, shape: Any) -> int:
        """Return a stable id for ``shape``, assigning one on first sight."""
        bucket = self._buckets.setdefault(self._hash_of(shape), [])
        for existing, identity in bucket:
            if self._is_same(existing, shape):
                return identity
        identity = self._next_id
        self._next_id += 1
        bucket.append((shape, identity))
        return identity

    def lookup(self, shape: Any) -> Optional[int]:
        """Return the id of an already-seen shape, or ``None``."""
        for existing, identity in self._buckets.get(self._hash_of(shape), ()):
            if self._is_same(existing, shape):
                return identity
        return None

    def __len__(self) -> int:
        return self._next_id - 1


def _downcast(shape: Any, kind: str) -> Any:
    """Cast a generic ``TopoDS_Shape`` to ``TopoDS_Face`` / ``TopoDS_Edge``.

    ``TopExp_Explorer`` and the ancestor maps hand back base-class shapes, but
    ``BRepAdaptor_Surface``/``BRepAdaptor_Curve`` only accept the concrete type.
    """
    fn = _resolve_static((topods, TopoDS), kind)
    if fn is None:
        return shape
    try:
        return fn(shape)
    except Exception:
        return shape


def to_face(shape: Any) -> Any:
    return _downcast(shape, "Face")


def to_edge(shape: Any) -> Any:
    return _downcast(shape, "Edge")


def to_vertex(shape: Any) -> Any:
    return _downcast(shape, "Vertex")


def to_shell(shape: Any) -> Any:
    return _downcast(shape, "Shell")


def make_compound(shapes: list) -> Any:
    """Wrap several shapes in a TopoDS_Compound."""
    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    for shape in shapes:
        builder.Add(compound, shape)
    return compound


def iter_shapes(shape: Any, shape_type: Any):
    """Yield every sub-shape of ``shape_type`` contained in ``shape``."""
    explorer = TopExp_Explorer(shape, shape_type)
    while explorer.More():
        yield explorer.Current()
        explorer.Next()


def iter_unique_shapes(shape: Any, shape_type: Any):
    """Yield each distinct sub-shape once.

    ``TopExp_Explorer`` revisits shapes shared between parents - a face shared
    by two solids, an edge shared by two faces - so a solid's face count would
    otherwise be inflated. Deduplication goes through :class:`ShapeIndex` rather
    than ``TopTools_IndexedMapOfShape`` to keep this binding-independent.
    """
    seen = ShapeIndex()
    for sub in iter_shapes(shape, shape_type):
        before = len(seen)
        seen.identify(sub)
        if len(seen) > before:
            yield sub


def set_static_cval(name: str, value: str) -> bool:
    """``Interface_Static::SetCVal`` across bindings; True when it took effect.

    OCP exposes this as ``SetCVal_s`` and pythonocc as ``SetCVal``, so the bare
    attribute lookup silently misses on one of them - and a missed unit setting
    is invisible, not fatal: the reader keeps the file's own unit and every
    ``*_mm`` field quietly carries inches. Callers check the return value.
    """
    if Interface_Static is None:
        return False
    fn = _resolve_static((Interface_Static,), "SetCVal")
    if fn is None:
        return False
    # OCCT returns False when the static is not defined yet - the parameter is
    # only registered once the relevant controller has been initialised, so
    # this must be called after the reader exists, not before.
    return bool(fn(name, value))


def brep_read_fn():
    """``BRepTools::Read`` across bindings, or ``None`` when unavailable."""
    return _resolve_static((breptools, BRepTools), "Read")


def read_brep(shape: Any, path: str, builder: Any) -> Any:
    """``BRepTools::Read`` -> the reader's return value (``False`` on failure)."""
    fn = brep_read_fn()
    if fn is None:
        raise KernelUnavailable("BRepTools.Read unavailable in this binding")
    return fn(shape, path, builder)


def mesh_shape(shape: Any, linear: float, angular: float, relative: bool) -> None:
    """Triangulate every face of ``shape`` in place.

    ``linear`` is the chord deflection (mm, or a fraction of edge size when
    ``relative``), ``angular`` is in radians. The constructor performs the
    meshing on both bindings, so no separate ``Perform()`` call is made.
    """
    # OCCT keeps an existing triangulation that is finer than the one asked for,
    # so without this a coarser re-mesh of the same shape changes nothing.
    clean = _resolve_static((breptools, BRepTools), "Clean")
    if clean is None:
        raise KernelUnavailable("BRepTools.Clean unavailable in this binding")
    clean(shape)
    require_symbol("BRepMesh_IncrementalMesh")(shape, linear, relative, angular, True)


def face_triangles(face: Any) -> Optional[tuple]:
    """Triangulation of one face of a meshed shape, or ``None`` if it has none.

    Returns ``(positions, indices)``: float32 ``(N, 3)`` points in mm with the
    face's location applied, and uint32 ``(M, 3)`` 0-based triangles wound so
    that their normals point out of the material.
    """
    fn = _resolve_static((require_symbol("BRep_Tool"),), "Triangulation")
    if fn is None:
        raise KernelUnavailable("BRep_Tool.Triangulation unavailable in this binding")
    location = require_symbol("TopLoc_Location")()
    triangulation = fn(face, location)
    if triangulation is None:
        return None

    nodes = [triangulation.Node(i) for i in range(1, triangulation.NbNodes() + 1)]
    mirrored = False
    if not location.IsIdentity():
        transform = location.Transformation()
        nodes = [node.Transformed(transform) for node in nodes]
        mirrored = transform.IsNegative()
    positions = np.array([(n.X(), n.Y(), n.Z()) for n in nodes], dtype=np.float32)

    indices = np.array(
        [
            triangulation.Triangle(i).Get()
            for i in range(1, triangulation.NbTriangles() + 1)
        ],
        dtype=np.uint32,
    ).reshape(-1, 3) - np.uint32(1)
    # Triangles follow the surface's own normal. A REVERSED face (the same test
    # as faces.py) and a mirroring location each flip it, so swap two corners
    # when exactly one of them holds.
    if (face.Orientation() == TopAbs_REVERSED) != mirrored:
        indices = indices[:, [0, 2, 1]]
    return positions, indices


def face_triangulation_size(face: Any) -> tuple[int, int]:
    """``(nodes, triangles)`` of a meshed face, ``(0, 0)`` if it has none.

    Reads only the counts, so sizing a mesh costs far less than reading it.
    """
    fn = _resolve_static((require_symbol("BRep_Tool"),), "Triangulation")
    if fn is None:
        raise KernelUnavailable("BRep_Tool.Triangulation unavailable in this binding")
    triangulation = fn(face, require_symbol("TopLoc_Location")())
    if triangulation is None:
        return 0, 0
    return int(triangulation.NbNodes()), int(triangulation.NbTriangles())
