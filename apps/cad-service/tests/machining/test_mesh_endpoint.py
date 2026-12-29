"""Integration tests for ``POST /api/v1/cad/mesh``.

The router is mounted on a bare FastAPI app, as in ``test_endpoint.py``. The
response headers and error codes are a contract with the FAQS backend.
"""

from __future__ import annotations

import glob
import hashlib
import logging
import os
import tempfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import machining as machining_router
from app.machining import occ
from app.machining.config import MachiningConfig, get_machining_config
from app.machining.glb import read_glb
from app.machining import mesh as mesh_module
from app.machining.mesh import MESH_VERSION
from app.machining.schemas import MachiningErrorResponse

from . import fixtures
from .conftest import requires_kernel

ENDPOINT = "/api/v1/cad/mesh"
ANALYZE = "/api/v1/cad/analyze-machining"


@pytest.fixture(scope="module")
def client() -> TestClient:
    app = FastAPI()
    app.include_router(machining_router.router, prefix="/api/v1/cad")
    return TestClient(app)


def _post(client, url: str, path: str):
    with open(path, "rb") as fh:
        return client.post(url, files={"file": (os.path.basename(path), fh)})


def _temp_files() -> set:
    return set(glob.glob(f"{tempfile.gettempdir()}/machining-*"))


def _with_limit(monkeypatch, limit: int) -> None:
    config = MachiningConfig(mesh_max_bytes=limit)
    monkeypatch.setattr(machining_router, "get_machining_config", lambda: config)


def _record_builds(monkeypatch, sizes: list, estimates=None, tried=None) -> list:
    """Make write i return ``sizes[i]`` bytes and step k estimate ``estimates[k]``.

    Estimates default to 0, so every step is written. Returns the deflections
    written; ``tried`` collects the deflections triangulated.
    """
    steps: list = []
    tried = [] if tried is None else tried

    def fake_triangulate(plan, deflection):
        tried.append(deflection)
        return 0 if estimates is None else estimates[len(tried) - 1]

    def fake_write(plan, deflection):
        steps.append(deflection)
        return b"x" * sizes[len(steps) - 1]

    monkeypatch.setattr(mesh_module, "triangulate", fake_triangulate)
    monkeypatch.setattr(mesh_module, "write_mesh", fake_write)
    return steps


def test_mesh_size_limit_defaults_to_40_mib():
    assert MachiningConfig().mesh_max_bytes == 41943040
    assert get_machining_config().mesh_max_bytes == 41943040


@requires_kernel
@pytest.mark.parametrize(
    "build", [fixtures.plate_with_hole_pattern, fixtures.named_assembly]
)
def test_mesh_returns_glb_matching_analysis(client, tmp_path, build):
    path = build(tmp_path)
    with open(path, "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()
    analysis = _post(client, ANALYZE, path).json()
    before = _temp_files()

    response = _post(client, ENDPOINT, path)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "model/gltf-binary"
    assert response.headers["x-face-fingerprint"] == analysis["face_fingerprint"]
    assert response.headers["x-mesh-version"] == str(MESH_VERSION)
    assert response.headers["x-face-count"] == str(analysis["model"]["face_count"])
    assert response.headers["x-source-sha256"] == digest

    gltf, _ = read_glb(response.content)
    extras = gltf["asset"]["extras"]
    assert extras["faceFingerprint"] == analysis["face_fingerprint"]
    assert extras["sourceSha256"] == digest
    assert _temp_files() - before == set()


@requires_kernel
def test_mesh_nodes_carry_the_part_names(client, tmp_path):
    response = _post(client, ENDPOINT, fixtures.named_assembly(tmp_path))
    gltf, _ = read_glb(response.content)
    assert [node["name"] for node in gltf["nodes"]] == [
        "Base Plate",
        "Bolt M6",
        "Bolt M6",
        "Bolt M6",
    ]


@requires_kernel
def test_an_oversized_mesh_is_retried_coarser(monkeypatch, client, tmp_path):
    _with_limit(monkeypatch, 100)
    steps = _record_builds(monkeypatch, [300, 200, 100])

    response = _post(client, ENDPOINT, fixtures.plate_with_hole_pattern(tmp_path))

    assert response.status_code == 200
    assert response.content == b"x" * 100
    assert len(steps) == 3
    assert steps[0].linear < steps[1].linear < steps[2].linear


@requires_kernel
def test_too_large_is_413_not_decimated(monkeypatch, client, tmp_path):
    _with_limit(monkeypatch, 100)
    path = fixtures.plate_with_hole_pattern(tmp_path)
    before = _temp_files()

    response = _post(client, ENDPOINT, path)

    assert response.status_code == 413
    body = response.json()
    MachiningErrorResponse.model_validate(body)
    assert body["errors"][0]["code"] == "MESH_TOO_LARGE"
    assert body["errors"][0]["detail"]["limit_bytes"] == 100
    assert body["errors"][0]["detail"]["size_bytes"] > 100
    assert body["errors"][0]["detail"]["steps_tried"] == 5
    assert _temp_files() - before == set()


@requires_kernel
def test_the_whole_ladder_is_tried_before_giving_up(monkeypatch, client, tmp_path):
    _with_limit(monkeypatch, 100)
    steps = _record_builds(monkeypatch, [500, 400, 300, 200, 101])

    response = _post(client, ENDPOINT, fixtures.plate_with_hole_pattern(tmp_path))

    assert response.status_code == 413
    assert len(steps) == 5


@requires_kernel
def test_garbage_upload_is_400(client):
    before = _temp_files()
    response = client.post(
        ENDPOINT, files={"file": ("part.step", b"definitely not a STEP file")}
    )
    assert response.status_code == 400
    assert response.json()["errors"][0]["code"] == "CORRUPT_CAD_FILE"
    assert _temp_files() - before == set()


@requires_kernel
def test_a_surface_model_is_422(client, tmp_path):
    response = _post(client, ENDPOINT, fixtures.open_surface_patch(tmp_path))
    assert response.status_code == 422
    assert response.json()["errors"][0]["code"] == "NO_SOLID_GEOMETRY"


@requires_kernel
def test_an_upload_above_the_size_limit_is_413(monkeypatch, client):
    config = MachiningConfig(max_upload_bytes=1024)
    monkeypatch.setattr(machining_router, "get_machining_config", lambda: config)
    response = client.post(ENDPOINT, files={"file": ("big.step", b"x" * 5000)})
    assert response.status_code == 413
    assert response.json()["errors"][0]["code"] == "FILE_TOO_LARGE"


@requires_kernel
def test_unsupported_extension_is_415(client):
    response = client.post(ENDPOINT, files={"file": ("part.stl", b"solid\n")})
    assert response.status_code == 415
    assert response.json()["errors"][0]["code"] == "UNSUPPORTED_FORMAT"


def test_a_missing_kernel_is_503(monkeypatch, client):
    monkeypatch.setattr(occ, "kernel_available", lambda: False)
    response = client.post(ENDPOINT, files={"file": ("part.step", b"ISO-10303-21;")})
    assert response.status_code == 503
    assert response.json()["errors"][0]["code"] == "CAD_KERNEL_UNAVAILABLE"


@requires_kernel
def test_mesh_succeeds_with_info_logging_on(client, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    response = _post(client, ENDPOINT, fixtures.plate_with_hole_pattern(tmp_path))
    assert response.status_code == 200, response.text


def test_the_route_is_documented(client):
    responses = client.app.openapi()["paths"][ENDPOINT]["post"]["responses"]
    assert set(responses) >= {"200", "400", "413", "415", "422", "500", "503"}
    failed = responses["500"]["content"]["application/json"]["examples"]
    assert [e["value"]["errors"][0]["code"] for e in failed.values()] == ["MESH_FAILED"]
    assert set(responses["200"]["content"]) == {"model/gltf-binary"}
    assert set(responses["200"]["headers"]) == {
        "X-Face-Fingerprint",
        "X-Mesh-Version",
        "X-Face-Count",
        "X-Source-Sha256",
    }
    too_large = responses["413"]["content"]["application/json"]["examples"]
    assert set(too_large) == {"too_large", "mesh_too_large"}
    # The analysis route must not advertise the mesh-only code.
    analyze = client.app.openapi()["paths"][ANALYZE]["post"]["responses"]
    assert set(analyze["413"]["content"]["application/json"]["examples"]) == {
        "too_large"
    }


@requires_kernel
def test_when_every_estimate_is_over_no_glb_is_built(monkeypatch, client, tmp_path, caplog):
    _with_limit(monkeypatch, 100)
    written = _record_builds(monkeypatch, [], estimates=[900, 800, 700, 600, 500])
    caplog.set_level(logging.INFO, logger=machining_router.logger.name)

    response = _post(client, ENDPOINT, fixtures.plate_with_hole_pattern(tmp_path))

    assert response.status_code == 413
    detail = response.json()["errors"][0]["detail"]
    assert written == []
    assert detail == {
        "filename": "plate_with_hole_pattern.step",
        "size_bytes": 500,
        "limit_bytes": 100,
        "steps_tried": 5,
    }
    record = next(r for r in caplog.records if "MESH_TOO_LARGE" in r.getMessage())
    assert record.levelno == logging.WARNING
    assert "500 bytes" in record.getMessage()
    assert "limit 100" in record.getMessage()
    assert "5 of 5 steps" in record.getMessage()


@requires_kernel
def test_a_step_estimated_over_the_limit_is_skipped(monkeypatch, client, tmp_path):
    _with_limit(monkeypatch, 100)
    tried: list = []
    written = _record_builds(
        monkeypatch, [60], estimates=[900, 800, 50, 40, 30], tried=tried
    )

    response = _post(client, ENDPOINT, fixtures.plate_with_hole_pattern(tmp_path))

    assert response.status_code == 200
    assert response.content == b"x" * 60
    assert len(tried) == 3
    assert written == [tried[2]]


@requires_kernel
def test_success_is_logged_with_sizes_and_timing(client, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=machining_router.logger.name)
    response = _post(client, ENDPOINT, fixtures.named_assembly(tmp_path))
    assert response.status_code == 200
    record = next(r for r in caplog.records if r.getMessage().startswith("mesh complete"))
    text = record.getMessage()
    assert f"{response.headers['x-face-count']} faces" in text
    assert "4 solids" in text
    assert f"{len(response.content)} bytes" in text
    assert "step 1 of 5" in text
    assert text.rstrip().endswith(" s")


@requires_kernel
def test_an_unexpected_failure_is_500_mesh_failed(monkeypatch, client, tmp_path):
    def boom(*args, **kwargs):
        raise RuntimeError("kernel fell over")

    monkeypatch.setattr(machining_router, "prepare_mesh", boom)
    before = _temp_files()
    response = _post(client, ENDPOINT, fixtures.plate_with_hole_pattern(tmp_path))
    assert response.status_code == 500
    body = response.json()
    MachiningErrorResponse.model_validate(body)
    assert body["errors"][0]["code"] == "MESH_FAILED"
    assert "kernel fell over" in body["errors"][0]["message"]
    assert _temp_files() - before == set()


def _brep_box(tmp_path) -> str:
    path = str(tmp_path / "box.brep")
    write = occ._resolve_static((occ.breptools, occ.BRepTools), "Write")
    write(fixtures._box(0, 0, 0, 10, 20, 30), path)
    return path


@requires_kernel
def test_part_names_are_read_only_for_step(monkeypatch, client, tmp_path):
    calls: list = []
    real = machining_router.read_part_names

    def spy(path, solids):
        calls.append(path)
        return real(path, solids)

    monkeypatch.setattr(machining_router, "read_part_names", spy)

    response = _post(client, ENDPOINT, _brep_box(tmp_path))
    assert response.status_code == 200, response.text
    assert calls == []
    gltf, _ = read_glb(response.content)
    assert [n["name"] for n in gltf["nodes"]] == ["Part 1"]

    response = _post(client, ENDPOINT, fixtures.named_assembly(tmp_path))
    assert response.status_code == 200 and len(calls) == 1
