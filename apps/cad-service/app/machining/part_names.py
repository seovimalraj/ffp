"""Best-effort part names for the mesh nodes, from a second XCAF read.

The analysis loads the plain STEP shape, which carries no product names. This
module reads the file again through XCAF, walks the assembly tree to its leaf
solids in order, and pairs leaf k with analysis solid k. A pair is accepted
only when both solids have the same bounding box and volume (1e-3 relative),
because a wrong name is worse than "Part k". Any failure gives "Part k".
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from typing import Any, Iterator, Optional

from . import occ
from .pmi import read_xcaf_document

logger = logging.getLogger(__name__)

#: Relative tolerance for the bounding-box and volume checks.
_MATCH_TOLERANCE = 1e-3
#: Guards against a cyclic or absurdly deep assembly tree.
_MAX_DEPTH = 32
#: Separator before "body k" for a product whose shape holds several solids.
_BODY_SEPARATOR = " \u2013 body "

# Names the STEP writer or OCCT's reader invent when a part has none. None of
# them names a part, so they count as no name:
# - "Open CASCADE STEP translator 7.9 1.1": OCCT's default product name;
# - "=>[0:1:1:2]": a label entry, given to instances written through XCAF;
# - "NAUO12": a NEXT_ASSEMBLY_USAGE_OCCURRENCE entity id.
_GENERATED_NAME = re.compile(r"^(Open CASCADE STEP translator\b.*|=>\[[0-9:]+\]|NAUO\d+)$")
# On an instance (component) label only: OCCT names an unnamed instance after
# its NAUO id, a bare counter ("1", "2", ... or "13" later in the process). On
# a product label digits are kept, since they may be a real part number.
_INSTANCE_COUNTER = re.compile(r"^\d+$")


@dataclass
class PartName:
    display: str
    raw: Optional[str]


# -- clean_part_name: port of part-display-name.ts getSafePartDisplayName ------

# JavaScript's \s and String.prototype.trim() set. Python's \s and str.strip()
# differ (they include U+001C-U+001F and U+0085, and exclude U+FEFF).
_JS_WS = "\t\n\u000b\u000c\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_TRIM = re.compile(f"^[{_JS_WS}]+|[{_JS_WS}]+$")
_CONTROLS = re.compile("[\u0000-\u001f\u007f-\u009f]")
_SPACES = re.compile(f"[{_JS_WS}]+")
_LATIN1_MOJIBAKE = re.compile("[\u00c3\u00c2\u00d0\u00d1][\u0080-\u00bf]")
_CP1252_MOJIBAKE = re.compile("\u00e2[\u0080-\u00bf]")
_ALNUM = re.compile("[A-Za-z0-9]")
_SYMBOL = re.compile(f"[^A-Za-z0-9{_JS_WS}_.\\-()\\[\\]{{}}]")


def _is_likely_unreadable(value: str) -> bool:
    if "\ufffd" in value:
        return True
    if _LATIN1_MOJIBAKE.search(value) or _CP1252_MOJIBAKE.search(value):
        return True
    return not _ALNUM.search(value) and bool(_SYMBOL.search(value))


def _readable(raw: Any) -> Optional[str]:
    """The cleaned name, or None when it is blank or looks garbled."""
    if not isinstance(raw, str):
        return None
    cleaned = _TRIM.sub("", raw)
    cleaned = _CONTROLS.sub("", cleaned)
    cleaned = _TRIM.sub("", _SPACES.sub(" ", cleaned))
    if not cleaned or _is_likely_unreadable(cleaned):
        return None
    return cleaned


def clean_part_name(raw: Optional[str], index: int) -> str:
    """A display name for solid ``index``: the cleaned name or ``Part {index+1}``."""
    return _readable(raw) or f"Part {index + 1}"


# -- XCAF walk -------------------------------------------------------------------


@dataclass
class _Leaf:
    shape: Any  # one solid, located in the model's coordinates
    raw: Optional[str]
    body: Optional[int]  # 1-based, when the product holds several solids


def _label_name(label: Any, instance: bool = False) -> Optional[str]:
    attribute = occ.TDataStd_Name()
    if not label.FindAttribute(occ.static_method(occ.TDataStd_Name, "GetID")(), attribute):
        return None
    value = attribute.Get()
    text = value.ToExtString() if hasattr(value, "ToExtString") else str(value)
    text = str(text).strip()
    if not text or _GENERATED_NAME.match(text):
        return None
    if instance and _INSTANCE_COUNTER.match(text):
        return None
    return text


def _xcaf_leaves(path: str) -> Optional[list[_Leaf]]:
    """Leaf solids of the XCAF tree in depth-first order, or None."""
    if occ.XCAFDoc_ShapeTool is None or occ.TDF_LabelSequence is None:
        return None
    doc = read_xcaf_document(path, colors=False, materials=False, gdt=False, millimetres=True)
    if doc is None:
        return None
    tool_class = occ.XCAFDoc_ShapeTool
    is_assembly = occ.static_method(tool_class, "IsAssembly")
    get_components = occ.static_method(tool_class, "GetComponents")
    get_referred = occ.static_method(tool_class, "GetReferredShape")
    get_shape = occ.static_method(tool_class, "GetShape")
    get_location = occ.static_method(tool_class, "GetLocation")

    shape_tool = occ.static_method(occ.XCAFDoc_DocumentTool, "ShapeTool")(doc.Main())
    free = occ.TDF_LabelSequence()
    shape_tool.GetFreeShapes(free)

    leaves: list[_Leaf] = []

    def product(label: Any, location: Any, name: Optional[str], depth: int) -> None:
        if depth > _MAX_DEPTH:
            raise ValueError("assembly tree too deep")
        if is_assembly(label):
            children = occ.TDF_LabelSequence()
            get_components(label, children, False)
            for i in range(1, children.Length() + 1):
                component = children.Value(i)
                referred = occ.TDF_Label()
                if not get_referred(component, referred):
                    raise ValueError("component without a referred shape")
                child_location = location.Multiplied(get_location(component))
                child_name = _label_name(component, instance=True) or _label_name(referred)
                product(referred, child_location, child_name, depth + 1)
            return
        shape = get_shape(label).Moved(location)
        solids = list(occ.iter_unique_shapes(shape, occ.TopAbs_SOLID))
        for j, solid in enumerate(solids):
            leaves.append(_Leaf(solid, name, j + 1 if len(solids) > 1 else None))

    for i in range(1, free.Length() + 1):
        label = free.Value(i)
        product(label, occ.TopLoc_Location(), _label_name(label), 0)
    return leaves


# -- pairing ---------------------------------------------------------------------


def _close(a: float, b: float, scale: float) -> bool:
    return abs(a - b) <= _MATCH_TOLERANCE * scale


def _signature(solid: Any) -> tuple[tuple[float, ...], float]:
    box = occ.Bnd_Box()
    occ.add_to_bbox(solid, box, False)
    corners = tuple(float(v) for v in box.Get())
    return corners, abs(float(occ.volume_props(solid).Mass()))


def _same_solid(a: Any, b: Any) -> bool:
    """Same bounding box (diagonal and corners) and volume, 1e-3 relative.

    The corners are checked as well as the diagonal so that two equal parts in
    different places (bolt 1 vs bolt 2) do not pair across a reordering.
    """
    corners_a, volume_a = _signature(a)
    corners_b, volume_b = _signature(b)
    diag_a = math.dist(corners_a[:3], corners_a[3:])
    diag_b = math.dist(corners_b[:3], corners_b[3:])
    scale = max(diag_a, diag_b)
    if scale <= 0 or not _close(diag_a, diag_b, scale):
        return False
    if not all(_close(p, q, scale) for p, q in zip(corners_a, corners_b)):
        return False
    return _close(volume_a, volume_b, max(volume_a, volume_b))


def _paired(leaves: list[_Leaf], solids: list[Any]) -> Iterator[PartName]:
    for k, solid in enumerate(solids):
        fallback = PartName(f"Part {k + 1}", None)
        leaf = leaves[k] if k < len(leaves) else None
        if leaf is None or leaf.raw is None:
            yield fallback
            continue
        try:
            same = _same_solid(leaf.shape, solid)
        except Exception as exc:
            logger.debug("Part name check for solid %s failed: %s", k, exc)
            same = False
        if not same:
            yield fallback
            continue
        cleaned = _readable(leaf.raw)
        if cleaned is None:
            yield PartName(fallback.display, leaf.raw)
        elif leaf.body is not None:
            yield PartName(f"{cleaned}{_BODY_SEPARATOR}{leaf.body}", leaf.raw)
        else:
            yield PartName(cleaned, leaf.raw)


def read_part_names(path: str, solids: list[Any]) -> list[PartName]:
    """One ``PartName`` per solid, in order. Never raises.

    On any failure every entry is ``PartName("Part k", None)``; a solid whose
    XCAF leaf does not match it gets that fallback alone.
    """
    fallback = [PartName(f"Part {k + 1}", None) for k in range(len(solids))]
    if not solids:
        return fallback
    try:
        leaves = _xcaf_leaves(path)
        if leaves is None:
            return fallback
        if len(leaves) != len(solids):
            logger.info(
                "XCAF tree has %d leaf solids, the analysis %d; pairing by order",
                len(leaves),
                len(solids),
            )
        return list(_paired(leaves, solids))
    except Exception as exc:
        logger.info("Part names unavailable, using Part k: %s", exc)
        return fallback
