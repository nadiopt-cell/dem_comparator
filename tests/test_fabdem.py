"""Cancellation tests for the HuggingFace-backed FABDEM source."""
from __future__ import annotations

import pytest

from conftest import HAVE_QGIS  # noqa: F401  (ensures stubs load first)

from dem_comparator.core.extent_utils import COMMON_CRS, ExtentInfo, QgsRectangle
from dem_comparator.core.orchestrator import OrchestratorCancelled
from dem_comparator.sources import fabdem
from dem_comparator.sources.fabdem import FABDEMSource


def _extent() -> ExtentInfo:
    return ExtentInfo(QgsRectangle(8.0, 46.0, 8.02, 46.02), COMMON_CRS)


def test_fabdem_cancelled_before_head_probes(tmp_path, monkeypatch):
    source = FABDEMSource(str(tmp_path))
    monkeypatch.setattr(
        fabdem, "_head_ok", lambda url: pytest.fail("HEAD must not run")
    )

    with pytest.raises(OrchestratorCancelled):
        source.download(
            _extent(),
            str(tmp_path / "out.tif"),
            is_cancelled=lambda: True,
        )


def test_fabdem_cancelled_before_tile_fetch(tmp_path, monkeypatch):
    source = FABDEMSource(str(tmp_path))
    monkeypatch.setattr(fabdem, "_head_ok", lambda url: True)
    monkeypatch.setattr(
        fabdem,
        "download_to_file",
        lambda *a, **k: pytest.fail("tile download must not start"),
    )

    checks = {"n": 0}

    def is_cancelled() -> bool:
        checks["n"] += 1
        # First check is the HEAD loop; the second precedes the download.
        return checks["n"] > 1

    with pytest.raises(OrchestratorCancelled):
        source.download(
            _extent(),
            str(tmp_path / "out.tif"),
            is_cancelled=is_cancelled,
        )
