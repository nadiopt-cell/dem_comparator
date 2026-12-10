"""Regression tests for per-source nodata handling (NASADEM vs Copernicus).

NASADEM COGs use -32768 as their void value, while Copernicus GLO-30 and
FABDEM use -9999. Forcing a single ``srcNodata`` for the whole mosaic used
to promote NASADEM voids into valid -32 km elevations.
"""
from __future__ import annotations

import numpy as np

from conftest import HAVE_GDAL  # noqa: F401  (ensures stubs load first)


def _make_tile(path, x0, nodata):
    from osgeo import gdal, osr

    gdal.UseExceptions()
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    ds = gdal.GetDriverByName("GTiff").Create(str(path), 10, 10, 1, gdal.GDT_Float32)
    ds.SetProjection(srs.ExportToWkt())
    ds.SetGeoTransform((x0, 0.001, 0.0, 46.01, 0.0, -0.001))
    arr = np.full((10, 10), 100.0, dtype=np.float32)
    arr[0, 0] = nodata
    band = ds.GetRasterBand(1)
    band.WriteArray(arr)
    band.SetNoDataValue(nodata)
    ds = None


def test_vrt_uses_each_sources_own_nodata(tmp_path, require_gdal):
    from osgeo import gdal

    from dem_comparator.core.align import NODATA
    from dem_comparator.core.pc_mosaic import build_vrt_for_items, cleanup_vrt

    left = tmp_path / "left.tif"
    right = tmp_path / "right.tif"
    _make_tile(left, 8.000, -32768.0)
    _make_tile(right, 8.010, -9999.0)

    vrt_path = build_vrt_for_items([str(left), str(right)])
    try:
        ds = gdal.Open(vrt_path)
        arr = ds.GetRasterBand(1).ReadAsArray()
        ds = None
        assert arr.shape == (10, 20)
        assert arr[0, 0] == NODATA, "NASADEM -32768 void must become VRT nodata"
        assert arr[0, 10] == NODATA, "Copernicus -9999 void must stay nodata"
        assert np.count_nonzero(arr == 100.0) == 198
    finally:
        cleanup_vrt(vrt_path)
