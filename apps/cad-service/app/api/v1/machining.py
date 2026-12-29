"""``POST /api/v1/cad/analyze-machining`` and ``POST /api/v1/cad/mesh``.

The controller is intentionally thin: it validates the upload, hands the file
to :mod:`app.machining`, and guarantees the temporary file is removed. All geometry work lives in ``app.machining``.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from ...machining import occ
from ...machining.config import get_machining_config
from ...machining.mesh import MESH_VERSION, mesh_within_limit, prepare_mesh
from ...machining.openapi import error_responses, mesh_responses, success_responses
from ...machining.parser import (
    SUPPORTED_FORMATS,
    CADParseError,
    CADParser,
    remove_quietly,
    sanitize_filename,
    validate_extension,
)
from ...machining.part_names import read_part_names
from ...machining.schemas import (
    ANALYSIS_VERSION,
    AnalysisError,
    MachiningAnalysisOptions,
    MachiningAnalysisResponse,
    MachiningErrorResponse,
    UnitSystem,
)
from ...machining.service import analyze_machining, fingerprint_face_details
from ...machining.topology import TopologyAnalyzer

logger = logging.getLogger(__name__)

router = APIRouter()


def _error(status_code: int, code: str, message: str, detail: Optional[dict] = None) -> JSONResponse:
    body = MachiningErrorResponse(
        analysis_version=ANALYSIS_VERSION,
        errors=[AnalysisError(code=code, message=message, detail=detail)],
    )
    return JSONResponse(status_code=status_code, content=body.model_dump(mode="json"))


ENDPOINT_DESCRIPTION = """
Deterministically extracts geometry, topology and machining features from a
**STEP**, **IGES** or **BREP** file using the OpenCASCADE kernel.

This endpoint answers one question: **what geometry exists?**

It deliberately does *not* answer how much machining costs, which machine or
process to use, what the hourly rate is, or what the price should be. Those
belong to downstream services. **No LLM is involved** - the same file always
produces the same JSON.

### What you get back

| Section | Contents |
|---|---|
| `model`, `topology` | Solid/shell/face/edge/vertex counts, validity, open shells |
| `geometry` | Bounding box, volume, surface area, centre of mass, inertia |
| `surface_summary` | Face-type histogram (plane, cylinder, cone, torus, freeform) |
| `features` | Holes, bores, pockets, slots, bosses, threads, fillets, chamfers |
| `feature_patterns` | Repeated features grouped as linear / circular / rectangular |
| `machining_flags` | `DEEP_HOLE`, `NARROW_SLOT`, ... against configurable thresholds |
| `machining_constraints` | Geometric maximum tool diameter per feature |
| `accessibility`, `setup_analysis` | Ray-cast reachability from the six principal directions |
| `stock_analysis` | Bounding-box estimate, always marked `estimated` |
| `suggestions` | Best-guess inferences (currently `stock_form`) kept apart from the measured facts above |
| `complexity_indicators` | Deterministic counts - no score, no difficulty rating |
| `pmi` | Metadata the file declares, tagged `CAD_METADATA` |

### Evidence, not guesses

Every feature carries a `detection` block naming the method, a confidence and
the supporting evidence. When geometry genuinely cannot settle a
classification, the feature is returned with `status: "ambiguous"` and a
`reason` instead of a guess - see the **ambiguous** response example.

A thread designation is **never** inferred from diameter: a 6.8 mm hole is the
tap drill for M8, but that is a manufacturing decision, not a geometric fact.

### Suggestions - not certain, not facts

`suggestions` holds classifications inferred from evidence that could point
another way, kept apart from the measured geometry above so a consumer never
mistakes a guess for a fact. Everything in this section can be wrong; nothing
in `model`, `geometry`, `features` or `stock_analysis` can.

`suggestions.stock_form` classifies the envelope as `SHEET`, `PLATE`,
`ROUND_BAR`, `SQUARE_BAR`, `RECTANGULAR_BAR` or `BLOCK`.

Flat stock is decided on extent ratios. A *formed* part is caught next - a bent
bracket has the envelope of a block, so its constant wall thickness is the only
evidence left; `sheet_evidence.formed` then flags that `sorted_dimensions_mm`
is the folded envelope, not the flat blank, which this endpoint does not
compute. Everything else is first checked for
being a body of revolution, since extents alone cannot tell round bar from
square bar: coaxial external cylinders are grouped, and a group qualifies when
the cross-section is round, its largest diameter fills that cross-section, and
its faces span most of the axis. The axis need not be the long one - a ring
turns about its shortest extent - and the outside diameter need not be a single
face, so a stepped shaft is read as the union of its coaxial faces.

The cutoffs are configuration, and a part sitting on a boundary comes back
`status: "ambiguous"` with both candidates rather than a coin flip.

This is a statement about *proportions*, not procurement: it does not claim the
stock exists in the required alloy, is available in that size, or is the
cheapest route. `bounds_method` reports `obb` when an oriented bounding box was
available and `aabb` when it was not - the axis-aligned fallback misjudges
parts modelled off-axis.

### Units

Analysis always runs in millimetres. With `unit_system=imperial` values are
converted to inches and `units` becomes `"in"`; field names keep their `_mm`
suffix so the schema is stable across unit systems, and direction vectors are
never scaled.

### Performance

Detection is O(faces) with an O(faces²) thin-wall scan that is skipped above
1500 planar faces. Uploads are streamed to disk and capped, and the file is
removed on every exit path.
"""


@router.post(
    "/analyze-machining",
    summary="Extract machining-relevant geometry from a CAD file",
    description=ENDPOINT_DESCRIPTION,
    response_model=MachiningAnalysisResponse,
    response_description=(
        "Normalized geometry and machining features. Contains no cost, machine "
        "selection or pricing information by design."
    ),
    responses={**success_responses(), **error_responses()},
    openapi_extra={
        "requestBody": {
            "content": {
                "multipart/form-data": {
                    "encoding": {"file": {"contentType": "model/step, model/iges"}}
                }
            }
        }
    },
)
async def analyze_machining_endpoint(
    request: Request,
    file: UploadFile = File(
        ...,
        description=(
            "The CAD file. Accepted extensions: `.step`, `.stp`, `.iges`, "
            "`.igs`, `.brep`, `.brp`. The extension is validated before the "
            "body is read, and the upload is size-capped while streaming."
        ),
    ),
    unit_system: UnitSystem = Form(
        UnitSystem.metric,
        description=(
            "`metric` returns millimetres (default). `imperial` returns inches "
            "and sets `units` to `in`; field names keep their `_mm` suffix so "
            "the schema is stable across unit systems."
        ),
    ),
    include_face_details: bool = Form(
        False,
        description=(
            "Return one `face_details` record per face - surface type, area, "
            "bounding box, axis, radius, cone angle, concavity. Adds roughly "
            "300 bytes per face, so it is off by default."
        ),
    ),
    include_feature_details: bool = Form(
        True,
        description=(
            "Return individual features. Set `false` for aggregate counts only "
            "(`complexity_indicators` and the fillet/chamfer summaries still "
            "reflect every feature found)."
        ),
    ),
    include_debug_geometry: bool = Form(
        False,
        description=(
            "Return the face-adjacency graph, unclassified face ids and "
            "per-stage timings. For diagnosing detection, not for production "
            "consumers."
        ),
    ),
    include_topology_entities: bool = Form(
        False,
        description=(
            "Return selectable faces, edges and vertices with their "
            "coordinates, for a 3D viewer. Capped per category; the counts "
            "always report the model total."
        ),
    ),
):
    config = get_machining_config()

    if not occ.kernel_available():
        return _error(
            503,
            "CAD_KERNEL_UNAVAILABLE",
            (
                "No OpenCASCADE binding is installed. Install 'OCP' (preferred) "
                "or 'pythonocc-core' from conda-forge."
            ),
        )

    filename = sanitize_filename(file.filename)
    try:
        # Reject the extension before reading a single byte off the wire.
        validate_extension(filename)
    except CADParseError as exc:
        return _error(
            exc.status_code,
            exc.code,
            exc.message,
            {"filename": filename, "supported": sorted(SUPPORTED_FORMATS)},
        )

    parser = CADParser(config)
    temp_path: Optional[str] = None

    try:
        temp_path, size, digest = await parser.stream_upload_to_temp(file, filename)

        options = MachiningAnalysisOptions(
            unit_system=unit_system,
            include_face_details=include_face_details,
            include_feature_details=include_feature_details,
            include_debug_geometry=include_debug_geometry,
            include_topology_entities=include_topology_entities,
        )

        # Import and analysis are CPU-bound OCCT work; keep the event loop free.
        payload = await run_in_threadpool(
            _load_and_analyze, parser, temp_path, filename, size, digest, options
        )

        # A payload that reports success=False means the pipeline could not
        # produce an analysis; returning 200 for that would make a total
        # failure indistinguishable from a clean result.
        if not payload.get("success", False):
            first = (payload.get("errors") or [{}])[0]
            logger.error(
                "machining analysis produced no result for %s: %s",
                filename,
                first.get("code"),
            )
            return JSONResponse(status_code=500, content=payload)

        logger.info(
            "machining analysis complete",
            extra={
                "filename": filename,
                "sha256": digest,
                "faces": payload.get("model", {}).get("face_count"),
                "duration_ms": payload.get("analysis_duration_ms"),
            },
        )
        return JSONResponse(status_code=200, content=payload)

    except CADParseError as exc:
        logger.info("machining analysis rejected: %s (%s)", exc.message, exc.code)
        return _error(exc.status_code, exc.code, exc.message, {"filename": filename})
    except occ.KernelUnavailable as exc:
        return _error(503, "CAD_KERNEL_UNAVAILABLE", str(exc))
    except Exception as exc:
        logger.exception("machining analysis failed for %s", filename)
        return _error(
            500,
            "ANALYSIS_FAILED",
            f"Analysis failed unexpectedly: {type(exc).__name__}: {exc}",
            {"filename": filename},
        )
    finally:
        # The temp file is removed on every path, including client disconnect.
        remove_quietly(temp_path)
        try:
            await file.close()
        except Exception:
            pass


def _load_and_analyze(parser, path, filename, size, digest, options):
    loaded = parser.load(path, filename, size, digest)
    return analyze_machining(loaded, options, parser.config)


MESH_DESCRIPTION = """
Triangulates a **STEP**, **IGES** or **BREP** file into a binary glTF (GLB)
whose triangle ranges carry the face ids of `analyze-machining`, so a viewer can
highlight exactly the faces a feature names.

One node per solid, in millimetres and in the analysis coordinates. Each mesh
lists `extras.faceRanges` as `[faceId, firstTriangle, triangleCount]`.

A mesh above the configured size limit is rebuilt with a coarser deflection.
Triangles are never decimated: a model still too large at the coarsest step is
rejected with `MESH_TOO_LARGE`.
"""


@router.post(
    "/mesh",
    summary="Mesh a CAD file into a face-linked GLB",
    description=MESH_DESCRIPTION,
    response_class=Response,
    responses=mesh_responses(),
)
async def mesh_endpoint(
    file: UploadFile = File(
        ...,
        description="The CAD file. Same formats and size cap as `analyze-machining`.",
    ),
):
    config = get_machining_config()

    if not occ.kernel_available():
        return _error(
            503,
            "CAD_KERNEL_UNAVAILABLE",
            (
                "No OpenCASCADE binding is installed. Install 'OCP' (preferred) "
                "or 'pythonocc-core' from conda-forge."
            ),
        )

    filename = sanitize_filename(file.filename)
    try:
        validate_extension(filename)
    except CADParseError as exc:
        return _error(
            exc.status_code,
            exc.code,
            exc.message,
            {"filename": filename, "supported": sorted(SUPPORTED_FORMATS)},
        )

    parser = CADParser(config)
    temp_path: Optional[str] = None

    try:
        temp_path, size, digest = await parser.stream_upload_to_temp(file, filename)

        started = time.perf_counter()
        outcome, headers, solid_count = await run_in_threadpool(
            _load_and_mesh, parser, temp_path, filename, size, digest
        )
        seconds = time.perf_counter() - started

        if outcome.glb is None:
            # The only record of how large rejected models are in production.
            logger.warning(
                "MESH_TOO_LARGE for %s: at least %d bytes after %d of %d steps, "
                "limit %d, %.2f s",
                filename,
                outcome.smallest_bytes,
                outcome.steps_tried,
                outcome.ladder_length,
                config.mesh_max_bytes,
                seconds,
            )
            return _error(
                413,
                "MESH_TOO_LARGE",
                (
                    f"The mesh is at least {outcome.smallest_bytes} bytes even at "
                    f"the coarsest deflection, above the {config.mesh_max_bytes} "
                    "byte limit."
                ),
                {
                    "filename": filename,
                    "size_bytes": outcome.smallest_bytes,
                    "limit_bytes": config.mesh_max_bytes,
                    "steps_tried": outcome.steps_tried,
                },
            )

        # "filename" is a reserved LogRecord attribute, so it is not in `extra`.
        logger.info(
            "mesh complete for %s: %s faces, %d solids, %d bytes, step %d of %d, %.2f s",
            filename,
            headers["X-Face-Count"],
            solid_count,
            len(outcome.glb),
            outcome.step + 1,
            outcome.ladder_length,
            seconds,
        )
        return Response(content=outcome.glb, media_type="model/gltf-binary", headers=headers)

    except CADParseError as exc:
        logger.info("mesh rejected: %s (%s)", exc.message, exc.code)
        return _error(exc.status_code, exc.code, exc.message, {"filename": filename})
    except occ.KernelUnavailable as exc:
        return _error(503, "CAD_KERNEL_UNAVAILABLE", str(exc))
    except Exception as exc:
        logger.exception("meshing failed for %s", filename)
        return _error(
            500,
            "MESH_FAILED",
            f"Meshing failed unexpectedly: {type(exc).__name__}: {exc}",
            {"filename": filename},
        )
    finally:
        remove_quietly(temp_path)
        try:
            await file.close()
        except Exception:
            pass


def _load_and_mesh(parser, path, filename, size, digest):
    """``(MeshOutcome, response headers, solid count)``.

    Walks the deflection ladder until the GLB fits; ``outcome.glb`` is None when
    no step does, for the caller to reject.
    """
    config = parser.config
    loaded = parser.load(path, filename, size, digest)
    model = TopologyAnalyzer(config).build(loaded.shape)
    # The same function the analysis fingerprint comes from, so the two match.
    face_details = fingerprint_face_details(model, config)
    part_names = None
    if loaded.file_format == "STEP":  # IGES and BREP carry no XCAF names
        solids = list(occ.iter_unique_shapes(loaded.shape, occ.TopAbs_SOLID))
        part_names = read_part_names(loaded.path, solids)
    plan = prepare_mesh(loaded, model, part_names, face_details)

    outcome = mesh_within_limit(plan, config.mesh_max_bytes)

    headers = {
        "X-Face-Fingerprint": plan.fingerprint,
        "X-Mesh-Version": str(MESH_VERSION),
        "X-Face-Count": str(len(model.faces)),
        "X-Source-Sha256": digest,
    }
    return outcome, headers, len(plan.solids)


@router.get(
    "/analyze-machining/capabilities",
    summary="Report kernel availability and effective analysis thresholds",
    description=(
        "Cheap pre-flight check. Confirms a CAD kernel is loaded and reports "
        "every threshold currently in force, so you can see what the detectors "
        "will do before uploading anything.\n\n"
        "Thresholds come from `app/machining/machining_config.json`, overridden "
        "by `$MACHINING_CONFIG_PATH` and then by `MACHINING_<FIELD>` "
        "environment variables."
    ),
    response_description="Kernel status, accepted formats, limits and thresholds",
    responses={
        200: {
            "content": {
                "application/json": {
                    "example": {
                        "analysis_version": "1.0",
                        "kernel_available": True,
                        "kernel": "OCP",
                        "supported_input_formats": ["BREP", "IGES", "STEP"],
                        "supported_extensions": [
                            ".brep", ".brp", ".iges", ".igs", ".step", ".stp",
                        ],
                        "max_upload_bytes": 104857600,
                        "max_faces": 50000,
                        "unit_systems": ["metric", "imperial"],
                        "thresholds": {
                            "deep_hole_depth_diameter_ratio": 5.0,
                            "stock_allowance_mm": 2.5,
                            "slot_min_aspect_ratio": 3.0,
                        },
                        "note": (
                            "This service extracts geometry only. It produces no "
                            "cost, process selection, machine selection, or price."
                        ),
                    }
                }
            }
        }
    },
)
async def capabilities():
    config = get_machining_config()
    return {
        "analysis_version": ANALYSIS_VERSION,
        # A binding can import and still be unusable - a partial OCCT install
        # loads TopoDS but not STEPControl. Reporting only `kernel_available`
        # made this endpoint answer 200/True right up to the 500 on upload.
        "kernel_available": occ.kernel_available() and not occ.broken_symbols(),
        "kernel": occ.kernel_name(),
        "kernel_binding_importable": occ.kernel_available(),
        "kernel_missing_symbols": occ.broken_symbols(),
        "kernel_import_failures": occ.import_failures,
        "supported_input_formats": sorted({v for v in SUPPORTED_FORMATS.values()}),
        "supported_extensions": sorted(SUPPORTED_FORMATS),
        "max_upload_bytes": config.max_upload_bytes,
        "max_faces": config.max_faces,
        "unit_systems": [u.value for u in UnitSystem],
        "thresholds": config.model_dump(),
        "note": (
            "This service extracts geometry only. It produces no cost, process "
            "selection, machine selection, or price."
        ),
    }
