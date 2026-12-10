"""Pure helpers of the non-Planetary-Computer sources.

FABDEM (HuggingFace) and SRTM (AWS Skadi) derive their tile URLs from the
AOI with fixed 1-degree grid rules. A regression there silently downloads
the wrong neighbour tile, so the naming helpers are tested explicitly.
No network access is performed here.
"""
from __future__ import annotations

import pytest

from conftest import HAVE_QGIS  # noqa: F401  (ensures stubs load first)

from dem_comparator.core.orchestrator import OrchestratorCancelled
from dem_comparator.sources import fabdem, srtm


def test_srtm_tile_name_hemispheres():
    assert srtm._tile_name(46, 8) == "N46E008"
    assert srtm._tile_name(-46, -8) == "S46W008"
    assert srtm._tile_name(0, 0) == "N00E000"


def test_srtm_tile_url_uses_three_letter_folder():
    assert srtm._tile_url(46, 8).endswith("/N46/N46E008.hgt.gz")
    assert srtm._tile_url(-46, -8).endswith("/S46/S46W008.hgt.gz")


def test_srtm_bbox_covering_one_cell():
    assert srtm._tiles_intersecting_bbox((8.0, 46.0, 8.02, 46.02)) == [(46, 8)]


def test_srtm_bbox_covering_four_cells():
    tiles = srtm._tiles_intersecting_bbox((8.0, 46.0, 9.0, 47.0))
    assert tiles == [(46, 8), (46, 9), (47, 8), (47, 9)]


def test_srtm_bbox_is_clamped_to_60_degrees():
    tiles = srtm._tiles_intersecting_bbox((8.0, 70.0, 9.0, 75.0))
    assert tiles == [(60, 8), (60, 9)]


def test_fabdem_tile_and_group_names():
    assert fabdem._tile_id(46, 8) == "N46E008"
    assert fabdem._tile_id(-46, -8) == "S46W008"
    assert fabdem._group_id(40, 0) == "N40E000-N50E010_FABDEM_V1-2"


def test_fabdem_one_degree_bbox_yields_one_tile():
    assert fabdem._tiles_intersecting_bbox((8.0, 46.0, 8.02, 46.02)) == [(46, 8)]


def test_source_metadata():
    assert fabdem.FABDEMSource.vertical_datum == "EGM2008"
    assert srtm.SRTMSource.vertical_datum == "EGM96"


def test_srtm_tile_cancellation_propagates(tmp_path, monkeypatch):
    source = srtm.SRTMSource(str(tmp_path))

    def cancel_download(*args, **kwargs):
        raise OrchestratorCancelled("cancelled")

    monkeypatch.setattr(srtm, "download_to_file", cancel_download)
    with pytest.raises(OrchestratorCancelled):
        source._ensure_tile(46, 8)
