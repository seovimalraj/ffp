"""Fingerprint of a model's face list.

It pairs a stored analysis with a mesh produced later: both must number and
measure the faces identically. The FAQS backend recomputes it from stored
``face_details`` with the same function, so the formula is a contract - change
it in both places or not at all.
"""

from __future__ import annotations

import hashlib
from typing import Any, Iterable, Mapping


def _number(value: float) -> str:
    # "+ 0.0" turns -0.0 into 0.0, so a rounded-away negative is not "-0.00".
    return f"{round(value, 2) + 0.0:.2f}"


def _line(face: Mapping[str, Any]) -> str:
    centroid = face["centroid"]
    point = (
        "-"
        if centroid is None
        else ",".join(_number(centroid[axis]) for axis in ("x", "y", "z"))
    )
    return (
        f"{face['face_id']}:{face['surface_type']}:{_number(face['area_mm2'])}:{point}"
    )


def face_fingerprint(face_details: Iterable[Mapping[str, Any]]) -> str:
    """SHA-256 hex over the faces of ``FaceDetail.model_dump(mode="json")``.

    Values must be the millimetre ones, not an imperial payload's.
    """
    faces = sorted(face_details, key=lambda face: face["face_id"])
    text = "\n".join(_line(face) for face in faces)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
